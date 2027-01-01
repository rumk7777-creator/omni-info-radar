"""V1.1 Phase 1 (P0) 端到端集成测试：Web API → SQLite → 运行器/零模型重排 → 最终排序结果。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlunsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from repo_courier.candidates import Analysis, Source, UnifiedItem, utc_now_iso
from repo_courier.database import RadarDatabase
from repo_courier.radar_provider import create_sqlite_radar_router
from repo_courier.radar_runner import rerank_from_db, run_radar
from repo_courier.ranking import RankingConfig
from repo_courier.sources.base import RawFetch, SourceAdapter


def _test_url(path: str) -> str:
    return urlunsplit(("https", "example.test", path, "", ""))


class _StaticAdapter(SourceAdapter):
    collector = "test_adapter"
    capability = "fulltext"

    def __init__(self, items_by_source: dict[str, list[UnifiedItem]]) -> None:
        self.items_by_source = items_by_source
        self.called_sources: list[str] = []

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        self.called_sources.append(source.source_id)
        items = list(self.items_by_source.get(source.source_id, []))
        return RawFetch(items=items, next_cursor="c1")


def _make_item(
    item_id: str,
    *,
    source_id: str,
    title: str,
    author_id: str = "",
    published_at: str | None = None,
    collected_at: str | None = None,
    content: str = "",
) -> UnifiedItem:
    now_iso = utc_now_iso()
    return UnifiedItem(
        item_id=item_id,
        source_platform="rss",
        source_id=source_id,
        source_name=source_id,
        collector="official_rss",
        title=title,
        url=_test_url(f"/{item_id}"),
        content=content or (f"{title} " * 40),
        summary=title,
        published_at=published_at or now_iso,
        collected_at=collected_at or now_iso,
        content_type="article",
        content_status="full",
        author=author_id or source_id,
        author_id=author_id or source_id,
        metadata={"event_id": f"evt-{item_id}"},
    )


def _build_client(
    db: RadarDatabase, *, state_path: Path | None = None, daily_path: Path | None = None
) -> TestClient:
    app = FastAPI()
    app.include_router(
        create_sqlite_radar_router(db=db, state_path=state_path, daily_path=daily_path)
    )
    return TestClient(app)


def test_state_json_migration_is_idempotent(tmp_path: Path) -> None:
    db_path = tmp_path / "radar.db"
    state_path = tmp_path / "state.json"
    daily_path = tmp_path / "daily.json"

    src = Source(
        source_id="src-alpha",
        platform="rss",
        name="Alpha Blog",
        url=_test_url("/rss.xml"),
        state="core",
    )
    item = _make_item("item-1", source_id="src-alpha", title="Agent 工程实战")

    with RadarDatabase(db_path) as db:
        db.save_source(src)
        db.save_item(item)

        legacy_state = {
            "preferences": {
                "interests": ["Agent 工程"],
                "exclusions": ["广告"],
                "compact": True,
            },
            "sources": {
                "src-alpha": {"state": "removed", "note": "旧状态已移除"},
            },
            "impressions": {
                "imp-legacy": {
                    "impression_id": "imp-legacy",
                    "run_id": "run-old",
                    "item_id": "item-1",
                    "position": 1,
                    "grade": "A",
                    "saved": True,
                    "reason": "非常有干货",
                }
            },
        }
        state_path.write_text(json.dumps(legacy_state, ensure_ascii=False), encoding="utf-8")

        client = _build_client(db, state_path=state_path, daily_path=daily_path)

        # 验证偏好、信源状态、反馈均已迁移至 SQLite
        prefs = db.get_preferences()
        assert prefs["interests"] == ["Agent 工程"]
        assert prefs["exclusions"] == ["广告"]
        assert prefs["compact"] is True

        migrated_src = db.get_source("src-alpha")
        assert migrated_src is not None
        assert migrated_src.state == "removed"
        assert migrated_src.config.get("note") == "旧状态已移除"

        imp_resp = client.post(
            "/api/radar/v1/impressions",
            json={"run_id": "run-old", "item_id": "item-1", "position": 1},
        )
        assert imp_resp.status_code == 200
        imp_data = imp_resp.json()
        assert imp_data["grade"] == "A"
        assert imp_data["saved"] is True
        assert imp_data["reason"] == "非常有干货"

        # 再次修改 SQLite 后重复调用迁移，不应被旧 state.json 覆盖
        db.update_source_for_api("src-alpha", state="core")
        db.migrate_state_json(state_path)
        updated_src = db.get_source("src-alpha")
        assert updated_src is not None and updated_src.state == "core"


def test_e2e_preferences_rerank_sources_skip_and_classic_vs_archive(tmp_path: Path) -> None:
    db_path = tmp_path / "radar.db"
    daily_path = tmp_path / "daily.json"
    now = datetime.now(timezone.utc)
    old_45d = (now - timedelta(days=45)).isoformat()

    src_keep = Source(
        source_id="src-keep",
        platform="rss",
        name="Keep Blog",
        url=_test_url("/keep.xml"),
        state="core",
    )
    src_drop = Source(
        source_id="src-drop",
        platform="rss",
        name="Drop Blog",
        url=_test_url("/drop.xml"),
        state="core",
    )

    item_plain = _make_item("item-plain", source_id="src-keep", title="普通工程日志")
    item_mcp = _make_item("item-mcp", source_id="src-keep", title="Rust MCP Agent 实战教程")
    item_spam = _make_item("item-spam", source_id="src-drop", title="空气币量化推广广告")
    item_classic = _make_item(
        "item-classic-45d",
        source_id="src-keep",
        title="LLM Eval 长期有效工程方法论",
        published_at=old_45d,
        collected_at=old_45d,
    )

    adapter = _StaticAdapter(
        {
            "src-keep": [item_plain, item_mcp, item_classic],
            "src-drop": [item_spam],
        }
    )

    summary1 = run_radar(
        db_path=db_path,
        daily_path=daily_path,
        sources=[src_keep, src_drop],
        adapters={"rss": adapter},
        use_llm=False,
        ranking_config=RankingConfig(today_limit=10),
    )
    assert summary1.classic_count == 1
    assert summary1.today_count == 3

    with RadarDatabase(db_path) as db:
        client = _build_client(db, daily_path=daily_path)

        # 1) 验证经典回顾与历史档案明确区分
        classic_resp = client.get("/api/radar/v1/feed?view=classic")
        assert classic_resp.status_code == 200
        classic_ids = [row["item"]["item_id"] for row in classic_resp.json()["items"]]
        assert classic_ids == ["item-classic-45d"]

        archive_resp = client.get("/api/radar/v1/feed?view=archive")
        assert archive_resp.status_code == 200
        archive_ids = {row["item"]["item_id"] for row in archive_resp.json()["items"]}
        assert {"item-plain", "item-mcp", "item-spam", "item-classic-45d"}.issubset(archive_ids)

        # 2) Web 修改偏好与排除项 → 写入 SQLite 并触发零模型重排
        pref_resp = client.put(
            "/api/radar/v1/preferences",
            json={"interests": ["Rust", "MCP"], "exclusions": ["空气币"]},
        )
        assert pref_resp.status_code == 200
        assert pref_resp.json()["reranked_run_id"]
        assert db.get_preferences()["exclusions"] == ["空气币"]

        today_after_pref = client.get("/api/radar/v1/feed?view=today").json()["items"]
        today_ids = [row["item"]["item_id"] for row in today_after_pref]
        assert "item-spam" not in today_ids
        assert today_ids[0] == "item-mcp"

        # 3) Web 移除信源 → 写回 SQLite → 下次 run_radar 跳过该信源
        patch_resp = client.patch(
            "/api/radar/v1/sources/src-drop",
            json={"state": "removed", "note": "广告过多"},
        )
        assert patch_resp.status_code == 200
        assert patch_resp.json()["state"] == "removed"
        dropped_src = db.get_source("src-drop")
        assert dropped_src is not None and dropped_src.state == "removed"

    adapter.called_sources.clear()
    run_radar(
        db_path=db_path,
        daily_path=daily_path,
        sources=[src_keep, src_drop],
        adapters={"rss": adapter},
        use_llm=False,
        ranking_config=RankingConfig(today_limit=10),
    )
    assert adapter.called_sources == ["src-keep"]


def test_e2e_feedback_affects_ranking_and_undo_restores(tmp_path: Path) -> None:
    db_path = tmp_path / "radar.db"
    daily_path = tmp_path / "daily.json"

    src = Source(
        source_id="src-feed",
        platform="rss",
        name="Feed",
        url=_test_url("/feed.xml"),
        state="core",
    )

    with RadarDatabase(db_path) as db:
        db.save_source(src)
        # 构造 5 条不同历史事件给 author-noisy，用于通过 Web API 达到 5 条反馈阈值
        hist_run = db.start_run(mode="refresh")
        for idx in range(5):
            h_item = _make_item(
                f"hist-{idx}",
                source_id="src-feed",
                title=f"历史帖子 {idx}",
                author_id="author-noisy",
            )
            db.save_item(h_item)
            db.save_analysis(
                Analysis(
                    item_id=h_item.item_id,
                    topics=["AI 协作"],
                    kind="article",
                    claim=f"概括 {idx}",
                    brief=f"导读 {idx}",
                    analysis_status="ok",
                    model="test-model",
                )
            )
        db.finish_run(hist_run, "ok")

        # 构造 2 条同分竞争条目：a-item (author-noisy) 与 z-item (author-good)
        # 无反馈时按 item_id 升序 a-item 排在 z-item 之前
        item_a = _make_item(
            "a-item", source_id="src-feed", title="同分条目A", author_id="author-noisy"
        )
        item_z = _make_item(
            "z-item", source_id="src-feed", title="同分条目Z", author_id="author-good"
        )
        for item in (item_a, item_z):
            db.save_item(item)
            db.save_analysis(
                Analysis(
                    item_id=item.item_id,
                    topics=["AI 协作"],
                    kind="article",
                    claim=item.title,
                    brief="详细导读",
                    analysis_status="ok",
                    model="test-model",
                )
            )

        client = _build_client(db, daily_path=daily_path)

        # 通过 Web API 对 author-noisy 的 5 条不同事件打 E 级差评
        imp_ids: list[str] = []
        for idx in range(5):
            imp_resp = client.post(
                "/api/radar/v1/impressions",
                json={"run_id": hist_run, "item_id": f"hist-{idx}", "position": idx + 1},
            )
            assert imp_resp.status_code == 200
            imp_id = imp_resp.json()["impression_id"]
            imp_ids.append(imp_id)
            fb_resp = client.put(f"/api/radar/v1/feedback/{imp_id}", json={"grade": "E"})
            assert fb_resp.status_code == 200
            assert fb_resp.json()["grade"] == "E"

        # 零模型重排：author-noisy 满 5 条 E 级差评，z-item (author-good) 应跃升至 a-item 之前
        rerank_from_db(db, daily_path=daily_path, ranking_config=RankingConfig(today_limit=10))
        today_items = client.get("/api/radar/v1/feed?view=today").json()["items"]
        positions = [
            row["item"]["item_id"]
            for row in today_items
            if row["item"]["item_id"] in {"a-item", "z-item"}
        ]
        assert positions == ["z-item", "a-item"]

        # 撤销其中 1 条 E 级差评（剩余 4 条 < 5 条阈值），重排后恢复原序
        undo_resp = client.put(f"/api/radar/v1/feedback/{imp_ids[0]}", json={"grade": None})
        assert undo_resp.status_code == 200
        assert undo_resp.json()["grade"] is None
        assert len(undo_resp.json()["history"]) >= 2

        rerank_from_db(db, daily_path=daily_path, ranking_config=RankingConfig(today_limit=10))
        today_after_undo = client.get("/api/radar/v1/feed?view=today").json()["items"]
        positions_after_undo = [
            row["item"]["item_id"]
            for row in today_after_undo
            if row["item"]["item_id"] in {"a-item", "z-item"}
        ]
        assert positions_after_undo == ["a-item", "z-item"]
