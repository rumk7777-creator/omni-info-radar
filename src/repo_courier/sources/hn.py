from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any
from urllib.parse import parse_qs, urlsplit

import httpx

from ..candidates import Source, UnifiedItem, stable_item_id, utc_now_iso
from .base import RawFetch, SourceAdapter, clean_html, http_client, iso_datetime, safe_error

API_BASE = "https://hacker-news.firebaseio.com/v0"


class HackerNewsCommentsAdapter(SourceAdapter):
    collector = "hackernews_official_api"
    capability = "comments"

    def __init__(self, client: httpx.Client | None = None) -> None:
        self.client = client

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        story_id = _story_id(source)
        max_comments = max(1, min(int(source.config.get("max_comments", 50)), 200))
        seen = _cursor_ids(cursor)
        with self._client(source) as client:
            story = self._get(client, story_id)
            if not isinstance(story, dict):
                raise ValueError("HN 故事不存在")
            pending = [(int(comment_id), 1) for comment_id in story.get("kids") or []]
            items: list[UnifiedItem] = []
            discovered: list[str] = []
            error = ""
            while pending and len(items) < max_comments:
                comment_id, depth = pending.pop(0)
                discovered.append(str(comment_id))
                try:
                    comment = self._get(client, comment_id)
                    if not isinstance(comment, dict):
                        continue
                    children = [int(child) for child in comment.get("kids") or []]
                    pending[0:0] = [(child, depth + 1) for child in children]
                    if str(comment_id) in seen or comment.get("deleted") or comment.get("dead"):
                        continue
                    text = clean_html(str(comment.get("text") or ""))
                    if not text:
                        continue
                    items.append(self._item(comment, story, story_id, source, text, depth))
                except Exception as exc:
                    if not error:
                        error = safe_error(exc)
        next_cursor = _encode_cursor(seen + discovered)
        return RawFetch(items=items, next_cursor=next_cursor, error=error)

    def _get(self, client: httpx.Client, item_id: int) -> Any:
        response = client.get(f"{API_BASE}/item/{item_id}.json")
        response.raise_for_status()
        return response.json()

    @staticmethod
    def _item(
        raw: dict,
        story: dict,
        story_id: int,
        source: Source,
        text: str,
        depth: int,
    ) -> UnifiedItem:
        comment_id = int(raw["id"])
        return UnifiedItem(
            item_id=stable_item_id("hackernews", source.source_id, str(comment_id)),
            source_platform="hackernews",
            source_id=source.source_id,
            source_name=source.name,
            collector=HackerNewsCommentsAdapter.collector,
            author=str(raw.get("by") or ""),
            author_id=str(raw.get("by") or ""),
            title=f"HN 评论 {comment_id} · {story.get('title') or story_id}",
            url=f"https://news.ycombinator.com/item?id={comment_id}",
            external_url=str(story.get("url") or f"https://news.ycombinator.com/item?id={story_id}"),
            content=text,
            summary=text[:200],
            published_at=iso_datetime(raw.get("time")),
            collected_at=utc_now_iso(),
            content_type="comment_thread",
            content_status="full",
            metadata={
                "story_id": story_id,
                "story_title": story.get("title") or "",
                "parent_id": raw.get("parent"),
                "depth": depth,
            },
            raw=raw,
        )

    @contextmanager
    def _client(self, source: Source) -> Iterator[httpx.Client]:
        if self.client is not None:
            yield self.client
        else:
            with http_client(source) as client:
                yield client


def _story_id(source: Source) -> int:
    value = source.config.get("story_id")
    if value in {None, ""}:
        query = parse_qs(urlsplit(source.url).query)
        value = query.get("id", [""])[0]
    story_id = int(value)
    if story_id < 1:
        raise ValueError("HN story_id 必须为正整数")
    return story_id


def _cursor_ids(cursor: str) -> list[str]:
    if not cursor:
        return []
    try:
        payload = json.loads(cursor)
    except json.JSONDecodeError:
        return [cursor]
    if isinstance(payload, dict) and isinstance(payload.get("comment_ids"), list):
        return [str(value) for value in payload["comment_ids"] if value]
    return []


def _encode_cursor(comment_ids: list[str]) -> str:
    unique = list(dict.fromkeys(value for value in comment_ids if value))
    return json.dumps({"comment_ids": unique[-1000:]}, separators=(",", ":"))
