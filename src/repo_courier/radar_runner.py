"""Radar V1 真实采集 → 分析/降级 → S3 排序 → SQLite 持久化与 daily.json 导出入口。

支持无模型 Key 时按规则基础分降级实跑，也支持配置 OpenAI 兼容模型后走完整
``AnalysisPipeline`` 精析；运行结果写入 ``data/radar.db`` 后可直接通过
``RADAR_API_MODE=sqlite`` 在本地新版阅读页查看。
"""

from __future__ import annotations

import argparse
import json
import logging
import os
import sys
import time
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlunsplit

import yaml

from .analysis.contracts import AnalyzedItem
from .analysis.pipeline import AnalysisPipeline, PipelineConfig
from .candidates import Analysis, Candidate, Source, UnifiedItem, utc_now_iso
from .config import RepoLlmConfig
from .database import RadarDatabase
from .dcu_inference import (
    DEFAULT_DCU_MODEL_NAME,
    dcu_record_to_analyzed_item,
    load_dcu_screen_results,
)
from .env_loader import load_dotenv
from .llm_client import ModelClient
from .ranking import FeedbackRecord, RankingConfig, RankingEntry, rank_candidates
from .sources import SourceAdapter, SourceCollector, default_adapters
from .sources.linuxdo import DEFAULT_LINUXDO_TOP_URL

logger = logging.getLogger(__name__)

DEFAULT_DB_PATH = Path("data") / "radar.db"
DEFAULT_DAILY_PATH = Path("data") / "daily.json"
DEFAULT_CANDIDATES_LIMIT = 300


def _https_url(host: str, path: str) -> str:
    return urlunsplit(("https", host, path, "", ""))


def default_radar_sources() -> list[Source]:
    """返回 V1.1 实测可用的默认公开信源清单（个人实践者 + 主流 AI 厂商官方渠道，不设厂商偏好）。"""
    return [
        Source(
            source_id="official-openai",
            platform="rss",
            name="OpenAI News (官方)",
            url=_https_url("openai.com", "/news/rss.xml"),
            state="core",
            use_proxy=True,
            config={"limit": 12, "discovered_via": "V1.1 P1 主流 AI 厂商官方公开 RSS"},
        ),
        Source(
            source_id="official-deepmind",
            platform="rss",
            name="Google DeepMind Blog (官方)",
            url=_https_url("deepmind.google", "/blog/rss.xml"),
            state="core",
            use_proxy=True,
            config={"limit": 12, "discovered_via": "V1.1 P1 主流 AI 厂商官方公开 RSS"},
        ),
        Source(
            source_id="official-huggingface",
            platform="rss",
            name="Hugging Face Blog (官方)",
            url=_https_url("huggingface.co", "/blog/feed.xml"),
            state="core",
            use_proxy=True,
            config={"limit": 12, "discovered_via": "V1.1 P1 主流 AI 厂商官方公开 RSS"},
        ),
        Source(
            source_id="official-mistral",
            platform="rss",
            name="Mistral AI News (官方)",
            url=_https_url("mistral.ai", "/news/rss"),
            state="core",
            use_proxy=True,
            config={"limit": 10, "discovered_via": "V1.1 P1 主流 AI 厂商官方公开 RSS"},
        ),
        Source(
            source_id="official-anthropic",
            platform="rss",
            name="Anthropic News (公开镜像)",
            url=_https_url("rsshub.bestblogs.dev", "/anthropic/news"),
            state="core",
            use_proxy=True,
            config={"limit": 10, "discovered_via": "V1.1 P1 主流 AI 厂商公开镜像 RSS"},
        ),
        Source(
            source_id="official-anthropic-eng",
            platform="rss",
            name="Anthropic Engineering (公开镜像)",
            url=_https_url(
                "raw.githubusercontent.com",
                "/Olshansk/rss-feeds/main/feeds/feed_anthropic_engineering.xml",
            ),
            state="core",
            use_proxy=True,
            config={"limit": 10, "discovered_via": "V1.1 P1 主流 AI 厂商工程博客公开镜像"},
        ),
        Source(
            source_id="blog-baoyu",
            platform="rss",
            name="宝玉的分享",
            url="https://baoyu.io/feed.xml",
            state="core",
            use_proxy=True,
            config={"limit": 15, "discovered_via": "MU-02 实测验证"},
        ),
        Source(
            source_id="blog-qiaomu",
            platform="rss",
            name="乔木博客",
            url="https://blog.qiaomu.ai/feed.xml",
            state="core",
            use_proxy=True,
            config={"limit": 15, "discovered_via": "MU-02 实测验证"},
        ),
        Source(
            source_id="blog-guizang",
            platform="rss",
            name="歸藏的 AI 工具箱",
            url="https://www.guizang.ai/rss.xml",
            state="core",
            use_proxy=True,
            config={"limit": 15, "discovered_via": "MU-02 实测验证"},
        ),
        Source(
            source_id="blog-simonw",
            platform="rss",
            name="Simon Willison's Weblog",
            url="https://simonwillison.net/atom/everything/",
            state="core",
            use_proxy=True,
            config={"limit": 15, "discovered_via": "MU-02 实测验证"},
        ),
        Source(
            source_id="wechat-khazix",
            platform="rss",
            name="数字生命卡兹克",
            url="https://wechat2rss.bestblogs.dev/feed/ff621c3e98d6ae6fceb3397e57441ffc6ea3c17f.xml",
            state="core",
            use_proxy=True,
            config={"limit": 12, "discovered_via": "BestBlogs 公开公众号 RSS 实测验证"},
        ),
        Source(
            source_id="wechat-lijigang",
            platform="rss",
            name="李继刚",
            url="https://wechat2rss.bestblogs.dev/feed/9645a69180041ff935c458753174fa8bc2061295.xml",
            state="core",
            use_proxy=True,
            config={"limit": 10, "discovered_via": "BestBlogs 公开公众号 RSS"},
        ),
        Source(
            source_id="wechat-karl-ai",
            platform="rss",
            name="卡尔的AI沃茨",
            url="https://wechat2rss.bestblogs.dev/feed/8a1fc997e5c742e91ad7c253836c28ca3a69ccb1.xml",
            state="core",
            use_proxy=True,
            config={"limit": 10, "discovered_via": "BestBlogs 公开公众号 RSS"},
        ),
        Source(
            source_id="blog-mitsuhiko",
            platform="rss",
            name="Armin Ronacher (mitsuhiko)",
            url="https://lucumr.pocoo.org/feed.atom",
            state="core",
            use_proxy=True,
            config={"limit": 10, "discovered_via": "MU-02 海外 P0 原生 Atom"},
        ),
        Source(
            source_id="blog-hamel",
            platform="rss",
            name="Hamel Husain",
            url="https://hamel.dev/index.xml",
            state="core",
            use_proxy=True,
            config={"limit": 10, "discovered_via": "MU-02 海外 P0 原生 RSS"},
        ),
        Source(
            source_id="blog-thorstenball",
            platform="rss",
            name="Thorsten Ball (Register Spill)",
            url="https://registerspill.thorstenball.com/feed",
            state="core",
            use_proxy=True,
            config={"limit": 10, "discovered_via": "MU-02 海外 P0 原生 RSS"},
        ),
        Source(
            source_id="blog-steipete",
            platform="rss",
            name="Peter Steinberger (steipete)",
            url="https://steipete.me/rss.xml",
            state="core",
            use_proxy=True,
            config={"limit": 10, "discovered_via": "MU-02 海外 P0 原生 RSS"},
        ),
        Source(
            source_id="hn-frontpage",
            platform="rss",
            name="Hacker News Frontpage",
            url="https://hnrss.org/frontpage",
            state="core",
            use_proxy=True,
            config={"limit": 20, "discovered_via": "MU-02 实测验证"},
        ),
        Source(
            source_id="v2ex-hot",
            platform="v2ex",
            name="V2EX 热门主题",
            url="https://www.v2ex.com/api/topics/hot.json",
            state="core",
            use_proxy=True,
            config={"limit": 20, "discovered_via": "MU-02 / WB-02 实测验证"},
        ),
        Source(
            source_id="github-ai-agents",
            platform="github",
            name="GitHub AI Agents 搜索",
            url="https://api.github.com/search/repositories",
            state="core",
            use_proxy=True,
            config={
                "query": "AI agent OR llm stars:>10",
                "limit": 15,
                "discovered_via": "WB-02 GitHub Search",
            },
        ),
        Source(
            source_id="linuxdo-latest",
            platform="linuxdo",
            name="Linux.do 今日热榜",
            url=DEFAULT_LINUXDO_TOP_URL,
            state="core",
            use_proxy=True,
            config={
                "limit": 12,
                "min_likes": 5,
                "fetch_detail_limit": 8,
                "discovered_via": "WB-02 Linux.do 今日热榜 + 正文与热评",
            },
        ),
    ]


