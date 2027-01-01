"""Unified OpenAI Chat Completions-compatible model calling client.

DSH-01: a single, independently testable module that wraps the raw HTTP
request/retry/parse loop behind a typed ``chat_json()`` interface.

Design goals
--------------
* One protocol: OpenAI Chat Completions (``/v1/chat/completions``).
* Zero changes to existing public files.
* Fully offline-testable with ``httpx.MockTransport``.
"""

from __future__ import annotations

import json
import logging
import math
import re
import threading
import time
from dataclasses import dataclass
from types import TracebackType
from typing import Any

import httpx
from json_repair import repair_json

from .config import RepoLlmConfig

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Custom exception
# ---------------------------------------------------------------------------


class LlmError(Exception):
    """Unified exception raised on every model-call failure.

    Fields
    ------
    kind : str
        Stable error category (e.g. ``"auth"``, ``"rate_limit"``, ``"timeout"``,
        ``"invalid_json"``, ``"server_error"``, ``"client_error"``).
    message : str
        Human-readable message that **must never** contain the API key or
        Authorization header value.
    status_code : int | None
        HTTP status code, if available.
    retryable : bool
        Whether the caller could retry (e.g. 429 / 5xx / timeout).
    """

    def __init__(
        self,
        kind: str,
        message: str,
        *,
        status_code: int | None = None,
        retryable: bool = False,
    ) -> None:
        self.kind = kind
        self.message = message
        self.status_code = status_code
        self.retryable = retryable
        super().__init__(message)


# ---------------------------------------------------------------------------
# Result value-object
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class LlmResult:
    """Normalised result from a single successful Chat Completions call.

    All fields are read-only for consumers.
    """

    data: dict[str, Any] | list[Any]
    """Parsed JSON body (dict or array)."""

    raw_text: str
    """Raw ``choices[0].message.content`` string returned by the API."""

    model: str
    """Model identifier from the response ``model`` field."""

    provider: str
    """Derived provider slug (e.g. ``"openai"``, ``"custom"``)."""

    request_tokens: int | None = None
    """Prompt tokens consumed (``usage.prompt_tokens``). ``None`` when absent."""

    response_tokens: int | None = None
    """Completion tokens consumed (``usage.completion_tokens``). ``None`` when absent."""

    latency_ms: int = 0
    """Wall-clock latency of the *successful* request in milliseconds."""

    retries: int = 0
    """Number of retries that preceded this successful result."""


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

_JSON_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.MULTILINE)


def _extract_provider(base_url: str) -> str:
    """Return a short provider slug derived from the base URL hostname."""
    try:
        host = httpx.URL(base_url).host or ""
    except Exception:
        return "custom"
    if "openai.com" in host:
        return "openai"
    if "deepseek" in host:
        return "deepseek"
    if "anthropic" in host:
        return "anthropic"
    if host:
        return host.split(".")[-2] if host.count(".") >= 2 else host
    return "custom"


def _redact_key(text: str, key: str) -> str:
    """Return *text* with every occurrence of *key* replaced by ``***``."""
    if not key:
        return text
    return text.replace(key, "***")


def _parse_content(raw: str) -> dict[str, Any] | list[Any]:
    """Strip Markdown fences, then parse as JSON (``json.loads`` first,
    ``repair_json`` fallback).

    The top-level value must be a JSON object or array; scalars raise
    ``LlmError(kind="invalid_json")``.
    """
    cleaned = _JSON_FENCE.sub("", raw.strip())
    payload: Any
    try:
        payload = json.loads(cleaned)
    except json.JSONDecodeError:
        try:
            payload = json.loads(repair_json(cleaned))
        except Exception:
            raise LlmError(
                kind="invalid_json",
                message="模型返回内容不是有效 JSON（已尝试容错修复）",
            ) from None
    if not isinstance(payload, (dict, list)):
        raise LlmError(
            kind="invalid_json",
            message="模型返回的 JSON 顶层必须是对象或数组",
        )
    return payload


# ---------------------------------------------------------------------------
# Client
# ---------------------------------------------------------------------------


