from __future__ import annotations

import json
import os
import sqlite3
import tempfile
import threading
import uuid
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from .candidates import (
    SCHEMA_VERSION,
    Analysis,
    Candidate,
    Feedback,
    FetchAttempt,
    Impression,
    Source,
    UnifiedItem,
    item_to_repository_dict,
    item_to_rss_item_dict,
    utc_now_iso,
)

SCHEMA_REVISION = 3

MIGRATION_1 = """
CREATE TABLE runs (
    run_id TEXT PRIMARY KEY,
    mode TEXT NOT NULL,
    started_at TEXT NOT NULL,
    finished_at TEXT,
    status TEXT NOT NULL
);
CREATE TABLE unified_items (
    item_id TEXT PRIMARY KEY,
    source_platform TEXT NOT NULL,
    source_id TEXT NOT NULL,
    content_type TEXT NOT NULL,
    collected_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX idx_items_source ON unified_items(source_platform, source_id);
CREATE TABLE analyses (
    item_id TEXT NOT NULL REFERENCES unified_items(item_id) ON DELETE CASCADE,
    content_version TEXT NOT NULL DEFAULT '',
    model TEXT NOT NULL DEFAULT '',
    prompt_version TEXT NOT NULL DEFAULT '',
    profile_version TEXT NOT NULL DEFAULT '',
    analyzed_at TEXT NOT NULL,
    claim TEXT,
    analysis_status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    PRIMARY KEY(item_id, content_version, model, prompt_version, profile_version)
);
CREATE TABLE candidates (
    candidate_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    item_id TEXT NOT NULL REFERENCES unified_items(item_id),
    need_id TEXT NOT NULL,
    score_version TEXT NOT NULL,
    event_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    reason TEXT NOT NULL,
    score REAL,
    created_at TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    UNIQUE(run_id, item_id, need_id, score_version)
);
CREATE INDEX idx_candidates_run_stage ON candidates(run_id, stage);
CREATE TABLE candidate_events (
    event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    item_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    status TEXT NOT NULL,
    drop_stage TEXT NOT NULL DEFAULT '',
    drop_reason TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL,
    created_at TEXT NOT NULL,
    UNIQUE(run_id, item_id, stage, drop_stage, drop_reason, created_at)
);
CREATE TABLE fetch_attempts (
    attempt_id INTEGER PRIMARY KEY AUTOINCREMENT,
    run_id TEXT NOT NULL REFERENCES runs(run_id) ON DELETE CASCADE,
    source_id TEXT NOT NULL,
    collector TEXT NOT NULL,
    capability TEXT NOT NULL,
    status TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    count INTEGER NOT NULL DEFAULT 0,
    attempted_at TEXT NOT NULL,
    cursor TEXT NOT NULL DEFAULT '',
    next_cursor TEXT NOT NULL DEFAULT '',
    payload_json TEXT NOT NULL
);
CREATE INDEX idx_attempts_run_status ON fetch_attempts(run_id, status);
CREATE TABLE sources (
    source_id TEXT PRIMARY KEY,
    platform TEXT NOT NULL,
    name TEXT NOT NULL,
    url TEXT NOT NULL,
    state TEXT NOT NULL,
    use_proxy INTEGER NOT NULL DEFAULT 0,
    cursor TEXT NOT NULL DEFAULT '',
    config_json TEXT NOT NULL,
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX idx_sources_state ON sources(state);
CREATE TABLE impressions (
    impression_id TEXT PRIMARY KEY,
    position INTEGER NOT NULL,
    run_id TEXT NOT NULL,
    item_id TEXT NOT NULL REFERENCES unified_items(item_id),
    need_id TEXT NOT NULL,
    score_version TEXT NOT NULL,
    shown_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE INDEX idx_impressions_run ON impressions(run_id, position);
CREATE TABLE feedback (
    impression_id TEXT PRIMARY KEY REFERENCES impressions(impression_id) ON DELETE CASCADE,
    grade TEXT,
    saved INTEGER NOT NULL DEFAULT 0,
    note TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    payload_json TEXT NOT NULL
);
CREATE TABLE feedback_events (
    feedback_event_id INTEGER PRIMARY KEY AUTOINCREMENT,
    impression_id TEXT NOT NULL REFERENCES impressions(impression_id) ON DELETE CASCADE,
    operation TEXT NOT NULL,
    previous_grade TEXT,
    previous_saved INTEGER NOT NULL,
    previous_note TEXT NOT NULL,
    grade TEXT,
    saved INTEGER NOT NULL,
    note TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

MIGRATION_2 = """
CREATE TABLE IF NOT EXISTS preferences (
    pref_key TEXT PRIMARY KEY,
    payload_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
"""

MIGRATION_3 = """
CREATE TABLE IF NOT EXISTS run_metrics (
    run_id TEXT PRIMARY KEY REFERENCES runs(run_id) ON DELETE CASCADE,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);
"""

ROLLBACK_3 = """
DROP TABLE IF EXISTS run_metrics;
"""

ROLLBACK_2 = """
DROP TABLE IF EXISTS preferences;
"""

ROLLBACK_1 = """
DROP TABLE IF EXISTS run_metrics;
DROP TABLE IF EXISTS preferences;
DROP TABLE IF EXISTS feedback_events;
DROP TABLE IF EXISTS feedback;
DROP TABLE IF EXISTS impressions;
DROP TABLE IF EXISTS sources;
DROP TABLE IF EXISTS fetch_attempts;
DROP TABLE IF EXISTS candidate_events;
DROP TABLE IF EXISTS candidates;
DROP TABLE IF EXISTS analyses;
DROP TABLE IF EXISTS unified_items;
DROP TABLE IF EXISTS runs;
"""

_UNSET = object()

DEFAULT_PREFERENCES: dict[str, Any] = {
    "interests": [],
    "exclusions": [],
    "compact": False,
}


class RadarDatabase:
    """Single-user radar.v1 persistence with additive, versioned SQLite migrations."""

    def __init__(self, path: str | Path = "data/radar.db") -> None:
        self.path = str(path)
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._connection = sqlite3.connect(self.path, check_same_thread=False)
        self._connection.row_factory = sqlite3.Row
        self._connection.execute("PRAGMA foreign_keys = ON")
        self._connection.execute("PRAGMA busy_timeout = 5000")
        if self.path != ":memory:":
            self._connection.execute("PRAGMA journal_mode = WAL")
        self.migrate()

    def __enter__(self) -> RadarDatabase:
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def close(self) -> None:
        with self._lock:
            self._connection.close()

    @property
    def schema_revision(self) -> int:
        return int(self._connection.execute("PRAGMA user_version").fetchone()[0])

    def migrate(self, target_revision: int = SCHEMA_REVISION) -> None:
        if target_revision not in {0, 1, 2, SCHEMA_REVISION}:
            raise ValueError("没有对应的迁移路径")
        with self._lock:
            current = self.schema_revision
            if current > SCHEMA_REVISION:
                raise RuntimeError("数据库由更新版本创建，拒绝降级")
            while current != target_revision:
                if current == 0 and target_revision >= 1:
                    next_rev, script = 1, MIGRATION_1
                elif current == 1 and target_revision >= 2:
                    next_rev, script = 2, MIGRATION_2
                elif current == 2 and target_revision >= 3:
                    next_rev, script = 3, MIGRATION_3
                elif current == 3 and target_revision <= 2:
                    next_rev, script = 2, ROLLBACK_3
                elif current == 2 and target_revision <= 1:
                    next_rev, script = 1, ROLLBACK_2
                elif current == 1 and target_revision == 0:
                    next_rev, script = 0, ROLLBACK_1
                else:
                    raise ValueError("没有对应的迁移路径")
                try:
                    self._connection.executescript(
                        f"BEGIN IMMEDIATE;\n{script}\nPRAGMA user_version = {next_rev};\nCOMMIT;"
                    )
                except Exception:
                    self._connection.rollback()
                    raise
                current = next_rev

    def backup(self, destination: str | Path) -> Path:
        destination = Path(destination)
        if self.path != ":memory:" and destination.resolve() == Path(self.path).resolve():
            raise ValueError("备份路径不能与当前数据库相同")
        destination.parent.mkdir(parents=True, exist_ok=True)
        with self._lock, sqlite3.connect(destination) as target:
            self._connection.backup(target)
        return destination

    def start_run(self, run_id: str | None = None, *, mode: str = "refresh") -> str:
        if mode not in {"refresh", "investigate"}:
            raise ValueError("run.mode 仅允许 refresh/investigate")
        run_id = run_id or uuid.uuid4().hex
        with self._lock, self._connection:
            self._connection.execute(
                "INSERT INTO runs(run_id, mode, started_at, status) VALUES (?, ?, ?, 'running')",
                (run_id, mode, utc_now_iso()),
            )
        return run_id

    def finish_run(self, run_id: str, status: str = "ok") -> None:
        if status not in {"ok", "partial", "failed"}:
            raise ValueError("run.status 仅允许 ok/partial/failed")
        with self._lock, self._connection:
            cursor = self._connection.execute(
                "UPDATE runs SET finished_at = ?, status = ? WHERE run_id = ?",
                (utc_now_iso(), status, run_id),
            )
            if cursor.rowcount != 1:
                raise KeyError(f"未知 run_id: {run_id}")

    def save_item(self, item: UnifiedItem) -> None:
        payload = _json(item.to_dict())
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO unified_items(
                    item_id, source_platform, source_id, content_type, collected_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id) DO UPDATE SET
                    source_platform = excluded.source_platform,
                    source_id = excluded.source_id,
                    content_type = excluded.content_type,
                    collected_at = excluded.collected_at,
                    payload_json = excluded.payload_json
                """,
                (
                    item.item_id,
                    item.source_platform,
                    item.source_id,
                    item.content_type,
                    item.collected_at,
                    payload,
                ),
            )

    def get_item(self, item_id: str) -> UnifiedItem | None:
        row = self._connection.execute(
            "SELECT payload_json FROM unified_items WHERE item_id = ?", (item_id,)
        ).fetchone()
        return UnifiedItem.from_dict(_payload(row)) if row else None

    def save_analysis(self, analysis: Analysis) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO analyses(
                    item_id, content_version, model, prompt_version, profile_version,
                    analyzed_at, claim, analysis_status, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(item_id, content_version, model, prompt_version, profile_version)
                DO UPDATE SET analyzed_at = excluded.analyzed_at, claim = excluded.claim,
                    analysis_status = excluded.analysis_status, payload_json = excluded.payload_json
                """,
                (
                    analysis.item_id,
                    analysis.content_version,
                    analysis.model,
                    analysis.prompt_version,
                    analysis.profile_version,
                    analysis.analyzed_at,
                    analysis.claim,
                    analysis.analysis_status,
                    _json(analysis.to_dict()),
                ),
            )

    def get_analysis(
        self,
        item_id: str,
        *,
        content_version: str | None = None,
        model: str | None = None,
        prompt_version: str | None = None,
        profile_version: str | None = None,
    ) -> Analysis | None:
        versions = (content_version, model, prompt_version, profile_version)
        if all(value is None for value in versions):
            row = self._connection.execute(
                "SELECT payload_json FROM analyses WHERE item_id = ? "
                "ORDER BY analyzed_at DESC, rowid DESC LIMIT 1",
                (item_id,),
            ).fetchone()
        elif any(value is None for value in versions):
            raise ValueError("分析缓存键必须全部提供或全部省略")
        else:
            row = self._connection.execute(
                "SELECT payload_json FROM analyses WHERE item_id = ? AND content_version = ? "
                "AND model = ? AND prompt_version = ? AND profile_version = ?",
                (item_id, *versions),
            ).fetchone()
        return Analysis.from_dict(_payload(row)) if row else None

    def save_candidate(self, candidate: Candidate) -> None:
        payload = _json(candidate.to_dict())
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO candidates(
                    run_id, item_id, need_id, score_version, event_id,
                    stage, reason, score, created_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(run_id, item_id, need_id, score_version) DO UPDATE SET
                    event_id = excluded.event_id, stage = excluded.stage,
                    reason = excluded.reason, score = excluded.score,
                    payload_json = excluded.payload_json
                """,
                (
                    candidate.run_id,
                    candidate.item_id,
                    candidate.need_id,
                    candidate.score_version,
                    candidate.event_id,
                    candidate.stage,
                    candidate.reason,
                    candidate.score,
                    candidate.created_at,
                    payload,
                ),
            )
            self._connection.execute(
                """
                INSERT OR IGNORE INTO candidate_events(
                    run_id, item_id, stage, status, drop_stage, drop_reason, reason, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    candidate.run_id,
                    candidate.item_id,
                    candidate.stage,
                    candidate.status,
                    candidate.drop_stage,
                    candidate.drop_reason,
                    candidate.reason,
                    candidate.created_at,
                ),
            )

    def save_case(
        self, item: UnifiedItem, candidate: Candidate, analysis: Analysis | None = None
    ) -> None:
        self.save_item(item)
        if analysis:
            self.save_analysis(analysis)
        self.save_candidate(candidate)

    def list_candidates(self, run_id: str, *, stages: set[str] | None = None) -> list[Candidate]:
        rows = self._connection.execute(
            "SELECT payload_json FROM candidates WHERE run_id = ? ORDER BY candidate_id", (run_id,)
        ).fetchall()
        candidates = [Candidate.from_dict(_payload(row)) for row in rows]
        return [
            candidate for candidate in candidates if stages is None or candidate.stage in stages
        ]

    def record_attempt(self, attempt: FetchAttempt) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO fetch_attempts(
                    run_id, source_id, collector, capability, status, reason,
                    count, attempted_at, cursor, next_cursor, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    attempt.run_id,
                    attempt.source_id,
                    attempt.collector,
                    attempt.capability,
                    attempt.status,
                    attempt.reason,
                    attempt.count,
                    attempt.attempted_at,
                    attempt.cursor,
                    attempt.next_cursor,
                    _json(attempt.to_dict()),
                ),
            )

    def list_attempts(self, run_id: str, *, status: str | None = None) -> list[FetchAttempt]:
        if status:
            rows = self._connection.execute(
                "SELECT payload_json FROM fetch_attempts WHERE run_id = ? AND status = ? "
                "ORDER BY attempt_id",
                (run_id, status),
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT payload_json FROM fetch_attempts WHERE run_id = ? ORDER BY attempt_id",
                (run_id,),
            ).fetchall()
        return [FetchAttempt.from_dict(_payload(row)) for row in rows]

    def save_source(self, source: Source) -> None:
        with self._lock, self._connection:
            existing = self.get_source(source.source_id)
            if existing:
                source = replace(source, cursor=existing.cursor)
            source.updated_at = utc_now_iso()
            self._connection.execute(
                """
                INSERT INTO sources(
                    source_id, platform, name, url, state, use_proxy, cursor,
                    config_json, updated_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(source_id) DO UPDATE SET
                    platform = excluded.platform, name = excluded.name, url = excluded.url,
                    state = excluded.state, use_proxy = excluded.use_proxy,
                    cursor = excluded.cursor, config_json = excluded.config_json,
                    updated_at = excluded.updated_at, payload_json = excluded.payload_json
                """,
                (
                    source.source_id,
                    source.platform,
                    source.name,
                    source.url,
                    source.state,
                    int(source.use_proxy),
                    source.cursor,
                    _json(source.config),
                    source.updated_at,
                    _json(source.to_dict()),
                ),
            )

    def get_source(self, source_id: str) -> Source | None:
        row = self._connection.execute(
            "SELECT payload_json FROM sources WHERE source_id = ?", (source_id,)
        ).fetchone()
        return Source.from_dict(_payload(row)) if row else None

    def list_sources(self, *, state: str | None = None) -> list[Source]:
        if state:
            rows = self._connection.execute(
                "SELECT payload_json FROM sources WHERE state = ? ORDER BY source_id", (state,)
            ).fetchall()
        else:
            rows = self._connection.execute(
                "SELECT payload_json FROM sources ORDER BY source_id"
            ).fetchall()
        return [Source.from_dict(_payload(row)) for row in rows]

    def update_source(self, source_id: str, **changes: Any) -> Source:
        allowed = {"name", "url", "state", "use_proxy", "config"}
        unknown = set(changes) - allowed
        if unknown:
            raise ValueError(f"不支持的 Source 更新字段: {', '.join(sorted(unknown))}")
        source = self.get_source(source_id)
        if source is None:
            raise KeyError(f"未知 source_id: {source_id}")
        source = replace(source, **changes, updated_at=utc_now_iso())
        self.save_source(source)
        return self.get_source(source_id)  # type: ignore[return-value]

    def set_source_cursor(self, source_id: str, cursor: str) -> None:
        source = self.get_source(source_id)
        if source is None:
            raise KeyError(f"未知 source_id: {source_id}")
        source.cursor = cursor
        source.updated_at = utc_now_iso()
        with self._lock, self._connection:
            self._connection.execute(
                "UPDATE sources SET cursor = ?, updated_at = ?, payload_json = ? "
                "WHERE source_id = ?",
                (cursor, source.updated_at, _json(source.to_dict()), source_id),
            )

    def save_impression(self, impression: Impression) -> None:
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO impressions(
                    impression_id, position, run_id, item_id, need_id,
                    score_version, shown_at, payload_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(impression_id) DO UPDATE SET
                    position = excluded.position, payload_json = excluded.payload_json
                """,
                (
                    impression.impression_id,
                    impression.position,
                    impression.run_id,
                    impression.item_id,
                    impression.need_id,
                    impression.score_version,
                    impression.shown_at,
                    _json(impression.to_dict()),
                ),
            )
            now = utc_now_iso()
            feedback = Feedback(impression.impression_id, updated_at=now)
            self._connection.execute(
                "INSERT OR IGNORE INTO feedback"
                "(impression_id, grade, saved, note, updated_at, payload_json) "
                "VALUES (?, NULL, 0, '', ?, ?)",
                (impression.impression_id, now, _json(feedback.to_dict())),
            )

    def get_impression(self, impression_id: str) -> Impression | None:
        row = self._connection.execute(
            "SELECT payload_json FROM impressions WHERE impression_id = ?", (impression_id,)
        ).fetchone()
        return Impression.from_dict(_payload(row)) if row else None

    def get_feedback(self, impression_id: str) -> Feedback | None:
        row = self._connection.execute(
            "SELECT payload_json FROM feedback WHERE impression_id = ?", (impression_id,)
        ).fetchone()
        return Feedback.from_dict(_payload(row)) if row else None

    def update_feedback(
        self,
        impression_id: str,
        *,
        grade: Any = _UNSET,
        saved: Any = _UNSET,
        note: Any = _UNSET,
    ) -> Feedback:
        with self._lock, self._connection:
            current = self.get_feedback(impression_id)
            if current is None:
                raise KeyError(f"未知 impression_id: {impression_id}")
            updated = Feedback(
                impression_id=impression_id,
                grade=current.grade if grade is _UNSET else grade,
                saved=current.saved if saved is _UNSET else saved,
                note=current.note if note is _UNSET else note,
                updated_at=utc_now_iso(),
            )
            self._write_feedback(current, updated, "set")
            return updated

    def undo_feedback(self, impression_id: str) -> Feedback:
        with self._lock, self._connection:
            current = self.get_feedback(impression_id)
            if current is None:
                raise KeyError(f"未知 impression_id: {impression_id}")
            row = self._connection.execute(
                "SELECT * FROM feedback_events WHERE impression_id = ? "
                "ORDER BY feedback_event_id DESC LIMIT 1",
                (impression_id,),
            ).fetchone()
            if row is None or row["operation"] != "set":
                raise ValueError("没有可撤销的反馈变更")
            restored = Feedback(
                impression_id=impression_id,
                grade=row["previous_grade"],
                saved=bool(row["previous_saved"]),
                note=row["previous_note"],
                updated_at=utc_now_iso(),
            )
            self._write_feedback(current, restored, "undo")
            return restored

    def _write_feedback(self, current: Feedback, updated: Feedback, operation: str) -> None:
        self._connection.execute(
            "UPDATE feedback SET grade = ?, saved = ?, note = ?, updated_at = ?, payload_json = ? "
            "WHERE impression_id = ?",
            (
                updated.grade,
                int(updated.saved),
                updated.note,
                updated.updated_at,
                _json(updated.to_dict()),
                updated.impression_id,
            ),
        )
        self._connection.execute(
            """
            INSERT INTO feedback_events(
                impression_id, operation, previous_grade, previous_saved, previous_note,
                grade, saved, note, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                updated.impression_id,
                operation,
                current.grade,
                int(current.saved),
                current.note,
                updated.grade,
                int(updated.saved),
                updated.note,
                updated.updated_at,
            ),
        )

    def get_preferences(self) -> dict[str, Any]:
        row = self._connection.execute(
            "SELECT payload_json, updated_at FROM preferences WHERE pref_key = 'default'"
        ).fetchone()
        if row is None:
            return {**DEFAULT_PREFERENCES, "updated_at": None}
        data = _payload(row)
        return {
            "interests": [str(v) for v in data.get("interests", []) if str(v).strip()],
            "exclusions": [str(v) for v in data.get("exclusions", []) if str(v).strip()],
            "compact": bool(data.get("compact", False)),
            "updated_at": row["updated_at"],
        }

    def save_preferences(
        self,
        *,
        interests: Any = _UNSET,
        exclusions: Any = _UNSET,
        compact: Any = _UNSET,
    ) -> dict[str, Any]:
        with self._lock, self._connection:
            current = self.get_preferences()
            updated = {
                "interests": current["interests"] if interests is _UNSET else list(interests),
                "exclusions": current["exclusions"] if exclusions is _UNSET else list(exclusions),
                "compact": current["compact"] if compact is _UNSET else bool(compact),
            }
            now = utc_now_iso()
            self._connection.execute(
                """
                INSERT INTO preferences(pref_key, payload_json, updated_at)
                VALUES ('default', ?, ?)
                ON CONFLICT(pref_key) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    updated_at = excluded.updated_at
                """,
                (_json(updated), now),
            )
            return {**updated, "updated_at": now}

    def _feedback_history(self, impression_id: str) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            """
            SELECT previous_grade, previous_saved, previous_note
            FROM feedback_events
            WHERE impression_id = ?
            ORDER BY feedback_event_id ASC
            """,
            (impression_id,),
        ).fetchall()
        return [
            {
                "grade": row["previous_grade"],
                "saved": bool(row["previous_saved"]),
                "reason": row["previous_note"] or None,
            }
            for row in rows
        ]

    def upsert_impression_for_api(
        self,
        run_id: str,
        item_id: str,
        position: int,
        *,
        need_id: str = "",
        score_version: str = "",
    ) -> dict[str, Any]:
        with self._lock, self._connection:
            row = self._connection.execute(
                "SELECT payload_json FROM impressions WHERE run_id = ? AND item_id = ? LIMIT 1",
                (run_id, item_id),
            ).fetchone()
            if row is not None:
                imp = Impression.from_dict(_payload(row))
            else:
                imp = Impression(
                    impression_id=f"imp-{uuid.uuid4().hex[:12]}",
                    position=max(1, int(position)),
                    run_id=run_id,
                    item_id=item_id,
                    need_id=need_id or "ai-practice",
                    score_version=score_version or "s3.v1",
                    shown_at=utc_now_iso(),
                )
                self.save_impression(imp)
            fb = self.get_feedback(imp.impression_id)
            return {
                "impression_id": imp.impression_id,
                "run_id": imp.run_id,
                "item_id": imp.item_id,
                "position": imp.position,
                "need_id": imp.need_id,
                "score_version": imp.score_version,
                "shown_at": imp.shown_at,
                "grade": fb.grade if fb else None,
                "saved": bool(fb.saved) if fb else False,
                "reason": (fb.note or None) if fb else None,
                "history": self._feedback_history(imp.impression_id),
                "updated_at": fb.updated_at if fb else imp.shown_at,
            }

    def update_feedback_for_api(
        self,
        impression_id: str,
        *,
        grade: Any = _UNSET,
        saved: Any = _UNSET,
        reason: Any = _UNSET,
    ) -> dict[str, Any]:
        with self._lock, self._connection:
            current = self.get_feedback(impression_id)
            if current is None:
                raise KeyError(f"未知 impression_id: {impression_id}")
            previous = {
                "grade": current.grade,
                "saved": bool(current.saved),
                "reason": current.note or None,
            }
            next_grade = current.grade if grade is _UNSET else grade
            next_saved = current.saved if saved is _UNSET else bool(saved)
            next_note = current.note if reason is _UNSET else (reason or "")
            changed = (
                next_grade != current.grade
                or next_saved != current.saved
                or next_note != current.note
            )
            if changed:
                updated = Feedback(
                    impression_id=impression_id,
                    grade=next_grade,
                    saved=next_saved,
                    note=next_note,
                    updated_at=utc_now_iso(),
                )
                self._write_feedback(current, updated, "set")
            else:
                updated = current
            return {
                "impression_id": impression_id,
                "grade": updated.grade,
                "saved": bool(updated.saved),
                "reason": updated.note or None,
                "previous": previous,
                "history": self._feedback_history(impression_id),
                "changed": changed,
            }

    def update_source_for_api(
        self,
        source_id: str,
        *,
        state: Any = _UNSET,
        note: Any = _UNSET,
    ) -> Source:
        with self._lock, self._connection:
            current = self.get_source(source_id)
            if current is None:
                raise KeyError(f"未知 source_id: {source_id}")
            next_config = dict(current.config)
            if note is not _UNSET:
                if note is None:
                    next_config.pop("note", None)
                else:
                    next_config["note"] = str(note)
            next_state = current.state if (state is _UNSET or state is None) else str(state)
            return self.update_source(source_id, state=next_state, config=next_config)

    def migrate_state_json(self, state_path: Path | None) -> dict[str, int]:
        """幂等迁移旧 state.json 中的偏好、信源状态和有效反馈到 SQLite。"""
        stats = {"preferences": 0, "sources": 0, "feedback": 0}
        if state_path is None or not Path(state_path).is_file():
            return stats
        with self._lock:
            marker = self._connection.execute(
                "SELECT 1 FROM preferences WHERE pref_key = 'state_json_migrated'"
            ).fetchone()
            if marker is not None:
                return stats
        try:
            raw = json.loads(Path(state_path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return stats
        if not isinstance(raw, dict):
            return stats
        with self._lock, self._connection:
            has_prefs = self._connection.execute(
                "SELECT 1 FROM preferences WHERE pref_key = 'default'"
            ).fetchone()
            raw_prefs = raw.get("preferences")
            if has_prefs is None and isinstance(raw_prefs, dict):
                interests = [str(v) for v in raw_prefs.get("interests", []) if str(v).strip()]
                exclusions = [str(v) for v in raw_prefs.get("exclusions", []) if str(v).strip()]
                compact = bool(raw_prefs.get("compact", False))
                if interests or exclusions or compact:
                    self.save_preferences(
                        interests=interests, exclusions=exclusions, compact=compact
                    )
                    stats["preferences"] = 1
            raw_sources = raw.get("sources")
            if isinstance(raw_sources, dict):
                for sid, override in raw_sources.items():
                    if not isinstance(override, dict) or self.get_source(str(sid)) is None:
                        continue
                    st = override.get("state")
                    note = override.get("note", _UNSET)
                    if st in {"observing", "core", "removed"} or note is not _UNSET:
                        self.update_source_for_api(
                            str(sid),
                            state=st if st in {"observing", "core", "removed"} else _UNSET,
                            note=note,
                        )
                        stats["sources"] += 1
            raw_imps = raw.get("impressions")
            if isinstance(raw_imps, dict):
                for imp_data in raw_imps.values():
                    if not isinstance(imp_data, dict):
                        continue
                    item_id = str(imp_data.get("item_id") or "")
                    run_id = str(imp_data.get("run_id") or "")
                    grade = imp_data.get("grade")
                    saved = bool(imp_data.get("saved", False))
                    reason = imp_data.get("reason")
                    if not item_id or not run_id or (grade is None and not saved and not reason):
                        continue
                    if self.get_item(item_id) is None:
                        continue
                    rec = self.upsert_impression_for_api(
                        run_id,
                        item_id,
                        int(imp_data.get("position", 1) or 1),
                        need_id=str(imp_data.get("need_id") or ""),
                        score_version=str(imp_data.get("score_version") or ""),
                    )
                    if rec["grade"] is None and not rec["saved"] and not rec["reason"]:
                        self.update_feedback_for_api(
                            rec["impression_id"],
                            grade=grade,
                            saved=saved,
                            reason=reason,
                        )
                        stats["feedback"] += 1
            self._connection.execute(
                """
                INSERT OR REPLACE INTO preferences(pref_key, payload_json, updated_at)
                VALUES ('state_json_migrated', ?, ?)
                """,
                (_json({"source": str(state_path), "stats": stats}), utc_now_iso()),
            )
        return stats

    def list_classic_eligible_items(
        self,
        *,
        min_age_days: int = 30,
        limit: int = 200,
        now: datetime | None = None,
    ) -> list[UnifiedItem]:
        """主动查询发布时间（或采集时间）超过 min_age_days 天的历史候选，供经典回顾筛选。"""
        ref = now or datetime.now(timezone.utc)
        if ref.tzinfo is None:
            ref = ref.replace(tzinfo=timezone.utc)
        cutoff = ref - timedelta(days=max(1, int(min_age_days)))
        rows = self._connection.execute(
            "SELECT payload_json FROM unified_items ORDER BY collected_at DESC"
        ).fetchall()
        eligible: list[tuple[datetime, UnifiedItem]] = []
        for row in rows:
            try:
                item = UnifiedItem.from_dict(_payload(row))
            except Exception:
                continue
            stamp_raw = item.published_at or item.collected_at
            if not stamp_raw:
                continue
            try:
                dt = datetime.fromisoformat(stamp_raw.replace("Z", "+00:00"))
                if dt.tzinfo is None:
                    dt = dt.replace(tzinfo=timezone.utc)
            except ValueError:
                continue
            if dt <= cutoff:
                eligible.append((dt, item))
        eligible.sort(key=lambda pair: pair[0], reverse=True)
        return [item for _, item in eligible[:limit]]

    def save_run_metrics(self, run_id: str, metrics: dict[str, Any]) -> None:
        now = utc_now_iso()
        payload = {**metrics, "run_id": run_id, "recorded_at": now}
        with self._lock, self._connection:
            self._connection.execute(
                """
                INSERT INTO run_metrics(run_id, payload_json, created_at)
                VALUES (?, ?, ?)
                ON CONFLICT(run_id) DO UPDATE SET
                    payload_json = excluded.payload_json,
                    created_at = excluded.created_at
                """,
                (run_id, _json(payload), now),
            )

    def get_run_metrics(self, run_id: str | None = None) -> dict[str, Any] | None:
        if run_id is None:
            row = self._connection.execute(
                """
                SELECT rm.payload_json
                FROM run_metrics rm
                JOIN runs r ON r.run_id = rm.run_id
                ORDER BY r.started_at DESC, r.rowid DESC
                LIMIT 1
                """
            ).fetchone()
        else:
            row = self._connection.execute(
                "SELECT payload_json FROM run_metrics WHERE run_id = ?",
                (run_id,),
            ).fetchone()
        return _payload(row) if row else None

    def list_run_metrics(self, *, limit: int = 14) -> list[dict[str, Any]]:
        rows = self._connection.execute(
            """
            SELECT rm.payload_json
            FROM run_metrics rm
            JOIN runs r ON r.run_id = rm.run_id
            ORDER BY r.started_at DESC, r.rowid DESC
            LIMIT ?
            """,
            (max(1, int(limit)),),
        ).fetchall()
        return [_payload(row) for row in rows]

    def get_previous_recommended_items(self, before_run_id: str) -> dict[str, str]:
        """返回当前运行之前最近一次已完成运行的推荐条目 {item_id: collected_at}。"""
        cur = self._connection.execute(
            "SELECT rowid FROM runs WHERE run_id = ?", (before_run_id,)
        ).fetchone()
        if cur is None:
            return {}
        prev = self._connection.execute(
            """
            SELECT run_id FROM runs
            WHERE rowid < ? AND status IN ('ok', 'partial')
            ORDER BY started_at DESC, rowid DESC
            LIMIT 1
            """,
            (int(cur["rowid"]),),
        ).fetchone()
        if prev is None:
            return {}
        rows = self._connection.execute(
            """
            SELECT c.item_id, u.collected_at
            FROM candidates c
            JOIN unified_items u ON u.item_id = c.item_id
            WHERE c.run_id = ? AND c.stage IN ('main', 'explore', 'classic')
            """,
            (str(prev["run_id"]),),
        ).fetchall()
        return {str(row["item_id"]): str(row["collected_at"] or "") for row in rows}

    def compute_feedback_metrics(self) -> dict[str, Any]:
        """实时汇总 SQLite 中的有效反馈数、正向反馈率与评价覆盖率。"""
        fb_row = self._connection.execute(
            """
            SELECT
                SUM(CASE WHEN grade IS NOT NULL OR saved = 1 THEN 1 ELSE 0 END) AS effective_cnt,
                SUM(CASE WHEN grade IS NOT NULL THEN 1 ELSE 0 END) AS rated_cnt,
                SUM(CASE WHEN grade IN ('A', 'B') THEN 1 ELSE 0 END) AS positive_cnt
            FROM feedback
            """
        ).fetchone()
        effective_cnt = int(fb_row["effective_cnt"] or 0) if fb_row else 0
        rated_cnt = int(fb_row["rated_cnt"] or 0) if fb_row else 0
        positive_cnt = int(fb_row["positive_cnt"] or 0) if fb_row else 0

        cov_row = self._connection.execute(
            """
            SELECT
                COUNT(DISTINCT i.item_id) AS shown_items,
                COUNT(DISTINCT CASE WHEN f.grade IS NOT NULL THEN i.item_id END) AS rated_items
            FROM impressions i
            LEFT JOIN feedback f ON f.impression_id = i.impression_id
            """
        ).fetchone()
        shown_items = int(cov_row["shown_items"] or 0) if cov_row else 0
        rated_items = int(cov_row["rated_items"] or 0) if cov_row else 0

        return {
            "effective_feedback_count": effective_cnt,
            "rated_feedback_count": rated_cnt,
            "positive_feedback_count": positive_cnt,
            "positive_feedback_rate": round(positive_cnt / rated_cnt, 4) if rated_cnt else 0.0,
            "shown_item_count": shown_items,
            "rated_item_count": rated_items,
            "rating_coverage_rate": round(rated_items / shown_items, 4) if shown_items else 0.0,
        }

    def get_metrics_overview(self, *, limit: int = 14) -> dict[str, Any]:
        runs = self.list_run_metrics(limit=limit)
        feedback = self.compute_feedback_metrics()
        latest = dict(runs[0]) if runs else None
        if latest is not None:
            latest.update(feedback)
        return {
            "latest": latest,
            "feedback": feedback,
            "runs": runs,
            "run_count": len(runs),
        }

    def get_feed(self, run_id: str | None = None, *, view: str = "today") -> dict[str, Any]:
        if view not in {"today", "classic", "archive"}:
            raise ValueError("feed.view 仅允许 today/classic/archive")
        if run_id is None:
            row = self._connection.execute(
                "SELECT run_id FROM runs ORDER BY started_at DESC, rowid DESC LIMIT 1"
            ).fetchone()
            run_id = row["run_id"] if row else ""
        if view == "archive":
            rows = self._connection.execute(
                """
                SELECT item_id
                FROM unified_items
                ORDER BY collected_at DESC, item_id ASC
                LIMIT 300
                """
            ).fetchall()
            records = []
            for row in rows:
                item_id = row["item_id"]
                item = self.get_item(item_id)
                if item is None:
                    continue
                cand_row = self._connection.execute(
                    """
                    SELECT payload_json FROM candidates
                    WHERE item_id = ?
                    ORDER BY candidate_id DESC
                    LIMIT 1
                    """,
                    (item_id,),
                ).fetchone()
                if cand_row is not None:
                    candidate_dict = _payload(cand_row)
                    if candidate_dict.get("stage") == "rejected":
                        continue
                    if candidate_dict.get("stage") not in {"main", "explore", "classic"}:
                        candidate_dict = {**candidate_dict, "stage": "main"}
                else:
                    candidate_dict = {
                        "run_id": run_id or "archive",
                        "item_id": item_id,
                        "stage": "main",
                        "reason": item.summary or item.title,
                        "why": item.summary or item.title,
                    }
                analysis = self.get_analysis(item_id)
                records.append(
                    {
                        "item": item.to_dict(),
                        "analysis": analysis.to_dict() if analysis else None,
                        "candidate": candidate_dict,
                    }
                )
            records.sort(
                key=lambda rec: (
                    str(rec["item"].get("published_at") or rec["item"].get("collected_at") or ""),
                    str(rec["item"].get("item_id") or ""),
                ),
                reverse=True,
            )
            return {
                "run_id": run_id or "archive",
                "items": records,
                "failures": [],
            }
        if not run_id:
            return {"run_id": "", "items": [], "failures": []}
        stages = {"classic"} if view == "classic" else {"main", "explore"}
        candidates = self.list_candidates(run_id, stages=stages)
        candidates.sort(
            key=lambda candidate: (
                candidate.rank_position is None,
                candidate.rank_position if candidate.rank_position is not None else 0,
                candidate.score is None,
                -(candidate.score or 0),
                candidate.item_id,
            )
        )
        records = []
        for candidate in candidates:
            item = self.get_item(candidate.item_id)
            if item is None:
                continue
            analysis = self.get_analysis(candidate.item_id)
            records.append(
                {
                    "item": item.to_dict(),
                    "analysis": analysis.to_dict() if analysis else None,
                    "candidate": candidate.to_dict(),
                }
            )
        return {
            "run_id": run_id,
            "items": records,
            "failures": [
                attempt.to_dict() for attempt in self.list_attempts(run_id, status="error")
            ],
        }

    def commit_run(
        self,
        run_id: str,
        daily_path: str | Path,
        *,
        day: str | None = None,
        rss_window: dict[str, str] | None = None,
        status: str = "ok",
    ) -> Path:
        self.finish_run(run_id, status)
        return self.export_daily(run_id, daily_path, day=day, rss_window=rss_window)

    def export_daily(
        self,
        run_id: str,
        daily_path: str | Path,
        *,
        day: str | None = None,
        rss_window: dict[str, str] | None = None,
    ) -> Path:
        run = self._connection.execute("SELECT * FROM runs WHERE run_id = ?", (run_id,)).fetchone()
        if run is None:
            raise KeyError(f"未知 run_id: {run_id}")
        selected = self.list_candidates(run_id, stages={"main", "explore", "classic"})
        selected.sort(
            key=lambda candidate: (
                candidate.rank_position is None,
                candidate.rank_position if candidate.rank_position is not None else 0,
                -(candidate.score or 0),
                candidate.item_id,
            )
        )
        repositories = []
        grouped: dict[str, dict[str, Any]] = {}
        scanned: dict[str, int] = {}
        shortlisted: dict[str, int] = {}
        for candidate in self.list_candidates(run_id):
            item = self.get_item(candidate.item_id)
            if item is None or item.content_type == "repo":
                continue
            channel_id = str(item.metadata.get("channel_id") or item.source_id)
            scanned[channel_id] = scanned.get(channel_id, 0) + 1
            if candidate.stage != "rejected":
                shortlisted[channel_id] = shortlisted.get(channel_id, 0) + 1
        for candidate in selected:
            item = self.get_item(candidate.item_id)
            if item is None:
                continue
            if item.content_type == "repo":
                repositories.append(item_to_repository_dict(item, candidate))
                continue
            channel_id = str(item.metadata.get("channel_id") or item.source_id)
            channel = grouped.setdefault(
                channel_id,
                {
                    "title": item.source_name,
                    "items": [],
                    "scanned_count": scanned.get(channel_id, 0),
                    "llm_candidate_count": shortlisted.get(channel_id, 0),
                    "errors": {},
                },
            )
            channel["items"].append(item_to_rss_item_dict(item, candidate))
        failures = self.list_attempts(run_id, status="error")
        for failure in failures:
            if failure.source_id in grouped:
                grouped[failure.source_id]["errors"][failure.source_id] = failure.reason
        payload = {
            "date": day or run["started_at"][:10],
            "rss_window": rss_window or {},
            "repositories": repositories,
            "rss_channels": grouped,
            "schema_version": SCHEMA_VERSION,
            "run_id": run_id,
            "failures": [attempt.to_dict() for attempt in failures],
        }
        path = Path(daily_path)
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary_name = ""
        try:
            with tempfile.NamedTemporaryFile(
                mode="w",
                encoding="utf-8",
                dir=path.parent,
                prefix=f".{path.name}.",
                suffix=".tmp",
                delete=False,
            ) as temporary:
                temporary_name = temporary.name
                json.dump(payload, temporary, ensure_ascii=False, indent=2)
                temporary.write("\n")
                temporary.flush()
                os.fsync(temporary.fileno())
            os.replace(temporary_name, path)
        finally:
            if temporary_name and os.path.exists(temporary_name):
                os.unlink(temporary_name)
        return path

    def cleanup(self, *, retention_days: int = 30, now: datetime | None = None) -> int:
        if retention_days < 1:
            raise ValueError("retention_days 必须大于 0")
        now = now or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ValueError("now 必须包含时区")
        cutoff = (now - timedelta(days=retention_days)).isoformat()
        deleted = 0
        with self._lock, self._connection:
            statements = [
                (
                    "DELETE FROM feedback_events WHERE julianday(created_at) < julianday(?)",
                    (cutoff,),
                ),
                (
                    "DELETE FROM feedback WHERE saved = 0 "
                    "AND julianday(updated_at) < julianday(?)",
                    (cutoff,),
                ),
                (
                    "DELETE FROM impressions WHERE julianday(shown_at) < julianday(?) "
                    "AND NOT EXISTS (SELECT 1 FROM feedback f "
                    "WHERE f.impression_id = impressions.impression_id AND f.saved = 1)",
                    (cutoff,),
                ),
                ("DELETE FROM runs WHERE julianday(started_at) < julianday(?)", (cutoff,)),
                (
                    "DELETE FROM fetch_attempts WHERE julianday(attempted_at) < julianday(?)",
                    (cutoff,),
                ),
                (
                    "DELETE FROM candidate_events WHERE julianday(created_at) < julianday(?)",
                    (cutoff,),
                ),
                (
                    "DELETE FROM analyses WHERE julianday(analyzed_at) < julianday(?) "
                    "AND NOT EXISTS (SELECT 1 FROM impressions i JOIN feedback f "
                    "ON f.impression_id = i.impression_id "
                    "WHERE i.item_id = analyses.item_id AND f.saved = 1)",
                    (cutoff,),
                ),
                (
                    "DELETE FROM unified_items WHERE julianday(collected_at) < julianday(?) "
                    "AND NOT EXISTS (SELECT 1 FROM candidates c "
                    "WHERE c.item_id = unified_items.item_id) "
                    "AND NOT EXISTS (SELECT 1 FROM impressions i "
                    "WHERE i.item_id = unified_items.item_id)",
                    (cutoff,),
                ),
            ]
            for statement, parameters in statements:
                cursor = self._connection.execute(statement, parameters)
                deleted += max(cursor.rowcount, 0)
        return deleted


def _json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def _payload(row: sqlite3.Row) -> dict[str, Any]:
    return json.loads(row["payload_json"])
