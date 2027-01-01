"""Radar V1 S3 排序与准入引擎（严格对齐 ``radar.v1`` 决议）。

核心约束：
- 六维 0–3 分加权计算基础分（满分 100，保留 2 位小数），品牌与高星不额外加分。
- 准入闸门：GitHub 仓库需 >= 11 星（缺星数为 ``pending``，<= 10 星为 ``rejected``）；
  ``content_status == "title_only"`` 保持 ``pending`` 且不给分。
- 个性化微调：同一 ``(author_id, topic)`` 在 30 天内满 5 条不同 ``event_id`` 的显式 A–E
  反馈后才生效；仅在基础分差 <= ``near_points``（3 分）内微调顺序，绝不推翻大幅分差；
  单次差评不拉黑；``saved`` 独立于 ``grade`` 不参与加减分。
- 配额：``today`` 最多 10 条（其中 ``explore`` 最多 2 条，允许空位）；``classic`` 独立分区。
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .candidates import (
    GITHUB_MIN_STARS,
    SCHEMA_VERSION,
    Analysis,
    Candidate,
    UnifiedItem,
    parse_iso_datetime,
)

DEFAULT_WEIGHTS: dict[str, int] = {
    "long_term": 30,
    "evidence": 25,
    "novelty": 15,
    "utility_or_inspiration": 15,
    "format": 10,
    "temporary": 5,
}

DEFAULT_FEEDBACK_VALUES: dict[str, int] = {
    "A": 2,
    "B": 1,
    "C": 0,
    "D": -1,
    "E": -2,
}


@dataclass(frozen=True, slots=True)
class RankingConfig:
    version: str = SCHEMA_VERSION
    github_min_stars: int = GITHUB_MIN_STARS
    weights: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    feedback_values: dict[str, int] = field(default_factory=lambda: dict(DEFAULT_FEEDBACK_VALUES))
    scale_max: int = 3
    near_points: float = 3.0
    min_feedback_events: int = 5
    brand_bonus: float = 0.0
    star_bonus: float = 0.0
    today_limit: int = 10
    explore_max: int = 2
    max_per_source: int = 0
    retention_days: int = 30

    @classmethod
    def from_defaults_dict(cls, data: Mapping[str, Any]) -> RankingConfig:
        eligibility = data.get("eligibility") or {}
        ranking = data.get("ranking") or {}
        weights = dict(data.get("weights") or DEFAULT_WEIGHTS)
        feedback_values = dict(data.get("feedback") or DEFAULT_FEEDBACK_VALUES)
        return cls(
            version=str(data.get("version") or SCHEMA_VERSION),
            github_min_stars=int(eligibility.get("github_min_stars", GITHUB_MIN_STARS)),
            weights={k: int(v) for k, v in weights.items()},
            feedback_values={k: int(v) for k, v in feedback_values.items()},
            scale_max=int(ranking.get("scale_max", 3)),
            near_points=float(ranking.get("near_points", 3.0)),
            min_feedback_events=int(ranking.get("min_feedback_events", 5)),
            brand_bonus=float(ranking.get("brand_bonus", 0.0)),
            star_bonus=float(ranking.get("star_bonus", 0.0)),
            today_limit=int(ranking.get("today", 10)),
            explore_max=int(ranking.get("explore_max", 2)),
            retention_days=int(data.get("retention_days", 30)),
        )

    @classmethod
    def from_defaults_file(cls, path: str | Path) -> RankingConfig:
        payload = json.loads(Path(path).read_text(encoding="utf-8"))
        return cls.from_defaults_dict(payload)


@dataclass(frozen=True, slots=True)
class FeedbackRecord:
    author_id: str
    topic: str
    event_id: str
    grade: str | None
    recorded_at: str
    saved: bool = False


@dataclass(slots=True)
class RankingEntry:
    item: UnifiedItem
    candidate: Candidate
    analysis: Analysis | None = None
    dimensions: Mapping[str, int | float | None] | None = None


@dataclass(slots=True)
class RankedItem:
    item: UnifiedItem
    candidate: Candidate
    analysis: Analysis | None = None
    base_score: float | None = None
    feedback_bonus: float = 0.0
    effective_score: float | None = None


@dataclass(slots=True)
class RankingOutput:
    today: list[RankedItem] = field(default_factory=list)
    classic: list[RankedItem] = field(default_factory=list)
    pending: list[RankedItem] = field(default_factory=list)
    rejected: list[RankedItem] = field(default_factory=list)
    folded: list[RankedItem] = field(default_factory=list)

    def all_candidates(self) -> list[Candidate]:
        return [
            entry.candidate
            for bucket in (self.today, self.classic, self.pending, self.rejected, self.folded)
            for entry in bucket
        ]


def evaluate_gate(
    item: UnifiedItem, config: RankingConfig | None = None
) -> tuple[str, str]:
    """返回 ``(gate, reason)``，其中 ``gate`` 为 ``eligible`` / ``pending`` / ``rejected``。"""
    cfg = config or RankingConfig()
    if item.content_status == "title_only":
        return "pending", "仅有标题，等待补抓"
    if item.source_platform == "github" and item.content_type == "repo":
        stars = item.metadata.get("stars")
        if stars is None or isinstance(stars, bool) or not isinstance(stars, (int, float)):
            return "pending", "缺少星数"
        if stars < cfg.github_min_stars:
            return "rejected", f"未达 {cfg.github_min_stars} 星"
    return "eligible", ""


def score_dimensions(
    dimensions: Mapping[str, int | float | None] | None,
    config: RankingConfig | None = None,
) -> float | None:
    """按六维权重计算基础分（0–100，保留 2 位小数）；缺维或越界返回 ``None``。"""
    if not dimensions:
        return None
    cfg = config or RankingConfig()
    total = 0.0
    for key, weight in cfg.weights.items():
        value = dimensions.get(key)
        if value is None or isinstance(value, bool) or not isinstance(value, (int, float)):
            return None
        if value < 0 or value > cfg.scale_max:
            return None
        total += float(value) * float(weight)
    return round(total / float(cfg.scale_max), 2)


def compute_author_topic_bonus(
    feedback_records: Sequence[FeedbackRecord],
    author_id: str,
    topics: Sequence[str],
    *,
    config: RankingConfig | None = None,
    now: datetime | None = None,
) -> float:
    """计算同一 ``(author_id, topic)`` 在保留窗口内满 5 条不同事件的均值微调分。"""
    cfg = config or RankingConfig()
    author = (author_id or "").strip()
    topic_set = {t.strip() for t in topics if t and t.strip()}
    if not author or not topic_set or not feedback_records:
        return 0.0

    reference_now = now or datetime.now(timezone.utc)
    if reference_now.tzinfo is None:
        reference_now = reference_now.replace(tzinfo=timezone.utc)
    cutoff = reference_now - timedelta(days=cfg.retention_days)

    per_topic_events: dict[str, dict[str, tuple[datetime, float]]] = {}
    for record in feedback_records:
        if (record.author_id or "").strip() != author:
            continue
        topic = (record.topic or "").strip()
        if topic not in topic_set:
            continue
        if record.grade is None or record.grade not in cfg.feedback_values:
            continue
        recorded_dt = parse_iso_datetime(record.recorded_at)
        if recorded_dt is None or recorded_dt < cutoff or recorded_dt > reference_now:
            continue
        event_key = (record.event_id or "").strip()
        if not event_key:
            continue
        events = per_topic_events.setdefault(topic, {})
        previous = events.get(event_key)
        val = float(cfg.feedback_values[record.grade])
        if previous is None or recorded_dt >= previous[0]:
            events[event_key] = (recorded_dt, val)

    qualifying_means: list[float] = []
    for events in per_topic_events.values():
        if len(events) >= cfg.min_feedback_events:
            mean_val = sum(score for _, score in events.values()) / float(len(events))
            qualifying_means.append(mean_val)

    if not qualifying_means:
        return 0.0
    return round(sum(qualifying_means) / float(len(qualifying_means)), 4)


def _sort_with_near_tiebreak(items: list[RankedItem], near_points: float) -> list[RankedItem]:
    """先按基础分降序，再在 ``near_points`` 内用相邻交换做反馈微调，严禁推翻大幅分差。"""
    ordered = sorted(
        items,
        key=lambda entry: (
            -(entry.base_score if entry.base_score is not None else -1.0),
            entry.item.item_id,
        ),
    )
    n = len(ordered)
    for _ in range(n):
        swapped = False
        for idx in range(n - 1):
            left = ordered[idx]
            right = ordered[idx + 1]
            assert left.base_score is not None and right.base_score is not None
            assert left.effective_score is not None and right.effective_score is not None
            # 只有当右侧基础分原本就不低于左侧，或差值 <= near_points 时才允许右项越过左项
            if (left.base_score - right.base_score) > near_points:
                continue
            if right.effective_score > left.effective_score + 1e-9:
                ordered[idx], ordered[idx + 1] = right, left
                swapped = True
        if not swapped:
            break
    return ordered


def rank_candidates(
    entries: Sequence[RankingEntry],
    *,
    feedback_records: Sequence[FeedbackRecord] = (),
    config: RankingConfig | None = None,
    now: datetime | None = None,
) -> RankingOutput:
    """对候选集合执行准入闸门、六维基础分、近分反馈微调与配额截断。"""
    cfg = config or RankingConfig()
    output = RankingOutput()
    today_pool: list[RankedItem] = []
    classic_pool: list[RankedItem] = []

    for entry in entries:
        item = entry.item
        analysis = entry.analysis
        candidate = entry.candidate
        dims = entry.dimensions if entry.dimensions is not None else candidate.dimensions

        gate, gate_reason = evaluate_gate(item, cfg)
        if gate in {"rejected", "pending"}:
            reason = (
                candidate.reason
                if candidate.stage == gate and candidate.reason
                else gate_reason
            )
            updated = replace(
                candidate,
                score_version=cfg.version,
                stage=gate,
                score=None,
                reason=reason,
                why=candidate.why or reason,
                status="dropped" if gate == "rejected" else "active",
                drop_stage="eligibility" if gate == "rejected" else candidate.drop_stage,
                drop_reason=gate_reason if gate == "rejected" else candidate.drop_reason,
            )
            ranked = RankedItem(item=item, candidate=updated, analysis=analysis)
            if gate == "rejected":
                output.rejected.append(ranked)
            else:
                output.pending.append(ranked)
            continue

        if candidate.stage == "rejected":
            updated = replace(
                candidate,
                score_version=cfg.version,
                score=None,
                status="dropped",
                drop_stage=candidate.drop_stage or "ai_screen",
                drop_reason=candidate.drop_reason or candidate.reason,
            )
            output.rejected.append(RankedItem(item=item, candidate=updated, analysis=analysis))
            continue

        if candidate.stage == "folded":
            updated = replace(
                candidate,
                score_version=cfg.version,
                score=None,
                status="dropped",
            )
            output.folded.append(RankedItem(item=item, candidate=updated, analysis=analysis))
            continue

        base_score = score_dimensions(dims, cfg)
        if base_score is None and candidate.score is not None:
            base_score = round(float(candidate.score), 2)

        if base_score is None:
            reason = candidate.reason or "等待维度评分"
            updated = replace(
                candidate,
                score_version=cfg.version,
                stage="pending",
                score=None,
                reason=reason,
                why=candidate.why or reason,
                status="active",
            )
            output.pending.append(RankedItem(item=item, candidate=updated, analysis=analysis))
            continue

        topics = analysis.topics if analysis is not None else []
        bonus = compute_author_topic_bonus(
            feedback_records,
            item.author_id,
            topics,
            config=cfg,
            now=now,
        )
        effective = round(base_score + bonus, 4)
        target_stage = (
            candidate.stage
            if candidate.stage in {"main", "explore", "classic"}
            else "main"
        )
        updated = replace(
            candidate,
            score_version=cfg.version,
            stage=target_stage,
            score=base_score,
            dimensions=dict(dims) if dims else dict(candidate.dimensions),
            status="active",
        )
        ranked = RankedItem(
            item=item,
            candidate=updated,
            analysis=analysis,
            base_score=base_score,
            feedback_bonus=bonus,
            effective_score=effective,
        )
        if target_stage == "classic":
            classic_pool.append(ranked)
        else:
            today_pool.append(ranked)

    sorted_classic = _sort_with_near_tiebreak(classic_pool, cfg.near_points)
    for pos, ranked in enumerate(sorted_classic, start=1):
        ranked.candidate = replace(ranked.candidate, rank_position=pos)
        output.classic.append(ranked)

    sorted_today = _sort_with_near_tiebreak(today_pool, cfg.near_points)
    explore_used = 0
    per_source_counts: dict[str, int] = {}
    for ranked in sorted_today:
        if len(output.today) >= cfg.today_limit:
            break
        if cfg.max_per_source > 0:
            src_key = ranked.item.source_id or ranked.item.source_platform
            if per_source_counts.get(src_key, 0) >= cfg.max_per_source:
                continue
        if ranked.candidate.stage == "explore":
            if explore_used >= cfg.explore_max:
                continue
            explore_used += 1
        ranked.candidate = replace(ranked.candidate, rank_position=len(output.today) + 1)
        output.today.append(ranked)
        if cfg.max_per_source > 0:
            src_key = ranked.item.source_id or ranked.item.source_platform
            per_source_counts[src_key] = per_source_counts.get(src_key, 0) + 1

    return output


__all__ = [
    "DEFAULT_FEEDBACK_VALUES",
    "DEFAULT_WEIGHTS",
    "FeedbackRecord",
    "RankedItem",
    "RankingConfig",
    "RankingEntry",
    "RankingOutput",
    "compute_author_topic_bonus",
    "evaluate_gate",
    "rank_candidates",
    "score_dimensions",
]
