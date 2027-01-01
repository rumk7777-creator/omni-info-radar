"""海光 BW DCU 离线推理接入模块：脱敏导出、结果校验、item_id 对齐与 SQLite 持久化。

核心职责：
1. 从本地 SQLite（``unified_items``）按信源、内容完整度（``content_status``）和正文长度分层抽样，
   导出公开候选情报 JSONL（100 条全量 + 30 条超算首测子集），剥离个人偏好、反馈与密钥；
2. 校验海光 DCU 上 Qwen3.5-4B 离线推理输出的 JSONL 结构化字段，执行 ``item_id`` 对齐；
3. 将通过校验的初筛结果持久化到 SQLite ``analyses`` 表，并转换为 ``AnalysisPipeline`` 可直接消费的
   ``AnalyzedItem``，用于控制第二阶段云端精析候选选择；缺失或畸形条目自动回退云端流程。
"""

from __future__ import annotations

import argparse
import json
import math
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .analysis.contracts import Analysis as PipelineAnalysis
from .analysis.contracts import (
    AnalyzedItem,
    DimensionScores,
    Evidence,
    clamp_dimension,
)
from .candidates import Analysis as StorageAnalysis
from .candidates import utc_now_iso
from .database import RadarDatabase

DCU_SCREEN_PROMPT_VERSION = "dcu.screen.v1"
DEFAULT_DCU_MODEL_NAME = "Qwen3.5-4B-DCU"

# 严格白名单：导出给超算端的公开指标键，拒绝任何个人偏好/认证/私密字段。
_ALLOWED_PUBLIC_METRIC_KEYS = frozenset(
    {
        "stars",
        "forks",
        "likes",
        "replies",
        "points",
        "comments",
        "views",
        "score",
        "language",
        "node",
    }
)

# 隐私与密钥防泄漏检测（导出前逐条校验，命中则脱敏或剔除）。
_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{16,}\b", re.IGNORECASE),
    re.compile(
        r"(?:api[_-]?key|access[_-]?token|secret[_-]?key|cookie)\s*[:=]\s*\S+",
        re.IGNORECASE,
    ),
)

_FORBIDDEN_EXPORT_KEYS = frozenset(
    {
        "api_key",
        "secret",
        "token",
        "password",
        "cookie",
        "preferences",
        "interests",
        "exclusions",
        "feedback",
        "grade",
        "saved",
        "note",
        "email",
        "phone",
        "proxy",
    }
)


def _sanitize_text(text: str, *, max_chars: int = 2400) -> str:
    cleaned = (text or "").strip()
    if not cleaned:
        return ""
    for pattern in _SECRET_VALUE_PATTERNS:
        cleaned = pattern.sub("[REDACTED]", cleaned)
    if len(cleaned) > max_chars:
        cleaned = cleaned[:max_chars].rstrip() + "..."
    return cleaned


def _extract_public_metrics(metadata: Mapping[str, Any] | None) -> dict[str, Any]:
    if not isinstance(metadata, Mapping):
        return {}
    metrics: dict[str, Any] = {}
    for key in _ALLOWED_PUBLIC_METRIC_KEYS:
        val = metadata.get(key)
        if isinstance(val, (int, float, str, bool)) and val != "":
            metrics[key] = _sanitize_text(val, max_chars=120) if isinstance(val, str) else val
    return metrics


def _quality_bucket(payload: Mapping[str, Any]) -> str:
    status = str(payload.get("content_status") or "meta")
    content_len = len(str(payload.get("content") or "").strip())
    summary_len = len(str(payload.get("summary") or "").strip())
    if status == "title_only":
        return "title_only"
    if status == "full" and content_len >= 1200:
        return "full_long"
    if status == "full":
        return "full_short"
    if status == "summary" and summary_len >= 180:
        return "summary_rich"
    if status == "summary":
        return "summary_brief"
    return "meta"


