"""AI-02 核心编排：批量粗筛 + 证据精析 + 缓存 + 预算 + 降级。

``AnalysisPipeline`` 复用 ``repo_courier.llm_client.ModelClient``（DSH-01）做底层请求，
自身只负责：

* 门控与降级：``title_only`` → ``pending``；缺密钥/模型失败/超时/格式错 → ``fallback``（不记负分）；
* 预算闸门：调度前按「1 主调用 + retry 上限」预留，超限即停止新调用；
* 缓存：命中即复用，不消耗预算；
* 用量统计：调用数 / 输入 / 输出 token / 命中 / 降级 / 预算停止次数。
"""

from __future__ import annotations

import logging
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any

from ..llm_client import LlmError, LlmResult, ModelClient
from .budget import BudgetGate, BudgetLimits
from .cache import AnalysisCache, content_version_of, make_cache_key
from .contracts import (
    DEFAULT_WEIGHTS,
    Analysis,
    AnalyzedItem,
    DimensionScores,
    Evidence,
    clamp_dimension,
)
from .prompts import (
    DEEP_PROMPT_VERSION,
    SCREEN_PROMPT_VERSION,
    build_deep_messages,
    build_screen_messages,
)

logger = logging.getLogger(__name__)

# 输出 token 的保守预估（未知价格不报零元；此处只作预算预留，不参与计费）。
_EST_OUTPUT_TOKENS_PER_BATCH = 2000
_EST_OUTPUT_TOKENS_PER_DEEP = 400

_PENDING_UNKNOWN = "仅有标题，等待补抓"
_FALLBACK_UNKNOWN = "模型暂不可用，已降级到规则结果"

# 缓存值类型：`(analysis, dimensions)` 二元组。
_Cached = tuple[Analysis, DimensionScores]


def estimate_tokens(text: str) -> int:
    """粗略估算文本 token 数：优先 ``tiktoken``，失败回退 ``len/4``。"""
    try:
        import tiktoken

        return len(tiktoken.get_encoding("cl100k_base").encode(text))
    except Exception:
        return max(1, len(text) // 4)


@dataclass(frozen=True, slots=True)
class PipelineConfig:
    """AI-02 可配置参数（默认值与 defaults.json `limits`/`weights` 对齐）。"""

    candidates_per_day: int = 300
    batch_size: int = 10
    deep_per_day: int = 20
    retry: int = 1
    concurrency: int = 2
    timeout_seconds: float = 30.0
    score_version: str = "radar.v1"
    github_min_stars: int = 11
    weights: Mapping[str, int] = field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    budget: BudgetLimits = field(default_factory=BudgetLimits)

    @classmethod
    def from_mapping(cls, m: Mapping[str, Any]) -> PipelineConfig:
        """从 defaults.json 结构化字段构造（未知键忽略）。"""
        limits = m.get("limits") or {}
        weights = m.get("weights") or {}
        return cls(
            candidates_per_day=int(limits.get("candidates_per_day", 300)),
            batch_size=int(limits.get("batch", 10)),
            deep_per_day=int(limits.get("deep_per_day", 20)),
            retry=int(limits.get("retry", 1)),
            concurrency=int(limits.get("concurrency", 2)),
            timeout_seconds=float(limits.get("timeout_seconds", 30.0)),
            weights=dict(weights),
            budget=BudgetLimits.from_mapping(limits),
        )


@dataclass(slots=True)
class UsageStats:
    """一次运行的用量统计。``budget_stops`` 计数预算拒绝次数。"""

    model_calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cache_hits: int = 0
    fallbacks: int = 0
    pending: int = 0
    deep_analyzed: int = 0
    budget_stops: int = 0
    dcu_screen_hits: int = 0
    dcu_screen_drops: int = 0

    def to_dict(self) -> dict[str, int]:
        data = {
            "model_calls": self.model_calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cache_hits": self.cache_hits,
            "fallbacks": self.fallbacks,
            "pending": self.pending,
            "deep_analyzed": self.deep_analyzed,
            "budget_stops": self.budget_stops,
        }
        if self.dcu_screen_hits > 0 or self.dcu_screen_drops > 0:
            data["dcu_screen_hits"] = self.dcu_screen_hits
            data["dcu_screen_drops"] = self.dcu_screen_drops
        return data


@dataclass(slots=True)
class PipelineResult:
    """``run`` 返回：按输入顺序的 ``AnalyzedItem`` 列表 + 用量统计 + 预算快照。"""

    items: list[AnalyzedItem] = field(default_factory=list)
    usage: UsageStats = field(default_factory=UsageStats)
    budget: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "items": [analyzed.to_dict() for analyzed in self.items],
            "usage": self.usage.to_dict(),
            "budget": self.budget,
        }