def load_radar_sources(path: str | Path | None = None) -> list[Source]:
    if path is None:
        return default_radar_sources()
    file_path = Path(path)
    raw_text = file_path.read_text(encoding="utf-8")
    is_json = file_path.suffix.lower() == ".json"
    loaded = json.loads(raw_text) if is_json else yaml.safe_load(raw_text)
    rows = loaded.get("sources") if isinstance(loaded, dict) else loaded
    if not isinstance(rows, list):
        raise ValueError("信源配置文件必须包含 sources 列表")
    return [Source.from_dict(row) for row in rows if isinstance(row, dict)]


def _normalize_chat_completions_url(base_url: str) -> str:
    cleaned = base_url.strip().rstrip("/")
    if not cleaned:
        return "https://api.openai.com/v1/chat/completions"
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


def build_model_client_from_env() -> tuple[ModelClient | None, str]:
    api_key = (
        os.getenv("REPO_LLM_API_KEY")
        or os.getenv("OPENAI_API_KEY")
        or os.getenv("AI_API_KEY")
        or ""
    ).strip()
    model = (
        os.getenv("REPO_LLM_MODEL")
        or os.getenv("OPENAI_MODEL")
        or os.getenv("AI_MODEL")
        or ""
    ).strip()
    if not api_key or not model:
        return None, ""
    raw_base_url = (
        os.getenv("REPO_LLM_BASE_URL")
        or os.getenv("OPENAI_BASE_URL")
        or os.getenv("AI_BASE_URL")
        or "https://api.openai.com/v1/chat/completions"
    )
    cfg = RepoLlmConfig(
        enabled=True,
        base_url=_normalize_chat_completions_url(raw_base_url),
        api_key=api_key,
        model=model,
        timeout_seconds=60.0,
    )
    concurrency = _resolve_env_int("RADAR_LLM_CONCURRENCY", 4, minimum=1)
    return ModelClient(cfg, max_retries=1, max_concurrency=concurrency), model


def rule_fallback_dimensions(item: UnifiedItem) -> dict[str, int]:
    """无模型或降级时的保守规则六维分（不给品牌/高星额外加分）。"""
    body_len = len((item.content or "").strip())
    has_full = item.content_status == "full" and body_len >= 200
    long_term = 2 if item.source_platform in {"rss", "github"} else 1
    evidence = 2 if has_full else 1
    novelty = 2 if item.published_at else 1
    utility = 2 if (item.content_type == "repo" or body_len >= 400) else 1
    fmt = 2 if has_full else 1
    return {
        "long_term": long_term,
        "evidence": evidence,
        "novelty": novelty,
        "utility_or_inspiration": utility,
        "format": fmt,
        "temporary": 0,
    }


def _to_storage_analysis(analyzed: AnalyzedItem, model_name: str) -> Analysis:
    src = analyzed.analysis
    return Analysis(
        item_id=src.item_id,
        topics=list(src.topics),
        kind=src.kind or "post",
        claim=src.claim,
        brief=src.brief,
        evidence=[ev.to_dict() for ev in src.evidence],
        unknowns=list(src.unknowns),
        analysis_status=src.analysis_status,
        model=model_name,
        analyzed_at=utc_now_iso(),
    )


def _load_recent_feedback_records(db: RadarDatabase) -> list[FeedbackRecord]:
    rows = db._connection.execute(
        """
        SELECT f.grade, f.saved, f.updated_at, i.item_id,
               u.payload_json AS item_json,
               (SELECT a.payload_json FROM analyses a
                WHERE a.item_id = i.item_id
                ORDER BY a.analyzed_at DESC, a.rowid DESC LIMIT 1) AS analysis_json,
               (SELECT c.event_id FROM candidates c
                WHERE c.run_id = i.run_id AND c.item_id = i.item_id LIMIT 1) AS event_id
        FROM feedback f
        JOIN impressions i ON i.impression_id = f.impression_id
        JOIN unified_items u ON u.item_id = i.item_id
        WHERE f.grade IS NOT NULL
        """
    ).fetchall()
    records: list[FeedbackRecord] = []
    for row in rows:
        item_data = json.loads(row["item_json"])
        author_id = str(
            item_data.get("author_id")
            or item_data.get("author")
            or item_data.get("source_id")
            or ""
        )
        if not author_id:
            continue
        topics: list[str] = []
        if row["analysis_json"]:
            analysis_data = json.loads(row["analysis_json"])
            topics = [str(t) for t in analysis_data.get("topics") or [] if t]
        if not topics:
            topics = ["AI 协作"]
        event_id = str(row["event_id"] or row["item_id"])
        for topic in topics:
            records.append(
                FeedbackRecord(
                    author_id=author_id,
                    topic=topic,
                    event_id=event_id,
                    grade=row["grade"],
                    recorded_at=row["updated_at"],
                    saved=bool(row["saved"]),
                )
            )
    return records


