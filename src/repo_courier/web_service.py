"""Radar V1 本地接口（``radar.v1``）：前端适配骨架 + 模拟样本回退。

- 只实现《GPT-02_V1开工决议》第 4 节列出的 ``/api/radar/v1`` 路由，整体做成一个
  ``APIRouter``，由 ``web.create_app`` 决定是否挂载；公共路由的最终注册由 INT-02 收口。
- 真实数据层（SQLite ``data/radar.db``）尚未接通，默认 ``MockPackProvider`` 直接读取
  ``gpt02-pack`` 的样本副本（``web_assets/mock/``），并在所有响应里显式标注
  ``simulated=true``——冷启动与降级不能伪装成真实采集成功。接入真实数据时只需提供一个同签名的
  ``FeedProvider``，路由与前端都不用改。
- 反馈（``grade`` / ``saved`` / ``reason``）与撤销历史保存在独立 JSON 文件
  （``RADAR_WEB_STATE_PATH``，默认 ``data/radar_web_state.json``），与原预览接口
  ``/api/preview*`` 完全隔离：预览无正式反馈副作用。
"""

from __future__ import annotations

import json
import logging
import os
import re
import threading
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Literal, Protocol
from uuid import uuid4

from fastapi import APIRouter, HTTPException, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, field_validator

logger = logging.getLogger(__name__)

RADAR_API_PREFIX = "/api/radar/v1"
GRADES = ("A", "B", "C", "D", "E")
FEED_VIEWS = ("today", "classic", "archive")
SOURCE_STATES = ("observing", "core", "removed")
RUN_MODES = ("refresh", "investigate")
MOCK_DIR = Path(__file__).with_name("web_assets") / "mock"
DEFAULT_STATE_PATH = Path("data") / "radar_web_state.json"
MEMORY_STATE_MARKER = "none"
MOCK_RUN_SECONDS = 2.0
INVESTIGATION_DEFAULT_DAYS = 30
MAX_BATCH_IMPRESSIONS = 50

# 观察名单样本：决议包未提供 sources 样例，这里由前端任务自拟，全部使用保留域 example.invalid。
MOCK_SOURCES: tuple[dict[str, Any], ...] = (
    {
        "source_id": "author-lichen",
        "name": "李辰 · 个人博客",
        "platform": "blog",
        "url": "https://example.invalid/blog/lichen",
        "state": "observing",
        "discovered_via": "从 A 级内容的明确引用中发现",
        "samples_checked": 3,
        "added_at": "2026-12-28T08:00:00+08:00",
    },
    {
        "source_id": "github-prompt-lab",
        "name": "prompt-lab",
        "platform": "github",
        "url": "https://example.invalid/github/prompt-lab",
        "state": "observing",
        "discovered_via": "GitHub Search · 提示词对照",
        "samples_checked": 2,
        "added_at": "2026-12-29T08:00:00+08:00",
    },
    {
        "source_id": "hn-commenter-k",
        "name": "HN 评论者 K",
        "platform": "hackernews",
        "url": "https://example.invalid/hn/k",
        "state": "observing",
        "discovered_via": "优质评论 · 批量模式反例",
        "samples_checked": 1,
        "added_at": "2026-12-31T08:00:00+08:00",
    },
    {
        "source_id": "blog-official-notes",
        "name": "官方工程博客",
        "platform": "blog",
        "url": "https://example.invalid/blog/official-notes",
        "state": "core",
        "discovered_via": "用户确认",
        "samples_checked": 5,
        "added_at": "2026-12-20T08:00:00+08:00",
    },
    {
        "source_id": "rss-weekly-digest",
        "name": "每周摘要 RSS",
        "platform": "rss",
        "url": "https://example.invalid/rss/weekly",
        "state": "removed",
        "discovered_via": "用户移除",
        "samples_checked": 0,
        "added_at": "2026-12-18T08:00:00+08:00",
    },
)


