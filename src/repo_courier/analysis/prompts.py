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
SCREEN_PROMPT_VERSION = "screen.v2"
DEEP_PROMPT_VERSION = "deep.v2"

# 六维评分键（与 defaults.json weights 对齐），随 Prompt 契约下发给模型。
_DIMENSION_KEYS = (
    "long_term",
    "evidence",
    "novelty",
    "utility_or_inspiration",
    "format",
    "temporary",
)

DEFAULT_PROFILE_TAGS = ("AI 实用玩法", "AI 编程与 Agent", "开源工具", "前沿模型动态")


def _public_item_view(item: Mapping[str, Any], *, max_chars: int = 2000) -> dict[str, Any]:
    """只取公开字段，避免把元数据中的私密内容透传给模型。"""
    raw_content = str(item.get("content", "") or item.get("summary", ""))
    return {
        "item_id": item.get("item_id", ""),
        "title": item.get("title", ""),
        "content": raw_content[:max_chars],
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

    要求模型严格过滤灌水/无干货帖，对有价值内容用直白中文概括项目/帖子定位与简要介绍。
    """
    tags = profile_tags or list(DEFAULT_PROFILE_TAGS)
    language_rule = (
        "Use concise English; keep original technical terms."
        if output_language == "en"
        else "全程用通俗直白的中文输出，保留必要专有名词，禁止直接照抄英文简介。"
    )
    system = (
        "你是个人 AI 情报雷达主编兼严格筛选器。只依据给定公开材料判断，不得臆造。"
        f"{language_rule}"
        "严格过滤无实用价值的水帖：纯吐槽、账号封禁/找回求助、纯伸手提问无解法、"
        "薅羊毛/额度抱怨、与 AI 或软件工程无关的日常水帖，必须将 long_term 与 "
        "utility_or_inspiration 均评为 0 分，并在 unknowns 注明“低价值水帖/无实用干货”。"
        "证据来源 basis 只取 official/firsthand/independent/secondary/unverified/unknown："
        "仅厂商官方公告/版本发布标 official；GitHub 开源仓库 README 与个人博客实测标 firsthand；"
        "社区讨论/早期传闻/尚未验证的新玩法标 unverified 或 secondary。"
    )
    user = (
        "关注主题标签："
        + "、".join(tags)
        + "\n"
        + "对下面每条 item 输出 JSON 对象（键为 item_id），每项含字段：\n"
        "- topics(1-3个简短中文主题词数组)\n"
        "- kind(取 content_type)\n"
        "- claim(一句直白中文概括：30-60字，说清这个项目/帖子是干什么的、"
        "解决什么问题或给出了什么实用玩法；若材料仅有无信息标题则置空)\n"
        "- brief(中文结构化导读：短文用2-3句讲清核心功能/实用做法与适用场景；"
        "若原文较长或包含多个要点，请用换行拆成2-4个【模块名】重点介绍，"
        "如【核心观点】【实测/案例】【关键结论】，禁止只用一句话敷衍带过)\n"
        "- evidence([{url,locator,basis}])\n"
        "- unknowns(字符串数组，记录局限或未知项)\n"
        "- dimensions(六维 0-3 整数，未知为 null：long_term/evidence/novelty/"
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
    """构造单条证据精析请求：聚焦中文定位概括、核心亮点、评论区实用结论与局限。"""
    tags = profile_tags or list(DEFAULT_PROFILE_TAGS)
    language_rule = (
        "Use concise English; keep original technical terms."
        if output_language == "en"
        else "全程用通俗直白的中文输出，保留必要专有名词，禁止堆砌英文原文。"
    )
    system = (
        "你是个人 AI 情报雷达深度编辑。对单条材料提炼清晰可读的中文导读，不得臆造。"
        f"{language_rule}"
        "如果该帖属于纯吐槽、账号封禁求助或无实际干货的水帖，必须将 long_term 与 "
        "utility_or_inspiration 均评为 0 分并在 unknowns 说明。"
        "basis 只取 official/firsthand/independent/secondary/unverified/unknown："
        "仅厂商官方公告/版本发布标 official；GitHub 开源仓库与个人博客实测标 firsthand；"
        "早期前沿线索/未完全验证的社区动向标 unverified。"
    )
    user = (
        "关注主题标签："
        + "、".join(tags)
        + "\n单条材料："
        + json.dumps(_public_item_view(item, max_chars=6000), ensure_ascii=False)
        + "\n输出 JSON 对象：\n"
        "- topics(1-3个简短中文主题词)\n"
        "- kind(取 content_type)\n"
        "- claim(一句直白中文概括：30-60字，一眼看懂这个项目/帖子是干什么的)\n"
        "- brief(中文重点导读：短文用3-4句说明核心作用、实用玩法或高赞回复里的有效解法；"
        "针对长文、深度模型评测或长教程，必须用换行拆成3-5个清晰模块重点介绍，"
        "每段以【模块名】开头，如【核心观点】【实测与案例】【玩法/技术拆解】【关键结论与启发】，"
        "每个模块2-3句讲透重点，禁止只用一两句话草率带过)\n"
        "- evidence([{url,locator,basis}])\n"
        "- unknowns(局限、前提条件或待核实项)\n"
        "- dimensions("
        + "/".join(_DIMENSION_KEYS)
        + " 六维 0-3 整数，未知 null)。"
    )
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]