def _sync_sources_to_db(
    db: RadarDatabase,
    sources: Sequence[Source],
    *,
    reset_cursor: bool = False,
) -> list[Source]:
    """将最新信源配置同步到 SQLite，保留用户 state 与 note；返回同步后的信源列表。"""
    synced: list[Source] = []
    for src in sources:
        existing = db.get_source(src.source_id)
        if existing is None:
            db.save_source(src)
            synced.append(src)
            continue
        keep_cursor = "" if (reset_cursor or existing.url != src.url) else existing.cursor
        merged_config = dict(src.config)
        if "note" in existing.config and "note" not in merged_config:
            merged_config["note"] = existing.config["note"]
        merged = replace(
            src,
            state=existing.state,
            cursor=keep_cursor,
            config=merged_config,
            created_at=existing.created_at,
        )
        db.save_source(merged)
        synced.append(merged)
    return synced


def _load_recent_db_items(
    db: RadarDatabase,
    source_ids: Sequence[str],
    *,
    lookback_hours: int = 72,
    per_source_limit: int = 12,
) -> list[UnifiedItem]:
    """从 SQLite 召回近 N 小时内已采集的各信源条目，避免同日重跑时被游标跳空。"""
    if lookback_hours <= 0 or not source_ids:
        return []
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=lookback_hours)).isoformat()
    placeholders = ",".join("?" for _ in source_ids)
    rows = db._connection.execute(
        f"""
        SELECT source_id, payload_json
        FROM unified_items
        WHERE source_id IN ({placeholders}) AND collected_at >= ?
        ORDER BY collected_at DESC
        """,
        (*source_ids, cutoff),
    ).fetchall()
    counts: dict[str, int] = {}
    items: list[UnifiedItem] = []
    for row in rows:
        sid = str(row["source_id"])
        if counts.get(sid, 0) >= per_source_limit:
            continue
        try:
            items.append(UnifiedItem.from_dict(json.loads(row["payload_json"])))
            counts[sid] = counts.get(sid, 0) + 1
        except Exception:
            continue
    return items


def _load_cached_analyses(
    db: RadarDatabase,
    item_ids: Sequence[str],
    *,
    model_name: str = "",
    require_brief: bool = True,
) -> dict[str, tuple[Analysis, dict[str, int | None]]]:
    """复用 SQLite 中已生成的结构化分析结果，避免无必要重复调模型。"""
    if not item_ids:
        return {}
    placeholders = ",".join("?" for _ in item_ids)
    params: list[Any] = list(item_ids)
    model_clause = ""
    status_clause = "AND a.analysis_status IN ('ok', 'fallback')"
    if model_name:
        model_clause = "AND a.model = ?"
        status_clause = "AND a.analysis_status = 'ok'"
        params.append(model_name)
    rows = db._connection.execute(
        f"""
        SELECT a.item_id, a.payload_json AS analysis_json,
               (SELECT c.payload_json FROM candidates c
                WHERE c.item_id = a.item_id ORDER BY c.candidate_id DESC LIMIT 1) AS cand_json
        FROM analyses a
        WHERE a.item_id IN ({placeholders})
          {status_clause}
          {model_clause}
        ORDER BY a.analyzed_at DESC, a.rowid DESC
        """,
        params,
    ).fetchall()
    cached: dict[str, tuple[Analysis, dict[str, int | None]]] = {}
    for row in rows:
        iid = str(row["item_id"])
        if iid in cached:
            continue
        try:
            analysis_obj = Analysis.from_dict(json.loads(row["analysis_json"]))
            if require_brief and not analysis_obj.brief:
                continue
            dims: dict[str, int | None] = {}
            if row["cand_json"]:
                cand_data = json.loads(row["cand_json"])
                raw_dims = cand_data.get("dimensions")
                if isinstance(raw_dims, dict):
                    dims = dict(raw_dims)
            cached[iid] = (analysis_obj, dims)
        except Exception:
            continue
    return cached


def _match_keywords(text: str, keywords: Sequence[str]) -> str:
    haystack = text.lower()
    for raw in keywords:
        kw = str(raw).strip()
        if kw and kw.lower() in haystack:
            return kw
    return ""


def _is_classic_aged(
    item: UnifiedItem,
    *,
    min_age_days: int = 30,
    now: datetime | None = None,
) -> bool:
    stamp = item.published_at or item.collected_at
    if not stamp:
        return False
    try:
        dt = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    ref = now or datetime.now(timezone.utc)
    if ref.tzinfo is None:
        ref = ref.replace(tzinfo=timezone.utc)
    return dt <= ref - timedelta(days=max(1, int(min_age_days)))


