"""零依赖本地 ``.env`` 加载器（支持 UTF-8 BOM、引号、注释与不覆盖已有环境变量）。"""

from __future__ import annotations

import os
from pathlib import Path


def _parse_value(raw: str) -> str:
    value = raw.strip()
    if not value:
        return ""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
        quote = value[0]
        inner = value[1:-1]
        if quote == '"':
            inner = (
                inner.replace(r"\n", "\n")
                .replace(r"\r", "\r")
                .replace(r"\t", "\t")
                .replace(r"\"", '"')
            )
        return inner
    # 未加引号时支持行尾 ` # 注释`
    for idx, ch in enumerate(value):
        if ch == "#" and idx > 0 and value[idx - 1].isspace():
            return value[:idx].rstrip()
    return value


def parse_dotenv(text: str) -> dict[str, str]:
    """解析 ``.env`` 文本为键值对。"""
    parsed: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export ") and len(line) > 7:
            line = line[7:].strip()
        if "=" not in line:
            continue
        key, raw_value = line.split("=", 1)
        key = key.strip()
        if not key or not (key[0].isalpha() or key[0] == "_"):
            continue
        parsed[key] = _parse_value(raw_value)
    return parsed


def load_dotenv(
    path: str | Path | None = None,
    *,
    override: bool = False,
) -> dict[str, str]:
    """读取本地 ``.env`` 文件并注入 ``os.environ``。

    默认不覆盖已存在的非空环境变量，确保命令行 ``set`` 或显式参数优先。
    文件不存在时静默返回空字典。
    """
    env_path = Path(path) if path is not None else Path.cwd() / ".env"
    if not env_path.is_file():
        return {}
    text = env_path.read_text(encoding="utf-8-sig")
    values = parse_dotenv(text)
    loaded: dict[str, str] = {}
    for key, value in values.items():
        if not override and os.environ.get(key):
            continue
        if value == "" and not override and key in os.environ:
            continue
        os.environ[key] = value
        loaded[key] = value
    return loaded


__all__ = ["load_dotenv", "parse_dotenv"]
