"""radar.v1 分析契约的本地纯数据对象（AI-02 输出侧）。

这些 dataclass 严格对齐 `GPT-02` 决议第 4 节的 `Analysis` 结构，与
`gpt02-pack/fixtures.json` 中的 `analysis` / `dimensions` 字段一一对应；不重写
WorkBuddy 的 `UnifiedItem` / `Candidate` 采集类型，仅作为 AI 分析层的输出与
六维评分载体。
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

# 证据性质词表（与 fixtures 中出现的取值对齐）
EVIDENCE_BASIS = frozenset(
    {"official", "firsthand", "independent", "secondary", "unverified", "unknown"}
)

# 分析状态：ok（有依据结论）/ pending（等补抓，如 title_only）/ fallback（模型失败降级）
ANALYSIS_STATUSES = frozenset({"ok", "pending", "fallback"})

# 六维原始评分键（与 defaults.json `weights` 键一致）
DIMENSION_KEYS: tuple[str, ...] = (
    "long_term",
    "evidence",
    "novelty",
    "utility_or_inspiration",
    "format",
    "temporary",
)

DEFAULT_WEIGHTS: dict[str, int] = {
    "long_term": 30,
    "evidence": 25,
    "novelty": 15,
    "utility_or_inspiration": 15,
    "format": 10,
    "temporary": 5,
}

# 六维每档上限（GPT-02 §5.4：每维 0–3 档）
SCALE_MAX = 3


@dataclass(frozen=True, slots=True)
class Evidence:
    """单条证据引用。``basis`` 取 ``EVIDENCE_BASIS`` 之一，未知用 ``"unknown"``。"""

    url: str
    locator: str
    basis: str = "unknown"

    def to_dict(self) -> dict[str, str]:
        return {"url": self.url, "locator": self.locator, "basis": self.basis}


@dataclass(slots=True)
class Analysis:
    """AI 分析输出（严格对齐 radar.v1 `Analysis` 契约）。

    字段
    ----
    item_id / topics / kind / claim / evidence / unknowns / analysis_status
    ``evidence`` 为 ``Evidence`` 列表；``unknowns`` 记录无依据或待补齐项。
    """

    item_id: str
    topics: list[str] = field(default_factory=list)
    kind: str = ""
    claim: str = ""
    brief: str = ""
    evidence: list[Evidence] = field(default_factory=list)
    unknowns: list[str] = field(default_factory=list)
    analysis_status: str = "pending"

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "item_id": self.item_id,
            "topics": list(self.topics),
            "kind": self.kind,
            "claim": self.claim,
            "evidence": [e.to_dict() for e in self.evidence],
            "unknowns": list(self.unknowns),
            "analysis_status": self.analysis_status,
        }
        if self.brief:
            payload["brief"] = self.brief
        return payload

    @classmethod
    def pending(
        cls, item_id: str, *, kind: str = "", unknowns: list[str] | None = None
    ) -> Analysis:
        """构造 `title_only` 等待补抓的占位分析：`claim=""`、`status=pending`。"""
        return cls(
            item_id=item_id,
            kind=kind,
            claim="",
            unknowns=list(unknowns or ["仅有标题，等待补抓"]),
            analysis_status="pending",
        )

    @classmethod
    def fallback(
        cls, item_id: str, *, kind: str = "", unknowns: list[str] | None = None
    ) -> Analysis:
        """构造模型失败时的降级分析：保留规则结果、绝不记负分。"""
        return cls(
            item_id=item_id,
            kind=kind,
            claim="",
            unknowns=list(unknowns or ["模型暂不可用，已降级到规则结果"]),
            analysis_status="fallback",
        )


@dataclass(slots=True)
class DimensionScores:
    """六维 0–3 档原始分。任一维度未知为 ``None``。"""

    long_term: int | None = None
    evidence: int | None = None
    novelty: int | None = None
    utility_or_inspiration: int | None = None
    format: int | None = None
    temporary: int | None = None

    def to_dict(self) -> dict[str, int | None]:
        return {key: getattr(self, key) for key in DIMENSION_KEYS}

    def is_complete(self) -> bool:
        return all(getattr(self, key) is not None for key in DIMENSION_KEYS)


@dataclass(slots=True)
class AnalyzedItem:
    """输入条目与其分析结果的三元组（``item`` + ``analysis`` + ``dimensions``）。"""

    item: Mapping[str, Any]
    analysis: Analysis
    dimensions: DimensionScores

    def to_dict(self) -> dict[str, Any]:
        return {
            "item": dict(self.item),
            "analysis": self.analysis.to_dict(),
            "dimensions": self.dimensions.to_dict(),
        }


def score_dimensions(
    dimensions: DimensionScores,
    weights: Mapping[str, int] | None = None,
) -> float | None:
    """按决议 §5.4 计算加权总分：``sum(维分 * 权重) / 3``（0–100）。

    任一维度未知（``None``）则整体返回 ``None``，与 fixtures 的分数语义一致
    （例：3*30+2*25+2*15+3*15+2*10+0*5 = 235 → 235/3 = 78.33）。
    """
    if not dimensions.is_complete():
        return None
    effective = weights if weights is not None else DEFAULT_WEIGHTS
    total = sum(
        (getattr(dimensions, key) or 0) * int(effective[key]) for key in DIMENSION_KEYS
    )
    return round(total / 3, 2)


def clamp_dimension(value: object) -> int | None:
    """把任意模型输出收敛为 0–3 档整数；无法判定的返回 ``None``。"""
    if value is None:
        return None
    if isinstance(value, bool):
        return int(value) if int(value) <= SCALE_MAX else None
    try:
        number = int(round(float(value)))
    except (TypeError, ValueError):
        return None
    if number < 0:
        return None
    return min(number, SCALE_MAX)