"""WB-02 Step 2 离线专项单测：留存清理、全量 CRUD 与边界语义。

全部使用构造数据与 httpx.MockTransport，离线运行，不含真实凭证或未脱敏采集记录。
"""

from __future__ import annotations

import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from repo_courier.candidates import (
    Analysis,
    Candidate,
    Feedback,
    FetchAttempt,
    Impression,
    Source,
    UnifiedItem,
)
from repo_courier.database import RadarDatabase
from repo_courier.sources.base import RawFetch, SourceAdapter, SourceCollector
from repo_courier.sources.rss import RssAtomAdapter

FIXED_NOW = datetime(2027, 1, 1, 0, 0, 0, tzinfo=timezone.utc)
RECENT = (FIXED_NOW - timedelta(days=1)).isoformat()
OLD = (FIXED_NOW - timedelta(days=40)).isoformat()
EDGE = (FIXED_NOW - timedelta(days=30)).isoformat()  # 恰好等于清理截止线，应保留


def _item(item_id: str, *, collected_at: str = RECENT, content: str = "body text") -> UnifiedItem:
    return UnifiedItem(
        item_id=item_id,
        source_platform="rss",
        source_id=f"src-{item_id}",
        source_name="Offline source",
        collector="test",
        title=f"Offline {item_id}",
        url=f"https://example.invalid/{item_id}",
        content=content,
        collected_at=collected_at,
        content_status="full" if content else "title_only",
    )


def _backdate_feedback(database: RadarDatabase, impression_id: str, timestamp: str) -> None:
    feedback = database.get_feedback(impression_id)
    payload = json.dumps(
        {**feedback.to_dict(), "updated_at": timestamp},
        ensure_ascii=False,
        separators=(",", ":"),
    )
    database._connection.execute(  # noqa: SLF001 - 测试内白盒回写时间戳
        "UPDATE feedback SET updated_at = ?, payload_json = ? WHERE impression_id = ?",
        (timestamp, payload, impression_id),
    )


# ---------------------------------------------------------------------------
# 30 天 cleanup 留存清理
# ---------------------------------------------------------------------------


def test_cleanup_keeps_recent_edge_and_saved_feedback_drops_stale_rows(tmp_path) -> None:
    with RadarDatabase(tmp_path / "radar.db") as database:
        old_run = database.start_run("run-old")
        new_run = database.start_run("run-new")
        database._connection.execute(  # noqa: SLF001
            "UPDATE runs SET started_at = ? WHERE run_id = ?", (OLD, old_run)
        )
        database._connection.execute(  # noqa: SLF001
            "UPDATE runs SET started_at = ? WHERE run_id = ?", (RECENT, new_run)
        )

        for item_id, collected_at in [
            ("old-saved", OLD),  # 40 天前，但有已收藏反馈 → 保留
            ("old-plain", OLD),  # 40 天前，无收藏 → 全链路清理
            ("old-candidate", OLD),  # 40 天前，仅挂在旧 run 的候选上 → 清理
            ("edge-item", EDGE),  # 恰好 30 天 → 保留
            ("recent", RECENT),  # 1 天前 → 保留
        ]:
            database.save_item(_item(item_id, collected_at=collected_at))

        database.save_candidate(
            Candidate(
                run_id=old_run,
                item_id="old-candidate",
                stage="main",
                reason="old evidence",
                score=5.0,
                created_at=OLD,
            )
        )
        database.save_candidate(
            Candidate(run_id=new_run, item_id="recent", stage="main", reason="fresh", score=9.0)
        )

        database.record_attempt(
            FetchAttempt(
                run_id=old_run,
                source_id="old-src",
                collector="stub",
                capability="search",
                status="error",
                reason="http_500",
                attempted_at=OLD,
            )
        )
        database.record_attempt(
            FetchAttempt(
                run_id=new_run,
                source_id="new-src",
                collector="stub",
                capability="search",
                status="ok",
                count=1,
                attempted_at=RECENT,
            )
        )

        database.save_analysis(Analysis(item_id="old-saved", claim="keep", analyzed_at=OLD))
        database.save_analysis(Analysis(item_id="old-plain", claim="drop", analyzed_at=OLD))
        database.save_analysis(Analysis(item_id="recent", claim="fresh"))

        database.save_impression(
            Impression("imp-old-saved", 1, old_run, "old-saved", shown_at=OLD)
        )
        database.update_feedback("imp-old-saved", grade="A", saved=True)
        _backdate_feedback(database, "imp-old-saved", OLD)

        database.save_impression(
            Impression("imp-old-plain", 2, old_run, "old-plain", shown_at=OLD)
        )
        database.update_feedback("imp-old-plain", grade="C")
        _backdate_feedback(database, "imp-old-plain", OLD)

        database.save_impression(Impression("imp-recent", 1, new_run, "recent", shown_at=RECENT))
        database.update_feedback("imp-recent", grade="B")

        deleted = database.cleanup(retention_days=30, now=FIXED_NOW)
        assert isinstance(deleted, int) and deleted > 0

        # 条目：有收藏反馈的旧条目、边界条目、新条目保留；无引用旧条目清理
        assert database.get_item("old-saved") is not None
        assert database.get_item("edge-item") is not None
        assert database.get_item("recent") is not None
        assert database.get_item("old-plain") is None
        assert database.get_item("old-candidate") is None

        # 曝光与反馈：saved=1 的旧行保留，未收藏旧行连同曝光一起清理
        assert database.get_impression("imp-old-saved") is not None
        assert database.get_impression("imp-recent") is not None
        assert database.get_impression("imp-old-plain") is None
        assert database.get_feedback("imp-old-saved").saved is True
        assert database.get_feedback("imp-old-saved").grade == "A"
        assert database.get_feedback("imp-recent").grade == "B"
        assert database.get_feedback("imp-old-plain") is None

        # 分析缓存：被收藏曝光引用的保留，其余过期清理
        assert database.get_analysis("old-saved").claim == "keep"
        assert database.get_analysis("recent") is not None
        assert database.get_analysis("old-plain") is None

        # run / 候选 / 采集记录 / 候选事件
        rows = database._connection.execute("SELECT run_id FROM runs").fetchall()  # noqa: SLF001
        assert [row["run_id"] for row in rows] == [new_run]
        assert len(database.list_candidates(new_run)) == 1
        assert database.list_candidates(old_run) == []
        assert len(database.list_attempts(new_run)) == 1
        assert database.list_attempts(old_run) == []


