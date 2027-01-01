from __future__ import annotations

import hashlib
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, TypeVar

from .models import Repository, RssItem

SCHEMA_VERSION = "radar.v1"
GITHUB_MIN_STARS = 11
CONTENT_STATUSES = {"full", "summary", "meta", "title_only"}
CANDIDATE_STAGES = {"main", "explore", "pending", "folded", "rejected", "classic"}
GRADES = {"A", "B", "C", "D", "E"}

RecordT = TypeVar("RecordT", bound="Record")


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def stable_item_id(source_platform: str, source_id: str, external_id: str) -> str:
    value = f"{source_platform}\0{source_id}\0{external_id}".encode()
    return hashlib.sha1(value, usedforsecurity=False).hexdigest()[:16]


def parse_iso_datetime(value: str | None) -> datetime | None:
    if not value:
        return None
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("时间必须包含时区")
    return parsed


@dataclass(slots=True)
class Record:
    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls: type[RecordT], data: dict[str, Any]) -> RecordT:
        allowed = cls.__dataclass_fields__.keys()
        return cls(**{key: value for key, value in data.items() if key in allowed})


@dataclass(slots=True)
class UnifiedItem(Record):
    item_id: str
    source_platform: str
    source_id: str
    source_name: str
    collector: str
    title: str
    url: str
    collected_at: str
    author: str = ""
    author_id: str = ""
    external_url: str = ""
    content: str = ""
    summary: str = ""
    published_at: str | None = None
    content_type: str = "post"
    content_status: str = "meta"
    metadata: dict[str, Any] = field(default_factory=dict)
    raw: dict[str, Any] = field(default_factory=dict)
    stage: str = "fetched"
    status: str = "active"
    drop_stage: str = ""
    drop_reason: str = ""

    def __post_init__(self) -> None:
        if not self.item_id:
            self.item_id = stable_item_id(self.source_platform, self.source_id, self.url)
        if self.content_status not in CONTENT_STATUSES:
            raise ValueError(f"未知 content_status: {self.content_status}")
        parse_iso_datetime(self.collected_at)
        parse_iso_datetime(self.published_at)
        if not self.summary:
            self.summary = self.content[:200]


@dataclass(slots=True)
class FetchAttempt(Record):
    run_id: str
    source_id: str
    collector: str
    capability: str
    status: str
    reason: str = ""
    count: int = 0
    attempted_at: str = field(default_factory=utc_now_iso)
    cursor: str = ""
    next_cursor: str = ""

    def __post_init__(self) -> None:
        if self.status not in {"ok", "error"}:
            raise ValueError("FetchAttempt.status 仅允许 ok/error")
        parse_iso_datetime(self.attempted_at)


@dataclass(slots=True)
class Analysis(Record):
    item_id: str
    topics: list[str] = field(default_factory=list)
    kind: str = "post"
    claim: str = ""
    brief: str = ""
    evidence: list[dict[str, Any]] = field(default_factory=list)
    unknowns: list[str] = field(default_factory=list)
    analysis_status: str = "pending"
    content_version: str = ""
    model: str = ""
    prompt_version: str = ""
    profile_version: str = ""
    analyzed_at: str = field(default_factory=utc_now_iso)


@dataclass(slots=True)
class Candidate(Record):
    run_id: str
    item_id: str
    need_id: str = "ai-practice"
    score_version: str = SCHEMA_VERSION
    event_id: str = ""
    stage: str = "pending"
    reason: str = "等待分析"
    score: float | None = None
    why: str = ""
    dimensions: dict[str, int | None] = field(default_factory=dict)
    status: str = "active"
    drop_stage: str = ""
    drop_reason: str = ""
    rank_position: int | None = None
    created_at: str = field(default_factory=utc_now_iso)

    def __post_init__(self) -> None:
        if self.stage not in CANDIDATE_STAGES:
            raise ValueError(f"未知 Candidate.stage: {self.stage}")
        if not self.event_id:
            self.event_id = self.item_id
        if not self.why:
            self.why = self.reason
        if self.stage in {"pending", "rejected"}:
            self.score = None

    @classmethod
    def from_item(
        cls,
        item: UnifiedItem,
        run_id: str,
        *,
        need_id: str = "ai-practice",
        stage: str | None = None,
    ) -> Candidate:
        gate = github_gate(item)
        resolved_stage = stage or (gate if gate != "eligible" else "pending")
        reason = item.drop_reason or ("等待分析" if resolved_stage == "pending" else "")
        return cls(
            run_id=run_id,
            item_id=item.item_id,
            need_id=need_id,
            event_id=str(item.metadata.get("event_id") or item.item_id),
            stage=resolved_stage,
            reason=reason or resolved_stage,
            status="dropped" if resolved_stage in {"rejected", "folded"} else "active",
            drop_stage="github_eligibility" if gate != "eligible" else item.drop_stage,
            drop_reason=item.drop_reason,
        )


@dataclass(slots=True)
class Impression(Record):
    impression_id: str
    position: int
    run_id: str
    item_id: str
    need_id: str = "ai-practice"
    score_version: str = SCHEMA_VERSION
    shown_at: str = field(default_factory=utc_now_iso)

    def __post_init__(self) -> None:
        if self.position < 1:
            raise ValueError("impression.position 必须从 1 开始")


@dataclass(slots=True)
class Feedback(Record):
    impression_id: str
    grade: str | None = None
    saved: bool = False
    note: str = ""
    updated_at: str = field(default_factory=utc_now_iso)

    def __post_init__(self) -> None:
        if self.grade is not None and self.grade not in GRADES:
            raise ValueError("grade 仅允许 A-E 或 null")