def _build_ranking_entries(
    items: Sequence[UnifiedItem],
    *,
    run_id: str,
    cfg: RankingConfig,
    analyzed_map: dict[str, AnalyzedItem],
    cached_analyses: dict[str, tuple[Analysis, dict[str, int | None]]],
    model_name: str,
    preferences: dict[str, Any],
    now: datetime,
) -> list[RankingEntry]:
    interests = [str(v).strip() for v in preferences.get("interests", []) if str(v).strip()]
    exclusions = [str(v).strip() for v in preferences.get("exclusions", []) if str(v).strip()]
    frontier_keywords = (
        "前沿",
        "趋势",
        "研究",
        "论文",
        "基准",
        "新模型",
        "预测",
        "路线图",
        "突破",
        "展望",
        "arxiv",
        "benchmark",
        "paper",
        "research",
    )
    entries: list[RankingEntry] = []
    for raw_item in items:
        # 确保 author_id 有稳定回退，使反馈微调对 RSS/社区信源同样生效
        norm_author_id = raw_item.author_id or raw_item.author or raw_item.source_id
        item = (
            replace(raw_item, author_id=norm_author_id)
            if norm_author_id != raw_item.author_id
            else raw_item
        )
        analyzed = analyzed_map.get(item.item_id)
        cached_pair = cached_analyses.get(item.item_id)
        ai_low_value = False
        if analyzed is not None:
            storage_analysis = _to_storage_analysis(analyzed, model_name)
            dims = dict(analyzed.dimensions.to_dict())
            incomplete = not analyzed.dimensions.is_complete()
            if incomplete and item.content_status != "title_only":
                dims = rule_fallback_dimensions(item)
            if (
                storage_analysis.analysis_status == "ok"
                and dims.get("long_term") == 0
                and dims.get("utility_or_inspiration") == 0
            ):
                ai_low_value = True
            reason = storage_analysis.claim or item.summary or item.title
        elif cached_pair is not None:
            storage_analysis, cached_dims = cached_pair
            dims = dict(cached_dims)
            if not dims and item.content_status != "title_only":
                dims = rule_fallback_dimensions(item)
            if (
                storage_analysis.analysis_status == "ok"
                and dims.get("long_term") == 0
                and dims.get("utility_or_inspiration") == 0
            ):
                ai_low_value = True
            reason = storage_analysis.claim or item.summary or item.title
        else:
            is_title_only = item.content_status == "title_only"
            storage_analysis = Analysis(
                item_id=item.item_id,
                topics=["AI 协作"],
                kind=item.content_type,
                claim="" if is_title_only else (item.summary or item.title)[:160],
                evidence=(
                    []
                    if is_title_only
                    else [
                        {
                            "url": item.url,
                            "locator": "来源原文",
                            "basis": (
                                "official"
                                if item.source_id.startswith("official-")
                                else "firsthand"
                            ),
                        }
                    ]
                ),
                unknowns=(
                    ["仅有标题，等待补抓"]
                    if is_title_only
                    else ["未启用模型，已按规则基础分排序"]
                ),
                analysis_status="pending" if is_title_only else "fallback",
                analyzed_at=utc_now_iso(),
            )
            dims = {} if is_title_only else rule_fallback_dimensions(item)
            reason = (
                "仅有标题，等待补抓"
                if is_title_only
                else (item.summary or item.title)[:120]
            )

        if item.content_type == "repo" and storage_analysis.evidence:
            normalized_evidence = [
                {**ev, "basis": "firsthand"}
                if isinstance(ev, dict)
                and str(ev.get("basis", "")).lower() == "official"
                else ev
                for ev in storage_analysis.evidence
            ]
            storage_analysis = replace(storage_analysis, evidence=normalized_evidence)

        match_blob = " ".join(
            [
                item.title,
                item.summary,
                item.source_name,
                item.author,
                storage_analysis.claim,
                " ".join(storage_analysis.topics),
            ]
        )
        excluded_kw = _match_keywords(match_blob, exclusions) if exclusions else ""
        matched_interest = (
            _match_keywords(match_blob, interests)
            if (interests and not ai_low_value and not excluded_kw)
            else ""
        )
        if matched_interest and item.content_status != "title_only":
            cur_util = dims.get("utility_or_inspiration")
            if isinstance(cur_util, int) and cur_util < 3:
                dims["utility_or_inspiration"] = cur_util + 1

        bases = {
            str(ev.get("basis", "")).lower()
            for ev in storage_analysis.evidence
            if isinstance(ev, dict)
        }
        frontier_text = " ".join(
            [
                item.title,
                storage_analysis.claim,
                " ".join(storage_analysis.topics),
            ]
        ).lower()
        is_classic = (
            not ai_low_value
            and not excluded_kw
            and item.content_status != "title_only"
            and _is_classic_aged(item, min_age_days=30, now=now)
            and (dims.get("long_term") or 0) >= 2
            and (dims.get("utility_or_inspiration") or 0) >= 2
        )
        is_frontier = (
            not ai_low_value
            and not excluded_kw
            and not is_classic
            and item.content_status != "title_only"
            and item.content_type not in {"repo", "release"}
            and "official" not in bases
            and (
                "unverified" in bases
                or (
                    (dims.get("novelty") or 0) >= 2
                    and item.source_platform
                    in {"rss", "hn", "hackernews", "v2ex", "linuxdo"}
                    and (
                        item.source_platform in {"hn", "hackernews"}
                        or any(kw in frontier_text for kw in frontier_keywords)
                    )
                )
            )
        )

        stage = "pending" if item.content_status == "title_only" else "main"
        drop_stage = ""
        drop_reason = ""
        final_reason = reason
        if excluded_kw:
            stage = "rejected"
            drop_stage = "preference_exclusion"
            drop_reason = f"命中个人排除项: {excluded_kw}"
            final_reason = drop_reason
        elif ai_low_value:
            stage = "rejected"
            is_dcu_drop = any(
                str(u).startswith("DCU初筛过滤:") for u in storage_analysis.unknowns
            )
            drop_stage = "dcu_screen" if is_dcu_drop else "ai_screen"
            drop_reason = (
                "DCU(Qwen) 初筛判定为低价值/无关内容"
                if is_dcu_drop
                else "AI 判定为低价值/无关水帖"
            )
            final_reason = drop_reason
        elif is_classic:
            stage = "classic"
        elif is_frontier:
            stage = "explore"

        candidate = Candidate(
            run_id=run_id,
            item_id=item.item_id,
            need_id="ai-practice",
            score_version=cfg.version,
            event_id=str(item.metadata.get("event_id") or item.item_id),
            stage=stage,
            reason=final_reason,
            why=reason,
            drop_stage=drop_stage,
            drop_reason=drop_reason,
        )
        entries.append(
            RankingEntry(
                item=item,
                analysis=storage_analysis,
                candidate=candidate,
                dimensions=dims,
            )
        )
    return entries


@dataclass(slots=True)
class RadarRunSummary:
    run_id: str
    db_path: Path
    daily_path: Path
    sources_ok: int
    sources_failed: int
    collected_count: int
    today_count: int
    classic_count: int
    pending_count: int
    rejected_count: int
    used_llm: bool
    failures: tuple[tuple[str, str], ...] = ()
    metrics: dict[str, Any] = field(default_factory=dict)


