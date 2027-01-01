"""SQLite ``FeedProvider`` 适配层（将 ``RadarDatabase`` 接到 ``/api/radar/v1``）。

- ``SqliteFeedProvider`` 实现 ``web_service.FeedProvider`` 协议，响应显式标注 ``simulated=False``。
- ``create_sqlite_radar_router`` 挂载 ``/api/radar/v1``，复用 ``web_service.create_radar_router``，
  保持路由契约完全一致，不修改前端静态资源。
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

from fastapi import APIRouter

from .candidates import Source
from .database import RadarDatabase
from .web_service import FeedUnavailable, create_radar_router

DEFAULT_DB_PATH = Path("data") / "radar.db"


def resolve_db_path() -> Path:
    configured = os.getenv("RADAR_DB_PATH", "").strip()
    return Path(configured) if configured else DEFAULT_DB_PATH


def _source_to_api_dict(source: Source) -> dict[str, Any]:
    state = source.state if source.state in {"core", "observing", "removed"} else "observing"
    return {
        "source_id": source.source_id,
        "name": source.name,
        "platform": source.platform,
        "url": source.url,
        "state": state,
        "discovered_via": str(source.config.get("discovered_via", "")),
        "samples_checked": int(source.config.get("samples_checked", 0)),
        "added_at": source.created_at,
    }


class SqliteFeedProvider:
    """读取 ``RadarDatabase`` 的 ``FeedProvider``，响应永远标注 ``simulated=False``。"""

    simulated = False

    def __init__(
        self,
        db: RadarDatabase,
        *,
        run_id: str | None = None,
        daily_path: Path | None = None,
    ) -> None:
        self.db = db
        self.run_id = run_id
        self.daily_path = daily_path or (
            Path(db.path).parent / "daily.json"
            if db.path != ":memory:"
            else Path("data/daily.json")
        )

    def feed(self, view: str) -> dict[str, Any]:
        try:
            data = self.db.get_feed(self.run_id, view=view)
        except Exception as exc:
            raise FeedUnavailable(f"SQLite 读取 feed 失败: {exc}") from exc
        data.setdefault("items", [])
        data.setdefault("failures", [])
        data["simulated"] = False
        return data

    def sources(self) -> list[dict[str, Any]]:
        result = []
        for source in self.db.list_sources():
            row = _source_to_api_dict(source)
            if "note" in source.config:
                row["note"] = source.config["note"]
            row["updated_at"] = source.updated_at
            result.append(row)
        return result


def create_sqlite_radar_router(
    db: RadarDatabase | None = None,
    *,
    run_id: str | None = None,
    state_path: Path | None = None,
    daily_path: Path | None = None,
) -> APIRouter:
    from .web_service import resolve_state_path

    database = db or RadarDatabase(resolve_db_path())
    migration_source = state_path if state_path is not None else resolve_state_path()
    database.migrate_state_json(migration_source)
    provider = SqliteFeedProvider(database, run_id=run_id, daily_path=daily_path)
    return create_radar_router(provider=provider, state_path=state_path)


__all__ = [
    "DEFAULT_DB_PATH",
    "SqliteFeedProvider",
    "create_sqlite_radar_router",
    "resolve_db_path",
]