@dataclass(slots=True)
class Source(Record):
    source_id: str
    platform: str
    name: str
    url: str = ""
    state: str = "core"
    use_proxy: bool = False
    cursor: str = ""
    config: dict[str, Any] = field(default_factory=dict)
    created_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    def __post_init__(self) -> None:
        if self.state not in {"core", "observing", "paused", "removed"}:
            raise ValueError(f"未知 Source.state: {self.state}")
        _reject_credentials(self.config)


def _reject_credentials(value: Any) -> None:
    if isinstance(value, dict):
        for key, nested in value.items():
            normalized = str(key).lower().replace("-", "_")
            if any(
                marker in normalized
                for marker in ("token", "secret", "password", "cookie", "session", "authorization")
            ) or normalized in {"api_key", "apikey"}:
                raise ValueError("Source.config 禁止保存凭证")
            _reject_credentials(nested)
    elif isinstance(value, list):
        for nested in value:
            _reject_credentials(nested)


def github_gate(item: UnifiedItem, minimum_stars: int = GITHUB_MIN_STARS) -> str:
    if item.source_platform != "github" or item.content_type != "repo":
        return "eligible"
    stars = item.metadata.get("stars")
    if stars is None or isinstance(stars, bool) or not isinstance(stars, (int, float)):
        return "pending"
    return "eligible" if stars >= minimum_stars else "rejected"


def apply_github_gate(item: UnifiedItem, minimum_stars: int = GITHUB_MIN_STARS) -> str:
    gate = github_gate(item, minimum_stars)
    item.metadata["gate"] = gate
    item.stage = gate
    if gate == "rejected":
        item.status = "dropped"
        item.drop_stage = "github_eligibility"
        item.drop_reason = f"未达 {minimum_stars} 星"
    elif gate == "pending":
        item.drop_stage = "github_eligibility"
        item.drop_reason = "缺少有效星数"
    return gate


def item_from_repository(repository: Repository, run_id: str = "") -> UnifiedItem:
    del run_id
    raw = repository.to_dict()
    return UnifiedItem(
        item_id=stable_item_id("github", repository.owner, repository.full_name),
        source_platform="github",
        source_id=repository.owner,
        source_name="GitHub Trending",
        collector="trending",
        author=repository.owner,
        author_id=repository.owner,
        title=repository.full_name,
        url=repository.url,
        external_url=repository.homepage,
        content=repository.readme_excerpt,
        summary=repository.description,
        published_at=None,
        collected_at=utc_now_iso(),
        content_type="repo",
        content_status="full" if repository.readme_excerpt else "meta",
        metadata={
            "stars": repository.stars,
            "forks": repository.forks,
            "stars_today": repository.stars_today,
            "language": repository.language,
            "topics": repository.topics,
        },
        raw=raw,
    )


def item_from_rss_item(item: RssItem, run_id: str = "") -> UnifiedItem:
    del run_id
    published_at = item.published_at.isoformat() if item.published_at else None
    return UnifiedItem(
        item_id=stable_item_id("rss", item.source_id, item.entry_id or item.url),
        source_platform="rss",
        source_id=item.source_id,
        source_name=item.source_name,
        collector="legacy_rss",
        title=item.title,
        url=item.url,
        content=item.content_excerpt,
        summary=item.feed_summary,
        published_at=published_at,
        collected_at=utc_now_iso(),
        content_type="article",
        content_status="full" if item.content_excerpt else "summary",
        metadata={"channel_id": item.channel_id, "tags": item.tags},
        raw=item.to_dict(),
    )


def item_to_repository_dict(
    item: UnifiedItem, candidate: Candidate | None = None
) -> dict[str, Any]:
    repository = Repository(
        rank=0,
        owner=item.author_id or item.source_id,
        name=item.title.partition("/")[2] or item.title,
        url=item.url,
    )
    allowed = set(Repository.__dataclass_fields__)
    for key, value in item.raw.items():
        if key in allowed:
            setattr(repository, key, value)
    repository.url = item.url
    repository.description = item.summary
    repository.readme_excerpt = item.content
    repository.summary = item.summary
    stars = item.metadata.get("stars")
    repository.stars = int(stars) if isinstance(stars, (int, float)) else 0
    if candidate:
        repository.relevance_score = int(round(candidate.score or 0))
        repository.recommendation = "关注" if candidate.score is not None else "略过"
        repository.why_for_you = candidate.why
        repository.pick_rank = None
    return repository.to_dict()


def item_to_rss_item_dict(item: UnifiedItem, candidate: Candidate | None = None) -> dict[str, Any]:
    published_at = parse_iso_datetime(item.published_at)
    legacy = RssItem(
        channel_id=str(
            item.raw.get("channel_id") or item.metadata.get("channel_id") or item.source_id
        ),
        source_id=item.source_id,
        source_name=item.source_name,
        entry_id=str(item.raw.get("entry_id") or item.raw.get("id") or item.item_id),
        title=item.title,
        url=item.url,
        published_at=published_at,
    )
    allowed = set(RssItem.__dataclass_fields__) - {"published_at"}
    for key, value in item.raw.items():
        if key in allowed:
            setattr(legacy, key, value)
    legacy.title = item.title
    legacy.url = item.url
    legacy.feed_summary = item.summary
    legacy.content_excerpt = item.content
    legacy.summary = item.summary
    if candidate:
        legacy.final_score = candidate.score or 0.0
        legacy.recommendation_reason = candidate.why
        legacy.analysis_status = "fallback" if candidate.score is not None else "pending"
    return legacy.to_dict()
