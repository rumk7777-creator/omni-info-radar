from __future__ import annotations

import json
import xml.etree.ElementTree as ET
from collections.abc import Iterator
from contextlib import contextmanager

import httpx

from ..candidates import Source, UnifiedItem, stable_item_id, utc_now_iso
from .base import (
    RawFetch,
    SourceAdapter,
    child_text,
    clean_html,
    http_client,
    iso_datetime,
    local_name,
)


class RssAtomAdapter(SourceAdapter):
    collector = "official_rss"
    capability = "fulltext"

    def __init__(self, client: httpx.Client | None = None) -> None:
        self.client = client

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        if not source.url.startswith(("http://", "https://")):
            raise ValueError("RSS URL 必须使用 HTTP(S)")
        with self._client(source) as client:
            response = client.get(source.url)
            response.raise_for_status()
        root = ET.fromstring(response.content)
        previous_ids = _cursor_ids(cursor)
        seen_ids: list[str] = []
        items: list[UnifiedItem] = []
        limit = max(1, min(int(source.config.get("limit", 100)), 500))
        max_chars = max(200, min(int(source.config.get("max_content_chars", 10000)), 50000))
        collected_at = utc_now_iso()
        for node in root.iter():
            if local_name(node.tag) not in {"item", "entry"}:
                continue
            url = _entry_url(node)
            external_id = child_text(node, {"guid", "id"}) or url
            title = clean_html(child_text(node, {"title"}))
            if not external_id or not title or not url:
                continue
            seen_ids.append(external_id)
            if external_id in previous_ids or len(items) >= limit:
                continue
            summary = clean_html(child_text(node, {"description", "summary"}))
            content = clean_html(child_text(node, {"encoded", "content"}))[:max_chars]
            author = child_text(node, {"creator", "author", "name"})
            tags = list(
                dict.fromkeys(
                    child.get("term", "").strip() or (child.text or "").strip()
                    for child in node.iter()
                    if local_name(child.tag) == "category"
                )
            )
            body = content or summary
            items.append(
                UnifiedItem(
                    item_id=stable_item_id("rss", source.source_id, external_id),
                    source_platform="rss",
                    source_id=source.source_id,
                    source_name=source.name,
                    collector=self.collector,
                    title=title,
                    url=url,
                    content=body,
                    summary=summary or body[:200],
                    published_at=iso_datetime(
                        child_text(node, {"pubDate", "published", "updated", "date"})
                    ),
                    collected_at=collected_at,
                    content_type=str(source.config.get("content_type", "article")),
                    content_status="full" if content else "summary" if summary else "title_only",
                    metadata={"tags": [tag for tag in tags if tag]},
                    raw={"id": external_id, "title": title, "link": url},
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


def _entry_url(node: ET.Element) -> str:
    for child in node.iter():
        if local_name(child.tag) != "link":
            continue
        href = child.get("href", "").strip()
        if href and child.get("rel", "alternate") == "alternate":
            return href
        if child.text and child.text.strip():
            return child.text.strip()
    return ""


def _cursor_ids(cursor: str) -> list[str]:
    if not cursor:
        return []
    try:
        payload = json.loads(cursor)
    except json.JSONDecodeError:
        return [cursor]
    if isinstance(payload, dict) and isinstance(payload.get("entry_ids"), list):
        return [str(value) for value in payload["entry_ids"] if value]
    return []


def _encode_cursor(entry_ids: list[str]) -> str:
    unique = list(dict.fromkeys(value for value in entry_ids if value))
    return json.dumps({"entry_ids": unique[-500:]}, ensure_ascii=False, separators=(",", ":"))