def _build_run_metrics(
    db: RadarDatabase,
    *,
    run_id: str,
    mode: str,
    raw_fetched_count: int,
    dedup_dropped_count: int | None = None,
    collected_items: Sequence[UnifiedItem],
    today_items: Sequence[Any],
    classic_items: Sequence[Any],
    pending_count: int,
    rejected_count: int,
    cache_hits: int,
    input_tokens: int,
    output_tokens: int,
    model_calls: int,
    duration_seconds: float,
    sources_ok: int,
    sources_failed: int,
) -> dict[str, Any]:
    collected_count = len(collected_items)
    if dedup_dropped_count is not None:
        raw_total = max(raw_fetched_count, dedup_dropped_count)
        dedup_dropped = max(0, dedup_dropped_count)
    else:
        raw_total = max(raw_fetched_count, collected_count)
        dedup_dropped = max(0, raw_total - collected_count)
    dedup_rate = round(dedup_dropped / raw_total, 4) if raw_total > 0 else 0.0

    recommended_ranked = [*today_items, *classic_items]
    recommended_count = len(recommended_ranked)
    cache_hit_rate = (
        round(min(cache_hits, collected_count) / collected_count, 4)
        if collected_count > 0
        else 0.0
    )

    collected_by_source: dict[str, int] = {}
    for it in collected_items:
        collected_by_source[it.source_id] = collected_by_source.get(it.source_id, 0) + 1
    recommended_by_source: dict[str, int] = {}
    for entry in recommended_ranked:
        sid = entry.item.source_id
        recommended_by_source[sid] = recommended_by_source.get(sid, 0) + 1
    per_source_yield = [
        {
            "source_id": sid,
            "collected": cnt,
            "recommended": recommended_by_source.get(sid, 0),
            "yield_rate": round(recommended_by_source.get(sid, 0) / cnt, 4) if cnt > 0 else 0.0,
        }
        for sid, cnt in sorted(collected_by_source.items())
    ]
    source_effective_yield_rate = (
        round(recommended_count / collected_count, 4) if collected_count > 0 else 0.0
    )

    prev_recommended = db.get_previous_recommended_items(run_id)
    zero_delta_repeat_count = 0
    if prev_recommended and recommended_ranked:
        for entry in recommended_ranked:
            prev_ts = prev_recommended.get(entry.item.item_id)
            if prev_ts is not None and prev_ts == (entry.item.collected_at or ""):
                zero_delta_repeat_count += 1
    zero_delta_repeat_rate = (
        round(zero_delta_repeat_count / recommended_count, 4)
        if (prev_recommended and recommended_count > 0)
        else 0.0
    )

    feedback_metrics = db.compute_feedback_metrics()
    return {
        "run_id": run_id,
        "mode": mode,
        "sources_ok": sources_ok,
        "sources_failed": sources_failed,
        "raw_fetched_count": raw_total,
        "collected_count": collected_count,
        "dedup_dropped_count": dedup_dropped,
        "dedup_rate": dedup_rate,
        "recommended_count": recommended_count,
        "today_count": len(today_items),
        "classic_count": len(classic_items),
        "pending_count": pending_count,
        "rejected_count": rejected_count,
        "model_tokens": {
            "input_tokens": input_tokens,
            "output_tokens": output_tokens,
            "total_tokens": input_tokens + output_tokens,
            "model_calls": model_calls,
        },
        "cache_hits": min(cache_hits, collected_count),
        "cache_hit_rate": cache_hit_rate,
        "duration_seconds": round(max(0.0, duration_seconds), 2),
        "source_effective_yield_rate": source_effective_yield_rate,
        "per_source_yield": per_source_yield,
        "zero_delta_repeat_count": zero_delta_repeat_count,
        "zero_delta_repeat_rate": zero_delta_repeat_rate,
        **feedback_metrics,
    }


def _resolve_screen_backend(cli_backend: str | None) -> str:
    raw = (cli_backend or os.getenv("RADAR_SCREEN_BACKEND", "cloud")).strip().lower()
    if raw in {"cloud", "dcu_offline"}:
        return raw
    logger.warning("未知的初筛后端 %r，自动回退 cloud", raw)
    return "cloud"


