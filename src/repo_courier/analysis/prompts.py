"""AI-02 Prompt 骨架：批量粗筛与证据精析的消息构造。

只传必要偏好标签（兴趣主题）与公开材料（标题 / 摘要 / 正文 / 公开 URL），
不传私密档案。中文提炼保留原术语与出处。Prompt 版本常量供缓存键使用，任何
措辞或输出契约变化都应 bump 版本。
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

# Prompt 版本号：改动输出契约或措辞时递增，触发缓存失效。
SCREEN_PROMPT_VERSION = "screen.v1"
DEEP_PROMPT_VERSION = "deep.v1"

# 六维评分键（与 defaults.json weights 对齐），随 Prompt 契约下发给模型。
_DIMENSION_KEYS = (
    "long_term",
    "evidence",
    "novelty",
    "utility_or_inspiration",
    "format",
    "temporary",
)

DEFAULT_PROFILE_TAGS = ("agent", "llm", "mcp", "ai")


def _public_item_view(item: Mapping[str, Any]) -> dict[str, Any]:
    """只取公开字段，避免把元数据中的私密内容透传给模型。"""
    return {
        "item_id": item.get("item_id", ""),
        "title": item.get("title", ""),
        "content": item.get("content", "") or item.get("summary", ""),
        "content_type": item.get("content_type", ""),
        "content_status": item.get("content_status", ""),
        "url": item.get("url", ""),
        "source_name": item.get("source_name", ""),
        "author": item.get("author", ""),
        "published_at": item.get("published_at"),
    }


def build_screen_messages(
    batch: list[Mapping[str, Any]],
    profile_tags: list[str] | None = None,
    *,
    output_language: str = "zh",
) -> list[dict[str, str]]:
    """构造一批（默认 10 条）粗筛请求。

    要求模型仅就给定材料做克制的判断，逐条返回 topics/kind/claim/evidence/
    unknowns/六维分；无依据必须置空并在 unknowns 注明，禁止臆造。
    """
    tags = profile_tags or list(DEFAULT_PROFILE_TAGS)
    language_rule = (
        "Use concise English; keep original technical terms."
        if output_language == "en"
        else "用简洁中文提炼，保留原文术语与出处。"
    )
    system = (
        "你是情报筛选分析器。只依据给定公开材料做克制判断，不得臆造。"
        f"{language_rule}"
        "证据来源 basis 只取 official/firsthand/independent/secondary/unverified/unknown。"
        "无依据结论一律置空并在 unknowns 说明；未证实线索标 unverified。"
    )
    user = (
        "关注主题标签："
        + "、".join(tags)
        + "\n"
        + "对下面每条 item 输出 JSON 对象（键为 item_id），每项含字段："
        "topics(字符串数组)、kind(取 content_type)、claim(一句话结论，无依据为空串)、"
        "evidence([{url,locator,basis}])、unknowns(字符串数组)、"
        "dimensions(六维 0-3 整数，未知为 null：long_term/evidence/novelty/"
        "utility_or_inspiration/format/temporary)。\n"
        + json.dumps([_public_item_view(item) for item in batch], ensure_ascii=False)
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def build_deep_messages(
    item: Mapping[str, Any],
    profile_tags: list[str] | None = None,
    *,
    output_language: str = "zh",
) -> list[dict[str, str]]:
    """构造单条证据精析请求：聚焦依据、出处与未知项。"""
    tags = profile_tags or list(DEFAULT_PROFILE_TAGS)
    language_rule = (
        "Use concise English; keep original technical terms."
        if output_language == "en"
        else "用简洁中文提炼，保留原文术语与出处。"
    )
    system = (
        "你是证据精析分析器。对单条材料做更细的依据审查，不得臆造。"
        f"{language_rule}"
        "basis 只取 official/firsthand/independent/secondary/unverified/unknown。"
        "claim 只陈述可被材料支撑的结论；无法支撑则置空并在 unknowns 说明。"
    )
    user = (
        "关注主题标签："
        + "、".join(tags)
        + "\n单条材料："
        + json.dumps(_public_item_view(item), ensure_ascii=False)
        + "\n输出 JSON 对象：topics/kind/claim/evidence([{url,locator,basis}])/"
        "unknowns/dimensions("
        + "/".join(_DIMENSION_KEYS)
        + " 六维 0-3 整数，未知 null)。"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]