def _to_public_export_record(payload: Mapping[str, Any]) -> dict[str, Any]:
    """将 SQLite ``unified_items`` 记录映射为严格脱敏的公开候选 JSONL 记录。"""
    record = {
        "item_id": str(payload.get("item_id") or "").strip(),
        "source_id": str(payload.get("source_id") or "").strip(),
        "source_platform": str(payload.get("source_platform") or "").strip(),
        "source_name": _sanitize_text(str(payload.get("source_name") or ""), max_chars=120),
        "content_type": str(payload.get("content_type") or "post").strip(),
        "content_status": str(payload.get("content_status") or "meta").strip(),
        "title": _sanitize_text(str(payload.get("title") or ""), max_chars=300),
        "url": _sanitize_text(str(payload.get("url") or ""), max_chars=500),
        "author": _sanitize_text(str(payload.get("author") or ""), max_chars=100),
        "published_at": str(payload.get("published_at") or "").strip(),
        "summary": _sanitize_text(str(payload.get("summary") or ""), max_chars=800),
        "content": _sanitize_text(str(payload.get("content") or ""), max_chars=2400),
        "public_metrics": _extract_public_metrics(payload.get("metadata")),
        "quality_bucket": _quality_bucket(payload),
    }
    for forbidden in _FORBIDDEN_EXPORT_KEYS:
        record.pop(forbidden, None)
    return record


def verify_no_sensitive_leak(record: Mapping[str, Any]) -> list[str]:
    """静态检查导出记录是否包含敏感键名或疑似密钥值。"""
    issues: list[str] = []
    for key in record:
        if str(key).lower() in _FORBIDDEN_EXPORT_KEYS:
            issues.append(f"forbidden_key:{key}")
    serialized = json.dumps(dict(record), ensure_ascii=False)
    for pattern in _SECRET_VALUE_PATTERNS:
        if pattern.search(serialized):
            issues.append(f"secret_pattern:{pattern.pattern}")
    return issues


def _stratified_select(
    rows: Sequence[dict[str, Any]],
    target_count: int,
) -> list[dict[str, Any]]:
    """按 ``content_status``、``source_id`` 与 ``quality_bucket`` 分层轮询抽样。"""
    if target_count <= 0 or not rows:
        return []
    if len(rows) <= target_count:
        return list(rows)

    status_groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for row in rows:
        status_groups[str(row.get("content_status") or "meta")].append(row)

    total = len(rows)
    quotas: dict[str, int] = {}
    for status, group in status_groups.items():
        proportional = max(1, int(round(target_count * (len(group) / total))))
        quotas[status] = min(len(group), proportional)

    # 调整配额使总和严格等于 target_count
    while sum(quotas.values()) > target_count:
        largest = max(
            (st for st, q in quotas.items() if q > 1),
            key=lambda st: quotas[st],
            default=None,
        )
        if largest is None:
            break
        quotas[largest] -= 1
    while sum(quotas.values()) < target_count:
        candidates = [st for st, grp in status_groups.items() if quotas[st] < len(grp)]
        if not candidates:
            break
        best = max(candidates, key=lambda st: len(status_groups[st]) - quotas[st])
        quotas[best] += 1

    selected: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    for status in ("full", "summary", "meta", "title_only"):
        group = status_groups.get(status, [])
        quota = quotas.get(status, 0)
        if not group or quota <= 0:
            continue
        # 在每个 content_status 内按 source_id 轮询，且每个信源内按内容长度分散选取
        by_source: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for row in group:
            by_source[str(row.get("source_id") or "")].append(row)
        for sid, srows in by_source.items():
            srows.sort(
                key=lambda r: (
                    len(str(r.get("content") or "")) + len(str(r.get("summary") or "")),
                    str(r.get("item_id") or ""),
                )
            )
            # 将长、中、短交替排列，避免只抽到极短或极长条目
            interleaved: list[dict[str, Any]] = []
            left, right = 0, len(srows) - 1
            while left <= right:
                interleaved.append(srows[right])
                if left != right:
                    interleaved.append(srows[left])
                left += 1
                right -= 1
            by_source[sid] = interleaved

        source_order = sorted(by_source.keys())
        taken = 0
        idx = 0
        while taken < quota:
            progressed = False
            for sid in source_order:
                srows = by_source[sid]
                if idx < len(srows):
                    cand = srows[idx]
                    cid = str(cand.get("item_id") or "")
                    if cid and cid not in seen_ids:
                        selected.append(cand)
                        seen_ids.add(cid)
                        taken += 1
                        progressed = True
                        if taken >= quota:
                            break
            if not progressed:
                break
            idx += 1

    # 兜底补齐（极少数边界情况）
    if len(selected) < target_count:
        for row in rows:
            cid = str(row.get("item_id") or "")
            if cid and cid not in seen_ids:
                selected.append(row)
                seen_ids.add(cid)
                if len(selected) >= target_count:
                    break
    return selected[:target_count]