def _item_id(item: Mapping[str, Any]) -> str:
    return str(item.get("item_id") or "")


def _content_type(item: Mapping[str, Any]) -> str:
    return str(item.get("content_type") or "")


class AnalysisPipeline:
    """批量粗筛与证据精析的编排器。"""

    def __init__(
        self,
        model_client: ModelClient,
        *,
        config: PipelineConfig | None = None,
        budget: BudgetGate | None = None,
        cache: AnalysisCache | None = None,
        model_name: str = "",
        model_ready: bool = True,
        dcu_screen_results: Mapping[str, AnalyzedItem] | None = None,
    ) -> None:
        self._model_client = model_client
        self._config = config or PipelineConfig()
        self._budget = budget or BudgetGate(self._config.budget)
        self._cache = cache if cache is not None else AnalysisCache()
        self._model_name = model_name
        self._model_ready = model_ready
        self._dcu_screen_results = dict(dcu_screen_results) if dcu_screen_results else {}

    # ------------------------------------------------------------------
    # 公开 API
    # ------------------------------------------------------------------

    def run(
        self,
        items: list[Mapping[str, Any]],
        *,
        profile_tags: list[str] | None = None,
        profile_version: str | None = None,
        dcu_screen_results: Mapping[str, AnalyzedItem] | None = None,
    ) -> PipelineResult:
        """粗筛全部条目，再对可精析者做证据精析，返回完整结果。"""
        usage = UsageStats()
        screened = self.screen_batch(
            items,
            profile_tags=profile_tags,
            profile_version=profile_version,
            usage=usage,
            dcu_screen_results=dcu_screen_results,
        )
        refined = self.deep_analyze(
            screened,
            profile_tags=profile_tags,
            profile_version=profile_version,
            usage=usage,
        )
        return PipelineResult(items=refined, usage=usage, budget=self._budget.snapshot())

    def screen_batch(
        self,
        items: list[Mapping[str, Any]],
        *,
        profile_tags: list[str] | None = None,
        profile_version: str | None = None,
        usage: UsageStats | None = None,
        dcu_screen_results: Mapping[str, AnalyzedItem] | None = None,
    ) -> list[AnalyzedItem]:
        """批量粗筛（每批 ``batch_size`` 条），返回按输入顺序的结果。"""
        usage = usage or UsageStats()
        results: list[AnalyzedItem] = []

        active_dcu = (
            dcu_screen_results if dcu_screen_results is not None else self._dcu_screen_results
        )
        to_screen: list[Mapping[str, Any]] = []
        for item in items:
            item_id = _item_id(item)
            kind = _content_type(item)
            if item.get("content_status") == "title_only":
                usage.pending += 1
                results.append(
                    AnalyzedItem(
                        item=item,
                        analysis=Analysis.pending(item_id, kind=kind, unknowns=[_PENDING_UNKNOWN]),
                        dimensions=DimensionScores(),
                    )
                )
                continue
            if active_dcu and item_id in active_dcu:
                dcu_entry = active_dcu[item_id]
                usage.dcu_screen_hits += 1
                if (
                    dcu_entry.dimensions.long_term == 0
                    and dcu_entry.dimensions.utility_or_inspiration == 0
                ):
                    usage.dcu_screen_drops += 1
                results.append(
                    AnalyzedItem(
                        item=item,
                        analysis=dcu_entry.analysis,
                        dimensions=dcu_entry.dimensions,
                    )
                )
                continue
            key = self._cache_key_for(item, profile_version)
            if self._cache.has(key):
                usage.cache_hits += 1
                results.append(self._from_cached(item, self._cache.get(key)))
                continue
            to_screen.append(item)

        batch_size = max(1, self._config.batch_size)
        scheduled_batches: list[list[Mapping[str, Any]]] = []
        for start in range(0, len(to_screen), batch_size):
            batch = to_screen[start : start + batch_size]
            if not self._model_ready:
                usage.fallbacks += len(batch)
                results.extend(self._fallback_all(batch))
                continue
            if not self._reserve_screen(batch):
                usage.budget_stops += 1
                usage.fallbacks += len(to_screen) - start
                results.extend(self._fallback_all(to_screen[start:]))
                break
            scheduled_batches.append(batch)

        workers = (
            max(1, min(self._config.concurrency, len(scheduled_batches)))
            if scheduled_batches
            else 1
        )
        if workers > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [
                    pool.submit(self._screen_one_batch, batch, profile_tags, profile_version)
                    for batch in scheduled_batches
                ]
                batch_outputs = [future.result() for future in futures]
        else:
            batch_outputs = [
                self._screen_one_batch(batch, profile_tags, profile_version)
                for batch in scheduled_batches
            ]

        for batch_results, batch_stats in batch_outputs:
            usage.model_calls += batch_stats.model_calls
            usage.input_tokens += batch_stats.input_tokens
            usage.output_tokens += batch_stats.output_tokens
            usage.fallbacks += batch_stats.fallbacks
            results.extend(batch_results)

        return self._reorder(results, items)

    def deep_analyze(
        self,
        analyzed: list[AnalyzedItem],
        *,
        profile_tags: list[str] | None = None,
        profile_version: str | None = None,
        usage: UsageStats | None = None,
    ) -> list[AnalyzedItem]:
        """对可精析条目并发做证据精析（上限 ``deep_per_day``），跳过低价值水帖。"""
        usage = usage or UsageStats()
        refined: list[AnalyzedItem] = list(analyzed)
        deep_count = 0
        pending_jobs: list[tuple[int, str, AnalyzedItem, list[dict[str, str]]]] = []
        for idx, entry in enumerate(analyzed):
            item = entry.item
            is_low_value = (
                entry.dimensions.long_term == 0
                and entry.dimensions.utility_or_inspiration == 0
            )
            if (
                deep_count >= self._config.deep_per_day
                or entry.analysis.analysis_status != "ok"
                or item.get("content_status") == "title_only"
                or is_low_value
            ):
                continue

            key = self._cache_key_for(item, profile_version, deep=True)
            if self._cache.has(key):
                usage.cache_hits += 1
                refined[idx] = self._from_cached(item, self._cache.get(key))
                continue

            if not self._model_ready:
                usage.fallbacks += 1
                deep_count += 1
                continue

            messages = build_deep_messages(item, profile_tags)
            if not self._reserve_deep(messages):
                usage.budget_stops += 1
                deep_count += 1
                continue

            pending_jobs.append((idx, key, entry, messages))
            deep_count += 1

        if not pending_jobs:
            return refined

        workers = max(1, min(self._config.concurrency, len(pending_jobs)))
        if workers > 1:
            with ThreadPoolExecutor(max_workers=workers) as pool:
                futures = [
                    (idx, key, entry, messages, pool.submit(self._deep_one_item, entry, messages))
                    for idx, key, entry, messages in pending_jobs
                ]
                completed = [
                    (idx, key, entry, messages, future.result())
                    for idx, key, entry, messages, future in futures
                ]
        else:
            completed = [
                (idx, key, entry, messages, self._deep_one_item(entry, messages))
                for idx, key, entry, messages in pending_jobs
            ]

        for idx, key, entry, messages, (new_entry, output_tokens, ok) in completed:
            usage.model_calls += 1
            usage.input_tokens += estimate_tokens(_messages_text(messages))
            usage.output_tokens += output_tokens
            if ok:
                usage.deep_analyzed += 1
                self._cache.set(key, (new_entry.analysis, new_entry.dimensions))
                refined[idx] = new_entry
            else:
                usage.fallbacks += 1
                refined[idx] = entry
        return refined

    # ------------------------------------------------------------------
    # 内部：门控 / 预留 / 单批模型调用
    # ------------------------------------------------------------------

    def _reserve_screen(self, batch: list[Mapping[str, Any]]) -> bool:
        messages = build_screen_messages(batch)
        return self._budget.reserve(
            calls=1 + self._config.retry,
            input_tokens=estimate_tokens(_messages_text(messages)),
            output_tokens=_EST_OUTPUT_TOKENS_PER_BATCH,
        )

    def _reserve_deep(self, messages: list[dict[str, str]]) -> bool:
        return self._budget.reserve(
            calls=1 + self._config.retry,
            input_tokens=estimate_tokens(_messages_text(messages)),
            output_tokens=_EST_OUTPUT_TOKENS_PER_DEEP,
        )

    def _screen_one_batch(
        self,
        batch: list[Mapping[str, Any]],
        profile_tags: list[str] | None,
        profile_version: str | None,
    ) -> tuple[list[AnalyzedItem], UsageStats]:
        stats = UsageStats()
        messages = build_screen_messages(batch, profile_tags)
        try:
            result = self._model_client.chat_json(messages, purpose="screen")
        except LlmError as exc:
            logger.warning("[AI-02/screen] 模型调用失败：%s", exc.kind)
            stats.fallbacks += len(batch)
            return self._fallback_all(batch), stats

        stats.model_calls = 1
        stats.input_tokens = result.request_tokens or estimate_tokens(_messages_text(messages))
        stats.output_tokens = result.response_tokens or 0
        payload = self._normalize_screen_data(result.data)

        analyzed: list[AnalyzedItem] = []
        for item in batch:
            normalized = self._analysis_from_model(item, payload.get(_item_id(item)), result)
            analyzed.append(normalized)
            if normalized.analysis.analysis_status != "fallback":
                self._cache.set(
                    self._cache_key_for(item, profile_version),
                    (normalized.analysis, normalized.dimensions),
                )
        return analyzed, stats

    def _deep_one_item(
        self, entry: AnalyzedItem, messages: list[dict[str, str]]
    ) -> tuple[AnalyzedItem, int, bool]:
        try:
            result = self._model_client.chat_json(messages, purpose="deep")
        except LlmError as exc:
            logger.warning("[AI-02/deep] 模型调用失败：%s", exc.kind)
            return entry, 0, False
        data = result.data if isinstance(result.data, dict) else {}
        normalized = self._analysis_from_model(entry.item, data, result)
        ok = normalized.analysis.analysis_status == "ok"
        return normalized, (result.response_tokens or 0), ok

    # ------------------------------------------------------------------
    # 内部：解析 / 缓存 / 重排
    # ------------------------------------------------------------------

    @staticmethod
    def _normalize_screen_data(data: Any) -> dict[str, Any]:
        """把模型返回归一化为 {item_id: 单条字段 dict}。"""
        if isinstance(data, list):
            mapped: dict[str, Any] = {}
            for entry in data:
                if isinstance(entry, dict) and entry.get("item_id"):
                    mapped[str(entry["item_id"])] = entry
            return mapped
        if isinstance(data, dict):
            if isinstance(data.get("items"), list):
                return AnalysisPipeline._normalize_screen_data(data["items"])
            return {str(k): v for k, v in data.items() if isinstance(v, dict)}
        return {}

    def _analysis_from_model(
        self, item: Mapping[str, Any], per_item: Any, result: LlmResult
    ) -> AnalyzedItem:
        item_id = _item_id(item)
        kind = _content_type(item)
        if not isinstance(per_item, dict):
            return AnalyzedItem(
                item=item,
                analysis=Analysis.fallback(item_id, kind=kind, unknowns=[_FALLBACK_UNKNOWN]),
                dimensions=DimensionScores(),
            )
        evidence = self._evidence_from(per_item.get("evidence"))
        claim = str(per_item.get("claim") or "").strip()
        brief = str(per_item.get("brief") or "").strip()
        topics = self._strings_from(per_item.get("topics"))
        unknowns = self._strings_from(per_item.get("unknowns"))

        # 无任何实质输出（主题/结论/证据全空）视为模型未给出可用结论 → 降级。
        if not topics and not claim and not brief and not evidence:
            return AnalyzedItem(
                item=item,
                analysis=Analysis.fallback(item_id, kind=kind, unknowns=[_FALLBACK_UNKNOWN]),
                dimensions=DimensionScores(),
            )
        if not claim and not evidence:
            unknowns = list(dict.fromkeys([*unknowns, "模型未给出可核实依据"]))
        analysis = Analysis(
            item_id=item_id,
            topics=topics,
            kind=str(per_item.get("kind") or kind),
            claim=claim,
            brief=brief,
            evidence=evidence,
            unknowns=unknowns,
            analysis_status="ok",
        )
        return AnalyzedItem(
            item=item,
            analysis=analysis,
            dimensions=self._dimensions_from_model(per_item.get("dimensions")),
        )

    @staticmethod
    def _evidence_from(value: Any) -> list[Evidence]:
        if not isinstance(value, list):
            return []
        result: list[Evidence] = []
        for entry in value:
            if not isinstance(entry, dict):
                continue
            url = str(entry.get("url") or "")
            locator = str(entry.get("locator") or "")
            if not url and not locator:
                continue
            result.append(
                Evidence(url=url, locator=locator, basis=str(entry.get("basis") or "unknown"))
            )
        return result

    @staticmethod
    def _strings_from(value: Any) -> list[str]:
        if not isinstance(value, list):
            return []
        return [str(v).strip() for v in value if str(v).strip()]

    @staticmethod
    def _dimensions_from_model(value: Any) -> DimensionScores:
        if not isinstance(value, dict):
            return DimensionScores()
        return DimensionScores(
            long_term=clamp_dimension(value.get("long_term")),
            evidence=clamp_dimension(value.get("evidence")),
            novelty=clamp_dimension(value.get("novelty")),
            utility_or_inspiration=clamp_dimension(value.get("utility_or_inspiration")),
            format=clamp_dimension(value.get("format")),
            temporary=clamp_dimension(value.get("temporary")),
        )

    def _fallback_all(self, items: list[Mapping[str, Any]]) -> list[AnalyzedItem]:
        return [
            AnalyzedItem(
                item=item,
                analysis=Analysis.fallback(
                    _item_id(item), kind=_content_type(item), unknowns=[_FALLBACK_UNKNOWN]
                ),
                dimensions=DimensionScores(),
            )
            for item in items
        ]

    def _cache_key_for(
        self,
        item: Mapping[str, Any],
        profile_version: str | None,
        *,
        deep: bool = False,
    ) -> str:
        return make_cache_key(
            item_id=_item_id(item),
            content_version=content_version_of(item),
            model=self._model_name,
            prompt_version=DEEP_PROMPT_VERSION if deep else SCREEN_PROMPT_VERSION,
            profile_version=profile_version,
        )

    @staticmethod
    def _from_cached(item: Mapping[str, Any], cached: Any) -> AnalyzedItem:
        if isinstance(cached, tuple) and len(cached) == 2:
            analysis, dimensions = cached
            if isinstance(analysis, Analysis) and isinstance(dimensions, DimensionScores):
                return AnalyzedItem(item=item, analysis=analysis, dimensions=dimensions)
        return AnalyzedItem(
            item=item,
            analysis=Analysis.fallback(
                _item_id(item), kind=_content_type(item), unknowns=[_FALLBACK_UNKNOWN]
            ),
            dimensions=DimensionScores(),
        )

    @staticmethod
    def _reorder(
        analyzed: list[AnalyzedItem], originals: list[Mapping[str, Any]]
    ) -> list[AnalyzedItem]:
        by_id = {_item_id(a.item): a for a in analyzed}
        ordered: list[AnalyzedItem] = []
        for item in originals:
            ordered.append(by_id.get(_item_id(item), AnalysisPipeline._missing(item)))
        return ordered

    @staticmethod
    def _missing(item: Mapping[str, Any]) -> AnalyzedItem:
        return AnalyzedItem(
            item=item,
            analysis=Analysis.fallback(
                _item_id(item), kind=_content_type(item), unknowns=[_FALLBACK_UNKNOWN]
            ),
            dimensions=DimensionScores(),
        )


def _messages_text(messages: list[dict[str, str]]) -> str:
    return "".join(f"{m.get('role', '')}:{m.get('content', '')}\n" for m in messages)