def test_cleanup_rejects_invalid_retention_and_naive_now() -> None:
    with RadarDatabase(":memory:") as database:
        with pytest.raises(ValueError):
            database.cleanup(retention_days=0)
        with pytest.raises(ValueError):
            database.cleanup(now=datetime(2027, 1, 1))  # 缺时区


# ---------------------------------------------------------------------------
# Analysis / Impression 全 CRUD
# ---------------------------------------------------------------------------


def test_analysis_full_crud_with_versioned_cache_keys() -> None:
    with RadarDatabase(":memory:") as database:
        assert database.get_analysis("missing") is None
        analysis = Analysis(
            item_id="crud-item",
            topics=["rag", "eval"],
            kind="post",
            claim="original claim",
            evidence=[{"quote": "q1"}],
            unknowns=["u1"],
            analysis_status="ok",
            content_version="v1",
            model="model-a",
            prompt_version="p1",
            profile_version="pf1",
        )
        database.save_item(_item("crud-item"))

        # Create + Read（最新版本读取与按完整缓存键读取）
        database.save_analysis(analysis)
        assert database.get_analysis("crud-item") == analysis
        assert (
            database.get_analysis(
                "crud-item",
                content_version="v1",
                model="model-a",
                prompt_version="p1",
                profile_version="pf1",
            )
            == analysis
        )

        # Update：同一缓存键覆盖，不产生第二行
        database.save_analysis(replace(analysis, claim="updated claim", analysis_status="ok"))
        keys = database._connection.execute(  # noqa: SLF001
            "SELECT count(*) AS n FROM analyses WHERE item_id = 'crud-item'"
        ).fetchone()["n"]
        assert keys == 1
        assert database.get_analysis("crud-item").claim == "updated claim"

        # 新 content_version 是新缓存键，latest 返回 analyzed_at 最新的一条
        newer = replace(
            analysis,
            content_version="v2",
            analyzed_at="2027-01-02T00:00:00+00:00",
            claim="newer claim",
        )
        older = replace(
            analysis,
            content_version="v0",
            analyzed_at="2026-12-01T00:00:00+00:00",
            claim="older claim",
        )
        database.save_analysis(newer)
        database.save_analysis(older)
        assert database.get_analysis("crud-item") == newer
        assert database.get_analysis(
            "crud-item",
            content_version="v0",
            model="model-a",
            prompt_version="p1",
            profile_version="pf1",
        ) == older

        # 缓存键必须全部提供或全部省略
        with pytest.raises(ValueError):
            database.get_analysis("crud-item", content_version="v1")


