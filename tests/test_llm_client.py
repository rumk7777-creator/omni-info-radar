"""Offline unit tests for ``repo_courier.llm_client`` (DSH-01).

All tests use ``httpx.MockTransport`` — no real network calls, no token
consumption.
"""

from __future__ import annotations

import json
import threading

import httpx
import pytest

from repo_courier.config import RepoLlmConfig
from repo_courier.llm_client import LlmError, LlmResult, ModelClient, _parse_retry_after

# ---------------------------------------------------------------------------
# Shared test constants
# ---------------------------------------------------------------------------

TEST_API_KEY = "sk-test-no-leak-12345"
TEST_BASE_URL = "https://api.openai.com/v1/chat/completions"
TEST_MODEL = "gpt-4o-mini"

MESSAGES = [{"role": "user", "content": '返回 {"ok": true}'}]


def _config(**overrides) -> RepoLlmConfig:
    """Build a RepoLlmConfig suitable for offline testing."""
    values = {
        "enabled": True,
        "api_key": TEST_API_KEY,
        "base_url": TEST_BASE_URL,
        "model": TEST_MODEL,
        "output_language": "zh",
        "verify_ssl": True,
        "timeout_seconds": 90.0,
    }
    values.update(overrides)
    return RepoLlmConfig(**values)


def _json_response(
    content: str,
    *,
    model: str = TEST_MODEL,
    usage: dict | None = None,
) -> httpx.Response:
    """Build a valid Chat Completions JSON response."""
    body: dict = {
        "choices": [{"message": {"content": content}}],
        "model": model,
    }
    if usage is not None:
        body["usage"] = usage
    return httpx.Response(200, json=body)


def _error_response(
    status_code: int,
    body_text: str = "",
    headers: dict | None = None,
) -> httpx.Response:
    return httpx.Response(
        status_code, content=body_text.encode(), headers=headers or {}
    )


def _client(transport: httpx.MockTransport) -> ModelClient:
    """Shorthand: build a ModelClient backed by *transport*."""
    return ModelClient(
        _config(),
        client=httpx.Client(transport=transport, base_url=TEST_BASE_URL),
    )


# ===================================================================
# Test 1 — normal JSON object + JSON array + usage stats
# ===================================================================


def test_normal_json_object_with_usage() -> None:
    """Valid JSON object response should parse correctly and extract usage tokens."""
    content = json.dumps({"relevance_score": 9, "innovation_score": 8, "summary": "测试"})
    transport = httpx.MockTransport(
        lambda req: _json_response(
            content, usage={"prompt_tokens": 120, "completion_tokens": 45}
        )
    )
    result = _client(transport).chat_json(MESSAGES, purpose="test")
    assert isinstance(result, LlmResult)
    assert result.data == {"relevance_score": 9, "innovation_score": 8, "summary": "测试"}
    assert result.raw_text == content
    assert result.model == TEST_MODEL
    assert result.provider == "openai"
    assert result.request_tokens == 120
    assert result.response_tokens == 45
    assert result.latency_ms >= 0
    assert result.retries == 0


def test_normal_json_array() -> None:
    """Valid JSON array response should parse correctly."""
    content = json.dumps([{"name": "repo-a"}, {"name": "repo-b"}])
    transport = httpx.MockTransport(lambda req: _json_response(content))
    result = _client(transport).chat_json(MESSAGES)
    assert isinstance(result.data, list)
    assert len(result.data) == 2
    assert result.data[0]["name"] == "repo-a"


def test_usage_missing_is_none() -> None:
    """When usage block is absent, token fields should be None."""
    content = json.dumps({"ok": True})
    transport = httpx.MockTransport(lambda req: _json_response(content))
    result = _client(transport).chat_json(MESSAGES)
    assert result.request_tokens is None
    assert result.response_tokens is None


# ===================================================================
# Test 2 — Markdown code fence + trailing comma recovery
# ===================================================================