def run_radar(
    *,
    db_path: str | Path = DEFAULT_DB_PATH,
    daily_path: str | Path = DEFAULT_DAILY_PATH,
    sources: Sequence[Source] | None = None,
    adapters: dict[str, SourceAdapter] | None = None,
    model_client: ModelClient | None = None,
    model_name: str = "",
    use_llm: bool = True,
    ranking_config: RankingConfig | None = None,
    mode: str = "refresh",
    profile_tags: list[str] | None = None,
    max_candidates: int = DEFAULT_CANDIDATES_LIMIT,
    lookback_hours: int = 72,
    reset_cursor: bool = False,
    screen_backend: str | None = None,
    dcu_screen_path: str | Path | None = None,
) -> RadarRunSummary:
    """执行一次完整的 Radar V1 采集、分析、排序、入库与 daily.json 导出。"""
    resolved_db = Path(db_path)
    resolved_daily = Path(daily_path)
    active_sources = list(sources) if sources is not None else default_radar_sources()
    active_adapters = adapters if adapters is not None else default_adapters()
    cfg = ranking_config or RankingConfig()
    effective_screen_backend = _resolve_screen_backend(screen_backend)
    resolved_dcu_path_str = (
        str(dcu_screen_path) if dcu_screen_path else os.getenv("RADAR_DCU_SCREEN_PATH", "").strip()
    )

    owned_client = False
    if use_llm and model_client is None:
        model_client, model_name = build_model_client_from_env()
        owned_client = model_client is not None

    try:
        with RadarDatabase(resolved_db) as db:
            synced_sources = _sync_sources_to_db(db, active_sources, reset_cursor=reset_cursor)
            runnable_sources = [src for src in synced_sources if src.state != "removed"]
            active_source_ids = [src.source_id for src in runnable_sources]
            removed_source_ids = {src.source_id for src in synced_sources if src.state == "removed"}
            prefs = db.get_preferences()
            effective_tags = (
                profile_tags
                or prefs.get("interests")
                or ["AI 实用玩法", "AI 编程与 Agent", "开源工具", "前沿模型动态"]
            )
            run_id = db.start_run(mode=mode)
            t_run_start = time.monotonic()
            t_collect = t_run_start
            print(f"[1/3] 正在采集 {len(runnable_sources)} 个信源...", flush=True)
            collector = SourceCollector(active_adapters, database=db)
            batch = collector.collect(runnable_sources, run_id)

            sources_ok = sum(1 for res in batch.results if res.attempt.status == "ok")
            sources_failed = sum(1 for res in batch.results if res.attempt.status != "ok")

            # 合并本轮新增 + 近 lookback_hours 小时内已入库候选 + 超过 30 天经典回顾候选
            unique_items: dict[str, UnifiedItem] = {}
            per_source_pool: dict[str, int] = {}
            per_source_pool_limit = 12
            for item in batch.items:
                if item.item_id not in unique_items:
                    unique_items[item.item_id] = item
                    per_source_pool[item.source_id] = per_source_pool.get(item.source_id, 0) + 1
                if len(unique_items) >= max_candidates:
                    break
            batch_dedup_dropped = max(0, len(batch.items) - len(unique_items))
            recalled = _load_recent_db_items(
                db,
                active_source_ids,
                lookback_hours=lookback_hours,
                per_source_limit=per_source_pool_limit,
            )
            for item in recalled:
                if len(unique_items) >= max_candidates:
                    break
                if item.item_id in unique_items:
                    continue
                if per_source_pool.get(item.source_id, 0) >= per_source_pool_limit:
                    continue
                unique_items[item.item_id] = item
                per_source_pool[item.source_id] = per_source_pool.get(item.source_id, 0) + 1
            now = datetime.now(timezone.utc)
            classic_recalled = [
                classic_item
                for classic_item in db.list_classic_eligible_items(
                    min_age_days=30, limit=60, now=now
                )
                if classic_item.source_id not in removed_source_ids
            ]
            for classic_item in classic_recalled:
                if len(unique_items) >= max_candidates:
                    break
                if classic_item.item_id not in unique_items:
                    unique_items[classic_item.item_id] = classic_item
            items = list(unique_items.values())
            raw_fetched_count = len(batch.items) if batch.items else len(items)
            print(
                f"      采集完成：成功 {sources_ok}/{len(runnable_sources)}，"
                f"本轮新增 {len(batch.items)} 条，合并候选共 {len(items)} 条"
                f"（{time.monotonic() - t_collect:.1f}s）",
                flush=True,
            )

            cached_analyses = (
                _load_cached_analyses(db, [it.item_id for it in items], model_name=model_name)
                if (use_llm and model_client is not None and items)
                else _load_cached_analyses(
                    db, [it.item_id for it in items], model_name="", require_brief=False
                )
            )
            items_to_analyze = [it for it in items if it.item_id not in cached_analyses]

            dcu_screen_map: dict[str, AnalyzedItem] = {}
            dcu_screen_stats: dict[str, Any] = {
                "requested_backend": effective_screen_backend,
                "active_backend": effective_screen_backend,
                "fallback_to_cloud": False,
                "aligned_valid_count": 0,
                "kept_count": 0,
                "dropped_count": 0,
                "invalid_count": 0,
            }
            if effective_screen_backend == "dcu_offline":
                if not resolved_dcu_path_str:
                    logger.warning("未提供 DCU 离线初筛结果文件，自动回退原有云端/规则流程")
                    dcu_screen_stats["active_backend"] = "cloud"
                    dcu_screen_stats["fallback_to_cloud"] = True
                else:
                    known_ids = {it.item_id for it in items}
                    dcu_report = load_dcu_screen_results(
                        resolved_dcu_path_str, known_item_ids=known_ids
                    )
                    dcu_screen_stats.update(
                        {
                            "source_path": str(dcu_report.source_path),
                            "aligned_valid_count": dcu_report.valid_count,
                            "kept_count": dcu_report.kept_count,
                            "dropped_count": dcu_report.dropped_count,
                            "invalid_count": dcu_report.invalid_count,
                            "unaligned_count": dcu_report.unaligned_count,
                            "valid_rate": dcu_report.valid_rate,
                            "keep_rate": dcu_report.keep_rate,
                            "avg_latency_ms": dcu_report.avg_latency_ms,
                        }
                    )
                    if not dcu_report.exists or not dcu_report.records:
                        logger.warning(
                            "DCU 离线初筛结果不可用或无有效对齐记录（%s），自动回退云端/规则流程",
                            resolved_dcu_path_str,
                        )
                        dcu_screen_stats["active_backend"] = "cloud"
                        dcu_screen_stats["fallback_to_cloud"] = True
                    else:
                        item_lookup = {it.item_id: it for it in items}
                        for iid, rec in dcu_report.records.items():
                            matched = item_lookup.get(iid)
                            if matched is None:
                                continue
                            db.save_item(matched)
                            db.save_analysis(
                                rec.to_storage_analysis(
                                    item_url=matched.url, content_type=matched.content_type
                                )
                            )
                            dcu_screen_map[iid] = dcu_record_to_analyzed_item(
                                matched.to_dict(), rec
                            )
                        # 有 DCU 初筛结果的条目需要参与本轮管线筛选（覆盖旧缓存）
                        items_to_analyze = [
                            it
                            for it in items
                            if it.item_id not in cached_analyses or it.item_id in dcu_screen_map
                        ]

            analyzed_map: dict[str, AnalyzedItem] = {}
            used_llm = bool(use_llm and model_client is not None and cached_analyses)
            llm_input_tokens = 0
            llm_output_tokens = 0
            llm_model_calls = 0
            llm_cache_hits = len(cached_analyses)
            if use_llm and model_client is not None and items_to_analyze:
                llm_concurrency = _resolve_env_int("RADAR_LLM_CONCURRENCY", 4, minimum=1)
                deep_limit = _resolve_env_int("RADAR_DEEP_LIMIT", 10, minimum=0)
                t_llm = time.monotonic()
                backend_label = (
                    f"DCU初筛({len(dcu_screen_map)}条) + 云端精析"
                    if dcu_screen_map
                    else "云端粗筛与精析"
                )
                print(
                    f"[2/3] 正在{backend_label}（待分析 {len(items_to_analyze)} 条，"
                    f"复用缓存 {len(cached_analyses)} 条，并发 {llm_concurrency}，"
                    f"精析上限 {deep_limit}）...",
                    flush=True,
                )
                pipeline_cfg = PipelineConfig(
                    concurrency=llm_concurrency,
                    deep_per_day=deep_limit,
                )
                pipeline = AnalysisPipeline(
                    model_client,
                    config=pipeline_cfg,
                    model_name=model_name,
                    dcu_screen_results=dcu_screen_map or None,
                )
                pipeline_result = pipeline.run(
                    [item.to_dict() for item in items_to_analyze],
                    profile_tags=list(effective_tags),
                )
                for analyzed in pipeline_result.items:
                    analyzed_map[analyzed.analysis.item_id] = analyzed
                llm_input_tokens = pipeline_result.usage.input_tokens
                llm_output_tokens = pipeline_result.usage.output_tokens
                llm_model_calls = pipeline_result.usage.model_calls
                llm_cache_hits += pipeline_result.usage.cache_hits
                dcu_screen_stats["deep_analyzed_count"] = pipeline_result.usage.deep_analyzed
                dcu_screen_stats["dcu_screen_hits"] = pipeline_result.usage.dcu_screen_hits
                dcu_screen_stats["dcu_screen_drops"] = pipeline_result.usage.dcu_screen_drops
                used_llm = True
                print(
                    f"      模型完成：调用 {pipeline_result.usage.model_calls} 次"
                    f"（{time.monotonic() - t_llm:.1f}s）",
                    flush=True,
                )
            elif dcu_screen_map:
                analyzed_map.update(dcu_screen_map)
                model_name = model_name or DEFAULT_DCU_MODEL_NAME
                print(
                    f"[2/3] 已应用 DCU 离线初筛结果 {len(dcu_screen_map)} 条"
                    "（未启用云端精析，缺失条目自动降级规则分）",
                    flush=True,
                )
            elif use_llm and model_client is not None and cached_analyses:
                print(
                    f"[2/3] 全部 {len(cached_analyses)} 条已命中本地模型缓存，跳过重复调用",
                    flush=True,
                )
            print("[3/3] 正在排序并写入本地数据库...", flush=True)

            entries = _build_ranking_entries(
                items,
                run_id=run_id,
                cfg=cfg,
                analyzed_map=analyzed_map,
                cached_analyses=cached_analyses,
                model_name=model_name,
                preferences=prefs,
                now=now,
            )

            feedback_records = _load_recent_feedback_records(db)
            ranked = rank_candidates(
                entries,
                feedback_records=feedback_records,
                config=cfg,
                now=now,
            )
            buckets = (
                ranked.today,
                ranked.classic,
                ranked.pending,
                ranked.rejected,
                ranked.folded,
            )
            for bucket in buckets:
                for ranked_item in bucket:
                    db.save_case(ranked_item.item, ranked_item.candidate, ranked_item.analysis)

            run_status = "ok"
            if sources_failed and sources_ok == 0:
                run_status = "failed"
            elif sources_failed:
                run_status = "partial"
            db.commit_run(run_id, resolved_daily, status=run_status)
            discovered_count = 0
            try:
                from .discovery import discover_candidate_sources

                discovered = discover_candidate_sources(db)
                discovered_count = len(discovered)
            except Exception as exc:
                logger.warning("轻量信源反向发现降级跳过: %s", exc)
            run_metrics = _build_run_metrics(
                db,
                run_id=run_id,
                mode=mode,
                raw_fetched_count=raw_fetched_count,
                dedup_dropped_count=batch_dedup_dropped,
                collected_items=items,
                today_items=ranked.today,
                classic_items=ranked.classic,
                pending_count=len(ranked.pending),
                rejected_count=len(ranked.rejected),
                cache_hits=llm_cache_hits,
                input_tokens=llm_input_tokens,
                output_tokens=llm_output_tokens,
                model_calls=llm_model_calls,
                duration_seconds=time.monotonic() - t_run_start,
                sources_ok=sources_ok,
                sources_failed=sources_failed,
            )
            run_metrics["discovered_sources_count"] = discovered_count
            run_metrics["screen_backend"] = dcu_screen_stats["active_backend"]
            run_metrics["dcu_screen"] = dcu_screen_stats
            db.save_run_metrics(run_id, run_metrics)

            failure_pairs = tuple(
                (res.attempt.source_id, res.attempt.reason)
                for res in batch.results
                if res.attempt.status != "ok"
            )
            return RadarRunSummary(
                run_id=run_id,
                db_path=resolved_db,
                daily_path=resolved_daily,
                sources_ok=sources_ok,
                sources_failed=sources_failed,
                collected_count=len(items),
                today_count=len(ranked.today),
                classic_count=len(ranked.classic),
                pending_count=len(ranked.pending),
                rejected_count=len(ranked.rejected),
                used_llm=used_llm,
                failures=failure_pairs,
                metrics=run_metrics,
            )
    finally:
        if owned_client and model_client is not None:
            model_client.close()


