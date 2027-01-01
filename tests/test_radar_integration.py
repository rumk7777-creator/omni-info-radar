"""INT-02 端到端集成测试：items → S3 ranking → SQLite → /api/radar/v1 → feedback → daily.json。"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from repo_courier.analysis.cache import AnalysisCache
from repo_courier.analysis.pipeline import AnalysisPipeline
from repo_courier.candidates import (
    Analysis,
    Candidate,
    FetchAttempt,
    Source,
    UnifiedItem,
)
from repo_courier.database import RadarDatabase
from repo_courier.radar_provider import SqliteFeedProvider, create_sqlite_radar_router
from repo_courier.ranking import (
    FeedbackRecord,
    RankingConfig,
    RankingEntry,
    compute_author_topic_bonus,
    evaluate_gate,
    rank_candidates,
    score_dimensions,
)
from repo_courier.web import create_app


def _sample_item(
    item_id: str,
    *,
    platform: str = "example",
    content_type: str = "post",
    content_status: str = "full",
    author_id: str = "author-a",
    stars: int | None = None,
) -> UnifiedItem:
    metadata: dict[str, Any] = {}
    if stars is not None or (platform == "github" and content_type == "repo"):
        metadata["stars"] = stars
    return UnifiedItem(
        item_id=item_id,
        source_platform=platform,
        source_id=f"src-{item_id}",
        source_name="测试信源",
        collector="test",
        title=f"标题 {item_id}",
        url=f"https://example.invalid/{item_id}",
        collected_at="2027-01-01T08:00:00+08:00",
        author="测试作者",
        author_id=author_id,
        content="" if content_status == "title_only" else f"正文 {item_id}",
        content_type=content_type,
        content_status=content_status,
        metadata=metadata,
    )


def test_gate_and_six_dimension_scoring() -> None:
    cfg = RankingConfig()
    repo_10 = _sample_item("r10", platform="github", content_type="repo", stars=10)
    repo_11 = _sample_item("r11", platform="github", content_type="repo", stars=11)
    repo_none = _sample_item("r_none", platform="github", content_type="repo", stars=None)
    headline = _sample_item("h1", content_status="title_only")

    assert evaluate_gate(repo_10, cfg)[0] == "rejected"
    assert evaluate_gate(repo_11, cfg)[0] == "eligible"
    assert evaluate_gate(repo_none, cfg)[0] == "pending"
    assert evaluate_gate(headline, cfg)[0] == "pending"

    dims = {
        "long_term": 3,
        "evidence": 2,
        "novelty": 2,
        "utility_or_inspiration": 3,
        "format": 2,
        "temporary": 0,
    }
    assert score_dimensions(dims, cfg) == 78.33
    assert score_dimensions({**dims, "evidence": None}, cfg) is None
    assert score_dimensions({}, cfg) is None


def test_feedback_tiebreak_and_near_points_guardrail() -> None:
    now = datetime(2027, 1, 1, 12, 0, tzinfo=timezone.utc)
    cfg = RankingConfig()

    def _rec(author: str, event_id: str, grade: str, days_ago: int) -> FeedbackRecord:
        ts = (now - timedelta(days=days_ago)).isoformat()
        return FeedbackRecord(author, "AI 协作", event_id, grade, ts)

    # 仅 4 条不同事件（< 5）不触发微调；单次 E 也不拉黑
    four_events = [_rec("author-good", f"ev-{i}", "A", i) for i in range(1, 5)]
    bonus_4 = compute_author_topic_bonus(
        four_events, "author-good", ["AI 协作"], config=cfg, now=now
    )
    assert bonus_4 == 0.0

    # 同一 event_id 重复 6 次仍只算 1 条事件
    dup_events = [_rec("author-good", "same-ev", "A", 1) for _ in range(6)]
    bonus_dup = compute_author_topic_bonus(
        dup_events, "author-good", ["AI 协作"], config=cfg, now=now
    )
    assert bonus_dup == 0.0

    # 超过 30 天的反馈不计入
    stale_events = [_rec("author-good", f"old-{i}", "A", 31 + i) for i in range(5)]
    bonus_stale = compute_author_topic_bonus(
        stale_events, "author-good", ["AI 协作"], config=cfg, now=now
    )
    assert bonus_stale == 0.0

    # 30 天内 5 条不同事件：author-good 均值 +2.0，author-bad 均值 -2.0
    records = [_rec("author-good", f"g-{i}", "A", i) for i in range(1, 6)] + [
        _rec("author-bad", f"b-{i}", "E", i) for i in range(1, 6)
    ]

    def _entry(item_id: str, author_id: str, score: float) -> RankingEntry:
        item = _sample_item(item_id, author_id=author_id)
        analysis = Analysis(item_id=item_id, topics=["AI 协作"], analysis_status="ok")
        candidate = Candidate(
            run_id="r1", item_id=item_id, stage="main", reason="ok", score=score
        )
        return RankingEntry(item=item, analysis=analysis, candidate=candidate)

    # 场景 1：分差 2.5（<= near_points=3.0），author-good (+2.0) 反超 author-bad (-2.0)
    near_out = rank_candidates(
        [_entry("high-bad", "author-bad", 80.0), _entry("low-good", "author-good", 77.5)],
        feedback_records=records,
        config=cfg,
        now=now,
    )
    assert [r.item.item_id for r in near_out.today] == ["low-good", "high-bad"]

    # 场景 2：分差 3.5（> near_points=3.0），严禁推翻大幅分差
    far_out = rank_candidates(
        [_entry("high-bad", "author-bad", 80.0), _entry("far-good", "author-good", 76.5)],
        feedback_records=records,
        config=cfg,
        now=now,
    )
    assert [r.item.item_id for r in far_out.today] == ["high-bad", "far-good"]


def test_today_quota_and_explore_cap() -> None:
    entries: list[RankingEntry] = []
    # 4 条 explore + 12 条 main + 2 条 classic
    for i in range(4):
        item = _sample_item(f"exp-{i}")
        cand = Candidate(
            run_id="r1", item_id=item.item_id, stage="explore", reason="线索", score=95.0 - i
        )
        entries.append(RankingEntry(item=item, candidate=cand))
    for i in range(12):
        item = _sample_item(f"main-{i:02d}")
        cand = Candidate(
            run_id="r1", item_id=item.item_id, stage="main", reason="主推", score=85.0 - i
        )
        entries.append(RankingEntry(item=item, candidate=cand))
    for i in range(2):
        item = _sample_item(f"cls-{i}")
        cand = Candidate(
            run_id="r1", item_id=item.item_id, stage="classic", reason="经典", score=90.0 - i
        )
        entries.append(RankingEntry(item=item, candidate=cand))

    out = rank_candidates(entries)
    assert len(out.today) == 10
    assert sum(1 for r in out.today if r.candidate.stage == "explore") == 2
    assert len(out.classic) == 2


def test_sqlite_end_to_end_api_and_daily_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    db_path = tmp_path / "radar.db"
    daily_path = tmp_path / "daily.json"
    state_path = tmp_path / "web_state.json"

    with RadarDatabase(db_path) as db:
        run_id = db.start_run("int02-run", mode="refresh")
        db.save_source(
            Source(
                source_id="blog-baoyu",
                platform="rss",
                name="宝玉博客",
                url="https://baoyu.io/feed.xml",
                state="core",
                config={"discovered_via": "用户确认", "samples_checked": 5},
            )
        )

        dims = {
            "long_term": 3,
            "evidence": 2,
            "novelty": 2,
            "utility_or_inspiration": 3,
            "format": 2,
            "temporary": 0,
        }
        raw_entries = [
            RankingEntry(
                item=_sample_item("repo10", platform="github", content_type="repo", stars=10),
                candidate=Candidate(
                    run_id=run_id, item_id="repo10", stage="main", reason="未达 11 星"
                ),
            ),
            RankingEntry(
                item=_sample_item("repo11", platform="github", content_type="repo", stars=11),
                analysis=Analysis(
                    item_id="repo11",
                    topics=["AI 协作"],
                    claim="可复现对照",
                    analysis_status="ok",
                ),
                candidate=Candidate(
                    run_id=run_id, item_id="repo11", stage="main", reason="通过准入"
                ),
                dimensions=dims,
            ),
            RankingEntry(
                item=_sample_item("classic1"),
                analysis=Analysis(
                    item_id="classic1",
                    topics=["AI 协作"],
                    claim="经典方法",
                    analysis_status="ok",
                ),
                candidate=Candidate(
                    run_id=run_id, item_id="classic1", stage="classic", reason="长期有效"
                ),
                dimensions=dims,
            ),
            RankingEntry(
                item=_sample_item("headline1", content_status="title_only"),
                candidate=Candidate(
                    run_id=run_id, item_id="headline1", stage="pending", reason="仅有标题"
                ),
            ),
        ]
        ranked = rank_candidates(raw_entries)
        buckets = (ranked.today, ranked.classic, ranked.pending, ranked.rejected, ranked.folded)
        for bucket in buckets:
            for entry in bucket:
                db.save_case(entry.item, entry.candidate, entry.analysis)

        db.record_attempt(
            FetchAttempt(
                run_id=run_id,
                source_id="x-public",
                collector="rss",
                capability="search",
                status="error",
                reason="timeout",
                count=0,
            )
        )
        exported = db.commit_run(run_id, daily_path, day="2027-01-01")
        assert exported.is_file()
        daily_payload = json.loads(exported.read_text(encoding="utf-8"))
        assert daily_payload["date"] == "2027-01-01"
        assert "repositories" in daily_payload

        # 通过 RADAR_API_MODE=sqlite 启动 FastAPI 应用并验证全链路
        monkeypatch.setenv("RADAR_API_MODE", "sqlite")
        monkeypatch.setenv("RADAR_DB_PATH", str(db_path))
        monkeypatch.setenv("RADAR_WEB_STATE_PATH", str(state_path))
        app = create_app()
        client = TestClient(app)

        today_resp = client.get("/api/radar/v1/feed?view=today")
        assert today_resp.status_code == 200
        today_data = today_resp.json()
        assert today_data["simulated"] is False
        assert today_data["run_id"] == run_id
        assert [row["item"]["item_id"] for row in today_data["items"]] == ["repo11"]
        assert today_data["items"][0]["candidate"]["score"] == 78.33
        assert len(today_data["failures"]) == 1

        classic_resp = client.get("/api/radar/v1/feed?view=classic")
        assert classic_resp.status_code == 200
        assert [row["item"]["item_id"] for row in classic_resp.json()["items"]] == ["classic1"]

        sources_resp = client.get("/api/radar/v1/sources")
        assert sources_resp.status_code == 200
        sources_data = sources_resp.json()
        assert sources_data["simulated"] is False
        assert sources_data["sources"][0]["source_id"] == "blog-baoyu"

        # 印象 -> A 级反馈 -> saved=True -> 清除 grade 不影响 saved
        imp_resp = client.post(
            "/api/radar/v1/impressions",
            json={"run_id": run_id, "item_id": "repo11", "position": 1, "need_id": "ai-practice"},
        )
        assert imp_resp.status_code == 200
        imp_id = imp_resp.json()["impression_id"]
        assert imp_resp.json()["simulated"] is False

        r1 = client.put(f"/api/radar/v1/feedback/{imp_id}", json={"grade": "A"})
        assert r1.status_code == 200
        assert r1.json()["grade"] == "A" and r1.json()["saved"] is False
        r2 = client.put(f"/api/radar/v1/feedback/{imp_id}", json={"saved": True})
        assert r2.status_code == 200
        assert r2.json()["grade"] == "A" and r2.json()["saved"] is True
        r3 = client.put(f"/api/radar/v1/feedback/{imp_id}", json={"grade": None})
        assert r3.status_code == 200
        assert r3.json()["grade"] is None and r3.json()["saved"] is True

        # 直接校验 SqliteFeedProvider 与 create_sqlite_radar_router
        provider = SqliteFeedProvider(db, run_id=run_id)
        assert provider.simulated is False
        assert create_sqlite_radar_router(db=db, state_path=None) is not None


def test_analysis_pipeline_preserves_explicit_empty_cache() -> None:
    class _DummyClient:
        def complete(self, *args: Any, **kwargs: Any) -> Any:
            raise NotImplementedError

    explicit_cache = AnalysisCache()
    assert len(explicit_cache) == 0
    pipeline = AnalysisPipeline(_DummyClient(), cache=explicit_cache)  # type: ignore[arg-type]
    assert pipeline._cache is explicit_cache