@dataclass(slots=True)
class ExportReport:
    total_db_items: int
    exported_count: int
    subset_count: int
    output_path: Path
    subset_path: Path | None
    manifest_path: Path | None
    by_content_status: dict[str, int]
    by_source_id: dict[str, int]
    by_quality_bucket: dict[str, int]
    subset_by_content_status: dict[str, int] = field(default_factory=dict)
    subset_by_source_id: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "total_db_items": self.total_db_items,
            "exported_count": self.exported_count,
            "subset_count": self.subset_count,
            "output_path": str(self.output_path),
            "subset_path": str(self.subset_path) if self.subset_path else None,
            "manifest_path": str(self.manifest_path) if self.manifest_path else None,
            "privacy_sanitized": True,
            "excluded_fields": sorted(_FORBIDDEN_EXPORT_KEYS),
            "by_content_status": dict(self.by_content_status),
            "by_source_id": dict(self.by_source_id),
            "by_quality_bucket": dict(self.by_quality_bucket),
            "subset_by_content_status": dict(self.subset_by_content_status),
            "subset_by_source_id": dict(self.subset_by_source_id),
        }


def _write_jsonl(path: Path, records: Sequence[Mapping[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for rec in records:
            fh.write(json.dumps(dict(rec), ensure_ascii=False) + "\n")


def export_public_candidates(
    db_path: str | Path,
    output_path: str | Path,
    *,
    subset_path: str | Path | None = None,
    manifest_path: str | Path | None = None,
    limit: int = 100,
    subset_limit: int = 30,
) -> ExportReport:
    """从 SQLite 导出分层脱敏的公开候选情报 JSONL（默认 100 条 + 30 条超算端测试子集）。"""
    conn = sqlite3.connect(str(db_path))
    conn.row_factory = sqlite3.Row
    try:
        raw_rows = conn.execute(
            "SELECT payload_json FROM unified_items ORDER BY collected_at DESC, item_id ASC"
        ).fetchall()
    finally:
        conn.close()

    sanitized_all: list[dict[str, Any]] = []
    for row in raw_rows:
        try:
            payload = json.loads(row["payload_json"])
        except Exception:
            continue
        if not isinstance(payload, dict) or not payload.get("item_id"):
            continue
        rec = _to_public_export_record(payload)
        if verify_no_sensitive_leak(rec):
            continue
        sanitized_all.append(rec)

    selected_full = _stratified_select(sanitized_all, min(limit, len(sanitized_all)))
    out_file = Path(output_path)
    _write_jsonl(out_file, selected_full)

    selected_subset: list[dict[str, Any]] = []
    sub_file: Path | None = None
    if subset_path is not None:
        sub_file = Path(subset_path)
        selected_subset = _stratified_select(
            selected_full, min(subset_limit, len(selected_full))
        )
        _write_jsonl(sub_file, selected_subset)

    report = ExportReport(
        total_db_items=len(sanitized_all),
        exported_count=len(selected_full),
        subset_count=len(selected_subset),
        output_path=out_file,
        subset_path=sub_file,
        manifest_path=Path(manifest_path) if manifest_path else None,
        by_content_status=dict(Counter(r["content_status"] for r in selected_full)),
        by_source_id=dict(sorted(Counter(r["source_id"] for r in selected_full).items())),
        by_quality_bucket=dict(Counter(r["quality_bucket"] for r in selected_full)),
        subset_by_content_status=dict(Counter(r["content_status"] for r in selected_subset)),
        subset_by_source_id=dict(sorted(Counter(r["source_id"] for r in selected_subset).items())),
    )

    if manifest_path is not None:
        mpath = Path(manifest_path)
        mpath.parent.mkdir(parents=True, exist_ok=True)
        manifest_payload = {
            "exported_at": utc_now_iso(),
            "source_db": str(db_path),
            **report.to_dict(),
        }
        mpath.write_text(
            json.dumps(manifest_payload, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
    return report


# ---------------------------------------------------------------------------
# DCU 离线初筛结果结构化校验、对齐、加载与 SQLite 持久化
# ---------------------------------------------------------------------------


@dataclass(slots=True)
class DcuScreenRecord:
    """单条经过结构化校验的 DCU 阶段一初筛结果。"""

    item_id: str
    keep: bool
    topics: list[str]
    claim: str
    dimensions: DimensionScores
    reason: str = ""
    model: str = DEFAULT_DCU_MODEL_NAME
    prompt_version: str = DCU_SCREEN_PROMPT_VERSION
    latency_ms: float | None = None
    input_tokens: int | None = None
    output_tokens: int | None = None

    def to_storage_analysis(
        self, *, item_url: str = "", content_type: str = "post"
    ) -> StorageAnalysis:
        evidence = (
            [{"url": item_url, "locator": "原文", "basis": "firsthand"}] if item_url else []
        )
        unknowns: list[str] = []
        if not self.keep:
            unknowns.append(f"DCU初筛过滤: {self.reason or '低价值/无关内容'}")
        return StorageAnalysis(
            item_id=self.item_id,
            topics=list(self.topics) if self.topics else ["AI 协作"],
            kind=content_type or "post",
            claim=self.claim or self.reason,
            brief="",
            evidence=evidence,
            unknowns=unknowns,
            analysis_status="ok",
            model=self.model or DEFAULT_DCU_MODEL_NAME,
            prompt_version=self.prompt_version or DCU_SCREEN_PROMPT_VERSION,
            analyzed_at=utc_now_iso(),
        )


def _parse_bool(value: Any) -> bool | None:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in {"true", "yes", "keep", "1"}:
            return True
        if low in {"false", "no", "drop", "reject", "0"}:
            return False
    return None


def _parse_optional_float(value: Any) -> float | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return None
    return parsed if math.isfinite(parsed) and parsed >= 0 else None


def _parse_optional_int(value: Any) -> int | None:
    if value is None or isinstance(value, bool):
        return None
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return None
    return parsed if parsed >= 0 else None


def validate_dcu_record(
    raw: Any,
    *,
    known_item_ids: set[str] | None = None,
    default_model: str = DEFAULT_DCU_MODEL_NAME,
) -> tuple[DcuScreenRecord | None, str | None]:
    """校验单条 DCU 初筛 JSON 记录；失败返回 ``(None, error_reason)``。"""
    if not isinstance(raw, Mapping):
        return None, "record_not_object"

    item_id = str(raw.get("item_id") or "").strip()
    if not item_id:
        return None, "missing_item_id"
    if known_item_ids is not None and item_id not in known_item_ids:
        return None, "unaligned_item_id"

    raw_status = str(raw.get("status") or "ok").strip().lower()
    if raw_status not in {"ok", ""}:
        return None, f"non_ok_status:{raw_status}"

    keep = _parse_bool(raw.get("keep"))
    if keep is None:
        return None, "invalid_or_missing_keep"

    raw_dims = raw.get("dimensions")
    if not isinstance(raw_dims, Mapping):
        return None, "invalid_or_missing_dimensions"

    dims = DimensionScores(
        long_term=clamp_dimension(raw_dims.get("long_term")),
        evidence=clamp_dimension(raw_dims.get("evidence")),
        novelty=clamp_dimension(raw_dims.get("novelty")),
        utility_or_inspiration=clamp_dimension(raw_dims.get("utility_or_inspiration")),
        format=clamp_dimension(raw_dims.get("format")),
        temporary=clamp_dimension(raw_dims.get("temporary")),
    )
    if not dims.is_complete():
        return None, "incomplete_dimensions"

    # 确保 keep=False 时严格触发第二阶段跳过条件（long_term=0 且 utility_or_inspiration=0）
    if not keep:
        dims = DimensionScores(
            long_term=0,
            evidence=dims.evidence,
            novelty=dims.novelty,
            utility_or_inspiration=0,
            format=dims.format,
            temporary=dims.temporary,
        )
    elif dims.long_term == 0 and dims.utility_or_inspiration == 0:
        # keep=True 但两核心维均为 0 属于自相矛盾输出，判定为格式/语义异常触发回退
        return None, "contradictory_keep_zero_core_dims"

    raw_topics = raw.get("topics")
    if isinstance(raw_topics, list):
        topics = [str(t).strip() for t in raw_topics if str(t).strip()][:5]
    elif isinstance(raw_topics, str) and raw_topics.strip():
        topics = [raw_topics.strip()]
    else:
        topics = []

    claim = str(raw.get("claim") or "").strip()
    reason = str(raw.get("reason") or "").strip()
    if keep and not claim and not reason:
        return None, "missing_claim_and_reason_for_keep"

    model = str(raw.get("model") or default_model).strip() or default_model
    prompt_version = str(raw.get("prompt_version") or DCU_SCREEN_PROMPT_VERSION).strip()
    return (
        DcuScreenRecord(
            item_id=item_id,
            keep=keep,
            topics=topics or ["AI 协作"],
            claim=claim or reason,
            dimensions=dims,
            reason=reason,
            model=model,
            prompt_version=prompt_version,
            latency_ms=_parse_optional_float(raw.get("latency_ms")),
            input_tokens=_parse_optional_int(raw.get("input_tokens")),
            output_tokens=_parse_optional_int(raw.get("output_tokens")),
        ),
        None,
    )


@dataclass(slots=True)
class DcuLoadReport:
    source_path: Path
    exists: bool = True
    total_lines: int = 0
    valid_count: int = 0
    invalid_count: int = 0
    unaligned_count: int = 0
    kept_count: int = 0
    dropped_count: int = 0
    records: dict[str, DcuScreenRecord] = field(default_factory=dict)
    errors: list[dict[str, Any]] = field(default_factory=list)
    total_latency_ms: float = 0.0
    latency_samples: int = 0
    input_tokens: int = 0
    output_tokens: int = 0

    @property
    def valid_rate(self) -> float:
        return round(self.valid_count / self.total_lines, 4) if self.total_lines > 0 else 0.0

    @property
    def keep_rate(self) -> float:
        return round(self.kept_count / self.valid_count, 4) if self.valid_count > 0 else 0.0

    @property
    def avg_latency_ms(self) -> float | None:
        if self.latency_samples <= 0:
            return None
        return round(self.total_latency_ms / self.latency_samples, 2)

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "source_path": str(self.source_path),
            "exists": self.exists,
            "total_lines": self.total_lines,
            "valid_count": self.valid_count,
            "invalid_count": self.invalid_count,
            "unaligned_count": self.unaligned_count,
            "kept_count": self.kept_count,
            "dropped_count": self.dropped_count,
            "valid_rate": self.valid_rate,
            "keep_rate": self.keep_rate,
            "avg_latency_ms": self.avg_latency_ms,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
        }


def load_dcu_screen_results(
    jsonl_path: str | Path,
    *,
    known_item_ids: set[str] | None = None,
    default_model: str = DEFAULT_DCU_MODEL_NAME,
) -> DcuLoadReport:
    """加载并校验 DCU 离线推理 JSONL 结果文件。文件不存在或损坏时不抛致命异常，交由调用方回退。"""
    path = Path(jsonl_path)
    report = DcuLoadReport(source_path=path)
    if not path.is_file():
        report.exists = False
        report.errors.append({"line": 0, "reason": "file_not_found"})
        return report

    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError as exc:
        report.exists = False
        report.errors.append({"line": 0, "reason": f"read_error:{exc}"})
        return report

    for lineno, raw_line in enumerate(lines, start=1):
        stripped = raw_line.strip()
        if not stripped:
            continue
        report.total_lines += 1
        try:
            obj = json.loads(stripped)
        except json.JSONDecodeError:
            report.invalid_count += 1
            report.errors.append({"line": lineno, "reason": "json_decode_error"})
            continue

        record, err = validate_dcu_record(
            obj, known_item_ids=known_item_ids, default_model=default_model
        )
        if record is None:
            if err == "unaligned_item_id":
                report.unaligned_count += 1
            else:
                report.invalid_count += 1
            report.errors.append(
                {
                    "line": lineno,
                    "item_id": str(obj.get("item_id") or "") if isinstance(obj, dict) else "",
                    "reason": err or "invalid_record",
                }
            )
            continue

        report.records[record.item_id] = record
        if record.latency_ms is not None:
            report.total_latency_ms += record.latency_ms
            report.latency_samples += 1
        if record.input_tokens is not None:
            report.input_tokens += record.input_tokens
        if record.output_tokens is not None:
            report.output_tokens += record.output_tokens

    report.valid_count = len(report.records)
    report.kept_count = sum(1 for r in report.records.values() if r.keep)
    report.dropped_count = sum(1 for r in report.records.values() if not r.keep)
    return report


def dcu_record_to_analyzed_item(
    item: Mapping[str, Any],
    record: DcuScreenRecord,
) -> AnalyzedItem:
    """将校验后的 ``DcuScreenRecord`` 转为 ``AnalysisPipeline`` 阶段一产物。"""
    item_id = str(item.get("item_id") or record.item_id)
    item_url = str(item.get("url") or "")
    kind = str(item.get("content_type") or "post")
    evidence = [Evidence(url=item_url, locator="原文", basis="firsthand")] if item_url else []
    unknowns: list[str] = []
    if not record.keep:
        unknowns.append(f"DCU初筛过滤: {record.reason or '低价值/无关内容'}")
    analysis = PipelineAnalysis(
        item_id=item_id,
        topics=list(record.topics),
        kind=kind,
        claim=record.claim,
        brief="",
        evidence=evidence,
        unknowns=unknowns,
        analysis_status="ok",
    )
    return AnalyzedItem(item=item, analysis=analysis, dimensions=record.dimensions)


@dataclass(slots=True)
class DcuImportReport:
    load_report: DcuLoadReport
    persisted_count: int = 0
    db_path: Path | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            **self.load_report.to_summary_dict(),
            "persisted_count": self.persisted_count,
            "db_path": str(self.db_path) if self.db_path else None,
            "errors_preview": self.load_report.errors[:20],
        }


def import_dcu_screen_results(
    db_path: str | Path,
    jsonl_path: str | Path,
    *,
    default_model: str = DEFAULT_DCU_MODEL_NAME,
    persist: bool = True,
) -> DcuImportReport:
    """将 DCU 离线初筛结果与 SQLite ``unified_items`` 对齐、校验并持久化至 ``analyses`` 表。"""
    resolved_db = Path(db_path)
    with RadarDatabase(resolved_db) as db:
        rows = db._connection.execute(
            "SELECT item_id, payload_json FROM unified_items"
        ).fetchall()
        item_meta: dict[str, tuple[str, str]] = {}
        for row in rows:
            iid = str(row["item_id"])
            try:
                pdata = json.loads(row["payload_json"])
                item_meta[iid] = (
                    str(pdata.get("url") or ""),
                    str(pdata.get("content_type") or "post"),
                )
            except Exception:
                item_meta[iid] = ("", "post")

        load_report = load_dcu_screen_results(
            jsonl_path,
            known_item_ids=set(item_meta.keys()),
            default_model=default_model,
        )
        persisted = 0
        if persist and load_report.records:
            for iid, record in load_report.records.items():
                item_url, content_type = item_meta.get(iid, ("", "post"))
                storage_obj = record.to_storage_analysis(
                    item_url=item_url, content_type=content_type
                )
                db.save_analysis(storage_obj)
                persisted += 1

    return DcuImportReport(
        load_report=load_report,
        persisted_count=persisted,
        db_path=resolved_db,
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m repo_courier.dcu_inference",
        description="海光 BW DCU 离线推理数据导出、结果校验与 SQLite 导入工具",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_exp = sub.add_parser("export", help="从 SQLite 导出脱敏公开候选集 JSONL")
    p_exp.add_argument("--db", default="data/radar.db", help="SQLite 数据库路径")
    p_exp.add_argument(
        "--out", default="data/dcu_eval/candidates_100.jsonl", help="100条全量导出路径"
    )
    p_exp.add_argument(
        "--subset-out",
        default="data/dcu_eval/candidates_30.jsonl",
        help="30条超算首测子集导出路径",
    )
    p_exp.add_argument(
        "--manifest",
        default="data/dcu_eval/manifest.json",
        help="导出样本分布清单 JSON 路径",
    )
    p_exp.add_argument("--limit", type=int, default=100, help="全量导出条数（默认 100）")
    p_exp.add_argument("--subset-limit", type=int, default=30, help="首测子集条数（默认 30）")

    p_imp = sub.add_parser("import", help="校验 DCU 初筛 JSONL 并对齐持久化到 SQLite")
    p_imp.add_argument("--db", default="data/radar.db", help="SQLite 数据库路径")
    p_imp.add_argument("--input", required=True, help="DCU 推理输出 JSONL 路径")
    p_imp.add_argument(
        "--model", default=DEFAULT_DCU_MODEL_NAME, help="缺省模型名称（默认 Qwen3.5-4B-DCU）"
    )
    p_imp.add_argument("--dry-run", action="store_true", help="仅校验对齐，不写入 SQLite")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.command == "export":
        report = export_public_candidates(
            args.db,
            args.out,
            subset_path=args.subset_out,
            manifest_path=args.manifest,
            limit=args.limit,
            subset_limit=args.subset_limit,
        )
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0
    if args.command == "import":
        report = import_dcu_screen_results(
            args.db,
            args.input,
            default_model=args.model,
            persist=not args.dry_run,
        )
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
        return 0 if report.load_report.exists else 1
    return 1


__all__ = [
    "DCU_SCREEN_PROMPT_VERSION",
    "DEFAULT_DCU_MODEL_NAME",
    "DcuImportReport",
    "DcuLoadReport",
    "DcuScreenRecord",
    "ExportReport",
    "dcu_record_to_analyzed_item",
    "export_public_candidates",
    "import_dcu_screen_results",
    "load_dcu_screen_results",
    "validate_dcu_record",
    "verify_no_sensitive_leak",
]

if __name__ == "__main__":
    sys.exit(main())
