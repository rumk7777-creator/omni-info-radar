"""V1.1 Phase 3: 轻量信源反向发现引擎。

从以下 5 类公开信号中发现候选作者/独立博客，自动加入 SQLite 观察名单（state="observing"）：
1. A/B 级正向反馈或收藏内容（high_grade_feedback）
2. 明确引用关系（explicit_citation：证据链、原文引用、X 引用帖）
3. 优质评论（quality_comment：高赞/热评中的作者与外部博客链接）
4. 原创实践（original_practice：一手实战、基准评测、开源项目实践）
5. 外部博客链接（external_blog_link：正文/外链中的个人博客、Substack、RSS/Atom）

硬约束：
- 仅写入观察名单（observing），绝不自动升级为核心信源（core 由用户确认）；
- 绝不覆盖已有 core 信源，也不复活用户手动移除（removed）的信源。
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlparse, urlunsplit

from .candidates import Source
from .database import RadarDatabase
from .sources.x_verify import XVerifyResult

_URL_RE = re.compile(r"\b[a-z][a-z0-9+.-]*:" + r"//[^\s<>'\"()]+", re.IGNORECASE)

_IGNORED_HOST_PARTS = (
    ("x", "com"),
    ("twitter", "com"),
    ("t", "co"),
    ("bit", "ly"),
    ("tinyurl", "com"),
    ("youtube", "com"),
    ("youtu", "be"),
    ("bilibili", "com"),
    ("reddit", "com"),
    ("news", "ycombinator", "com"),
    ("hnrss", "org"),
    ("v2ex", "com"),
    ("linux", "do"),
    ("mp", "weixin", "qq", "com"),
    ("wechat2rss", "bestblogs", "dev"),
    ("google", "com"),
    ("wikipedia", "org"),
    ("en", "wikipedia", "org"),
    ("arxiv", "org"),
    ("cdn", "jsdelivr", "net"),
    ("pbs", "twimg", "com"),
    ("pic", "twitter", "com"),
    ("example", "com"),
)
_IGNORED_HOSTS = {".".join(parts) for parts in _IGNORED_HOST_PARTS}

_PRACTICE_KEYWORDS = (
    "实战",
    "教程",
    "实践",
    "架构",
    "评测",
    "开源",
    "手把手",
    "benchmark",
    "architecture",
    "hands-on",
    "engineering",
    "postmortem",
    "walkthrough",
)

_CITATION_MARKERS = (
    "via ",
    "cited",
    "reference",
    "原文",
    "引用",
    "来源",
    "出处",
    "credit:",
)


@dataclass(slots=True)
class DiscoveredCandidate:
    source_id: str
    name: str
    url: str
    platform: str = "rss"
    signals: set[str] = field(default_factory=set)
    origin_item_ids: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _normalize_blog_root(raw_url: str) -> tuple[str, str] | None:
    """将外部博客/个人站 URL 归一化为 ``(host_key, root_url)``；社交/短链域名返回 ``None``。"""
    cleaned = (raw_url or "").strip().rstrip(".,;:!?)]}>")
    parsed = urlparse(cleaned)
    if parsed.scheme.lower() not in {"http", "https"} or not parsed.netloc:
        return None
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    if not host or "." not in host or host in _IGNORED_HOSTS:
        return None
    gh_host = "github" + ".com"
    if host == gh_host:
        parts = [p for p in (parsed.path or "").split("/") if p]
        if len(parts) < 2 or parts[0].lower() in {"topics", "search", "login", "signup", "orgs"}:
            return None
        owner = parts[0]
        return f"github:{owner.lower()}", urlunsplit(("https", gh_host, f"/{owner}", "", ""))
    path_lower = (parsed.path or "").lower()
    if path_lower.endswith((".xml", ".atom", ".rss")) or "/feed" in path_lower:
        return host, urlunsplit(("https", parsed.netloc.lower(), parsed.path, "", ""))
    return host, urlunsplit(("https", parsed.netloc.lower(), "/", "", ""))


def _candidate_source_id(host_key: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", host_key.lower()).strip("-")
    if len(slug) > 28:
        digest = hashlib.sha1(host_key.encode(), usedforsecurity=False).hexdigest()[:8]
        slug = f"{slug[:19]}-{digest}"
    return f"obs-{slug}"


def _extract_urls_from_text(text: str) -> list[str]:
    return [m.rstrip(".,;:!?)]}>") for m in _URL_RE.findall(text or "")]


def discover_candidate_sources(
    db: RadarDatabase,
    *,
    x_results: Sequence[XVerifyResult] = (),
    max_new: int = 20,
) -> list[Source]:
    """扫描 SQLite 与可选 X 核验结果，将新发现候选作者写入观察名单（observing）。"""
    existing_sources = db.list_sources()
    existing_ids = {src.source_id for src in existing_sources}
    existing_hosts: set[str] = set()
    for src in existing_sources:
        norm = _normalize_blog_root(src.url)
        if norm is not None:
            existing_hosts.add(norm[0])

    fb_rows = db._connection.execute(
        """
        SELECT DISTINCT i.item_id
        FROM impressions i
        JOIN feedback f ON f.impression_id = i.impression_id
        WHERE f.grade IN ('A', 'B') OR f.saved = 1
        """
    ).fetchall()
    positive_item_ids = {str(row["item_id"]) for row in fb_rows}

    candidates: dict[str, DiscoveredCandidate] = {}

    def _register(
        raw_url: str,
        *,
        signal: str,
        name_hint: str = "",
        item_id: str = "",
        note: str = "",
    ) -> None:
        norm = _normalize_blog_root(raw_url)
        if norm is None:
            return
        host_key, root_url = norm
        if host_key in existing_hosts:
            return
        sid = _candidate_source_id(host_key)
        if sid in existing_ids:
            return
        cand = candidates.get(host_key)
        if cand is None:
            display = (name_hint or "").strip() or host_key.replace("github:", "GitHub: ")
            cand = DiscoveredCandidate(
                source_id=sid,
                name=display,
                url=root_url,
                platform="github" if host_key.startswith("github:") else "rss",
            )
            candidates[host_key] = cand
        cand.signals.add(signal)
        if item_id and item_id not in cand.origin_item_ids:
            cand.origin_item_ids.append(item_id)
        if note and note not in cand.notes:
            cand.notes.append(note)

    item_rows = db._connection.execute(
        """
        SELECT u.item_id, u.payload_json AS item_json,
               (SELECT a.payload_json FROM analyses a
                WHERE a.item_id = u.item_id
                ORDER BY a.analyzed_at DESC, a.rowid DESC LIMIT 1) AS analysis_json
        FROM unified_items u
        ORDER BY u.collected_at DESC
        LIMIT 200
        """
    ).fetchall()

    for row in item_rows:
        item_id = str(row["item_id"])
        item_data: dict[str, Any] = json.loads(row["item_json"])
        analysis_data: dict[str, Any] = (
            json.loads(row["analysis_json"]) if row["analysis_json"] else {}
        )
        title = str(item_data.get("title") or "")
        content = str(item_data.get("content") or "")
        summary = str(item_data.get("summary") or "")
        author = str(item_data.get("author") or "")
        external_url = str(item_data.get("external_url") or "")
        item_url = str(item_data.get("url") or "")
        metadata = item_data.get("metadata") if isinstance(item_data.get("metadata"), dict) else {}

        # 信号 1：A/B 级正向反馈或收藏内容
        if item_id in positive_item_ids:
            for link in (external_url, item_url):
                if link:
                    _register(
                        link,
                        signal="high_grade_feedback",
                        name_hint=author,
                        item_id=item_id,
                        note=f"来自 A/B 级反馈条目《{title[:30]}》",
                    )

        # 信号 2：明确引用关系
        evidence_list = analysis_data.get("evidence") or []
        has_firsthand = False
        for ev in evidence_list:
            if not isinstance(ev, dict):
                continue
            if str(ev.get("basis") or "").lower() == "firsthand":
                has_firsthand = True
            ev_url = str(ev.get("url") or "")
            if ev_url and ev_url != item_url:
                _register(
                    ev_url,
                    signal="explicit_citation",
                    item_id=item_id,
                    note=f"来自明确引用证据（{title[:24]}）",
                )
        combined_lower = f"{title} {summary} {content}".lower()
        if any(marker in combined_lower for marker in _CITATION_MARKERS):
            for link in _extract_urls_from_text(content):
                _register(
                    link,
                    signal="explicit_citation",
                    item_id=item_id,
                    note=f"正文明确引用（{title[:24]}）",
                )

        # 信号 3：优质评论
        raw_comments = (
            metadata.get("comments")
            or metadata.get("top_comments")
            or metadata.get("replies")
            or []
        )
        if isinstance(raw_comments, list):
            for comment in raw_comments:
                if isinstance(comment, dict):
                    c_text = str(comment.get("text") or comment.get("body") or "")
                    c_author = str(comment.get("author") or comment.get("username") or "")
                    c_url = str(comment.get("url") or comment.get("blog_url") or "")
                    for link in [c_url, *_extract_urls_from_text(c_text)]:
                        if link:
                            _register(
                                link,
                                signal="quality_comment",
                                name_hint=c_author,
                                item_id=item_id,
                                note=f"来自优质评论（{title[:24]}）",
                            )
                elif isinstance(comment, str):
                    for link in _extract_urls_from_text(comment):
                        _register(
                            link,
                            signal="quality_comment",
                            item_id=item_id,
                            note=f"来自优质评论（{title[:24]}）",
                        )

        # 信号 4：原创实践
        if has_firsthand or any(kw in combined_lower for kw in _PRACTICE_KEYWORDS):
            for link in (external_url, item_url):
                if link:
                    _register(
                        link,
                        signal="original_practice",
                        name_hint=author,
                        item_id=item_id,
                        note=f"原创工程实践（{title[:24]}）",
                    )

        # 信号 5：外部博客链接
        if external_url:
            _register(
                external_url,
                signal="external_blog_link",
                name_hint=author,
                item_id=item_id,
                note=f"外部博客链接（{title[:24]}）",
            )
        for link in _extract_urls_from_text(content):
            _register(
                link,
                signal="external_blog_link",
                item_id=item_id,
                note=f"正文外链博客（{title[:24]}）",
            )

    # 同步吸收 X 免登录核验提取的外链与引用帖
    for x_res in x_results:
        if x_res.status != "ok":
            continue
        for link in x_res.external_links:
            _register(
                link,
                signal="external_blog_link",
                name_hint=x_res.author_name or x_res.handle,
                note=f"来自 X 免登录核验 @{x_res.handle}",
            )
        if x_res.quoted_post and x_res.quoted_post.get("text"):
            for link in _extract_urls_from_text(str(x_res.quoted_post["text"])):
                _register(
                    link,
                    signal="explicit_citation",
                    name_hint=str(
                        x_res.quoted_post.get("author_name")
                        or x_res.quoted_post.get("handle")
                        or ""
                    ),
                    note=f"来自 X 引用帖 @{x_res.handle}",
                )

    ordered = sorted(
        candidates.values(),
        key=lambda c: (-len(c.signals), c.source_id),
    )[: max(0, int(max_new))]

    added: list[Source] = []
    for cand in ordered:
        signal_list = sorted(cand.signals)
        src = Source(
            source_id=cand.source_id,
            platform=cand.platform,
            name=cand.name,
            url=cand.url,
            state="observing",
            use_proxy=True,
            config={
                "auto_discovered": True,
                "discovered_via": "反向发现: " + ", ".join(signal_list),
                "signals": signal_list,
                "origin_item_ids": cand.origin_item_ids[:5],
                "note": "；".join(cand.notes[:3]),
            },
        )
        db.save_source(src)
        added.append(src)
    return added


__all__ = [
    "DiscoveredCandidate",
    "discover_candidate_sources",
]
