from __future__ import annotations

import json
import os
from collections.abc import Iterator
from contextlib import contextmanager

import httpx

from ..candidates import Source, UnifiedItem, apply_github_gate, stable_item_id, utc_now_iso
from .base import RawFetch, SourceAdapter, http_client, iso_datetime

API_BASE = "https://api.github.com"


class GitHubSearchAdapter(SourceAdapter):
    collector = "github_public_search"
    capability = "search"

    def __init__(self, client: httpx.Client | None = None, *, include_readme: bool = True) -> None:
        self.client = client
        self.include_readme = include_readme

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        query = str(source.config.get("query") or "").strip()
        if not query:
            raise ValueError("GitHub Search 必须配置 query")
        limit = max(1, min(int(source.config.get("limit", 30)), 100))
        page = _page(cursor)
        with self._client(source) as client:
            response = client.get(
                f"{API_BASE}/search/repositories",
                params={
                    "q": query,
                    "sort": "updated",
                    "order": "desc",
                    "per_page": limit,
                    "page": page,
                },
            )
            response.raise_for_status()
            payload = response.json()
            if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
                raise ValueError("GitHub Search 响应缺少 items")
            items = [self._item(raw, source, client) for raw in payload["items"]]
        total = int(payload.get("total_count") or 0)
        has_next = len(payload["items"]) == limit and page * limit < min(total, 1000)
        next_page = page + 1 if has_next else 1
        next_cursor = json.dumps({"page": next_page}, separators=(",", ":"))
        return RawFetch(items=items, next_cursor=next_cursor)

    def _item(self, raw: dict, source: Source, client: httpx.Client) -> UnifiedItem:
        if not isinstance(raw, dict) or not raw.get("full_name"):
            raise ValueError("GitHub 仓库记录缺少 full_name")
        full_name = str(raw["full_name"])
        owner = raw.get("owner") if isinstance(raw.get("owner"), dict) else {}
        author = str(owner.get("login") or full_name.partition("/")[0])
        description = str(raw.get("description") or "")
        content = ""
        readme_status = "pending"
        stars = raw.get("stargazers_count")
        preliminary = UnifiedItem(
            item_id=stable_item_id("github", source.source_id, str(raw.get("id") or full_name)),
            source_platform="github",
            source_id=source.source_id,
            source_name=source.name,
            collector=self.collector,
            author=author,
            author_id=author,
            title=full_name,
            url=str(raw.get("html_url") or f"https://github.com/{full_name}"),
            external_url=str(raw.get("homepage") or ""),
            summary=description,
            published_at=iso_datetime(raw.get("created_at")),
            collected_at=utc_now_iso(),
            content_type="repo",
            content_status="summary" if description else "meta",
            metadata={"stars": stars},
        )
        if self.include_readme and apply_github_gate(preliminary) == "eligible":
            try:
                response = client.get(
                    f"{API_BASE}/repos/{full_name}/readme",
                    headers={"Accept": "application/vnd.github.raw+json"},
                )
                if response.status_code == 404:
                    readme_status = "empty"
                else:
                    response.raise_for_status()
                    content = response.text[:10000]
                    readme_status = "full" if content else "empty"
            except (httpx.HTTPError, ValueError):
                readme_status = "unavailable"
        else:
            apply_github_gate(preliminary)
        preliminary.content = content
        if content:
            preliminary.content_status = "full"
        preliminary.metadata.update(
            {
                "stars": stars,
                "forks": raw.get("forks_count"),
                "language": raw.get("language") or "",
                "topics": raw.get("topics") or [],
                "license": (raw.get("license") or {}).get("spdx_id", ""),
                "open_issues": raw.get("open_issues_count"),
                "updated_at": raw.get("updated_at"),
                "readme_status": readme_status,
            }
        )
        preliminary.raw = raw
        return preliminary

    @contextmanager
    def _client(self, source: Source) -> Iterator[httpx.Client]:
        if self.client is not None:
            yield self.client
            return
        headers = {
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        token = os.getenv("GITHUB_TOKEN", "").strip()
        if token:
            headers["Authorization"] = f"Bearer {token}"
        with http_client(source, headers=headers) as client:
            yield client


def _page(cursor: str) -> int:
    if not cursor:
        return 1
    try:
        payload = json.loads(cursor)
        page = int(payload.get("page", 1)) if isinstance(payload, dict) else 1
    except (json.JSONDecodeError, TypeError, ValueError):
        return 1
    return max(1, min(page, 10))