class FeedUnavailable(RuntimeError):
    """样本或数据源不可用；调用方应返回 503，而不是伪装成空结果。"""


class FeedProvider(Protocol):
    """路由与数据层之间唯一的接缝：接入 SQLite 时提供一个同签名的实现即可。"""

    simulated: bool

    def feed(self, view: str) -> dict[str, Any]: ...

    def sources(self) -> list[dict[str, Any]]: ...


class MockPackProvider:
    """读取 ``gpt02-pack`` 的样本副本；响应永远标注 ``simulated=true``。"""

    simulated = True

    def __init__(self, pack_dir: Path = MOCK_DIR) -> None:
        self.pack_dir = Path(pack_dir)

    def feed(self, view: str) -> dict[str, Any]:
        path = self.pack_dir / f"feed-{view}.json"
        if not path.is_file() and view == "archive":
            path = self.pack_dir / "feed-today.json"
        if not path.is_file():
            raise FeedUnavailable(f"缺少样本文件: {path}")
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise FeedUnavailable(f"样本文件不可读: {path}") from exc
        if not isinstance(data, dict):
            raise FeedUnavailable(f"样本格式不是对象: {path}")
        data.setdefault("items", [])
        data.setdefault("failures", [])
        data["simulated"] = True
        return data

    def sources(self) -> list[dict[str, Any]]:
        return [dict(source) for source in MOCK_SOURCES]


def resolve_pack_dir() -> Path:
    configured = os.getenv("RADAR_MOCK_PACK", "").strip()
    return Path(configured) if configured else MOCK_DIR


def resolve_state_path() -> Path | None:
    """``RADAR_WEB_STATE_PATH``：未设置用默认文件；设为 ``none`` 则仅保存在内存。"""
    configured = os.getenv("RADAR_WEB_STATE_PATH", "").strip()
    if not configured:
        return DEFAULT_STATE_PATH
    return None if configured.lower() == MEMORY_STATE_MARKER else Path(configured)


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _snapshot(record: dict[str, Any]) -> dict[str, Any]:
    return {"grade": record["grade"], "saved": record["saved"], "reason": record["reason"]}


def _public_impression(record: dict[str, Any], simulated: bool) -> dict[str, Any]:
    return {
        "impression_id": record["impression_id"],
        "position": record["position"],
        "run_id": record["run_id"],
        "item_id": record["item_id"],
        "need_id": record["need_id"],
        "score_version": record["score_version"],
        **_snapshot(record),
        "history": [dict(entry) for entry in record["history"]],
        "simulated": simulated,
    }