def rerank_from_db(
    db: RadarDatabase,
    *,
    daily_path: str | Path = DEFAULT_DAILY_PATH,
    ranking_config: RankingConfig | None = None,
    lookback_hours: int = 72,
    now: datetime | None = None,
) -> RadarRunSummary | None:
    """基于 SQLite 已有结构化分析结果与最新偏好/反馈重排，不触发任何模型调用。"""
    t_start = time.monotonic()
    all_sources = db.list_sources()
    removed_ids = {src.source_id for src in all_sources if src.state == "removed"}
    active_ids = [src.source_id for src in all_sources if src.state != "removed"]

    ref_now = now or datetime.now(timezone.utc)
    unique_items: dict[str, UnifiedItem] = {}

    # 1) 召回最近一次 run 的非移除信源条目，保证偏好变更立即作用于当前榜单
    latest_run = db._connection.execute(
        "SELECT run_id FROM runs ORDER BY started_at DESC, rowid DESC LIMIT 1"
    ).fetchone()
    if latest_run is not None:
        for cand in db.list_candidates(str(latest_run["run_id"])):
            item = db.get_item(cand.item_id)
            if item is not None and item.source_id not in removed_ids:
                unique_items[item.item_id] = item

    # 2) 补齐近 lookback_hours 小时内的活跃信源条目
    for item in _load_recent_db_items(db, active_ids, lookback_hours=lookback_hours):
        if item.item_id not in unique_items:
            unique_items[item.item_id] = item

    # 3) 主动纳入超过 30 天的历史优质候选，供经典回顾筛选
    for classic_item in db.list_classic_eligible_items(min_age_days=30, limit=60, now=ref_now):
        if classic_item.source_id in removed_ids:
            continue
        if classic_item.item_id not in unique_items:
            unique_items[classic_item.item_id] = classic_item

    items = list(unique_items.values())
    if not items:
        return None

    today_limit = _resolve_today_limit(None)
    cfg = ranking_config or RankingConfig(
        today_limit=today_limit,
        explore_max=max(4, today_limit // 4),
        max_per_source=max(4, today_limit // 3),
    )
    prefs = db.get_preferences()
    cached_analyses = _load_cached_analyses(
        db,
        [it.item_id for it in items],
        model_name="",
        require_brief=False,
    )
    run_id = db.start_run(mode="refresh")
    entries = _build_ranking_entries(
        items,
        run_id=run_id,
        cfg=cfg,
        analyzed_map={},
        cached_analyses=cached_analyses,
        model_name="",
        preferences=prefs,
        now=ref_now,
    )
    feedback_records = _load_recent_feedback_records(db)
    ranked = rank_candidates(
        entries,
        feedback_records=feedback_records,
        config=cfg,
        now=ref_now,
    )
    for bucket in (ranked.today, ranked.classic, ranked.pending, ranked.rejected, ranked.folded):
        for ranked_item in bucket:
            db.save_case(ranked_item.item, ranked_item.candidate, ranked_item.analysis)

    resolved_daily = Path(daily_path)
    db.commit_run(run_id, resolved_daily, status="ok")
    run_metrics = _build_run_metrics(
        db,
        run_id=run_id,
        mode="rerank",
        raw_fetched_count=len(items),
        collected_items=items,
        today_items=ranked.today,
        classic_items=ranked.classic,
        pending_count=len(ranked.pending),
        rejected_count=len(ranked.rejected),
        cache_hits=len(cached_analyses),
        input_tokens=0,
        output_tokens=0,
        model_calls=0,
        duration_seconds=time.monotonic() - t_start,
        sources_ok=len(active_ids),
        sources_failed=0,
    )
    db.save_run_metrics(run_id, run_metrics)
    return RadarRunSummary(
        run_id=run_id,
        db_path=Path(db.path),
        daily_path=resolved_daily,
        sources_ok=len(active_ids),
        sources_failed=0,
        collected_count=len(items),
        today_count=len(ranked.today),
        classic_count=len(ranked.classic),
        pending_count=len(ranked.pending),
        rejected_count=len(ranked.rejected),
        used_llm=False,
        metrics=run_metrics,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="repo-courier-radar",
        description="执行 Radar V1 真实采集、分析/降级、S3 排序并写入 SQLite",
    )
    parser.add_argument("--db", default=str(DEFAULT_DB_PATH), help="SQLite 数据库路径")
    parser.add_argument("--daily", default=str(DEFAULT_DAILY_PATH), help="兼容 daily.json 输出路径")
    parser.add_argument("--sources", help="自定义信源 YAML/JSON 文件路径")
    parser.add_argument("--only", help="仅抓取指定 source_id（逗号分隔）")
    parser.add_argument("--proxy", help="可选代理地址，如 socks5://...（覆盖 .env 的 RADAR_PROXY）")
    parser.add_argument(
        "--today-limit",
        type=int,
        default=None,
        help="今日精选条数上限（默认读取 .env 的 RADAR_TODAY_LIMIT 或 10）",
    )
    parser.add_argument("--env-file", help="可选 .env 文件路径（默认读取当前目录下的 .env）")
    parser.add_argument(
        "--screen-backend",
        choices=("cloud", "dcu_offline"),
        default=None,
        help="第一阶段初筛后端：cloud（默认云端API）或 dcu_offline（海光DCU离线结果）",
    )
    parser.add_argument(
        "--dcu-screen-file",
        default=None,
        help="DCU 离线初筛结果 JSONL 路径（覆盖 RADAR_DCU_SCREEN_PATH）",
    )
    parser.add_argument("--no-llm", action="store_true", help="跳过模型调用，按规则基础分快速实跑")
    parser.add_argument("--verbose", action="store_true", help="输出调试日志")
    return parser


def _resolve_env_int(name: str, default: int, *, minimum: int = 0) -> int:
    raw = os.getenv(name, "").strip()
    if not raw:
        return default
    try:
        return max(minimum, int(raw))
    except ValueError:
        logger.warning("忽略无效的 %s=%r，回退默认值 %d", name, raw, default)
        return default


def _resolve_today_limit(cli_limit: int | None) -> int:
    if cli_limit is not None:
        return max(1, int(cli_limit))
    return _resolve_env_int("RADAR_TODAY_LIMIT", 10, minimum=1)


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s - %(message)s",
    )
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)

    load_dotenv(args.env_file)

    proxy = (args.proxy or os.getenv("RADAR_PROXY", "")).strip()
    if proxy:
        os.environ["HTTP_PROXY"] = proxy
        os.environ["HTTPS_PROXY"] = proxy
        os.environ["ALL_PROXY"] = proxy

    try:
        sources = load_radar_sources(args.sources)
        if args.only:
            wanted = {part.strip() for part in args.only.split(",") if part.strip()}
            sources = [src for src in sources if src.source_id in wanted]
            if not sources:
                raise ValueError(f"未匹配到指定信源: {args.only}")
        today_limit = _resolve_today_limit(args.today_limit)
        per_source_cap = max(4, today_limit // 3) if not args.only else 0
        explore_cap = max(4, today_limit // 4)
        cfg = RankingConfig(
            today_limit=today_limit,
            explore_max=explore_cap,
            max_per_source=per_source_cap,
        )
        summary = run_radar(
            db_path=args.db,
            daily_path=args.daily,
            sources=sources,
            ranking_config=cfg,
            use_llm=not args.no_llm,
            screen_backend=args.screen_backend,
            dcu_screen_path=args.dcu_screen_file,
        )
    except Exception as exc:
        logger.error("Radar 运行失败: %s", exc)
        return 1

    mode_label = "模型精析" if summary.used_llm else "规则基础分（未启用模型）"
    print(
        f"完成 run_id={summary.run_id}（{mode_label}）："
        f"信源成功 {summary.sources_ok} / 失败 {summary.sources_failed}，"
        f"采集 {summary.collected_count} 条，"
        f"今日精选 {summary.today_count} 条，待补抓 {summary.pending_count} 条，"
        f"过滤 {summary.rejected_count} 条"
    )
    if summary.failures:
        print("失败明细：")
        for source_id, reason in summary.failures:
            print(f"  - {source_id}: {reason}")
    print(f"SQLite：{summary.db_path}")
    print(f"Daily JSON：{summary.daily_path}")
    return 0


__all__ = [
    "DEFAULT_DAILY_PATH",
    "DEFAULT_DB_PATH",
    "RadarRunSummary",
    "build_model_client_from_env",
    "build_parser",
    "default_radar_sources",
    "load_radar_sources",
    "main",
    "rule_fallback_dimensions",
    "run_radar",
]


if __name__ == "__main__":
    sys.exit(main())