class ModelClient:
    """Thin, typed wrapper around an OpenAI Chat Completions-compatible endpoint.

    Parameters
    ----------
    config : RepoLlmConfig
        Read-only configuration (endpoint, key, model, timeouts, SSL).
    client : httpx.Client | None
        Pre-built ``httpx.Client`` for the transport layer.  When ``None`` a
        new one is created from *config*.  Inject a client backed by
        ``httpx.MockTransport`` for offline testing.
    max_retries : int
        Maximum retry attempts for retryable errors (429, 5xx, timeouts).
        Defaults to 2 (i.e. up to 1 initial + 2 retries = 3 total attempts).
    max_concurrency : int
        Maximum number of in-flight ``chat_json`` calls (``threading.Semaphore``).
    """

    def __init__(
        self,
        config: RepoLlmConfig,
        *,
        client: httpx.Client | None = None,
        max_retries: int = 2,
        max_concurrency: int = 4,
    ) -> None:
        self._config = config
        self._max_retries = max_retries
        self._semaphore = threading.Semaphore(max_concurrency)
        self._provider = _extract_provider(config.base_url)
        self._owns_client = client is None
        self._client = client or httpx.Client(
            timeout=config.timeout_seconds,
            verify=config.verify_ssl,
        )

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    def chat_json(
        self,
        messages: list[dict[str, str]],
        *,
        purpose: str = "",
        model: str | None = None,
        temperature: float = 0.2,
        response_format: dict[str, str] | None = None,
    ) -> LlmResult:
        """Send a Chat Completions request and return a typed ``LlmResult``.

        Parameters
        ----------
        messages : list[dict[str, str]]
            OpenAI-style message list (``role`` / ``content`` keys).
        purpose : str
            Diagnostic label **only** — logged but not sent to the API.
        model : str | None
            Override the configured model.  Uses ``config.model`` when ``None``.
        temperature : float
            Sampling temperature (default 0.2).
        response_format : dict | None
            If ``None`` defaults to ``{"type": "json_object"}``.

        Returns
        -------
        LlmResult

        Raises
        ------
        LlmError
            On any failure after exhausting retries.
        """
        effective_model = model or self._config.model
        effective_format = (
            {"type": "json_object"} if response_format is None else response_format
        )

        with self._semaphore:
            return self._call(
                messages=messages,
                model=effective_model,
                temperature=temperature,
                response_format=effective_format,
                purpose=purpose,
            )

    def close(self) -> None:
        """Close the underlying ``httpx.Client`` if it was created internally.

        An injected client belongs to the caller and is left open.
        """
        if self._owns_client:
            self._client.close()

    def __enter__(self) -> ModelClient:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _call(
        self,
        *,
        messages: list[dict[str, str]],
        model: str,
        temperature: float,
        response_format: dict[str, str],
        purpose: str,
    ) -> LlmResult:
        for attempt in range(self._max_retries + 1):
            t0 = time.monotonic()
            try:
                resp = self._client.post(
                    self._config.base_url,
                    headers={
                        "Authorization": f"Bearer {self._config.api_key}",
                        "Content-Type": "application/json",
                    },
                    json={
                        "model": model,
                        "temperature": temperature,
                        "response_format": response_format,
                        "messages": messages,
                    },
                )
                latency_ms = int((time.monotonic() - t0) * 1000)

                # –– 429 Too Many Requests –– retryable
                if resp.status_code == 429:
                    retry_after = _parse_retry_after(resp.headers.get("Retry-After"))
                    if attempt < self._max_retries:
                        logger.warning(
                            "[LLM] %s 429 rate-limited; retrying in %.1fs (attempt %d/%d)",
                            purpose or "request",
                            retry_after,
                            attempt + 1,
                            self._max_retries,
                        )
                        time.sleep(retry_after)
                        continue
                    raise LlmError(
                        kind="rate_limit",
                        message=f"请求被限流（429），已重试 {self._max_retries} 次仍未成功",
                        status_code=429,
                        retryable=True,
                    )

                # –– 5xx –– retryable
                if resp.status_code >= 500:
                    if attempt < self._max_retries:
                        delay = 2**attempt
                        logger.warning(
                            "[LLM] %s server error %d; retrying in %ds (attempt %d/%d)",
                            purpose or "request",
                            resp.status_code,
                            delay,
                            attempt + 1,
                            self._max_retries,
                        )
                        time.sleep(delay)
                        continue
                    raise LlmError(
                        kind="server_error",
                        message=f"服务端错误 {resp.status_code}，已重试 {self._max_retries} 次",
                        status_code=resp.status_code,
                        retryable=True,
                    )

                # –– Other 4xx –– not retryable
                if resp.status_code >= 400:
                    kind_map = {401: "auth", 403: "auth", 404: "client_error"}
                    kind = kind_map.get(resp.status_code, "client_error")
                    msg = _redact_key(
                        _safe_body_text(resp) or f"HTTP {resp.status_code}",
                        self._config.api_key,
                    )
                    raise LlmError(
                        kind=kind,
                        message=msg,
                        status_code=resp.status_code,
                        retryable=False,
                    )

                # –– Success ––
                body = resp.json()
                content = _extract_content(body)
                usage = body.get("usage", {}) or {}
                return LlmResult(
                    data=_parse_content(content),
                    raw_text=content,
                    model=body.get("model", model),
                    provider=self._provider,
                    request_tokens=usage.get("prompt_tokens"),
                    response_tokens=usage.get("completion_tokens"),
                    latency_ms=latency_ms,
                    retries=attempt,
                )

            except httpx.TimeoutException as exc:
                if attempt < self._max_retries:
                    delay = 2**attempt
                    logger.warning(
                        "[LLM] %s timeout; retrying in %ds (attempt %d/%d)",
                        purpose or "request",
                        delay,
                        attempt + 1,
                        self._max_retries,
                    )
                    time.sleep(delay)
                    continue
                raise LlmError(
                    kind="timeout",
                    message=f"请求超时，已重试 {self._max_retries} 次",
                    retryable=True,
                ) from exc

            except LlmError:
                raise

            except (httpx.HTTPError, json.JSONDecodeError, KeyError, TypeError) as exc:
                msg = _redact_key(str(exc), self._config.api_key)
                raise LlmError(kind="client_error", message=msg) from exc

        # Should be unreachable — keep the type checker happy
        raise LlmError(kind="client_error", message="未知错误")