def test_markdown_fence_stripped() -> None:
    r"""\`\`\`json ... \`\`\` fence is stripped before parsing."""
    raw = '```json\n{"key": "value"}\n```'
    transport = httpx.MockTransport(lambda req: _json_response(raw))
    result = _client(transport).chat_json(MESSAGES)
    assert result.data == {"key": "value"}


def test_markdown_fence_no_lang() -> None:
    r"""\`\`\` ... \`\`\` fence without language tag is also stripped."""
    raw = '```\n{"a": 1}\n```'
    transport = httpx.MockTransport(lambda req: _json_response(raw))
    result = _client(transport).chat_json(MESSAGES)
    assert result.data == {"a": 1}


def test_trailing_comma_recovery() -> None:
    """Trailing commas are tolerated via json_repair fallback."""
    raw = '{"items": ["a", "b",],}'
    transport = httpx.MockTransport(lambda req: _json_response(raw))
    result = _client(transport).chat_json(MESSAGES)
    assert result.data == {"items": ["a", "b"]}


def test_broken_json_raises() -> None:
    """Unrepairable JSON raises LlmError(kind=invalid_json)."""
    raw = "this is not json at all!!!"
    transport = httpx.MockTransport(lambda req: _json_response(raw))
    with pytest.raises(LlmError) as exc_info:
        _client(transport).chat_json(MESSAGES)
    assert exc_info.value.kind == "invalid_json"


def test_missing_content_field_raises() -> None:
    """Response body missing choices[0].message.content raises LlmError."""
    transport = httpx.MockTransport(
        lambda req: httpx.Response(200, json={"choices": [{"message": {}}]})
    )
    with pytest.raises(LlmError) as exc_info:
        _client(transport).chat_json(MESSAGES)
    assert exc_info.value.kind == "invalid_json"


# ===================================================================
# Test 3 — 429 + Retry-After and 500/503 retry-then-success / exhausted
# ===================================================================


def test_429_retry_then_success() -> None:
    """429 with Retry-After: retry once, then succeed."""
    call_count = [0]

    def handler(req: httpx.Request) -> httpx.Response:
        call_count[0] += 1
        if call_count[0] == 1:
            return _error_response(429, "rate limited", headers={"Retry-After": "0.01"})
        return _json_response(json.dumps({"ok": True}))

    transport = httpx.MockTransport(handler)
    result = _client(transport).chat_json(MESSAGES, purpose="test")
    assert call_count[0] == 2
    assert result.retries == 1
    assert result.data == {"ok": True}


def test_429_exhausted() -> None:
    """429 on every attempt -> LlmError(kind=rate_limit) after max_retries."""
    transport = httpx.MockTransport(
        lambda req: _error_response(429, "rate limited", headers={"Retry-After": "0.01"})
    )
    client = ModelClient(
        _config(),
        max_retries=1,
        client=httpx.Client(transport=transport, base_url=TEST_BASE_URL),
    )
    with pytest.raises(LlmError) as exc_info:
        client.chat_json(MESSAGES)
    assert exc_info.value.kind == "rate_limit"
    assert exc_info.value.status_code == 429
    assert exc_info.value.retryable is True


def test_500_retry_then_success() -> None:
    """500 is retried and succeeds on second attempt."""
    call_count = [0]

    def handler(req: httpx.Request) -> httpx.Response:
        call_count[0] += 1
        if call_count[0] == 1:
            return _error_response(500, "boom")
        return _json_response(json.dumps({"ok": True}))

    transport = httpx.MockTransport(handler)
    result = _client(transport).chat_json(MESSAGES)
    assert call_count[0] == 2
    assert result.retries == 1
    assert result.data == {"ok": True}


def test_503_exhausted() -> None:
    """503 on every attempt -> LlmError(kind=server_error)."""
    transport = httpx.MockTransport(lambda req: _error_response(503, "unavailable"))
    client = ModelClient(
        _config(),
        max_retries=1,
        client=httpx.Client(transport=transport, base_url=TEST_BASE_URL),
    )
    with pytest.raises(LlmError) as exc_info:
        client.chat_json(MESSAGES)
    assert exc_info.value.kind == "server_error"
    assert exc_info.value.status_code == 503
    assert exc_info.value.retryable is True


