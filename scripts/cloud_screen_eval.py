#!/usr/bin/env python3
"""使用现有 .env 中的云端模型 API 对同一批脱敏候选集执行阶段一初筛，用于同批 A/B 实测对比。

输出格式严格对齐 ``repo_courier.dcu_inference`` 与 ``repo_courier.dcu_benchmark`` 契约，
记录每条真实耗时（``latency_ms``）与真实 Token 消耗（``input_tokens`` / ``output_tokens``）。
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path
from typing import Any

from repo_courier.env_loader import load_dotenv
from repo_courier.llm_client import LlmError
from repo_courier.radar_runner import build_model_client_from_env

PROMPT_VERSION = "cloud.screen.v1"

SYSTEM_PROMPT = (
    "你是情报雷达的第一阶段 AI 初筛助手。"
    "你的任务是阅读一条公开技术/AI 情报，判断是否值得进入第二阶段云端精析，并给出结构化六维评分。\n"
    "请严格只输出一个 JSON 对象，不要输出 Markdown 代码块、解释或多余文本。\n"
    "字段要求：\n"
    '- "keep": boolean（高信息密度、实用工程实践或一手研究为 true；'
    "水帖、求问、广告或无关闲聊为 false）\n"
    '- "topics": string 数组（1-3 个简短中文主题标签）\n'
    '- "claim": string（一句话概括核心内容，不超过 60 字）\n'
    '- "reason": string（一句话说明保留或过滤理由，不超过 50 字）\n'
    '- "dimensions": 对象，包含 6 个 0-3 整数：'
    '{"long_term":0-3,"evidence":0-3,"novelty":0-3,'
    '"utility_or_inspiration":0-3,"format":0-3,"temporary":0-3}\n'
    "注意：当 keep=false 时，long_term 与 utility_or_inspiration 必须为 0。"
)


def _build_user_prompt(item: dict[str, Any]) -> str:
    title = str(item.get("title") or "").strip()
    source_name = str(item.get("source_name") or item.get("source_id") or "").strip()
    content_status = str(item.get("content_status") or "").strip()
    summary = str(item.get("summary") or "").strip()[:500]
    content = str(item.get("content") or "").strip()[:1400]
    body = content or summary or "(仅标题)"
    return (
        f"item_id: {item.get('item_id', '')}\n"
        f"来源: {source_name} ({item.get('source_platform', '')})\n"
        f"完整度: {content_status}\n"
        f"标题: {title}\n"
        f"正文/摘要:\n{body}\n"
        "请直接输出 JSON："
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="使用当前 .env 配置的云端 API 运行同批阶段一初筛（用于 A/B 实测对比）"
    )
    parser.add_argument("--input", required=True, help="候选集 JSONL（如 candidates_30.jsonl）")
    parser.add_argument("--output", required=True, help="输出云端初筛结果 JSONL")
    parser.add_argument("--summary-out", help="可选：输出实测统计摘要 JSON")
    parser.add_argument("--env-file", help="可选 .env 文件路径")
    args = parser.parse_args(argv)

    load_dotenv(args.env_file)
    client, model_name = build_model_client_from_env()
    if client is None or not model_name:
        print("错误：未在 .env 或环境变量中找到云端模型配置（REPO_LLM_API_KEY / REPO_LLM_MODEL）")
        return 1

    items = [
        json.loads(line)
        for line in Path(args.input).read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    valid_count = 0
    kept_count = 0
    error_count = 0
    total_in = 0
    total_out = 0
    t_all = time.monotonic()

    try:
        with out_path.open("w", encoding="utf-8", newline="\n") as fh:
            for idx, item in enumerate(items, start=1):
                item_id = str(item.get("item_id") or "")
                messages = [
                    {"role": "system", "content": SYSTEM_PROMPT},
                    {"role": "user", "content": _build_user_prompt(item)},
                ]
                t0 = time.monotonic()
                try:
                    res = client.chat_json(messages, purpose="screen")
                    latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
                    data = res.data if isinstance(res.data, dict) else None
                    in_tok = res.request_tokens
                    out_tok = res.response_tokens
                    if in_tok:
                        total_in += in_tok
                    if out_tok:
                        total_out += out_tok
                    if data is not None:
                        valid_count += 1
                        if data.get("keep") is True:
                            kept_count += 1
                        record: dict[str, Any] = {
                            "item_id": item_id,
                            "status": "ok",
                            "model": model_name,
                            "prompt_version": PROMPT_VERSION,
                            "keep": data.get("keep"),
                            "topics": data.get("topics") or [],
                            "claim": data.get("claim") or "",
                            "reason": data.get("reason") or "",
                            "dimensions": data.get("dimensions") or {},
                            "latency_ms": latency_ms,
                            "input_tokens": in_tok,
                            "output_tokens": out_tok,
                        }
                    else:
                        error_count += 1
                        record = {
                            "item_id": item_id,
                            "status": "error",
                            "model": model_name,
                            "prompt_version": PROMPT_VERSION,
                            "error": "non_dict_json",
                            "latency_ms": latency_ms,
                            "input_tokens": in_tok,
                            "output_tokens": out_tok,
                        }
                except LlmError as exc:
                    latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
                    error_count += 1
                    record = {
                        "item_id": item_id,
                        "status": "error",
                        "model": model_name,
                        "prompt_version": PROMPT_VERSION,
                        "error": f"{exc.kind}: {exc.message}",
                        "latency_ms": latency_ms,
                    }
                fh.write(json.dumps(record, ensure_ascii=False) + "\n")
                fh.flush()
                print(
                    f"[{idx}/{len(items)}] item_id={item_id} status={record['status']} "
                    f"keep={record.get('keep')} latency={latency_ms}ms",
                    flush=True,
                )
    finally:
        client.close()

    summary = {
        "mode": "cloud_api",
        "model": model_name,
        "prompt_version": PROMPT_VERSION,
        "sample_size": len(items),
        "valid_json_count": valid_count,
        "error_count": error_count,
        "kept_count": kept_count,
        "total_wall_seconds": round(time.monotonic() - t_all, 2),
        "total_input_tokens": total_in,
        "total_output_tokens": total_out,
        "output_path": str(out_path),
    }
    if args.summary_out:
        Path(args.summary_out).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    sys.exit(main())
