#!/usr/bin/env python3
"""海光 BW DCU 64GB 独立推理脚本：运行 Qwen3.5-4B 执行情报雷达第一阶段 AI 初筛。

零外部仓库依赖，可直接拷贝至海光超算节点运行。支持两种后端：
1. ``--mode vllm``（推荐）：调用本机已启动的 vLLM / OpenAI 兼容服务；
2. ``--mode transformers``：直接使用 PyTorch(ROCm/DTK) + Transformers 加载本地模型权重。

输出严格对齐 ``repo_courier.dcu_inference`` 校验契约的 JSONL 文件，
每条记录包含真实推理耗时（``latency_ms``）与 Token 计数（``input_tokens``/``output_tokens``）。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any
from urllib.parse import urlunsplit

PROMPT_VERSION = "dcu.screen.v1"

SYSTEM_PROMPT = (
    "你是情报雷达的第一阶段 AI 初筛助手。"
    "你的任务是阅读一条公开技术/AI 情报，判断是否值得进入第二阶段云端精析，并给出结构化六维评分。\n"
    "请严格只输出一个 JSON 对象，不要输出 Markdown 代码块、解释或多余文本。\n"
    "字段要求：\n"
    '- "keep": boolean（高信息密度、实用工程实践或一手研究为 true；'
    '水帖、求问、广告或无关闲聊为 false）\n'
    '- "topics": string 数组（1-3 个简短中文主题标签）\n'
    '- "claim": string（一句话概括核心内容，不超过 60 字）\n'
    '- "reason": string（一句话说明保留或过滤理由，不超过 50 字）\n'
    '- "dimensions": 对象，包含 6 个 0-3 整数：'
    '{"long_term":0-3,"evidence":0-3,"novelty":0-3,"utility_or_inspiration":0-3,"format":0-3,"temporary":0-3}\n'
    "注意：当 keep=false 时，long_term 与 utility_or_inspiration 必须为 0。"
)

_THINK_RE = re.compile(r"<think>.*?</think>", re.DOTALL | re.IGNORECASE)
_FENCE_RE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def build_user_prompt(item: dict[str, Any]) -> str:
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


def extract_json_object(raw_text: str) -> dict[str, Any] | None:
    cleaned = _THINK_RE.sub("", raw_text or "").strip()
    cleaned = _FENCE_RE.sub("", cleaned).strip()
    if not cleaned:
        return None
    try:
        parsed = json.loads(cleaned)
        return parsed if isinstance(parsed, dict) else None
    except json.JSONDecodeError:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start >= 0 and end > start:
            try:
                parsed = json.loads(cleaned[start : end + 1])
                return parsed if isinstance(parsed, dict) else None
            except json.JSONDecodeError:
                return None
    return None


def call_vllm(
    endpoint: str,
    model: str,
    messages: list[dict[str, str]],
    *,
    temperature: float,
    max_tokens: int,
    timeout: float,
    api_key: str,
) -> tuple[str, int | None, int | None]:
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
    }
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    req = urllib.request.Request(
        endpoint,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers=headers,
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = json.loads(resp.read().decode("utf-8"))
    choices = body.get("choices") or []
    content = ""
    if choices and isinstance(choices[0], dict):
        msg = choices[0].get("message") or {}
        content = str(msg.get("content") or "")
    usage = body.get("usage") or {}
    in_tok = usage.get("prompt_tokens")
    out_tok = usage.get("completion_tokens")
    return content, (int(in_tok) if in_tok is not None else None), (
        int(out_tok) if out_tok is not None else None
    )


class TransformersRunner:
    def __init__(
        self,
        model_path: str,
        dtype: str = "bfloat16",
        attn_implementation: str = "eager",
    ) -> None:
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer

        torch_dtype = getattr(torch, dtype, torch.bfloat16)
        self.tokenizer = AutoTokenizer.from_pretrained(
            model_path, trust_remote_code=True, local_files_only=True
        )
        load_kwargs: dict[str, Any] = {
            "dtype": torch_dtype,
            "device_map": "auto",
            "trust_remote_code": True,
            "local_files_only": True,
            "use_kernels": False,
        }
        if attn_implementation:
            load_kwargs["attn_implementation"] = attn_implementation
        try:
            self.model = AutoModelForCausalLM.from_pretrained(model_path, **load_kwargs)
        except TypeError:
            load_kwargs.pop("use_kernels", None)
            load_kwargs["torch_dtype"] = load_kwargs.pop("dtype")
            self.model = AutoModelForCausalLM.from_pretrained(model_path, **load_kwargs)
        self.model.eval()
        self._torch = torch

    def generate(
        self,
        messages: list[dict[str, str]],
        *,
        temperature: float,
        max_tokens: int,
    ) -> tuple[str, int, int]:
        try:
            prompt_text = self.tokenizer.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
                enable_thinking=False,
            )
        except TypeError:
            prompt_text = self.tokenizer.apply_chat_template(
                messages,
                tokenize=False,
                add_generation_prompt=True,
            )
        inputs = self.tokenizer(prompt_text, return_tensors="pt").to(self.model.device)
        in_tokens = int(inputs["input_ids"].shape[1])
        do_sample = temperature > 0.0
        with self._torch.no_grad():
            outputs = self.model.generate(
                **inputs,
                max_new_tokens=max_tokens,
                do_sample=do_sample,
                temperature=temperature if do_sample else None,
            )
        gen_ids = outputs[0][in_tokens:]
        out_tokens = int(gen_ids.shape[0])
        text = self.tokenizer.decode(gen_ids, skip_special_tokens=True)
        return text, in_tokens, out_tokens


def main(argv: list[str] | None = None) -> int:
    default_endpoint = urlunsplit(("http", "127.0.0.1:8000", "/v1/chat/completions", "", ""))
    parser = argparse.ArgumentParser(
        description="在海光 BW DCU 64GB 上运行 Qwen3.5-4B 执行情报雷达第一阶段离线初筛"
    )
    parser.add_argument("--input", required=True, help="输入候选集 JSONL（如 candidates_30.jsonl）")
    parser.add_argument("--output", required=True, help="输出初筛结果 JSONL")
    parser.add_argument("--summary-out", help="可选：输出实测统计摘要 JSON")
    parser.add_argument(
        "--mode", choices=("vllm", "transformers"), default="vllm", help="推理后端模式"
    )
    parser.add_argument(
        "--model", default="Qwen/Qwen3.5-4B", help="模型名（vLLM）或本地权重路径（transformers）"
    )
    parser.add_argument("--endpoint", default=default_endpoint, help="vLLM OpenAI 兼容接口地址")
    parser.add_argument("--api-key", default="", help="可选：本地/远程服务 API Key")
    parser.add_argument(
        "--dtype", default="bfloat16", help="transformers 权重精度（默认 bfloat16）"
    )
    parser.add_argument(
        "--attn-implementation",
        default="eager",
        help="transformers 注意力实现（海光 DTK 推荐 eager）",
    )
    parser.add_argument("--temperature", type=float, default=0.1, help="采样温度（默认 0.1）")
    parser.add_argument("--max-tokens", type=int, default=384, help="最大生成 token 数")
    parser.add_argument("--timeout", type=float, default=60.0, help="单条请求超时秒数")
    args = parser.parse_args(argv)

    in_path = Path(args.input)
    out_path = Path(args.output)
    out_path.parent.mkdir(parents=True, exist_ok=True)

    items: list[dict[str, Any]] = []
    for line in in_path.read_text(encoding="utf-8").splitlines():
        if line.strip():
            items.append(json.loads(line))

    tf_runner: TransformersRunner | None = None
    if args.mode == "transformers":
        tf_runner = TransformersRunner(
            args.model,
            dtype=args.dtype,
            attn_implementation=args.attn_implementation,
        )

    total_in_tok = 0
    total_out_tok = 0
    valid_json_count = 0
    kept_count = 0
    error_count = 0
    t_all = time.monotonic()

    with out_path.open("w", encoding="utf-8", newline="\n") as fh:
        for idx, item in enumerate(items, start=1):
            item_id = str(item.get("item_id") or "")
            messages = [
                {"role": "system", "content": SYSTEM_PROMPT},
                {"role": "user", "content": build_user_prompt(item)},
            ]
            t0 = time.monotonic()
            raw_text = ""
            in_tok: int | None = None
            out_tok: int | None = None
            err_msg = ""
            try:
                if args.mode == "vllm":
                    raw_text, in_tok, out_tok = call_vllm(
                        args.endpoint,
                        args.model,
                        messages,
                        temperature=args.temperature,
                        max_tokens=args.max_tokens,
                        timeout=args.timeout,
                        api_key=args.api_key,
                    )
                else:
                    assert tf_runner is not None
                    raw_text, in_tok, out_tok = tf_runner.generate(
                        messages,
                        temperature=args.temperature,
                        max_tokens=args.max_tokens,
                    )
            except Exception as exc:
                err_msg = str(exc)

            latency_ms = round((time.monotonic() - t0) * 1000.0, 2)
            if in_tok:
                total_in_tok += in_tok
            if out_tok:
                total_out_tok += out_tok

            parsed = extract_json_object(raw_text) if not err_msg else None
            if parsed is not None:
                valid_json_count += 1
                if parsed.get("keep") is True:
                    kept_count += 1
                record = {
                    "item_id": item_id,
                    "status": "ok",
                    "model": args.model,
                    "prompt_version": PROMPT_VERSION,
                    "keep": parsed.get("keep"),
                    "topics": parsed.get("topics") or [],
                    "claim": parsed.get("claim") or "",
                    "reason": parsed.get("reason") or "",
                    "dimensions": parsed.get("dimensions") or {},
                    "latency_ms": latency_ms,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                }
            else:
                error_count += 1
                record = {
                    "item_id": item_id,
                    "status": "error",
                    "model": args.model,
                    "prompt_version": PROMPT_VERSION,
                    "error": err_msg or "invalid_json_output",
                    "raw_preview": raw_text[:200],
                    "latency_ms": latency_ms,
                    "input_tokens": in_tok,
                    "output_tokens": out_tok,
                }
            fh.write(json.dumps(record, ensure_ascii=False) + "\n")
            fh.flush()
            print(
                f"[{idx}/{len(items)}] item_id={item_id} status={record['status']} "
                f"keep={record.get('keep')} latency={latency_ms}ms",
                flush=True,
            )

    total_sec = round(time.monotonic() - t_all, 2)
    summary = {
        "mode": args.mode,
        "model": args.model,
        "prompt_version": PROMPT_VERSION,
        "sample_size": len(items),
        "valid_json_count": valid_json_count,
        "error_count": error_count,
        "kept_count": kept_count,
        "total_wall_seconds": total_sec,
        "total_input_tokens": total_in_tok,
        "total_output_tokens": total_out_tok,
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
