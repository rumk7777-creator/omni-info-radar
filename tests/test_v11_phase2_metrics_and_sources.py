"""V1.1 Phase 2 (P1) 集成测试：主流 AI 厂商官方源、海外实践者源与 11 项运行/反馈统计指标。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlunsplit

from fastapi import FastAPI
from fastapi.testclient import TestClient

from repo_courier.candidates import Source, UnifiedItem, utc_now_iso
from repo_courier.database import RadarDatabase
from repo_courier.radar_provider import create_sqlite_radar_router
from repo_courier.radar_runner import default_radar_sources, run_radar
from repo_courier.ranking import RankingConfig
from repo_courier.sources.base import RawFetch, SourceAdapter


def _test_url(path: str) -> str:
    return urlunsplit(("https", "example.test", path, "", ""))


class _StaticAdapter(SourceAdapter):
    collector = "test_adapter"
    capability = "fulltext"

    def __init__(self, items_by_source: dict[str, list[UnifiedItem]]) -> None:
        self.items_by_source = items_by_source

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        items = list(self.items_by_source.get(source.source_id, []))
        return RawFetch(items=items, next_cursor="c1")


def _make_item(
    item_id: str,
    *,
    source_id: str,
    title: str,
    collected_at: str | None = None,
    published_at: str | None = None,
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
        content=f"{title} " * 40,
        summary=title,
        published_at=published_at or now_iso,
        collected_at=collected_at or now_iso,
        content_type="article",
        content_status="full",
        author=source_id,
        author_id=source_id,
        metadata={"event_id": f"evt-{item_id}"},
    )


def test_default_sources_include_official_ai_labs_and_overseas_practitioners() -> None:
    sources = {src.source_id: src for src in default_radar_sources()}
    # 主流 AI 厂商官方/公开镜像渠道
    for expected_official in (
        "official-openai",
        "official-deepmind",
        "official-huggingface",
        "official-mistral",
        "official-anthropic",
        "official-anthropic-eng",
    ):
        assert expected_official in sources
        assert sources[expected_official].state == "core"

    # 已批准的海外实践者原生 RSS/Atom 源
    for expected_overseas in (
        "blog-mitsuhiko",
        "blog-hamel",
        "blog-thorstenball",
        "blog-steipete",
        "blog-simonw",
    ):
        assert expected_overseas in sources
        assert sources[expected_overseas].state == "core"


def test_e2e_run_and_feedback_metrics_end_to_end(tmp_path: Path) -> None:
    db_path = tmp_path / "radar.db"
    daily_path = tmp_path / "daily.json"
    fixed_ts = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat(timespec="seconds")

    src_official = Source(
        source_id="official-openai",
        platform="rss",
        name="OpenAI News (官方)",
        url=_test_url("/openai.xml"),
        state="core",
    )
    src_blog = Source(
        source_id="blog-mitsuhiko",
        platform="rss",
        name="Armin Ronacher",
        url=_test_url("/armin.atom"),
        state="core",
    )

    item_1 = _make_item(
        "item-off-1",
        source_id="official-openai",
        title="Model Release Notes",
        collected_at=fixed_ts,
        published_at=fixed_ts,
    )
    item_2 = _make_item(
        "item-blog-1",
        source_id="blog-mitsuhiko",
        title="Agent Tooling Architecture",
        collected_at=fixed_ts,
        published_at=fixed_ts,
    )
    # 故意在 batch 中放入重复条目，验证去重率 > 0
    adapter = _StaticAdapter(
        {
            "official-openai": [item_1, item_1],
            "blog-mitsuhiko": [item_2],
        }
    )

    # 第 1 次运行：首次无历史，无增量重复推荐率应为 0.0
    summary1 = run_radar(
        db_path=db_path,
        daily_path=daily_path,
        sources=[src_official, src_blog],
        adapters={"rss": adapter},
        use_llm=False,
        ranking_config=RankingConfig(today_limit=10),
    )
    m1 = summary1.metrics
    assert m1["collected_count"] == 2
    assert m1["dedup_dropped_count"] == 1
    assert m1["dedup_rate"] == round(1 / 3, 4)
    assert m1["recommended_count"] == 2
    assert m1["source_effective_yield_rate"] == 1.0
    assert len(m1["per_source_yield"]) == 2
    assert m1["zero_delta_repeat_rate"] == 0.0
    assert m1["model_tokens"]["total_tokens"] == 0
    assert m1["duration_seconds"] >= 0.0

    # 验证官方源不设厂商偏好的中立打分（同条件同基础分），但证据标为 official
    with RadarDatabase(db_path) as db:
        feed_items = db.get_feed(summary1.run_id, view="today")["items"]
        by_id = {row["item"]["item_id"]: row for row in feed_items}
        off_score = by_id["item-off-1"]["candidate"]["score"]
        blog_score = by_id["item-blog-1"]["candidate"]["score"]
        assert off_score == blog_score
        assert by_id["item-off-1"]["analysis"]["evidence"][0]["basis"] == "official"

    # 第 2 次相同数据运行：验证无增量重复推荐率 == 1.0 且缓存命中率 == 1.0
    summary2 = run_radar(
        db_path=db_path,
        daily_path=daily_path,
        sources=[src_official, src_blog],
        adapters={"rss": adapter},
        use_llm=False,
        ranking_config=RankingConfig(today_limit=10),
    )
    m2 = summary2.metrics
    assert m2["zero_delta_repeat_count"] == 2
    assert m2["zero_delta_repeat_rate"] == 1.0
    assert m2["cache_hit_rate"] == 1.0

    # 通过 Web API 登记展示 + 打分（1 条 A 级、1 条未评），验证 /api/radar/v1/metrics 实时返回
    with RadarDatabase(db_path) as db:
        app = FastAPI()
        app.include_router(create_sqlite_radar_router(db=db, daily_path=daily_path))
        client = TestClient(app)

        imp1 = client.post(
            "/api/radar/v1/impressions",
            json={"run_id": summary2.run_id, "item_id": "item-off-1", "position": 1},
        ).json()
        client.post(
            "/api/radar/v1/impressions",
            json={"run_id": summary2.run_id, "item_id": "item-blog-1", "position": 2},
        )
        client.put(f"/api/radar/v1/feedback/{imp1['impression_id']}", json={"grade": "A"})

        metrics_resp = client.get("/api/radar/v1/metrics")
        assert metrics_resp.status_code == 200
        data = metrics_resp.json()
        assert data["run_count"] == 2
        assert data["feedback"]["effective_feedback_count"] == 1
        assert data["feedback"]["positive_feedback_rate"] == 1.0
        assert data["feedback"]["rating_coverage_rate"] == 0.5
        assert data["latest"]["zero_delta_repeat_rate"] == 1.0
        assert data["latest"]["source_effective_yield_rate"] == 1.0
