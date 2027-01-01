"""AI-02 分析管线：批量粗筛、证据精析、缓存、预算与降级。

本包是 `repo_courier.llm_client`（DSH-01）之上的独立应用层，不修改任何公共文件。
所有逻辑组件（``AnalysisPipeline`` / ``BudgetGate`` / ``AnalysisCache`` /
``build_screen_messages`` / ``build_deep_messages``）均可离线组合
``httpx.MockTransport`` 的 ``ModelClient`` 做确定性测试。
"""

from __future__ import annotations

from .budget import BudgetGate, BudgetLimits
from .cache import AnalysisCache, content_version_of, make_cache_key
from .contracts import (
    ANALYSIS_STATUSES,
    EVIDENCE_BASIS,
    Analysis,
    AnalyzedItem,
    DimensionScores,
    Evidence,
    score_dimensions,
)
from .pipeline import AnalysisPipeline, PipelineConfig, PipelineResult, UsageStats
from .prompts import (
    DEEP_PROMPT_VERSION,
    SCREEN_PROMPT_VERSION,
    build_deep_messages,
    build_screen_messages,
)

__all__ = [
    "ANALYSIS_STATUSES",
    "EVIDENCE_BASIS",
    "Analysis",
    "AnalysisCache",
    "AnalysisPipeline",
    "AnalyzedItem",
    "BudgetGate",
    "BudgetLimits",
    "DEEP_PROMPT_VERSION",
    "DimensionScores",
    "Evidence",
    "PipelineConfig",
    "PipelineResult",
    "SCREEN_PROMPT_VERSION",
    "UsageStats",
    "build_deep_messages",
    "build_screen_messages",
    "content_version_of",
    "make_cache_key",
    "score_dimensions",
]