# ===================================================================
# Test 4 — 401/400 immediate fail without retry
# ===================================================================


def test_401_immediate_fail() -> None:
    """401 should fail immediately (no retry)."""
    counter = {"calls": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        counter["calls"] += 1
        return _error_response(401, '{"error": "invalid key"}')

    transport = httpx.MockTransport(handler)
    with pytest.raises(LlmError) as exc_info:
        _client(transport).chat_json(MESSAGES)
    assert exc_info.value.kind == "auth"
    assert exc_info.value.status_code == 401
    assert exc_info.value.retryable is False
    assert counter["calls"] == 1  # no retry


def test_400_immediate_fail() -> None:
    """400 should fail immediately (no retry)."""
    counter = {"calls": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        counter["calls"] += 1
        return _error_response(400, "bad request")

    transport = httpx.MockTransport(handler)
    with pytest.raises(LlmError) as exc_info:
        _client(transport).chat_json(MESSAGES)
    assert exc_info.value.kind == "client_error"
    assert exc_info.value.status_code == 400
    assert exc_info.value.retryable is False
    assert counter["calls"] == 1


def test_403_immediate_fail() -> None:
    """403 should fail immediately (no retry)."""
    counter = {"calls": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        counter["calls"] += 1
        return _error_response(403, "forbidden")

    transport = httpx.MockTransport(handler)
    with pytest.raises(LlmError) as exc_info:
        _client(transport).chat_json(MESSAGES)
    assert exc_info.value.kind == "auth"
    assert exc_info.value.status_code == 403
    assert counter["calls"] == 1


# ===================================================================
# Test 5 — timeout retry and final failure
# ===================================================================


def test_timeout_retry_then_success() -> None:
    """Timeout on first call, retry succeeds."""
    counter = {"calls": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        counter["calls"] += 1
        if counter["calls"] == 1:
            raise httpx.TimeoutException("timed out")
        return _json_response(json.dumps({"ok": True}))

    transport = httpx.MockTransport(handler)
    result = _client(transport).chat_json(MESSAGES)
    assert counter["calls"] == 2
    assert result.retries == 1
    assert result.data == {"ok": True}


def test_timeout_exhausted() -> None:
    """Timeout on every attempt -> LlmError(kind=timeout)."""
    transport = httpx.MockTransport(
        lambda req: (_ for _ in ()).throw(httpx.TimeoutException("timed out"))
    )
    client = ModelClient(
        _config(),
        max_retries=1,
        client=httpx.Client(transport=transport, base_url=TEST_BASE_URL),
    )
    with pytest.raises(LlmError) as exc_info:
        client.chat_json(MESSAGES)
    assert exc_info.value.kind == "timeout"
    assert exc_info.value.retryable is True


# ===================================================================
# Test 6 — API key never leaked in error messages
# ===================================================================


def test_api_key_not_in_llm_error_message() -> None:
    """Error message from LlmError must not contain the API key."""
    transport = httpx.MockTransport(
        lambda req: _error_response(401, f"bad key: {TEST_API_KEY}")
    )
    with pytest.raises(LlmError) as exc_info:
        _client(transport).chat_json(MESSAGES)
    assert TEST_API_KEY not in exc_info.value.message
    assert "***" in exc_info.value.message or "401" in exc_info.value.message


def test_api_key_not_in_exception_string() -> None:
    """str(LlmError) must not contain the API key."""
    transport = httpx.MockTransport(
        lambda req: _error_response(401, f"invalid: {TEST_API_KEY}")
    )
    with pytest.raises(LlmError) as exc_info:
        _client(transport).chat_json(MESSAGES)
    assert TEST_API_KEY not in str(exc_info.value)


def test_api_key_not_in_httpx_error_redaction() -> None:
    """When httpx raises an HTTPError with the key in its message, it is redacted."""
    transport = httpx.MockTransport(
        lambda req: (_ for _ in ()).throw(
            httpx.HTTPError(f"Connection failed with key {TEST_API_KEY}")
        )
    )
    with pytest.raises(LlmError) as exc_info:
        _client(transport).chat_json(MESSAGES)
    assert TEST_API_KEY not in exc_info.value.message


# ===================================================================
# Test 7 — concurrency limit (Semaphore)
# ===================================================================


def test_concurrency_limit_enforced() -> None:
    """Only up to max_concurrency calls can enter chat_json simultaneously."""
    max_conc = 3
    transport = httpx.MockTransport(lambda req: _json_response(json.dumps({"ok": True})))
    client = ModelClient(
        _config(),
        max_concurrency=max_conc,
        client=httpx.Client(transport=transport, base_url=TEST_BASE_URL),
    )

    # Verify the semaphore starts full
    assert client._semaphore._value == max_conc

    # Acquire all permits, verify none remain
    for _ in range(max_conc):
        assert client._semaphore.acquire(blocking=False)
    assert client._semaphore.acquire(blocking=False) is False  # exhausted

    # Release them back
    for _ in range(max_conc):
        client._semaphore.release()
    assert client._semaphore._value == max_conc


def test_concurrency_semaphore_exists() -> None:
    """ModelClient has a threading.Semaphore with the configured value."""
    for conc in [1, 2, 5]:
        client = ModelClient(
            _config(),
            max_concurrency=conc,
            client=httpx.Client(
                transport=httpx.MockTransport(lambda req: _json_response("{}")),
                base_url=TEST_BASE_URL,
            ),
        )
        assert isinstance(client._semaphore, threading.Semaphore)
        assert client._semaphore._value == conc


# ===================================================================
# Additional edge cases
# ===================================================================


def test_model_override() -> None:
    """chat_json's model= kwarg overrides config.model."""
    seen_model = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen_model.append(body["model"])
        return _json_response(json.dumps({"ok": True}), model=body["model"])

    transport = httpx.MockTransport(handler)
    result = _client(transport).chat_json(MESSAGES, model="custom-model")
    assert result.model == "custom-model"
    assert seen_model == ["custom-model"]


def test_response_format_override() -> None:
    """Custom response_format is sent to the API."""
    seen_format = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen_format.append(body.get("response_format"))
        return _json_response(json.dumps({"ok": True}))

    transport = httpx.MockTransport(handler)
    _client(transport).chat_json(MESSAGES, response_format={"type": "text"})
    assert seen_format == [{"type": "text"}]


def test_default_response_format_is_json_object() -> None:
    """When response_format is omitted, it defaults to {"type": "json_object"}."""
    seen_format = []

    def handler(req: httpx.Request) -> httpx.Response:
        body = json.loads(req.content)
        seen_format.append(body.get("response_format"))
        return _json_response(json.dumps({"ok": True}))

    transport = httpx.MockTransport(handler)
    _client(transport).chat_json(MESSAGES)
    assert seen_format == [{"type": "json_object"}]


def test_provider_from_deepseek_url() -> None:
    """Provider is 'deepseek' when base_url contains deepseek."""
    config = _config(base_url="https://api.deepseek.com/v1/chat/completions")
    transport = httpx.MockTransport(lambda req: _json_response("{}"))
    client = ModelClient(
        config, client=httpx.Client(transport=transport, base_url=config.base_url)
    )
    result = client.chat_json(MESSAGES)
    assert result.provider == "deepseek"


def test_provider_from_unknown_url() -> None:
    """Unknown host yields a derived provider slug."""
    config = _config(base_url="https://llm.example.com/v1/chat/completions")
    transport = httpx.MockTransport(lambda req: _json_response("{}"))
    client = ModelClient(
        config, client=httpx.Client(transport=transport, base_url=config.base_url)
    )
    result = client.chat_json(MESSAGES)
    assert result.provider == "example"


def test_purpose_passed_through() -> None:
    """purpose parameter is accepted without error (diagnostic only)."""
    transport = httpx.MockTransport(lambda req: _json_response("{}"))
    result = _client(transport).chat_json(MESSAGES, purpose="rss-analysis")
    assert result.data == {}


# ===================================================================
# Robustness — Retry-After bounds, JSON top-level validation, cleanup
# ===================================================================


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        ("0", 0.0),
        ("1.5", 1.5),
        ("60", 60.0),
        ("3600", 60.0),
        ("999999", 60.0),
        ("-5", 2.0),
        ("", 2.0),
        ("not-a-number", 2.0),
        ("nan", 2.0),
        ("inf", 2.0),
        ("-inf", 2.0),
        (None, 2.0),
    ],
)
def test_parse_retry_after_is_bounded(header: str | None, expected: float) -> None:
    """Abnormal Retry-After headers never produce an out-of-range sleep."""
    assert _parse_retry_after(header) == expected


def test_retry_after_header_capped_during_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    """A huge Retry-After header is clamped to 60s when retrying."""
    sleeps: list[float] = []
    monkeypatch.setattr("repo_courier.llm_client.time.sleep", sleeps.append)
    calls = {"n": 0}

    def handler(req: httpx.Request) -> httpx.Response:
        calls["n"] += 1
        if calls["n"] == 1:
            return _error_response(429, "slow down", headers={"Retry-After": "3600"})
        return _json_response(json.dumps({"ok": True}))

    result = _client(httpx.MockTransport(handler)).chat_json(MESSAGES, purpose="cap")
    assert calls["n"] == 2
    assert result.retries == 1
    assert sleeps == [60.0]


@pytest.mark.parametrize("raw", ["42", '"just a string"', "true", "null"])
def test_non_container_json_top_level_is_rejected(raw: str) -> None:
    """Scalar JSON top-level values raise LlmError(kind=invalid_json)."""
    transport = httpx.MockTransport(lambda req: _json_response(raw))
    with pytest.raises(LlmError) as exc_info:
        _client(transport).chat_json(MESSAGES)
    assert exc_info.value.kind == "invalid_json"


def test_close_closes_internally_created_client() -> None:
    """close() releases the httpx.Client created from config."""
    client = ModelClient(_config())
    inner = client._client
    assert inner.is_closed is False
    client.close()
    assert inner.is_closed is True


def test_close_is_idempotent() -> None:
    """Calling close() twice is safe."""
    client = ModelClient(_config())
    inner = client._client
    client.close()
    client.close()
    assert inner.is_closed is True


def test_close_leaves_injected_client_open() -> None:
    """An injected client is owned by the caller and stays open on close()."""
    inner = httpx.Client(transport=httpx.MockTransport(lambda req: _json_response("{}")))
    try:
        client = ModelClient(_config(), client=inner)
        client.close()
        assert inner.is_closed is False
    finally:
        inner.close()


def test_context_manager_closes_owned_client() -> None:
    """Using ModelClient as a context manager closes its own client."""
    with ModelClient(_config()) as client:
        assert client._client.is_closed is False
    assert client._client.is_closed is True


def test_context_manager_leaves_injected_client_open() -> None:
    """Context manager exit does not close an injected client."""
    inner = httpx.Client(transport=httpx.MockTransport(lambda req: _json_response("{}")))
    try:
        with ModelClient(_config(), client=inner) as client:
            assert client.chat_json(MESSAGES).data == {}
        assert inner.is_closed is False
    finally:
        inner.close()


def test_context_manager_propagates_errors_and_closes() -> None:
    """__exit__ does not swallow exceptions and still closes the owned client."""
    client = ModelClient(_config())
    with pytest.raises(RuntimeError, match="boom"):
        with client as entered:
            assert entered is client
            raise RuntimeError("boom")
    assert client._client.is_closed is True
