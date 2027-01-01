from __future__ import annotations

import json

import httpx

from repo_courier.candidates import (
    Analysis,
    Candidate,
    Impression,
    Source,
    UnifiedItem,
    apply_github_gate,
    github_gate,
)
from repo_courier.database import RadarDatabase
from repo_courier.sources.base import RawFetch, SourceAdapter, SourceCollector
from repo_courier.sources.github_search import GitHubSearchAdapter
from repo_courier.sources.hn import HackerNewsCommentsAdapter
from repo_courier.sources.rss import RssAtomAdapter

NOW = "2027-01-01T08:00:00+08:00"


def _item(item_id: str = "item", *, source_id: str = "source") -> UnifiedItem:
    return UnifiedItem(
        item_id=item_id,
        source_platform="rss",
        source_id=source_id,
        source_name="Offline source",
        collector="test",
        title="Offline item",
        url=f"https://example.invalid/{item_id}",
        content="reproducible evidence",
        collected_at=NOW,
        content_status="full",
    )


def _repo(repo_id: int, stars: int | None) -> dict:
    return {
        "id": repo_id,
        "full_name": f"acme/repo{repo_id}",
        "owner": {"login": "acme"},
        "html_url": f"https://example.invalid/repo{repo_id}",
        "description": "Prompt comparison fixture",
        "stargazers_count": stars,
    }


def test_migration_copy_feedback_undo_and_atomic_daily_export(tmp_path) -> None:
    path = tmp_path / "radar.db"
    with RadarDatabase(path) as database:
        run_id = database.start_run("run-core")
        item = _item("repo11")
        item.source_platform = "github"
        item.author = "acme"
        item.author_id = "acme"
        item.title = "acme/repo11"
        item.content_type = "repo"
        item.metadata = {"stars": 11}
        candidate = Candidate(
            run_id=run_id,
            item_id=item.item_id,
            stage="main",
            reason="checked evidence",
            score=78.33,
        )
        database.save_case(item, candidate, Analysis(item_id=item.item_id, claim="evidence"))
        database.save_impression(Impression("demo-i", 1, run_id, item.item_id))
        database.update_feedback("demo-i", grade="A")
        database.update_feedback("demo-i", saved=True)
        database.update_feedback("demo-i", grade=None)
        assert database.get_feedback("demo-i").grade is None
        assert database.get_feedback("demo-i").saved is True
        restored = database.undo_feedback("demo-i")
        assert (restored.grade, restored.saved) == ("A", True)

        daily = database.commit_run(run_id, tmp_path / "reports" / "daily.json", day="2027-01-01")
        payload = json.loads(daily.read_text(encoding="utf-8"))
        assert {"date", "rss_window", "repositories", "rss_channels"} <= payload.keys()
        assert payload["run_id"] == run_id
        assert payload["repositories"][0]["stars"] == 11
        assert list(daily.parent.glob("*.tmp")) == []
        backup = database.backup(tmp_path / "radar-copy.db")

    with RadarDatabase(backup) as migrated:
        assert migrated.schema_revision == 1
        migrated.migrate(0)
        assert migrated.schema_revision == 0
        migrated.migrate(1)
        assert migrated.list_candidates(run_id) == []
    with RadarDatabase(path) as original:
        assert original.get_item(item.item_id) is not None


class _SuccessAdapter(SourceAdapter):
    collector = "stub"
    capability = "search"

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        return RawFetch([_item("ok", source_id=source.source_id)], next_cursor="next")


def test_hn_partial_failure_preserves_cursor_and_other_source_continues() -> None:
    comments = {
        1: {"id": 1, "by": "alice", "text": "firsthand steps", "time": 1},
        2: {"id": 2, "by": "bob", "text": "unavailable", "time": 2},
        3: {"id": 3, "by": "carol", "text": "independent result", "time": 3},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        item_id = int(request.url.path.rsplit("/", 1)[-1].removesuffix(".json"))
        if item_id == 2:
            return httpx.Response(500)
        if item_id == 99:
            return httpx.Response(200, json={"id": 99, "title": "Root", "kids": [1, 2, 3]})
        return httpx.Response(200, json=comments[item_id])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    adapters = {
        "hackernews": HackerNewsCommentsAdapter(client),
        "rss": _SuccessAdapter(),
    }
    old_cursor = json.dumps({"comment_ids": []}, separators=(",", ":"))
    sources = [
        Source("hn", "hackernews", "HN", cursor=old_cursor, config={"story_id": 99}),
        Source("next", "rss", "Other"),
    ]
    with RadarDatabase(":memory:") as database:
        run_id = database.start_run("run-isolation")
        batch = SourceCollector(adapters, database=database).collect(sources, run_id)
        failed, succeeded = batch.results
        assert failed.attempt.status == "error"
        assert failed.attempt.reason == "http_500"
        assert len(failed.items) == 2
        assert database.get_source("hn").cursor == old_cursor
        assert succeeded.attempt.status == "ok"
        assert database.get_source("next").cursor == "next"
        assert len(database.list_candidates(run_id)) == 3


def test_github_search_preserves_10_11_and_missing_star_candidates() -> None:
    requested: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requested.append(request.url.path)
        if request.url.path == "/search/repositories":
            return httpx.Response(
                200,
                json={"total_count": 3, "items": [_repo(10, 10), _repo(11, 11), _repo(0, None)]},
            )
        return httpx.Response(200, text="README evidence")

    adapter = GitHubSearchAdapter(httpx.Client(transport=httpx.MockTransport(handler)))
    source = Source("gh", "github", "GitHub", config={"query": "prompt"})
    result = adapter.fetch(source)
    by_title = {item.title: item for item in result.items}
    assert apply_github_gate(by_title["acme/repo10"]) == "rejected"
    assert apply_github_gate(by_title["acme/repo11"]) == "eligible"
    assert apply_github_gate(by_title["acme/repo0"]) == "pending"
    assert by_title["acme/repo11"].content == "README evidence"
    assert not any("repo10/readme" in path or "repo0/readme" in path for path in requested)
    assert github_gate(by_title["acme/repo11"]) == "eligible"


def test_rss_atom_incremental_cursor_deduplicates_entries() -> None:
    xml = """<rss xmlns:content="http://purl.org/rss/1.0/modules/content/"><channel>
    <item><guid>one</guid><title>First</title><link>https://example.invalid/one</link>
    <description>Summary</description><content:encoded>Full text</content:encoded>
    <pubDate>Thu, 01 Jan 2027 00:00:00 GMT</pubDate></item>
    <item><guid>two</guid><title>Second</title><link>https://example.invalid/two</link>
    <description>Another summary</description></item></channel></rss>"""
    client = httpx.Client(
        transport=httpx.MockTransport(lambda _: httpx.Response(200, text=xml))
    )
    adapter = RssAtomAdapter(client)
    source = Source("feed", "rss", "Feed", url="https://example.invalid/feed.xml")
    first = adapter.fetch(source)
    assert [item.title for item in first.items] == ["First", "Second"]
    assert first.items[0].content_status == "full"
    assert first.items[1].content_status == "summary"
    second = adapter.fetch(source, first.next_cursor)
    assert second.items == []
    assert second.next_cursor == first.next_cursor
