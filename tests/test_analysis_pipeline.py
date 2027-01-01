"""Offline unit tests for the AI-02 analysis pipeline.

All model calls go through ``httpx.MockTransport``; no network access and no
token consumption. The repo11/headline fixture values are copied from
``radar-management/gpt02-pack/fixtures.json`` so the checks stay hermetic.
"""

from __future__ import annotations

import json
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest

from repo_courier.analysis import pipeline as pipeline_module
from repo_courier.analysis.budget import BudgetGate, BudgetLimits
from repo_courier.analysis.cache import AnalysisCache
from repo_courier.analysis.contracts import DimensionScores, score_dimensions
from repo_courier.analysis.pipeline import AnalysisPipeline, PipelineConfig, UsageStats
from repo_courier.config import RepoLlmConfig
from repo_courier.llm_client import ModelClient

TEST_API_KEY = "sk-test-offline-only"
TEST_BASE_URL = "https://api.openai.com/v1/chat/completions"
TEST_MODEL = "gpt-4o-mini"
TOKEN_ESTIMATE = 10
MESSAGES = [{"role": "user", "content": "ping"}]

FIXTURE_REPO11_ITEM: dict[str, Any] = {
    "item_id": "repo11",
    "source_platform": "github",
    "source_id": "mock-repo11",
    "source_name": "模拟来源",
    "collector": "mock",
    "author": "模拟作者",
    "author_id": "repo11",
    "title": "模拟仓库 · 提示词输出对照",
    "url": "https://example.invalid/repo11",
    "external_url": "",
    "content": "模拟仓库 · 提示词输出对照",
    "summary": "",
    "content_type": "repo",
    "content_status": "full",
    "published_at": None,
    "collected_at": "2027-01-01T08:00:00+08:00",
    "metadata": {"stars": 11},
    "raw": {},
}

FIXTURE_REPO11_ANALYSIS: dict[str, Any] = {
    "item_id": "repo11",
    "topics": ["AI 协作"],
    "kind": "repo",
    "claim": "模拟仓库 · 提示词输出对照",
    "evidence": [
        {
            "url": "https://example.invalid/repo11",
            "locator": "模拟文本",
            "basis": "firsthand",
        }
    ],
    "unknowns": [],
    "analysis_status": "ok",
}

FIXTURE_REPO11_DIMENSIONS: dict[str, int] = {
    "long_term": 3,
    "evidence": 2,
    "novelty": 2,
    "utility_or_inspiration": 3,
    "format": 2,
    "temporary": 0,
}
FIXTURE_REPO11_SCORE = 78.33

FIXTURE_HEADLINE_ITEM: dict[str, Any] = {
    "item_id": "headline",
    "source_platform": "example",
    "source_id": "mock-headline",
    "source_name": "模拟来源",
    "collector": "mock",
    "author": "模拟作者",
    "author_id": "headline",
    "title": "教程标题，正文不可用",
    "url": "https://example.invalid/headline",
    "external_url": "",
    "content": "",
    "summary": "",
    "content_type": "post",
    "content_status": "title_only",
    "published_at": None,
    "collected_at": "2027-01-01T08:00:00+08:00",
    "metadata": {},
    "raw": {},
}