# ---------------------------------------------------------------------------
# Internal helpers
# ---------------------------------------------------------------------------


def _extract_content(body: dict[str, Any]) -> str:
    """Extract ``choices[0].message.content`` from a Chat Completions response.

    Raises ``LlmError(kind="invalid_json")`` when the content is missing.
    """
    try:
        return body["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError) as exc:
        raise LlmError(
            kind="invalid_json",
            message="API 响应缺少 choices[0].message.content",
        ) from exc


_RETRY_AFTER_DEFAULT_SECONDS = 2.0
_RETRY_AFTER_MAX_SECONDS = 60.0


def _parse_retry_after(value: str | None) -> float:
    """Parse a ``Retry-After`` header into a bounded number of seconds.

    Missing, non-numeric, negative or non-finite values fall back to 2.0
    seconds; values above 60 seconds are clamped to the upper bound so an
    abnormal upstream header cannot block the caller for a long time.
    """
    if value is None:
        return _RETRY_AFTER_DEFAULT_SECONDS
    try:
        parsed = float(value.strip())
    except (ValueError, AttributeError):
        return _RETRY_AFTER_DEFAULT_SECONDS
    if not math.isfinite(parsed) or parsed < 0.0:
        return _RETRY_AFTER_DEFAULT_SECONDS
    return min(parsed, _RETRY_AFTER_MAX_SECONDS)


def _safe_body_text(resp: httpx.Response) -> str:
    """Return the response body as a truncated string, or ``""``."""
    try:
        text = resp.text
    except Exception:
        return ""
    if len(text) > 500:
        text = text[:500] + "…"
    return text
