"""AI-02 缓存：按内容版本 + 模型 + Prompt 版本（含画像版本）做缓存键。

使用进程内 ``dict`` 作为默认后端；键设计成可被外部持久化后端（SQLite）复用，
避免把缓存与具体模型请求的生命周期耦合。
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from typing import Any

# 参与内容版本计算的字段（按优先级拼接；缺失项跳过）
_CONTENT_FIELDS = ("content", "summary", "title", "url")


def content_version_of(item: Mapping[str, Any]) -> str:
    """返回条目的稳定内容版本：对内容相关字段做短哈希。

    内容变化会导致版本变化；``title_only`` 条目无正文，版本主要来自标题与 URL。
    """
    material = "\x1f".join(str(item.get(field) or "") for field in _CONTENT_FIELDS)
    digest = hashlib.sha256(material.encode("utf-8")).hexdigest()
    return digest[:16]


def make_cache_key(
    *,
    item_id: str,
    content_version: str,
    model: str,
    prompt_version: str,
    profile_version: str | None = None,
) -> str:
    """组合缓存键：内容 + 模型 + Prompt 版本（+ 画像版本）。

    个人匹配（画像）参与时追加 ``profile_version``，画像变化使键失效。
    """
    parts = [item_id, content_version, model, prompt_version]
    if profile_version is not None and profile_version != "":
        parts.append(profile_version)
    return "\x1f".join(parts)


class AnalysisCache:
    """进程内简单缓存：``get`` / ``set`` / ``has`` 均摊 O(1)。"""

    def __init__(self) -> None:
        self._store: dict[str, Any] = {}

    def get(self, key: str) -> Any | None:
        return self._store.get(key)

    def has(self, key: str) -> bool:
        return key in self._store

    def set(self, key: str, value: Any) -> None:
        self._store[key] = value

    def __len__(self) -> int:
        return len(self._store)