def test_impression_full_crud_and_auto_feedback_row() -> None:
    with RadarDatabase(":memory:") as database:
        run_id = database.start_run("run-crud")
        database.save_item(_item("crud-item"))
        assert database.get_impression("missing") is None
        assert database.get_feedback("missing") is None

        # Create + Read：曝光自动建立一条空白反馈
        impression = Impression("imp-crud", 3, run_id, "crud-item", need_id="ai-practice")
        database.save_impression(impression)
        assert database.get_impression("imp-crud") == impression
        feedback = database.get_feedback("imp-crud")
        assert (feedback.grade, feedback.saved, feedback.note) == (None, False, "")

        # Update：同 impression_id 覆盖位置，反馈行不重复
        database.save_impression(replace(impression, position=5))
        assert database.get_impression("imp-crud").position == 5
        rows = database._connection.execute(  # noqa: SLF001
            "SELECT count(*) AS n FROM feedback WHERE impression_id = 'imp-crud'"
        ).fetchone()["n"]
        assert rows == 1

        # 约束：position 从 1 开始
        with pytest.raises(ValueError):
            Impression("imp-bad", 0, run_id, "crud-item")

        # 引用完整性：删除曝光会级联删除其反馈行，条目本身不受影响
        database._connection.execute(  # noqa: SLF001
            "DELETE FROM impressions WHERE impression_id = 'imp-crud'"
        )
        assert database.get_feedback("imp-crud") is None
        assert database.get_item("crud-item") is not None


# ---------------------------------------------------------------------------
# title_only 缺文进 pending
# ---------------------------------------------------------------------------


class _TitleOnlyAdapter(SourceAdapter):
    collector = "stub"
    capability = "fulltext"

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        item = _item("title-only", content="")
        item.content_status = "title_only"
        return RawFetch(items=[item], next_cursor="cursor-title")


def test_title_only_item_without_content_lands_in_pending() -> None:
    with RadarDatabase(":memory:") as database:
        run_id = database.start_run("run-title")
        batch = SourceCollector(
            {"rss": _TitleOnlyAdapter()}, database=database
        ).collect([Source("t", "rss", "Title only feed")], run_id)

        result = batch.results[0]
        assert result.attempt.status == "ok"
        assert len(result.items) == 1

        candidates = database.list_candidates(run_id)
        assert len(candidates) == 1
        candidate = candidates[0]
        assert candidate.item_id == result.items[0].item_id
        assert candidate.stage == "pending"
        assert candidate.score is None
        assert candidate.reason == "等待分析"
        assert candidate.status == "active"
        item = database.get_item(candidate.item_id)
        assert item.content_status == "title_only"
        assert item.content == ""
        # 缺文不阻断游标推进
        assert database.get_source("t").cursor == "cursor-title"


def test_github_repo_with_stars_but_no_readme_also_pending() -> None:
    repo = _item("repo-no-readme", content="")
    repo.source_platform = "github"
    repo.title = "acme/repo-no-readme"
    repo.content_type = "repo"
    repo.metadata = {"stars": 12}
    candidate = Candidate.from_item(repo, "run-gate")
    assert candidate.stage == "pending"
    assert candidate.score is None
    assert candidate.reason == "等待分析"


# ---------------------------------------------------------------------------
# 重复提交反馈不重复加权
# ---------------------------------------------------------------------------


def test_duplicate_feedback_submission_does_not_stack() -> None:
    with RadarDatabase(":memory:") as database:
        run_id = database.start_run("run-fb")
        database.save_item(_item("fb-item"))
        database.save_impression(Impression("imp-fb", 1, run_id, "fb-item"))
        # 同一曝光重复落库：反馈行仍只有一条
        database.save_impression(Impression("imp-fb", 1, run_id, "fb-item"))
        rows = database._connection.execute(  # noqa: SLF001
            "SELECT count(*) AS n FROM feedback WHERE impression_id = 'imp-fb'"
        ).fetchone()["n"]
        assert rows == 1

        first = database.update_feedback("imp-fb", grade="A", saved=True, note="good")
        # 重复提交完全相同的反馈：最终状态与提交一次完全一致，不叠加
        second = database.update_feedback("imp-fb", grade="A", saved=True, note="good")
        assert (second.grade, second.saved, second.note) == ("A", True, "good")
        assert database.get_feedback("imp-fb") == second == first

        events = database._connection.execute(  # noqa: SLF001
            "SELECT operation, previous_grade, previous_saved FROM feedback_events "
            "WHERE impression_id = 'imp-fb' ORDER BY feedback_event_id"
        ).fetchall()
        assert [event["operation"] for event in events] == ["set", "set"]
        # 第二次重复提交记录的“前值”仍是提交后的同一状态，说明未发生二次加权
        assert (events[1]["previous_grade"], bool(events[1]["previous_saved"])) == ("A", True)

        # 撤销一次回到重复提交前的状态；撤销事件之后不可继续撤销
        restored = database.undo_feedback("imp-fb")
        assert (restored.grade, restored.saved, restored.note) == ("A", True, "good")
        with pytest.raises(ValueError):
            database.undo_feedback("imp-fb")


