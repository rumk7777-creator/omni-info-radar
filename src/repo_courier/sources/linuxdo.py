from __future__ import annotations

import json
import os
from collections.abc import Callable
from typing import Any

from ..candidates import Source, UnifiedItem, stable_item_id, utc_now_iso
from .base import RawFetch, SourceAdapter, clean_html, iso_datetime, load_proxy_env

DEFAULT_LINUXDO_URL = "https://linux.do/latest.json"

Fetcher = Callable[[str, str | None], Any]


def _resolve_proxy(source: Source) -> str | None:
    if not source.use_proxy:
        return None
    load_proxy_env()
    for key in ("HTTPS_PROXY", "HTTP_PROXY", "ALL_PROXY", "https_proxy", "http_proxy", "all_proxy"):
        value = os.getenv(key, "").strip()
        if value:
            return value
    return None


def _default_curl_cffi_fetch(url: str, proxy: str | None) -> Any:
    try:
        from curl_cffi import requests as curl_requests
    except ImportError as exc:
        raise RuntimeError(
            "Linux.do 采集需要 curl-cffi（请运行 uv sync 或安装 curl-cffi）"
        ) from exc

    proxies = {"http": proxy, "https": proxy} if proxy else None
    response = curl_requests.get(
        url,
        impersonate="chrome",
        proxies=proxies,
        timeout=30,
        allow_redirects=True,
    )
    if response.status_code >= 400:
        raise RuntimeError(f"HTTP {response.status_code} 访问 Linux.do 失败")
    return response.json()


class LinuxDoAdapter(SourceAdapter):
    """Linux.do 公开 Discourse JSON 采集器（免登录，使用 curl_cffi 浏览器 TLS 指纹）。"""

    collector = "linuxdo_public_json"
    capability = "summary"

    def __init__(self, fetcher: Fetcher | None = None) -> None:
        self._fetcher = fetcher or _default_curl_cffi_fetch

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        url = source.url or DEFAULT_LINUXDO_URL
        if not url.startswith(("http://", "https://")):
            raise ValueError("Linux.do URL 必须使用 HTTP(S)")

        proxy = _resolve_proxy(source)
        payload = self._fetcher(url, proxy)
        if not isinstance(payload, dict):
            raise ValueError("Linux.do 响应格式不是对象")

        topic_list = payload.get("topic_list")
        topics = topic_list.get("topics") if isinstance(topic_list, dict) else None
        if not isinstance(topics, list):
            raise ValueError("Linux.do 响应缺少 topic_list.topics")

        users_by_id: dict[int, str] = {}
        for user in payload.get("users") or []:
            if isinstance(user, dict) and isinstance(user.get("id"), int):
                username = str(user.get("username") or "").strip()
                if username:
                    users_by_id[user["id"]] = username

        previous_ids = _cursor_ids(cursor)
        seen_ids: list[str] = []
        items: list[UnifiedItem] = []
        limit = max(1, min(int(source.config.get("limit", 20)), 100))
        collected_at = utc_now_iso()

        for topic in topics:
            if not isinstance(topic, dict):
                continue
            topic_id = str(topic.get("id") or "").strip()
            title = clean_html(str(topic.get("title") or ""))
            if not topic_id or not title:
                continue
            seen_ids.append(topic_id)
            if topic_id in previous_ids or len(items) >= limit:
                continue

            slug = str(topic.get("slug") or "topic").strip()
            topic_url = f"https://linux.do/t/{slug}/{topic_id}"
            excerpt = clean_html(str(topic.get("excerpt") or ""))
            author = _original_poster(topic, users_by_id)
            tags = [str(tag).strip() for tag in topic.get("tags") or [] if str(tag).strip()]
            published_at = iso_datetime(
                str(topic.get("created_at") or topic.get("bumped_at") or "")
            )
            posts_count = int(topic.get("posts_count") or 0)
            views = int(topic.get("views") or 0)
            like_count = int(topic.get("like_count") or 0)
            meta_summary = f"{posts_count} 条回复 · {views} 次浏览 · {like_count} 赞"
            items.append(
                UnifiedItem(
                    item_id=stable_item_id("linuxdo", source.source_id, topic_id),
                    source_platform="linuxdo",
                    source_id=source.source_id,
                    source_name=source.name,
                    collector=self.collector,
                    title=title,
                    url=topic_url,
                    content=excerpt or meta_summary,
                    summary=excerpt[:200] if excerpt else meta_summary,
                    published_at=published_at,
                    collected_at=collected_at,
                    content_type="post",
                    content_status="summary" if excerpt else "meta",
                    metadata={
                        "topic_id": topic_id,
                        "category_id": topic.get("category_id"),
                        "tags": tags,
                        "posts_count": posts_count,
                        "views": views,
                        "like_count": like_count,
                    },
                    raw={"id": topic_id, "title": title, "slug": slug},
                    author=author,
                    author_id=author,
                )
            )
        next_cursor = _encode_cursor(previous_ids + list(dict.fromkeys(seen_ids)))
        return RawFetch(items=items, next_cursor=next_cursor)


def _original_poster(topic: dict[str, Any], users_by_id: dict[int, str]) -> str:
    posters = topic.get("posters")
    if isinstance(posters, list):
        for poster in posters:
            if not isinstance(poster, dict):
                continue
            desc = str(poster.get("description") or "")
            uid = poster.get("user_id")
            if isinstance(uid, int) and uid in users_by_id and "Original Poster" in desc:
                return users_by_id[uid]
        for poster in posters:
            if isinstance(poster, dict) and isinstance(poster.get("user_id"), int):
                uid = poster["user_id"]
                if uid in users_by_id:
                    return users_by_id[uid]
    return str(topic.get("last_poster_username") or "")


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
