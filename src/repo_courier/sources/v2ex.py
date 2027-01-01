from __future__ import annotations

import json
from collections.abc import Iterator
from contextlib import contextmanager

import httpx

from ..candidates import Source, UnifiedItem, stable_item_id, utc_now_iso
from .base import RawFetch, SourceAdapter, clean_html, http_client, iso_datetime

DEFAULT_V2EX_URL = "https://www.v2ex.com/api/topics/hot.json"


class V2exPublicAdapter(SourceAdapter):
    """V2EX 公开主题 JSON 采集器（免登录，支持代理与游标去重）。"""

    collector = "v2ex_public_json"
    capability = "fulltext"

    def __init__(self, client: httpx.Client | None = None) -> None:
        self.client = client

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        url = source.url or DEFAULT_V2EX_URL
        if not url.startswith(("http://", "https://")):
            raise ValueError("V2EX URL 必须使用 HTTP(S)")
        with self._client(source) as client:
            response = client.get(url)
            response.raise_for_status()
            payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("V2EX 响应格式不是列表")

        previous_ids = _cursor_ids(cursor)
        seen_ids: list[str] = []
        items: list[UnifiedItem] = []
        limit = max(1, min(int(source.config.get("limit", 30)), 100))
        max_chars = max(200, min(int(source.config.get("max_content_chars", 8000)), 30000))
        collected_at = utc_now_iso()

        for entry in payload:
            if not isinstance(entry, dict):
                continue
            topic_id = str(entry.get("id") or "").strip()
            title = clean_html(str(entry.get("title") or ""))
            topic_url = str(entry.get("url") or "").strip()
            if not topic_id or not title or not topic_url:
                continue
            seen_ids.append(topic_id)
            if topic_id in previous_ids or len(items) >= limit:
                continue
            raw_content = str(entry.get("content") or "")
            content = clean_html(raw_content)[:max_chars]
            member = entry.get("member") if isinstance(entry.get("member"), dict) else {}
            author = str(member.get("username") or "")
            node = entry.get("node") if isinstance(entry.get("node"), dict) else {}
            node_name = str(node.get("name") or "")
            node_title = str(node.get("title") or "")
            replies = entry.get("replies")
            items.append(
                UnifiedItem(
                    item_id=stable_item_id("v2ex", source.source_id, topic_id),
                    source_platform="v2ex",
                    source_id=source.source_id,
                    source_name=source.name,
                    collector=self.collector,
                    title=title,
                    url=topic_url,
                    content=content,
                    summary=content[:200],
                    published_at=iso_datetime(entry.get("created")),
                    collected_at=collected_at,
                    content_type="post",
                    content_status="full" if content else "title_only",
                    metadata={
                        "topic_id": topic_id,
                        "node": node_name,
                        "node_title": node_title,
                        "replies": int(replies) if isinstance(replies, int) else 0,
                    },
                    raw={"id": topic_id, "title": title, "url": topic_url},
                    author=author,
                    author_id=author,
                )
            )
        next_cursor = _encode_cursor(previous_ids + list(dict.fromkeys(seen_ids)))
        return RawFetch(items=items, next_cursor=next_cursor)

    @contextmanager
    def _client(self, source: Source) -> Iterator[httpx.Client]:
        if self.client is not None:
            yield self.client
        else:
            with http_client(source) as client:
                yield client


def _cursor_ids(cursor: str) -> list[str]:
    if not cursor:
        return []
    try:
        payload = json.loads(cursor)
    except json.JSONDecodeError:
        return [cursor]
    if isinstance(payload, dict) and isinstance(payload.get("topic_ids"), list):
        return [str(value) for value in payload["topic_ids"] if value]
    return []


def _encode_cursor(topic_ids: list[str]) -> str:
    unique = list(dict.fromkeys(value for value in topic_ids if value))
    return json.dumps({"topic_ids": unique[-500:]}, ensure_ascii=False, separators=(",", ":"))
