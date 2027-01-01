"""同批候选情报 A/B 对比评测工具（原有云端 API vs 海光 BW DCU Qwen3.5-4B）。

所有统计均基于传入的真实运行结果文件，绝不生成或填充模拟数据；
输出中显式注明测试条件、样本量与缺失项状态。
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .dcu_inference import DcuLoadReport, load_dcu_screen_results


@dataclass(slots=True)
class ClassificationMetrics:
    gold_sample_size: int
    evaluated_count: int
    tp: int
    fp: int
    tn: int
    fn: int
    precision: float | None
    recall: float | None
    f1: float | None
    accuracy: float | None

    def to_dict(self) -> dict[str, Any]:
        return {
            "gold_sample_size": self.gold_sample_size,
            "evaluated_count": self.evaluated_count,
            "tp": self.tp,
            "fp": self.fp,
            "tn": self.tn,
            "fn": self.fn,
            "precision": self.precision,
            "recall": self.recall,
            "f1": self.f1,
            "accuracy": self.accuracy,
        }


def _percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    k = (len(ordered) - 1) * pct
    lower = int(k)
    upper = min(len(ordered) - 1, lower + 1)
    if lower == upper:
        return round(ordered[lower], 2)
    weight = k - lower
    return round(ordered[lower] * (1.0 - weight) + ordered[upper] * weight, 2)


def _load_candidate_ids(candidates_path: str | Path) -> list[str]:
    ids: list[str] = []
    for line in Path(candidates_path).read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        obj = json.loads(stripped)
        iid = str(obj.get("item_id") or "").strip()
        if iid:
            ids.append(iid)
    return ids


def _load_gold_labels(gold_path: str | Path) -> dict[str, bool]:
    labels: dict[str, bool] = {}
    for line in Path(gold_path).read_text(encoding="utf-8").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        obj = json.loads(stripped)
        iid = str(obj.get("item_id") or "").strip()
        keep = obj.get("keep")
        if iid and isinstance(keep, bool):
            labels[iid] = keep
    return labels


def compute_classification_metrics(
    predictions: Mapping[str, bool],
    gold_labels: Mapping[str, bool],
) -> ClassificationMetrics:
    tp = fp = tn = fn = 0
    evaluated = 0
    for iid, truth in gold_labels.items():
        if iid not in predictions:
            continue
        pred = predictions[iid]
        evaluated += 1
        if pred and truth:
            tp += 1
        elif pred and not truth:
            fp += 1
        elif not pred and not truth:
            tn += 1
        else:
            fn += 1
    precision = round(tp / (tp + fp), 4) if (tp + fp) > 0 else None
    recall = round(tp / (tp + fn), 4) if (tp + fn) > 0 else None
    f1 = (
        round(2 * precision * recall / (precision + recall), 4)
        if (precision is not None and recall is not None and (precision + recall) > 0)
        else None
    )
    accuracy = round((tp + tn) / evaluated, 4) if evaluated > 0 else None
    return ClassificationMetrics(
        gold_sample_size=len(gold_labels),
        evaluated_count=evaluated,
        tp=tp,
        fp=fp,
        tn=tn,
        fn=fn,
        precision=precision,
        recall=recall,
        f1=f1,
        accuracy=accuracy,
    )


def _summarize_backend(
    name: str,
    report: DcuLoadReport,
    sample_size: int,
    *,
    deep_limit: int | None = None,
    gold_labels: Mapping[str, bool] | None = None,
) -> dict[str, Any]:
    latencies = [
        r.latency_ms for r in report.records.values() if r.latency_ms is not None
    ]
    valid_rate = round(report.valid_count / sample_size, 4) if sample_size > 0 else 0.0
    keep_rate = (
        round(report.kept_count / report.valid_count, 4) if report.valid_count > 0 else 0.0
    )
    fallback_count = max(0, sample_size - report.valid_count)
    # 进入第二阶段云端精析的候选条数：保留条数 + 异常回退条数（受 deep_limit 约束时同步列出）
    eligible_for_deep = report.kept_count + fallback_count
    effective_deep_calls = (
        min(eligible_for_deep, deep_limit) if deep_limit is not None else eligible_for_deep
    )
    summary: dict[str, Any] = {
        "backend_name": name,
        "sample_size": sample_size,
        "valid_count": report.valid_count,
        "invalid_count": report.invalid_count,
        "unaligned_count": report.unaligned_count,
        "fallback_count": fallback_count,
        "valid_output_rate": valid_rate,
        "kept_count": report.kept_count,
        "dropped_count": report.dropped_count,
        "keep_rate": keep_rate,
        "eligible_for_cloud_deep": eligible_for_deep,
        "effective_cloud_deep_calls": effective_deep_calls,
        "latency_samples": len(latencies),
        "avg_latency_ms": round(statistics.mean(latencies), 2) if latencies else None,
        "p50_latency_ms": _percentile(latencies, 0.50),
        "p95_latency_ms": _percentile(latencies, 0.95),
        "total_latency_ms": round(sum(latencies), 2) if latencies else None,
        "stage1_input_tokens": report.input_tokens,
        "stage1_output_tokens": report.output_tokens,
        "stage1_total_tokens": report.input_tokens + report.output_tokens,
    }
    if gold_labels:
        preds = {iid: rec.keep for iid, rec in report.records.items()}
        summary["gold_metrics"] = compute_classification_metrics(preds, gold_labels).to_dict()
    else:
        summary["gold_metrics"] = None
    return summary


def compare_screening_backends(
    candidates_path: str | Path,
    cloud_jsonl_path: str | Path,
    dcu_jsonl_path: str | Path,
    *,
    gold_labels_path: str | Path | None = None,
    deep_limit: int | None = None,
    cloud_deep_tokens_per_item: int | None = None,
    test_conditions: str = "",
) -> dict[str, Any]:
    """对比同一批候选情报上原有云端 API 与 DCU Qwen 模型的真实运行结果。"""
    candidate_ids = _load_candidate_ids(candidates_path)
    known_ids = set(candidate_ids)
    sample_size = len(candidate_ids)

    cloud_report = load_dcu_screen_results(cloud_jsonl_path, known_item_ids=known_ids)
    dcu_report = load_dcu_screen_results(dcu_jsonl_path, known_item_ids=known_ids)
    gold_labels = _load_gold_labels(gold_labels_path) if gold_labels_path else None

    cloud_summary = _summarize_backend(
        "cloud_api",
        cloud_report,
        sample_size,
        deep_limit=deep_limit,
        gold_labels=gold_labels,
    )
    dcu_summary = _summarize_backend(
        "dcu_qwen",
        dcu_report,
        sample_size,
        deep_limit=deep_limit,
        gold_labels=gold_labels,
    )

    overlap_ids = set(cloud_report.records.keys()) & set(dcu_report.records.keys())
    agreed = sum(
        1
        for iid in overlap_ids
        if cloud_report.records[iid].keep == dcu_report.records[iid].keep
    )
    agreement_rate = round(agreed / len(overlap_ids), 4) if overlap_ids else None

    # 云端 Stage-1 调用与 Token 节省（按同批实测值计算）
    cloud_stage1_tokens = cloud_summary["stage1_total_tokens"]
    dcu_dropped = dcu_summary["dropped_count"]
    estimated_deep_tokens_saved = (
        dcu_dropped * cloud_deep_tokens_per_item
        if cloud_deep_tokens_per_item is not None and cloud_deep_tokens_per_item >= 0
        else None
    )

    return {
        "sample_size": sample_size,
        "candidates_path": str(candidates_path),
        "cloud_jsonl_path": str(cloud_jsonl_path),
        "dcu_jsonl_path": str(dcu_jsonl_path),
        "gold_labels_path": str(gold_labels_path) if gold_labels_path else None,
        "test_conditions": test_conditions or "未填写附加测试条件",
        "cloud": cloud_summary,
        "dcu": dcu_summary,
        "comparison": {
            "overlap_valid_count": len(overlap_ids),
            "keep_agreement_count": agreed,
            "keep_agreement_rate": agreement_rate,
            "cloud_stage1_tokens_offloaded": cloud_stage1_tokens,
            "cloud_deep_candidates_reduced": max(
                0,
                cloud_summary["eligible_for_cloud_deep"]
                - dcu_summary["eligible_for_cloud_deep"],
            ),
            "dcu_filtered_out_before_deep": dcu_dropped,
            "estimated_cloud_deep_tokens_saved": estimated_deep_tokens_saved,
        },
    }


def _fmt_pct(val: float | None) -> str:
    return f"{val * 100:.2f}%" if val is not None else "未提供"


def _fmt_num(val: Any) -> str:
    return str(val) if val is not None else "未提供"


def render_benchmark_markdown(report: Mapping[str, Any]) -> str:
    cloud = report["cloud"]
    dcu = report["dcu"]
    comp = report["comparison"]
    c_valid = (
        f"{_fmt_pct(cloud['valid_output_rate'])} "
        f"({cloud['valid_count']}/{cloud['sample_size']})"
    )
    d_valid = f"{_fmt_pct(dcu['valid_output_rate'])} ({dcu['valid_count']}/{dcu['sample_size']})"
    c_keep = f"{_fmt_pct(cloud['keep_rate'])} ({cloud['kept_count']}/{cloud['valid_count']})"
    d_keep = f"{_fmt_pct(dcu['keep_rate'])} ({dcu['kept_count']}/{dcu['valid_count']})"
    c_avg = _fmt_num(cloud["avg_latency_ms"])
    d_avg = _fmt_num(dcu["avg_latency_ms"])
    c_p95 = _fmt_num(cloud["p95_latency_ms"])
    d_p95 = _fmt_num(dcu["p95_latency_ms"])
    c_deep = cloud["eligible_for_cloud_deep"]
    d_deep = dcu["eligible_for_cloud_deep"]
    c_tok = f"{cloud['stage1_input_tokens']} / {cloud['stage1_output_tokens']}"
    d_tok = f"{dcu['stage1_input_tokens']} / {dcu['stage1_output_tokens']}"
    lines = [
        "## 同批 A/B 实测对比结果",
        "",
        f"- **样本量（N）**：{report['sample_size']} 条（源文件：`{report['candidates_path']}`）",
        f"- **测试条件**：{report['test_conditions']}",
        "",
        "| 指标 | 原有云端 API | 海光 DCU (Qwen3.5-4B) |",
        "| --- | ---: | ---: |",
        f"| 有效输出率 | {c_valid} | {d_valid} |",
        f"| 筛选保留率 (keep=true) | {c_keep} | {d_keep} |",
        f"| 异常/缺失回退条数 | {cloud['fallback_count']} | {dcu['fallback_count']} |",
        f"| 单条平均推理耗时 (ms) | {c_avg} | {d_avg} |",
        f"| P95 推理耗时 (ms) | {c_p95} | {d_p95} |",
        f"| 进入云端精析候选数 | {c_deep} | {d_deep} |",
        f"| 第一阶段输入/输出 Token | {c_tok} | {d_tok} |",
    ]
    if cloud.get("gold_metrics") or dcu.get("gold_metrics"):
        cg = cloud.get("gold_metrics") or {}
        dg = dcu.get("gold_metrics") or {}
        cp, dp = _fmt_pct(cg.get("precision")), _fmt_pct(dg.get("precision"))
        cr, dr = _fmt_pct(cg.get("recall")), _fmt_pct(dg.get("recall"))
        cf1, df1 = _fmt_pct(cg.get("f1")), _fmt_pct(dg.get("f1"))
        lines.extend(
            [
                f"| 人工基准准确率 (Precision) | {cp} | {dp} |",
                f"| 人工基准召回率 (Recall) | {cr} | {dr} |",
                f"| 人工基准 F1 | {cf1} | {df1} |",
            ]
        )
    agree_str = (
        f"{_fmt_pct(comp['keep_agreement_rate'])} "
        f"({comp['keep_agreement_count']}/{comp['overlap_valid_count']})"
    )
    lines.extend(
        [
            "",
            f"- **有效重叠样本一致率**：{agree_str}",
            f"- **DCU 第一阶段拦截低价值条目数**：{comp['dcu_filtered_out_before_deep']} 条",
            f"- **卸载的云端第一阶段 Token**：{comp['cloud_stage1_tokens_offloaded']} tokens",
        ]
    )
    return "\n".join(lines) + "\n"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m repo_courier.dcu_benchmark",
        description="同批候选情报 A/B 实测对比（云端 API vs 海光 DCU Qwen3.5-4B）",
    )
    parser.add_argument(
        "--candidates", required=True, help="候选集 JSONL（如 candidates_100.jsonl）"
    )
    parser.add_argument("--cloud", required=True, help="原有云端 API 实测输出 JSONL")
    parser.add_argument("--dcu", required=True, help="海光 DCU Qwen3.5-4B 实测输出 JSONL")
    parser.add_argument("--gold", help="可选：人工参考标注 JSONL（item_id + keep）")
    parser.add_argument("--deep-limit", type=int, default=None, help="可选：云端精析上限")
    parser.add_argument(
        "--conditions",
        default="",
        help="测试条件说明（硬件型号、模型权重、量化精度、并发与时间）",
    )
    parser.add_argument("--out-json", help="可选：输出对比 JSON 路径")
    parser.add_argument("--out-md", help="可选：输出对比 Markdown 路径")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    report = compare_screening_backends(
        args.candidates,
        args.cloud,
        args.dcu,
        gold_labels_path=args.gold,
        deep_limit=args.deep_limit,
        test_conditions=args.conditions,
    )
    if args.out_json:
        Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out_json).write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
    md = render_benchmark_markdown(report)
    if args.out_md:
        Path(args.out_md).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out_md).write_text(md, encoding="utf-8")
    print(md)
    return 0


__all__ = [
    "ClassificationMetrics",
    "compare_screening_backends",
    "compute_classification_metrics",
    "render_benchmark_markdown",
]

if __name__ == "__main__":
    sys.exit(main())