@pytest.fixture(autouse=True)
def _fixed_token_estimate(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep budget math deterministic and avoid tiktoken downloads."""
    monkeypatch.setattr(pipeline_module, "estimate_tokens", lambda _text: TOKEN_ESTIMATE)


def _item(item_id: str, *, content_status: str = "full") -> dict[str, Any]:
    return {
        "item_id": item_id,
        "title": f"测试条目 {item_id}",
        "url": f"https://example.invalid/{item_id}",
        "content": f"测试正文 {item_id}",
        "summary": "",
        "content_type": "post",
        "content_status": content_status,
    }


def _llm_config() -> RepoLlmConfig:
    return RepoLlmConfig(
        enabled=True,
        api_key=TEST_API_KEY,
        base_url=TEST_BASE_URL,
        model=TEST_MODEL,
        output_language="zh",
        verify_ssl=True,
        timeout_seconds=30.0,
    )


def _model_client(
    transport: httpx.MockTransport,
    *,
    max_retries: int = 0,
    max_concurrency: int = 4,
) -> ModelClient:
    inner = httpx.Client(transport=transport, base_url=TEST_BASE_URL)
    return ModelClient(
        _llm_config(),
        client=inner,
        max_retries=max_retries,
        max_concurrency=max_concurrency,
    )


def _config(**overrides: Any) -> PipelineConfig:
    values: dict[str, Any] = {"retry": 0, "batch_size": 10, "deep_per_day": 20}
    values.update(overrides)
    return PipelineConfig(**values)


def _pipeline(
    transport: httpx.MockTransport,
    *,
    config: PipelineConfig | None = None,
    budget: BudgetGate | None = None,
    cache: AnalysisCache | None = None,
    model_ready: bool = True,
) -> AnalysisPipeline:
    return AnalysisPipeline(
        _model_client(transport),
        config=config or _config(),
        budget=budget,
        cache=cache,
        model_name=TEST_MODEL,
        model_ready=model_ready,
    )


def _chat_response(
    content: str,
    *,
    prompt_tokens: int = 120,
    completion_tokens: int = 60,
) -> httpx.Response:
    return httpx.Response(
        200,
        json={
            "choices": [{"message": {"content": content}}],
            "model": TEST_MODEL,
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
            },
        },
    )


def _fixture_fields(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "topics": list(FIXTURE_REPO11_ANALYSIS["topics"]),
        "kind": FIXTURE_REPO11_ANALYSIS["kind"],
        "claim": FIXTURE_REPO11_ANALYSIS["claim"],
        "evidence": [dict(entry) for entry in FIXTURE_REPO11_ANALYSIS["evidence"]],
        "unknowns": list(FIXTURE_REPO11_ANALYSIS["unknowns"]),
        "dimensions": dict(FIXTURE_REPO11_DIMENSIONS),
    }
    fields.update(overrides)
    return fields


def _screen_content(item_id: str, **overrides: Any) -> str:
    return json.dumps({item_id: _fixture_fields(**overrides)}, ensure_ascii=False)


def _deep_content(**overrides: Any) -> str:
    return json.dumps(_fixture_fields(**overrides), ensure_ascii=False)


def _request_kind(request: httpx.Request) -> str:
    body = json.loads(request.content)
    user_text = body["messages"][1]["content"]
    return "deep" if "单条材料：" in user_text else "screen"


def _failure_transport(case: str, attempts: list[int]) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        attempts.append(1)
        if case == "timeout":
            raise httpx.TimeoutException("offline timeout")
        if case == "invalid_json":
            return _chat_response("this is not json at all!!!")
        return _chat_response(json.dumps({"item-1": {"item_id": "item-1"}}))

    return httpx.MockTransport(handler)


# ===================================================================
# GPT-02 fixtures: structured output + six-dimension scoring
# ===================================================================


def test_screen_output_matches_fixture_contract_and_six_dim_score() -> None:
    bodies: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return _chat_response(_screen_content("repo11"))

    pipeline = _pipeline(httpx.MockTransport(handler))
    usage = UsageStats()
    results = pipeline.screen_batch([FIXTURE_REPO11_ITEM], usage=usage)

    assert len(bodies) == 1
    assert bodies[0]["response_format"] == {"type": "json_object"}
    assert "repo11" in bodies[0]["messages"][1]["content"]
    assert len(results) == 1

    result = results[0]
    assert result.analysis.to_dict() == FIXTURE_REPO11_ANALYSIS
    assert result.dimensions.to_dict() == FIXTURE_REPO11_DIMENSIONS
    assert score_dimensions(result.dimensions) == FIXTURE_REPO11_SCORE
    assert usage.model_calls == 1
    assert usage.fallbacks == 0
    assert usage.input_tokens == 120
    assert usage.output_tokens == 60


def test_six_dim_score_requires_all_dimensions() -> None:
    complete = DimensionScores(**FIXTURE_REPO11_DIMENSIONS)
    assert score_dimensions(complete) == 78.33
    assert score_dimensions(DimensionScores(long_term=3, evidence=2)) is None
    assert score_dimensions(DimensionScores()) is None


def test_title_only_becomes_pending_with_empty_claim_and_no_calls() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _chat_response("{}")

    pipeline = _pipeline(httpx.MockTransport(handler))
    result = pipeline.run([FIXTURE_HEADLINE_ITEM])

    assert calls == []
    assert len(result.items) == 1
    entry = result.items[0]
    assert entry.analysis.item_id == "headline"
    assert entry.analysis.kind == "post"
    assert entry.analysis.analysis_status == "pending"
    assert entry.analysis.claim == ""
    assert entry.analysis.evidence == []
    assert entry.analysis.unknowns == ["仅有标题，等待补抓"]
    assert entry.dimensions == DimensionScores()
    assert result.usage.pending == 1
    assert result.usage.model_calls == 0
    assert result.usage.fallbacks == 0


# ===================================================================
# Missing key / timeout / invalid JSON / missing fields
# ===================================================================


def test_model_not_ready_degrades_with_zero_calls_and_no_budget_use() -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _chat_response(_screen_content("item-1"))

    gate = BudgetGate()
    pipeline = _pipeline(
        httpx.MockTransport(handler), budget=gate, model_ready=False
    )
    result = pipeline.run(
        [_item("item-1"), _item("headline", content_status="title_only")]
    )

    assert calls == []
    assert [entry.analysis.analysis_status for entry in result.items] == [
        "fallback",
        "pending",
    ]
    fallback = result.items[0]
    assert fallback.analysis.claim == ""
    assert fallback.analysis.unknowns == ["模型暂不可用，已降级到规则结果"]
    assert fallback.dimensions == DimensionScores()
    assert score_dimensions(fallback.dimensions) is None
    assert result.usage.model_calls == 0
    assert result.usage.fallbacks == 1
    assert result.usage.pending == 1
    assert result.usage.budget_stops == 0
    assert gate.used_calls == 0
    assert gate.used_input_tokens == 0
    assert gate.used_output_tokens == 0


@pytest.mark.parametrize("case", ["timeout", "invalid_json", "missing_fields"])
def test_screen_failures_fall_back_without_negative_scores(case: str) -> None:
    attempts: list[int] = []
    cache = AnalysisCache()
    pipeline = _pipeline(_failure_transport(case, attempts), cache=cache)
    usage = UsageStats()
    results = pipeline.screen_batch([_item("item-1")], usage=usage)

    assert len(attempts) == 1
    entry = results[0]
    assert entry.analysis.analysis_status == "fallback"
    assert entry.analysis.claim == ""
    assert entry.analysis.evidence == []
    assert entry.analysis.unknowns == ["模型暂不可用，已降级到规则结果"]
    assert entry.dimensions == DimensionScores()
    assert score_dimensions(entry.dimensions) is None
    assert len(cache) == 0


# ===================================================================
# Budget gate: exact boundaries, stop + degrade
# ===================================================================


@pytest.mark.parametrize(
    ("limits", "reserve_kwargs", "overrun_kwargs", "used_key", "limit_value"),
    [
        (
            BudgetLimits(
                calls_per_day=3,
                input_tokens_per_day=1000,
                output_tokens_per_day=1000,
            ),
            {"calls": 3},
            {"calls": 1},
            "calls_used",
            3,
        ),
        (
            BudgetLimits(
                calls_per_day=1000,
                input_tokens_per_day=100,
                output_tokens_per_day=1000,
            ),
            {"input_tokens": 100},
            {"input_tokens": 1},
            "input_tokens_used",
            100,
        ),
        (
            BudgetLimits(
                calls_per_day=1000,
                input_tokens_per_day=1000,
                output_tokens_per_day=50,
            ),
            {"output_tokens": 50},
            {"output_tokens": 1},
            "output_tokens_used",
            50,
        ),
    ],
    ids=["calls", "input_tokens", "output_tokens"],
)
def test_budget_gate_accepts_exact_limit_and_rejects_one_more(
    limits: BudgetLimits,
    reserve_kwargs: dict[str, int],
    overrun_kwargs: dict[str, int],
    used_key: str,
    limit_value: int,
) -> None:
    gate = BudgetGate(limits)
    assert gate.reserve(**reserve_kwargs) is True
    snapshot = gate.snapshot()
    assert snapshot[used_key] == limit_value

    assert gate.reserve(**overrun_kwargs) is False
    assert gate.snapshot() == snapshot


@pytest.mark.parametrize(
    ("limits", "used_key", "limit_value"),
    [
        (
            BudgetLimits(
                calls_per_day=1,
                input_tokens_per_day=10**9,
                output_tokens_per_day=10**9,
            ),
            "calls_used",
            1,
        ),
        (
            BudgetLimits(
                calls_per_day=10**9,
                input_tokens_per_day=TOKEN_ESTIMATE,
                output_tokens_per_day=10**9,
            ),
            "input_tokens_used",
            TOKEN_ESTIMATE,
        ),
        (
            BudgetLimits(
                calls_per_day=10**9,
                input_tokens_per_day=10**9,
                output_tokens_per_day=2000,
            ),
            "output_tokens_used",
            2000,
        ),
    ],
    ids=["calls", "input_tokens", "output_tokens"],
)
def test_budget_overrun_stops_new_calls_and_degrades_remaining_items(
    limits: BudgetLimits, used_key: str, limit_value: int
) -> None:
    calls: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(1)
        return _chat_response(_screen_content("item-0"))

    gate = BudgetGate(limits)
    pipeline = _pipeline(
        httpx.MockTransport(handler),
        config=_config(batch_size=1, deep_per_day=0),
        budget=gate,
    )
    usage = UsageStats()
    results = pipeline.screen_batch(
        [_item("item-0"), _item("item-1"), _item("item-2")], usage=usage
    )

    assert len(calls) == 1
    statuses = [entry.analysis.analysis_status for entry in results]
    assert statuses == ["ok", "fallback", "fallback"]
    assert usage.model_calls == 1
    assert usage.fallbacks == 2
    assert usage.budget_stops == 1
    assert gate.snapshot()[used_key] == limit_value
    assert gate.used_calls == 1
    assert gate.used_input_tokens == TOKEN_ESTIMATE
    assert gate.used_output_tokens == 2000


@pytest.mark.parametrize(
    "limits",
    [
        BudgetLimits(
            calls_per_day=1,
            input_tokens_per_day=10**9,
            output_tokens_per_day=10**9,
        ),
        BudgetLimits(
            calls_per_day=10**9,
            input_tokens_per_day=15,
            output_tokens_per_day=10**9,
        ),
        BudgetLimits(
            calls_per_day=10**9,
            input_tokens_per_day=10**9,
            output_tokens_per_day=2100,
        ),
    ],
    ids=["calls", "input_tokens", "output_tokens"],
)
def test_deep_budget_denial_keeps_screen_result(limits: BudgetLimits) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(_request_kind(request))
        if calls[-1] == "deep":
            return _chat_response(_deep_content())
        return _chat_response(_screen_content("item-1"))

    gate = BudgetGate(limits)
    pipeline = _pipeline(
        httpx.MockTransport(handler),
        config=_config(batch_size=10, deep_per_day=20),
        budget=gate,
    )
    result = pipeline.run([_item("item-1")])

    assert calls == ["screen"]
    entry = result.items[0]
    assert entry.analysis.analysis_status == "ok"
    assert entry.analysis.claim == FIXTURE_REPO11_ANALYSIS["claim"]
    assert entry.dimensions.to_dict() == FIXTURE_REPO11_DIMENSIONS
    assert result.usage.model_calls == 1
    assert result.usage.deep_analyzed == 0
    assert result.usage.budget_stops == 1
    assert result.budget["calls_used"] == 1
    assert result.budget["input_tokens_used"] == TOKEN_ESTIMATE
    assert result.budget["output_tokens_used"] == 2000


# ===================================================================
# Cache reuse + deep failure retention
# ===================================================================


def test_second_run_hits_cache_without_extra_calls_or_budget() -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(_request_kind(request))
        if calls[-1] == "deep":
            return _chat_response(_deep_content(claim="精析结论"))
        return _chat_response(_screen_content("item-1", claim="粗筛结论"))

    gate = BudgetGate(
        BudgetLimits(
            calls_per_day=2,
            input_tokens_per_day=10**6,
            output_tokens_per_day=10**6,
        )
    )
    cache = AnalysisCache()
    pipeline = _pipeline(
        httpx.MockTransport(handler),
        config=_config(deep_per_day=20),
        budget=gate,
        cache=cache,
    )

    first = pipeline.run([_item("item-1")])
    snapshot_after_first = gate.snapshot()

    assert calls == ["screen", "deep"]
    assert first.usage.model_calls == 2
    assert first.usage.cache_hits == 0
    assert first.usage.deep_analyzed == 1
    assert first.items[0].analysis.claim == "精析结论"
    assert snapshot_after_first["calls_used"] == 2
    assert gate.exhausted is True

    second = pipeline.run([_item("item-1")])

    assert calls == ["screen", "deep"]
    assert second.usage.model_calls == 0
    assert second.usage.cache_hits == 2
    assert second.usage.deep_analyzed == 0
    assert second.items[0].analysis.claim == "精析结论"
    assert second.items[0].dimensions.to_dict() == FIXTURE_REPO11_DIMENSIONS
    assert gate.snapshot() == snapshot_after_first


@pytest.mark.parametrize("case", ["timeout", "invalid_json", "missing_fields"])
def test_deep_failure_keeps_screen_result(case: str) -> None:
    calls: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        kind = _request_kind(request)
        calls.append(kind)
        if kind == "screen":
            return _chat_response(_screen_content("item-1", claim="粗筛保留结论"))
        if case == "timeout":
            raise httpx.TimeoutException("deep timeout")
        if case == "invalid_json":
            return _chat_response("this is not json at all!!!")
        return _chat_response(json.dumps({"item_id": "item-1"}))

    pipeline = _pipeline(
        httpx.MockTransport(handler),
        config=_config(deep_per_day=20),
    )
    result = pipeline.run([_item("item-1")])

    assert calls == ["screen", "deep"]
    entry = result.items[0]
    assert entry.analysis.analysis_status == "ok"
    assert entry.analysis.claim == "粗筛保留结论"
    assert entry.analysis.evidence[0].basis == "firsthand"
    assert entry.dimensions.to_dict() == FIXTURE_REPO11_DIMENSIONS
    assert result.usage.model_calls == 2
    assert result.usage.deep_analyzed == 0
    assert result.usage.fallbacks == 1


# ===================================================================
# concurrency=2
# ===================================================================


def test_concurrency_limit_of_two_is_enforced() -> None:
    assert PipelineConfig().concurrency == 2
    assert PipelineConfig.from_mapping({"limits": {"concurrency": 2}}).concurrency == 2

    lock = threading.Lock()
    barrier = threading.Barrier(2)
    active = 0
    peak = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal active, peak
        with lock:
            active += 1
            peak = max(peak, active)
        try:
            barrier.wait(timeout=5)
            return _chat_response(json.dumps({"ok": True}))
        finally:
            with lock:
                active -= 1

    inner = httpx.Client(
        transport=httpx.MockTransport(handler), base_url=TEST_BASE_URL
    )
    client = ModelClient(
        _llm_config(), client=inner, max_retries=0, max_concurrency=2
    )
    try:
        with ThreadPoolExecutor(max_workers=6) as pool:
            futures = [pool.submit(client.chat_json, MESSAGES) for _ in range(6)]
            results = [future.result(timeout=10) for future in futures]
    finally:
        inner.close()

    assert len(results) == 6
    assert all(result.data == {"ok": True} for result in results)
    assert peak == 2
