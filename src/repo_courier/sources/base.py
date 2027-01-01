from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from abc import ABC, abstractmethod
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path
from typing import Any

import httpx
from bs4 import BeautifulSoup

from ..candidates import Candidate, FetchAttempt, Source, UnifiedItem, utc_now_iso
from ..database import RadarDatabase

USER_AGENT = "RepoCourier/0.2 (public radar.v1 collector)"
_PROXY_KEYS = {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"}


@dataclass(slots=True)
class RawFetch:
    items: list[UnifiedItem] = field(default_factory=list)
    next_cursor: str = ""
    error: str = ""


@dataclass(slots=True)
class SourceResult:
    source: Source
    items: list[UnifiedItem]
    attempt: FetchAttempt


@dataclass(slots=True)
class CollectionBatch:
    results: list[SourceResult]

    @property
    def items(self) -> list[UnifiedItem]:
        return [item for result in self.results for item in result.items]

    @property
    def attempts(self) -> list[FetchAttempt]:
        return [result.attempt for result in self.results]


class SourceAdapter(ABC):
    collector = ""
    capability = "search"

    @abstractmethod
    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        raise NotImplementedError


class SourceCollector:
    """Isolate each source; cursor advancement is committed only after full success."""

    def __init__(
        self,
        adapters: dict[str, SourceAdapter],
        *,
        database: RadarDatabase | None = None,
        max_workers: int = 2,
    ) -> None:
        self.adapters = adapters
        self.database = database
        self.max_workers = max(1, min(max_workers, 2))

    def collect(self, sources: list[Source], run_id: str) -> CollectionBatch:
        if not sources:
            return CollectionBatch([])
        with ThreadPoolExecutor(max_workers=self.max_workers) as executor:
            results = list(executor.map(lambda source: self.collect_one(source, run_id), sources))
        return CollectionBatch(results)

    def collect_one(self, source: Source, run_id: str) -> SourceResult:
        adapter_key = str(source.config.get("adapter") or source.platform)
        adapter = self.adapters.get(adapter_key)
        if self.database:
            stored = self.database.get_source(source.source_id)
            if stored:
                source = stored
            else:
                self.database.save_source(source)
        old_cursor = source.cursor
        if adapter is None:
            result = RawFetch(error="unsupported_source")
            collector = "unknown"
            capability = "search"
        else:
            collector = adapter.collector
            capability = adapter.capability
            try:
                result = adapter.fetch(source, old_cursor)
            except Exception as exc:
                result = RawFetch(error=safe_error(exc))
        status = "error" if result.error else "ok"
        next_cursor = old_cursor
        if status == "ok" and result.next_cursor:
            next_cursor = result.next_cursor
        attempt = FetchAttempt(
            run_id=run_id,
            source_id=source.source_id,
            collector=collector,
            capability=capability,
            status=status,
            reason=result.error,
            count=len(result.items),
            attempted_at=utc_now_iso(),
            cursor=old_cursor,
            next_cursor=next_cursor,
        )
        if self.database:
            for item in result.items:
                self.database.save_item(item)
                self.database.save_candidate(Candidate.from_item(item, run_id))
            self.database.record_attempt(attempt)
            if status == "ok" and next_cursor != old_cursor:
                self.database.set_source_cursor(source.source_id, next_cursor)
        return SourceResult(source, result.items, attempt)


@contextmanager
def http_client(source: Source, *, headers: dict[str, str] | None = None) -> Iterator[httpx.Client]:
    if source.use_proxy:
        load_proxy_env()
    request_headers = {"User-Agent": USER_AGENT, **(headers or {})}
    with httpx.Client(
        timeout=30,
        follow_redirects=True,
        trust_env=source.use_proxy,
        headers=request_headers,
    ) as client:
        yield client


def load_proxy_env(path: str | Path = ".env") -> None:
    """Load only proxy variables, without overriding the process environment."""
    file_path = Path(path)
    if not file_path.is_file():
        return
    for raw_line in file_path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        line = line.removeprefix("export ")
        key, separator, value = line.partition("=")
        key = key.strip()
        if separator and key in _PROXY_KEYS and key not in os.environ:
            os.environ[key] = value.strip().strip("\"'")


def safe_error(exc: Exception) -> str:
    if isinstance(exc, httpx.TimeoutException):
        return "timeout"
    if isinstance(exc, httpx.HTTPStatusError):
        return f"http_{exc.response.status_code}"
    if isinstance(exc, httpx.RequestError):
        return "network_error"
    if isinstance(exc, ET.ParseError):
        return "parse_error"
    if isinstance(exc, (ValueError, TypeError, KeyError)):
        return "invalid_response"
    return "collector_error"


def clean_html(value: str) -> str:
    if "<" not in value and "&" not in value:
        return re.sub(r"\s+", " ", value).strip()
    text = BeautifulSoup(value or "", "html.parser").get_text(" ")
    return re.sub(r"\s+", " ", text).strip()


def local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def child_text(node: ET.Element, names: set[str]) -> str:
    for child in node.iter():
        if local_name(child.tag) in names and child.text:
            return child.text.strip()
    return ""


def iso_datetime(value: Any) -> str | None:
    if value in {None, ""}:
        return None
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return datetime.fromtimestamp(value, timezone.utc).isoformat(timespec="seconds")
    if isinstance(value, datetime):
        parsed = value
    else:
        text = str(value).strip()
        try:
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            try:
                parsed = parsedate_to_datetime(text)
            except (TypeError, ValueError):
                return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.isoformat(timespec="seconds")
