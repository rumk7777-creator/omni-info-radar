"""Step 1 实跑流水线单元测试：V2EX 采集器 + radar_runner → SQLite → SqliteFeedProvider。"""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from repo_courier.candidates import Source, UnifiedItem
from repo_courier.database import RadarDatabase
from repo_courier.radar_provider import SqliteFeedProvider
from repo_courier.radar_runner import default_radar_sources, run_radar
from repo_courier.sources.base import RawFetch, SourceAdapter
from repo_courier.sources.v2ex import V2exPublicAdapter


def test_v2ex_public_adapter_fetches_and_dedups_with_cursor() -> None:
    payload = [
        {
            "id": 1001,
            "title": "本地部署 Agent 实践记录",
            "url": "https://www.v2ex.com/t/1001",
            "content": "<p>完整复现步骤与 benchmark 数据。</p>",
            "created": 1798780800,
            "replies": 42,
            "member": {"username": "alice"},
            "node": {"name": "programmer", "title": "程序员"},
        },
        {
            "id": 1002,
            "title": "仅标题帖子",
            "url": "https://www.v2ex.com/t/1002",
            "content": "",
            "created": 1798780810,
            "replies": 3,
            "member": {"username": "bob"},
            "node": {"name": "share", "title": "分享发现"},
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path.endswith("/topics/hot.json")
        return httpx.Response(200, json=payload)

    source = Source(
        source_id="v2ex-hot",
        platform="v2ex",
        name="V2EX 热门",
        url="https://www.v2ex.com/api/topics/hot.json",
    )
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        adapter = V2exPublicAdapter(client=client)
        first = adapter.fetch(source)
        assert len(first.items) == 2
        assert first.items[0].content_status == "full"
        assert first.items[0].author_id == "alice"
        assert first.items[1].content_status == "title_only"
        assert first.next_cursor

        second = adapter.fetch(source, cursor=first.next_cursor)
        assert second.items == []


class _StubOkAdapter(SourceAdapter):
    collector = "stub_rss"
    capability = "fulltext"

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        del cursor
        return RawFetch(
            items=[
                UnifiedItem(
                    item_id="stub-article-1",
                    source_platform="rss",
                    source_id=source.source_id,
                    source_name=source.name,
                    collector=self.collector,
                    title="实测多 Agent 协作工作流",
                    url="https://example.invalid/article-1",
                    collected_at="2027-01-01T08:00:00+08:00",
                    author="作者甲",
                    author_id="author-jia",
                    content="A" * 500,
                    summary="完整实测与步骤对照",
                    published_at="2027-01-01T07:00:00+08:00",
                    content_type="article",
                    content_status="full",
                ),
                UnifiedItem(
                    item_id="stub-repo-low",
                    source_platform="github",
                    source_id=source.source_id,
                    source_name=source.name,
                    collector=self.collector,
                    title="low-star/repo",
                    url="https://example.invalid/low-star",
                    collected_at="2027-01-01T08:00:00+08:00",
                    content="demo",
                    content_type="repo",
                    content_status="full",
                    metadata={"stars": 5},
                ),
            ],
            next_cursor="c1",
        )


class _StubFailAdapter(SourceAdapter):
    collector = "stub_fail"
    capability = "search"

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        del source, cursor
        raise RuntimeError("network timeout")


def test_run_radar_rule_fallback_writes_sqlite_and_daily(tmp_path: Path) -> None:
    db_path = tmp_path / "radar.db"
    daily_path = tmp_path / "daily.json"
    sources = [
        Source(source_id="ok-rss", platform="rss", name="测试博客", url="https://example.invalid/rss"),
        Source(source_id="bad-src", platform="fail", name="异常信源", url="https://example.invalid/bad"),
    ]
    summary = run_radar(
        db_path=db_path,
        daily_path=daily_path,
        sources=sources,
        adapters={"rss": _StubOkAdapter(), "fail": _StubFailAdapter()},
        use_llm=False,
    )
    assert summary.sources_ok == 1
    assert summary.sources_failed == 1
    assert summary.collected_count == 2
    assert summary.today_count == 1
    assert summary.rejected_count == 1
    assert summary.used_llm is False
    assert daily_path.is_file()
    daily_data = json.loads(daily_path.read_text(encoding="utf-8"))
    assert "repositories" in daily_data

    with RadarDatabase(db_path) as db:
        provider = SqliteFeedProvider(db, run_id=summary.run_id)
        feed = provider.feed("today")
        assert feed["simulated"] is False
        assert [row["item"]["item_id"] for row in feed["items"]] == ["stub-article-1"]
        assert len(feed["failures"]) == 1
        assert feed["failures"][0]["source_id"] == "bad-src"


def test_default_radar_sources_cover_verified_channels() -> None:
    ids = {src.source_id for src in default_radar_sources()}
    expected = {
        "blog-baoyu",
        "blog-qiaomu",
        "blog-guizang",
        "blog-simonw",
        "hn-frontpage",
        "v2ex-hot",
        "github-ai-agents",
    }
    assert expected <= ids
