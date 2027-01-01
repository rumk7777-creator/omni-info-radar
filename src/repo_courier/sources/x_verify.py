"""V1.1 Phase 3: 免登录 X 单帖与评论上下文辅助核验模块。

严格遵守项目红线：
- 仅访问公开免登录接口（FxTwitter 公共 JSON + 官方公开 oEmbed）；
- 严禁传入或读取任何 Cookie / Session / 账号登录凭证；
- 单源或单帖失败自动降级并返回结构化失败原因，绝不中断主流程。
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlencode, urlparse, urlunsplit

import httpx

_X_HOSTS = {
    "x" + ".com",
    "www.x" + ".com",
    "mobile.x" + ".com",
    "twitter" + ".com",
    "www.twitter" + ".com",
    "mobile.twitter" + ".com",
    "fxtwitter" + ".com",
    "vxtwitter" + ".com",
}
_MEDIA_HOSTS = {"t" + ".co", "pic.twitter" + ".com", "pbs.twimg" + ".com"}
_STATUS_PATH_RE = re.compile(r"^/([A-Za-z0-9_]{1,30})/status/(\d+)")
_URL_SCHEME_RE = re.compile(r"\b[a-z][a-z0-9+.-]*:" + r"//[^\s<>'\"()]+", re.IGNORECASE)
_HTML_TAG_RE = re.compile(r"<[^>]+>")


def _public_url(host: str, path: str, query: str = "") -> str:
    return urlunsplit(("https", host, path, query, ""))


def parse_x_status_url(url: str) -> tuple[str, str] | None:
    """解析公开 X/Twitter 单帖链接，返回 ``(handle, status_id)``；非合法单帖链接返回 ``None``。"""
    raw = (url or "").strip()
    if not raw:
        return None
    parsed = urlparse(raw)
    if parsed.scheme.lower() not in {"http", "https"}:
        return None
    if parsed.netloc.lower() not in _X_HOSTS:
        return None
    match = _STATUS_PATH_RE.match(parsed.path or "")
    if not match:
        return None
    return match.group(1), match.group(2)


def extract_x_status_urls(text: str) -> list[str]:
    """从任意文本中提取去重后的 X/Twitter 单帖 URL 列表。"""
    seen: set[str] = set()
    urls: list[str] = []
    for match in _URL_SCHEME_RE.findall(text or ""):
        cleaned = match.rstrip(".,;:!?)]}>")
        if parse_x_status_url(cleaned) and cleaned not in seen:
            seen.add(cleaned)
            urls.append(cleaned)
    return urls


def _strip_html(raw: str) -> str:
    text = _HTML_TAG_RE.sub(" ", raw or "")
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


def _extract_external_links(text: str, extra_urls: list[str] | None = None) -> list[str]:
    candidates: list[str] = list(extra_urls or [])
    for match in _URL_SCHEME_RE.findall(text or ""):
        candidates.append(match.rstrip(".,;:!?)]}>"))
    seen: set[str] = set()
    result: list[str] = []
    for raw in candidates:
        parsed = urlparse(raw)
        if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
            continue
        host = parsed.netloc.lower()
        if host in _X_HOSTS or host in _MEDIA_HOSTS:
            continue
        if raw not in seen:
            seen.add(raw)
            result.append(raw)
    return result


@dataclass(slots=True)
class XVerifyResult:
    url: str
    handle: str = ""
    status_id: str = ""
    status: str = "degraded"  # "ok" | "degraded"
    provider: str = ""  # "fxtwitter" | "oembed" | ""
    reason: str = ""
    author_name: str = ""
    text: str = ""
    created_at: str = ""
    metrics: dict[str, int] = field(default_factory=dict)
    quoted_post: dict[str, Any] | None = None
    comment_context: list[dict[str, str]] = field(default_factory=list)
    external_links: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "url": self.url,
            "handle": self.handle,
            "status_id": self.status_id,
            "status": self.status,
            "provider": self.provider,
            "reason": self.reason,
            "author_name": self.author_name,
            "text": self.text,
            "created_at": self.created_at,
            "metrics": dict(self.metrics),
            "quoted_post": dict(self.quoted_post) if self.quoted_post else None,
            "comment_context": [dict(c) for c in self.comment_context],
            "external_links": list(self.external_links),
        }


def _verify_via_fxtwitter(
    client: httpx.Client,
    handle: str,
    status_id: str,
    original_url: str,
) -> XVerifyResult:
    endpoint = _public_url("api." + "fxtwitter" + ".com", f"/{handle}/status/{status_id}")
    response = client.get(
        endpoint,
        headers={
            "Accept": "application/json",
            "User-Agent": "OmniInfoRadar/1.1 (public-no-login-verifier)",
        },
    )
    if response.status_code != 200:
        raise httpx.HTTPStatusError(
            f"fxtwitter_http_{response.status_code}",
            request=response.request,
            response=response,
        )
    payload = response.json()
    tweet = payload.get("tweet") if isinstance(payload, dict) else None
    if not isinstance(tweet, dict) or not (tweet.get("text") or tweet.get("raw_text")):
        raise ValueError("fxtwitter_empty_tweet")

    author = tweet.get("author") if isinstance(tweet.get("author"), dict) else {}
    text = str(tweet.get("text") or "").strip()
    extra_urls: list[str] = []
    if isinstance(author.get("website"), dict) and author["website"].get("url"):
        extra_urls.append(str(author["website"]["url"]))

    quoted_post: dict[str, Any] | None = None
    comment_context: list[dict[str, str]] = []
    raw_quote = tweet.get("quote")
    if isinstance(raw_quote, dict) and raw_quote.get("text"):
        q_author = raw_quote.get("author") if isinstance(raw_quote.get("author"), dict) else {}
        quoted_post = {
            "handle": str(q_author.get("screen_name") or ""),
            "author_name": str(q_author.get("name") or ""),
            "text": str(raw_quote.get("text") or "").strip(),
            "url": str(raw_quote.get("url") or ""),
        }
        if quoted_post["text"]:
            extra_urls.extend(_extract_external_links(quoted_post["text"]))
            comment_context.append(
                {
                    "kind": "quote",
                    "author": quoted_post["handle"] or quoted_post["author_name"],
                    "text": quoted_post["text"],
                }
            )

    replying_to = str(tweet.get("replying_to") or "").strip()
    if replying_to:
        comment_context.append(
            {
                "kind": "reply_target",
                "author": replying_to,
                "text": f"回复 @{replying_to}",
            }
        )

    raw_replies = tweet.get("replies_preview") or tweet.get("comments") or []
    if isinstance(raw_replies, list):
        for reply in raw_replies[:5]:
            if isinstance(reply, dict) and reply.get("text"):
                r_text = str(reply.get("text") or "").strip()
                r_author = str(reply.get("author") or reply.get("handle") or "").strip()
                comment_context.append({"kind": "comment", "author": r_author, "text": r_text})
                extra_urls.extend(_extract_external_links(r_text))

    metrics = {
        "likes": int(tweet.get("likes") or 0),
        "retweets": int(tweet.get("retweets") or 0),
        "replies": int(tweet.get("replies") or 0),
        "views": int(tweet.get("views") or 0),
    }
    return XVerifyResult(
        url=original_url,
        handle=str(author.get("screen_name") or handle),
        status_id=status_id,
        status="ok",
        provider="fxtwitter",
        reason="",
        author_name=str(author.get("name") or handle),
        text=text,
        created_at=str(tweet.get("created_at") or ""),
        metrics=metrics,
        quoted_post=quoted_post,
        comment_context=comment_context,
        external_links=_extract_external_links(text, extra_urls),
    )


def _verify_via_oembed(
    client: httpx.Client,
    handle: str,
    status_id: str,
    original_url: str,
) -> XVerifyResult:
    canonical = _public_url("twitter" + ".com", f"/{handle}/status/{status_id}")
    endpoint = _public_url(
        "publish." + "twitter" + ".com",
        "/oembed",
        urlencode({"url": canonical, "omit_script": "true"}),
    )
    response = client.get(
        endpoint,
        headers={
            "Accept": "application/json",
            "User-Agent": "OmniInfoRadar/1.1 (public-no-login-verifier)",
        },
    )
    if response.status_code != 200:
        raise httpx.HTTPStatusError(
            f"oembed_http_{response.status_code}",
            request=response.request,
            response=response,
        )
    payload = response.json()
    if not isinstance(payload, dict) or not payload.get("html"):
        raise ValueError("oembed_empty_html")
    plain = _strip_html(str(payload.get("html") or ""))
    return XVerifyResult(
        url=original_url,
        handle=handle,
        status_id=status_id,
        status="ok",
        provider="oembed",
        reason="",
        author_name=str(payload.get("author_name") or handle),
        text=plain,
        external_links=_extract_external_links(plain),
    )


def verify_x_post(
    url: str,
    *,
    client: httpx.Client | None = None,
    timeout: float = 10.0,
) -> XVerifyResult:
    """免登录核验单条 X 帖子及其公开引用/评论上下文；任何异常自动降级并记录原因。"""
    parsed = parse_x_status_url(url)
    if parsed is None:
        return XVerifyResult(
            url=url,
            status="degraded",
            reason="invalid_x_status_url",
        )
    handle, status_id = parsed
    owned_client = client is None
    active_client = client or httpx.Client(timeout=timeout, follow_redirects=True)
    errors: list[str] = []
    try:
        try:
            return _verify_via_fxtwitter(active_client, handle, status_id, url)
        except Exception as exc:
            errors.append(f"fxtwitter:{type(exc).__name__}:{exc}")
        try:
            return _verify_via_oembed(active_client, handle, status_id, url)
        except Exception as exc:
            errors.append(f"oembed:{type(exc).__name__}:{exc}")
        return XVerifyResult(
            url=url,
            handle=handle,
            status_id=status_id,
            status="degraded",
            provider="",
            reason="; ".join(errors)[:300],
        )
    finally:
        if owned_client:
            active_client.close()


__all__ = [
    "XVerifyResult",
    "extract_x_status_urls",
    "parse_x_status_url",
    "verify_x_post",
]