class RadarState:
    """JSON 文件存储：印象、反馈历史、信源状态与运行记录；原子写入，线程安全。"""

    def __init__(self, path: Path | None) -> None:
        self.path = Path(path) if path is not None else None
        self.lock = threading.Lock()
        self._data: dict[str, Any] = {
            "version": 1,
            "impressions": {},
            "sources": {},
            "runs": {},
            "preferences": {},
        }
        if self.path is not None and self.path.is_file():
            try:
                loaded = json.loads(self.path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                logger.warning("Radar 状态文件损坏，按空状态启动: %s", self.path)
            else:
                if isinstance(loaded, dict):
                    for key in self._data:
                        value = loaded.get(key)
                        if isinstance(value, dict):
                            self._data[key] = value

    def commit_locked(self) -> None:
        """调用方必须已持有 ``lock``；临时文件 + ``os.replace`` 保证原子替换。"""
        if self.path is None:
            return
        self.path.parent.mkdir(parents=True, exist_ok=True)
        temporary = self.path.with_suffix(self.path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(self._data, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        os.replace(temporary, self.path)


class ImpressionIn(BaseModel):
    run_id: str = Field(min_length=1, max_length=120)
    item_id: str = Field(min_length=1, max_length=120)
    position: int | None = Field(default=None, ge=1, le=10_000)
    need_id: str | None = Field(default=None, max_length=120)
    score_version: str | None = Field(default=None, max_length=60)


class ImpressionBatch(BaseModel):
    impressions: list[ImpressionIn] = Field(min_length=1, max_length=MAX_BATCH_IMPRESSIONS)


class FeedbackUpdate(BaseModel):
    """只改显式给出的字段：``{"grade": null}`` 清除评分但不动收藏（对齐 fixtures 反馈序列）。"""

    grade: Literal["A", "B", "C", "D", "E"] | None = None
    saved: bool | None = None
    reason: str | None = Field(default=None, max_length=200)

    @field_validator("reason")
    @classmethod
    def clean_reason(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class SourceUpdate(BaseModel):
    state: Literal["core", "observing", "removed"] | None = None
    note: str | None = Field(default=None, max_length=200)

    @field_validator("note")
    @classmethod
    def clean_note(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        return cleaned or None


class RunRequest(BaseModel):
    mode: Literal["refresh", "investigate"]
    topic: str | None = Field(default=None, max_length=120)
    date_from: date | None = None
    date_to: date | None = None
    sources: list[str] | None = Field(default=None, max_length=30)


class PreferencesUpdate(BaseModel):
    """阅读偏好（契约扩展，待 INT-02 定版）：只改显式给出的字段。"""

    interests: list[str] | None = Field(default=None, max_length=12)
    exclusions: list[str] | None = Field(default=None, max_length=12)
    compact: bool | None = None

    @field_validator("interests", "exclusions")
    @classmethod
    def clean_terms(cls, values: list[str] | None) -> list[str] | None:
        if values is None:
            return None
        cleaned: list[str] = []
        for raw_value in values:
            value = re.sub(r"\s+", " ", raw_value).strip()[:40]
            if value and value.lower() not in {item.lower() for item in cleaned}:
                cleaned.append(value)
        return cleaned


def _public_preferences(record: dict[str, Any], simulated: bool) -> dict[str, Any]:
    return {
        "interests": list(record.get("interests", [])),
        "exclusions": list(record.get("exclusions", [])),
        "compact": bool(record.get("compact", False)),
        "updated_at": record.get("updated_at"),
        "simulated": simulated,
    }


def _item_date(item: dict[str, Any]) -> date | None:
    raw = item.get("published_at") or item.get("collected_at")
    if not isinstance(raw, str) or len(raw) < 10:
        return None
    try:
        return date.fromisoformat(raw[:10])
    except ValueError:
        return None


def _investigation_items(
    feed: dict[str, Any], topic: str, start: date, end: date, sources: set[str]
) -> list[dict[str, Any]]:
    needle = topic.strip().lower()
    matched: list[dict[str, Any]] = []
    for entry in feed.get("items", []):
        if not isinstance(entry, dict):
            continue
        item = entry.get("item") or {}
        analysis = entry.get("analysis") or {}
        haystack = " ".join(
            str(part or "")
            for part in (item.get("title"), item.get("content"), analysis.get("claim"))
        ).lower()
        if needle and needle not in haystack:
            continue
        # sources 可给平台名（github / example）或具体 source_id，二者任一命中即可。
        if sources and not ({item.get("source_id"), item.get("source_platform")} & sources):
            continue
        published = _item_date(item)
        if published is not None and not (start <= published <= end):
            continue
        matched.append(entry)
    return matched


def create_radar_router(
    provider: FeedProvider | None = None,
    state_path: Path | None = None,
) -> APIRouter:
    """构建 ``/api/radar/v1`` 路由。``state_path`` 缺省读环境变量，再缺省落到 ``data/``。"""
    provider = provider or MockPackProvider(resolve_pack_dir())
    state = RadarState(resolve_state_path() if state_path is None else state_path)
    simulated = bool(getattr(provider, "simulated", False))

    def public_run(record: dict[str, Any], **extra: Any) -> dict[str, Any]:
        return {**record, **extra, "simulated": simulated}

    def finish_run_locked(record: dict[str, Any]) -> dict[str, Any]:
        """调用方持有锁；模拟任务到点后在首次查询时完成。"""
        if record["status"] != "running":
            return record
        if datetime.now(timezone.utc) < datetime.fromisoformat(record["available_at"]):
            return record
        try:
            feed = provider.feed("today")
        except FeedUnavailable:
            feed = {"items": []}
        if record["mode"] == "investigate":
            request = record["request"]
            matched = _investigation_items(
                feed,
                request["topic"],
                date.fromisoformat(request["date_from"]),
                date.fromisoformat(request["date_to"]),
                set(request.get("sources") or []),
            )
            record["items"] = matched
            record["summary"] = (
                f"模拟调查：在 {len(feed.get('items', []))} 条样本中找到 {len(matched)} 条匹配"
            )
        else:
            record["items"] = []
            record["summary"] = "模拟刷新完成，样本数据未变化"
        record["status"] = "completed"
        record["finished_at"] = utc_now()
        state.commit_locked()
        return record

    sqlite_db = getattr(provider, "db", None)
    router = APIRouter(prefix=RADAR_API_PREFIX, tags=["radar"])

    @router.get("/feed")
    def get_feed(view: str = "today") -> dict[str, Any]:
        if view not in FEED_VIEWS:
            raise HTTPException(status_code=400, detail="view 仅支持 today、classic 或 archive")
        try:
            feed = provider.feed(view)
        except FeedUnavailable as exc:
            logger.warning("Radar feed 不可用: %s", exc)
            raise HTTPException(status_code=503, detail="数据暂不可用，请稍后再试") from exc
        feed["simulated"] = simulated
        return feed

    @router.post("/impressions")
    def create_impressions(payload: ImpressionBatch | ImpressionIn) -> dict[str, Any]:
        requests = payload.impressions if isinstance(payload, ImpressionBatch) else [payload]
        if sqlite_db is not None:
            public_db: list[dict[str, Any]] = []
            for req in requests:
                if sqlite_db.get_item(req.item_id) is not None:
                    rec = sqlite_db.upsert_impression_for_api(
                        req.run_id,
                        req.item_id,
                        req.position,
                        need_id=req.need_id or "",
                        score_version=req.score_version or "",
                    )
                    public_db.append(_public_impression(rec, simulated))
                else:
                    with state.lock:
                        record = next(
                            (
                                candidate
                                for candidate in state._data["impressions"].values()
                                if candidate["run_id"] == req.run_id
                                and candidate["item_id"] == req.item_id
                            ),
                            None,
                        )
                        if record is None:
                            now_ts = utc_now()
                            record = {
                                "impression_id": f"imp-{uuid4().hex[:12]}",
                                "position": req.position,
                                "run_id": req.run_id,
                                "item_id": req.item_id,
                                "need_id": req.need_id,
                                "score_version": req.score_version,
                                "grade": None,
                                "saved": False,
                                "reason": None,
                                "history": [],
                                "created_at": now_ts,
                                "updated_at": now_ts,
                            }
                            state._data["impressions"][record["impression_id"]] = record
                            state.commit_locked()
                    public_db.append(_public_impression(record, simulated))
            if isinstance(payload, ImpressionBatch):
                return {"impressions": public_db, "simulated": simulated}
            return public_db[0]

        now = utc_now()
        created = False
        with state.lock:
            records: list[dict[str, Any]] = []
            for request in requests:
                record = next(
                    (
                        candidate
                        for candidate in state._data["impressions"].values()
                        if candidate["run_id"] == request.run_id
                        and candidate["item_id"] == request.item_id
                    ),
                    None,
                )
                if record is None:
                    record = {
                        "impression_id": f"imp-{uuid4().hex[:12]}",
                        "position": request.position,
                        "run_id": request.run_id,
                        "item_id": request.item_id,
                        "need_id": request.need_id,
                        "score_version": request.score_version,
                        "grade": None,
                        "saved": False,
                        "reason": None,
                        "history": [],
                        "created_at": now,
                        "updated_at": now,
                    }
                    state._data["impressions"][record["impression_id"]] = record
                    created = True
                records.append(record)
            if created:
                state.commit_locked()
        public = [_public_impression(record, simulated) for record in records]
        if isinstance(payload, ImpressionBatch):
            return {"impressions": public, "simulated": simulated}
        return public[0]

    @router.put("/feedback/{impression_id}")
    def put_feedback(impression_id: str, body: FeedbackUpdate) -> dict[str, Any]:
        fields = body.model_fields_set
        if not fields:
            raise HTTPException(
                status_code=400, detail="至少提供一个要修改的字段（grade / saved / reason）"
            )
        if sqlite_db is not None and sqlite_db.get_feedback(impression_id) is not None:
            from .database import _UNSET

            result = sqlite_db.update_feedback_for_api(
                impression_id,
                grade=body.grade if "grade" in fields else _UNSET,
                saved=body.saved if ("saved" in fields and body.saved is not None) else _UNSET,
                reason=body.reason if "reason" in fields else _UNSET,
            )
            return {**result, "simulated": simulated}
        with state.lock:
            record = state._data["impressions"].get(impression_id)
            if record is None:
                raise HTTPException(status_code=404, detail="印象不存在")
            previous = _snapshot(record)
            changed = False
            if "grade" in fields and body.grade != record["grade"]:
                record["grade"] = body.grade
                changed = True
            if "saved" in fields and body.saved is not None and body.saved != record["saved"]:
                record["saved"] = body.saved
                changed = True
            if "reason" in fields and body.reason != record["reason"]:
                record["reason"] = body.reason
                changed = True
            if changed:
                record["history"].append(previous)
                record["updated_at"] = utc_now()
                state.commit_locked()
            history = [dict(entry) for entry in record["history"]]
        return {
            "impression_id": impression_id,
            **_snapshot(record),
            "previous": previous,
            "history": history,
            "changed": changed,
            "simulated": simulated,
        }

    @router.get("/sources")
    def get_sources(
        state_filter: str | None = Query(default=None, alias="state"),
    ) -> dict[str, Any]:
        if state_filter is not None and state_filter not in SOURCE_STATES:
            raise HTTPException(status_code=400, detail="state 仅支持 observing / core / removed")
        if sqlite_db is not None:
            sources = [
                dict(source)
                for source in provider.sources()
                if state_filter is None or source.get("state") == state_filter
            ]
            return {"sources": sources, "simulated": simulated}
        with state.lock:
            overrides = {key: dict(value) for key, value in state._data["sources"].items()}
        sources = []
        for source in provider.sources():
            merged = dict(source)
            merged.update(overrides.get(source["source_id"], {}))
            if state_filter is None or merged.get("state") == state_filter:
                sources.append(merged)
        return {"sources": sources, "simulated": simulated}

    @router.patch("/sources/{source_id}")
    def patch_source(source_id: str, body: SourceUpdate) -> dict[str, Any]:
        if source_id not in {source["source_id"] for source in provider.sources()}:
            raise HTTPException(status_code=404, detail="信源不存在")
        fields = body.model_fields_set
        if not fields:
            raise HTTPException(status_code=400, detail="至少提供一个要修改的字段（state / note）")
        if sqlite_db is not None:
            from .database import _UNSET

            sqlite_db.update_source_for_api(
                source_id,
                state=body.state if ("state" in fields and body.state is not None) else _UNSET,
                note=body.note if "note" in fields else _UNSET,
            )
            merged = next(
                dict(source) for source in provider.sources() if source["source_id"] == source_id
            )
            merged["simulated"] = simulated
            return merged
        with state.lock:
            override = state._data["sources"].setdefault(source_id, {})
            if "state" in fields and body.state is not None:
                override["state"] = body.state
            if "note" in fields:
                override["note"] = body.note
            override["updated_at"] = utc_now()
            state.commit_locked()
        merged = next(
            dict(source) for source in provider.sources() if source["source_id"] == source_id
        )
        merged.update(override)
        merged["simulated"] = simulated
        return merged

    @router.post("/runs", response_model=None)
    def create_run(payload: RunRequest) -> JSONResponse:
        topic = (payload.topic or "").strip()
        if payload.mode == "investigate" and not topic:
            raise HTTPException(status_code=400, detail="临时调查需要填写题目")
        end = payload.date_to or date.today()
        start = payload.date_from or (end - timedelta(days=INVESTIGATION_DEFAULT_DAYS - 1))
        if start > end:
            raise HTTPException(status_code=400, detail="日期范围起始不能晚于结束")
        sources = sorted({source.strip() for source in (payload.sources or []) if source.strip()})
        now = datetime.now(timezone.utc)
        x_verifications: list[dict[str, Any]] = []
        discovered_sources: list[dict[str, Any]] = []
        if payload.mode == "investigate" and topic:
            from .sources.x_verify import extract_x_status_urls, verify_x_post

            x_urls = extract_x_status_urls(topic)
            if x_urls:
                results = [verify_x_post(x_url) for x_url in x_urls[:3]]
                x_verifications = [res.to_dict() for res in results]
                if sqlite_db is not None:
                    from .discovery import discover_candidate_sources

                    discovered = discover_candidate_sources(sqlite_db, x_results=results)
                    discovered_sources = [src.to_dict() for src in discovered]
        with state.lock:
            # 运行中合并重复触发：同模式（调查还需同题目）的运行中任务直接复用。
            for existing in state._data["runs"].values():
                if (
                    existing["status"] == "running"
                    and existing["mode"] == payload.mode
                    and existing["request"].get("topic") == topic
                    and now < datetime.fromisoformat(existing["available_at"])
                ):
                    return JSONResponse(
                        status_code=200, content=public_run(existing, deduplicated=True)
                    )
            record = {
                "run_id": f"run-{uuid4().hex[:12]}",
                "mode": payload.mode,
                "status": "running",
                "created_at": now.isoformat(timespec="seconds"),
                # 保留完整精度：按秒截断会让"运行中"窗口随机缩短，去重判定变得不稳定。
                "available_at": (now + timedelta(seconds=MOCK_RUN_SECONDS)).isoformat(),
                "request": {
                    "topic": topic,
                    "date_from": start.isoformat(),
                    "date_to": end.isoformat(),
                    "sources": sources,
                },
                "items": [],
                "summary": "",
            }
            if x_verifications:
                record["x_verifications"] = x_verifications
            if discovered_sources:
                record["discovered_sources"] = discovered_sources
            state._data["runs"][record["run_id"]] = record
            state.commit_locked()
        body_out = public_run(record, deduplicated=False)
        if x_verifications:
            body_out["x_verifications"] = x_verifications
        if discovered_sources:
            body_out["discovered_sources"] = discovered_sources
        return JSONResponse(status_code=202, content=body_out)

    @router.get("/runs/{run_id}")
    def get_run(run_id: str) -> dict[str, Any]:
        with state.lock:
            record = state._data["runs"].get(run_id)
            if record is None:
                raise HTTPException(status_code=404, detail="运行记录不存在")
            record = finish_run_locked(record)
            snapshot = {**record, "items": list(record["items"])}
        return public_run(snapshot, deduplicated=False)

    # ---- 契约扩展：阅读偏好持久化（web_service 自有，待 INT-02 定版后并入正式契约） ----
    @router.get("/preferences")
    def get_preferences() -> dict[str, Any]:
        if sqlite_db is not None:
            return _public_preferences(sqlite_db.get_preferences(), simulated)
        with state.lock:
            record = dict(state._data["preferences"])
        return _public_preferences(record, simulated)

    @router.put("/preferences")
    def put_preferences(body: PreferencesUpdate) -> dict[str, Any]:
        fields = body.model_fields_set
        if not fields:
            raise HTTPException(status_code=400, detail="至少提供一个要修改的字段")
        if sqlite_db is not None:
            from .database import _UNSET
            from .radar_runner import rerank_from_db

            snapshot = sqlite_db.save_preferences(
                interests=(
                    body.interests
                    if ("interests" in fields and body.interests is not None)
                    else _UNSET
                ),
                exclusions=(
                    body.exclusions
                    if ("exclusions" in fields and body.exclusions is not None)
                    else _UNSET
                ),
                compact=(
                    body.compact
                    if ("compact" in fields and body.compact is not None)
                    else _UNSET
                ),
            )
            reranked_run_id = None
            if "interests" in fields or "exclusions" in fields:
                try:
                    summary = rerank_from_db(
                        sqlite_db,
                        daily_path=getattr(provider, "daily_path", Path("data/daily.json")),
                    )
                    if summary is not None:
                        reranked_run_id = summary.run_id
                except Exception as exc:
                    logger.warning("偏好变更后零模型重排失败: %s", exc)
            response = _public_preferences(snapshot, simulated)
            if reranked_run_id is not None:
                response["reranked_run_id"] = reranked_run_id
            return response
        with state.lock:
            record = state._data["preferences"]
            for key in ("interests", "exclusions"):
                if key in fields and getattr(body, key) is not None:
                    record[key] = getattr(body, key)
            if "compact" in fields and body.compact is not None:
                record["compact"] = body.compact
            record["updated_at"] = utc_now()
            state.commit_locked()
            snapshot = dict(record)
        return _public_preferences(snapshot, simulated)

    @router.get("/metrics")
    def get_metrics(limit: int = Query(default=14, ge=1, le=90)) -> dict[str, Any]:
        if sqlite_db is not None:
            overview = sqlite_db.get_metrics_overview(limit=limit)
            overview["simulated"] = simulated
            return overview
        return {
            "latest": None,
            "feedback": {
                "effective_feedback_count": 0,
                "rated_feedback_count": 0,
                "positive_feedback_count": 0,
                "positive_feedback_rate": 0.0,
                "shown_item_count": 0,
                "rated_item_count": 0,
                "rating_coverage_rate": 0.0,
            },
            "runs": [],
            "run_count": 0,
            "simulated": simulated,
        }

    @router.post("/x/verify")
    def post_x_verify(payload: dict[str, Any]) -> dict[str, Any]:
        url = str(payload.get("url") or "").strip()
        if not url:
            raise HTTPException(status_code=400, detail="请提供 X 单帖链接 url")
        from .sources.x_verify import verify_x_post

        result = verify_x_post(url)
        discovered: list[dict[str, Any]] = []
        if sqlite_db is not None and result.status == "ok":
            from .discovery import discover_candidate_sources

            discovered = [
                src.to_dict() for src in discover_candidate_sources(sqlite_db, x_results=[result])
            ]
        return {
            **result.to_dict(),
            "discovered_sources": discovered,
            "simulated": simulated,
        }

    @router.post("/sources/discover")
    def post_discover_sources(max_new: int = Query(default=20, ge=1, le=50)) -> dict[str, Any]:
        if sqlite_db is None:
            return {"discovered": [], "count": 0, "simulated": simulated}
        from .discovery import discover_candidate_sources

        added = discover_candidate_sources(sqlite_db, max_new=max_new)
        return {
            "discovered": [src.to_dict() for src in added],
            "count": len(added),
            "simulated": simulated,
        }

    return router


__all__ = [
    "RADAR_API_PREFIX",
    "FeedbackUpdate",
    "FeedProvider",
    "FeedUnavailable",
    "ImpressionBatch",
    "ImpressionIn",
    "MockPackProvider",
    "PreferencesUpdate",
    "RadarState",
    "RunRequest",
    "SourceUpdate",
    "create_radar_router",
    "resolve_pack_dir",
    "resolve_state_path",
]