# ---------------------------------------------------------------------------
# 收藏与评价（A-E/null）独立撤销
# ---------------------------------------------------------------------------


def test_saved_flag_and_grade_undo_independently() -> None:
    with RadarDatabase(":memory:") as database:
        run_id = database.start_run("run-ind")
        database.save_item(_item("ind-item"))
        database.save_impression(Impression("imp-ind", 1, run_id, "ind-item"))

        database.update_feedback("imp-ind", grade="A")
        database.update_feedback("imp-ind", saved=True)
        assert database.get_feedback("imp-ind").grade == "A"

        # 撤销收藏：评价 A 不受影响
        restored = database.undo_feedback("imp-ind")
        assert restored.saved is False
        assert restored.grade == "A"
        assert database.get_feedback("imp-ind").saved is False

        # 评价可改档，撤销改档后收藏仍保持独立
        database.update_feedback("imp-ind", grade="C")
        restored = database.undo_feedback("imp-ind")
        assert (restored.grade, restored.saved) == ("A", False)

        # 评价可置空（null 合法）；置空与收藏可同时变更，撤销整体回到前值
        database.update_feedback("imp-ind", grade=None, saved=True)
        assert database.get_feedback("imp-ind").grade is None
        restored = database.undo_feedback("imp-ind")
        assert (restored.grade, restored.saved) == ("A", False)


def test_feedback_grade_validation() -> None:
    with pytest.raises(ValueError):
        Feedback("imp-any", grade="F")
    Feedback("imp-any", grade=None)  # null 合法
    for grade in "ABCDE":
        Feedback("imp-any", grade=grade)


# ---------------------------------------------------------------------------
# 单源失败保留游标
# ---------------------------------------------------------------------------

_OK_FEED = """<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
<item><guid>ok-1</guid><title>Ok entry</title><link>https://example.invalid/ok-1</link>
<description>summary</description></item></channel></rss>"""


def test_single_source_failure_keeps_cursor_and_other_source_advances() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if "blocked.example" in str(request.url):
            return httpx.Response(403)
        return httpx.Response(200, text=_OK_FEED)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapters = {"rss": RssAtomAdapter(client)}
    sources = [
        Source("blocked", "rss", "Blocked", url="https://blocked.example/feed", cursor="keep-me"),
        Source("healthy", "rss", "Healthy", url="https://healthy.example/feed", cursor="old-c"),
    ]
    with RadarDatabase(":memory:") as database:
        run_id = database.start_run("run-fail")
        batch = SourceCollector(adapters, database=database).collect(sources, run_id)
        by_source = {result.source.source_id: result for result in batch.results}

        failed = by_source["blocked"]
        assert failed.attempt.status == "error"
        assert failed.attempt.reason == "http_403"
        assert failed.items == []
        assert failed.attempt.cursor == "keep-me"
        assert failed.attempt.next_cursor == "keep-me"
        assert database.get_source("blocked").cursor == "keep-me"

        healthy = by_source["healthy"]
        assert healthy.attempt.status == "ok"
        assert len(healthy.items) == 1
        advanced = database.get_source("healthy").cursor
        assert advanced and advanced != "old-c"

        attempts = database.list_attempts(run_id)
        assert sorted(attempt.status for attempt in attempts) == ["error", "ok"]
        feed = database.get_feed(run_id)
        assert [failure["source_id"] for failure in feed["failures"]] == ["blocked"]
        # rss 条目候选处于 pending 阶段，today 视图（main/explore）不含它，但失败可见
        assert feed["items"] == []


def test_network_error_also_preserves_cursor() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("offline")

    adapter = RssAtomAdapter(httpx.Client(transport=httpx.MockTransport(handler)))
    source = Source("net", "rss", "Net", url="https://unreachable.example/feed", cursor="prev")
    with RadarDatabase(":memory:") as database:
        run_id = database.start_run("run-net")
        result = SourceCollector({"rss": adapter}, database=database).collect_one(source, run_id)
        assert result.attempt.status == "error"
        assert result.attempt.reason == "network_error"
        assert result.items == []
        assert database.get_source("net").cursor == "prev"
        assert database.list_candidates(run_id) == []
