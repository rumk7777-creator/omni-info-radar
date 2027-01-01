"""国产开源大模型（海光 BW DCU Qwen3.5-4B）阶段一初筛接入端到端测试。

覆盖需求：
1. 从 SQLite 分层导出公开候选情报（覆盖多信源与完整度），严格过滤个人偏好、密钥与隐私字段；
2. DCU 离线 JSONL 结果解析、结构化字段校验、item_id 对齐、SQLite 持久化；
3. 可切换初筛后端（cloud vs dcu_offline）：DCU 过滤条目不进第二阶段云端精析，真实降本；
4. 缺失结果、格式异常或文件不可用时自动回退原有云端/规则流程，不阻塞主链路；
5. 同批 A/B 对比评测（有效输出率、保留率、耗时、云端精析调用量与人工基准精确率/召回率）。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from urllib.parse import urlunsplit

from repo_courier.candidates import Source, UnifiedItem
from repo_courier.database import RadarDatabase
from repo_courier.dcu_benchmark import compare_screening_backends, render_benchmark_markdown
from repo_courier.dcu_inference import (
    export_public_candidates,
    import_dcu_screen_results,
    load_dcu_screen_results,
    verify_no_sensitive_leak,
)
from repo_courier.llm_client import LlmResult
from repo_courier.radar_runner import run_radar
from repo_courier.ranking import RankingConfig
from repo_courier.sources.base import RawFetch, SourceAdapter


def _https_url(host: str, path: str) -> str:
    return urlunsplit(("https", host, path, "", ""))


def _make_item(
    item_id: str,
    *,
    source_id: str = "blog-simonw",
    platform: str = "rss",
    content_status: str = "full",
    title: str = "AI Agent Engineering Deep Dive",
    body: str = "Detailed architecture and reproducible benchmark notes." * 25,
    extra_meta: dict[str, Any] | None = None,
) -> UnifiedItem:
    return UnifiedItem(
        item_id=item_id,
        source_platform=platform,
        source_id=source_id,
        source_name=f"Source {source_id}",
        collector="test_rss",
        content_type="post",
        content_status=content_status,
        title=title,
        url=_https_url("example.org", f"/posts/{item_id}"),
        author="tester",
        published_at="2027-01-01T00:00:00+00:00",
        collected_at="2027-01-01T01:00:00+00:00",
        summary=body[:160] if content_status != "title_only" else "",
        content=body if content_status == "full" else "",
        metadata=extra_meta or {"likes": 12},
    )


class _StubAdapter(SourceAdapter):
    collector = "test_adapter"
    capability = "fulltext"

    def __init__(self, items: list[UnifiedItem]) -> None:
        self._items = items

    def fetch(self, source: Source, cursor: str = "") -> RawFetch:
        matched = [it for it in self._items if it.source_id == source.source_id]
        return RawFetch(items=matched, next_cursor=cursor)


class _RecordingModelClient:
    """记录每次云端 API 调用的 purpose（screen/deep）与涉及的 item_id。"""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def chat_json(self, messages: list[dict[str, str]], *, purpose: str = "") -> LlmResult:
        joined = "\n".join(m.get("content", "") for m in messages)
        self.calls.append({"purpose": purpose, "content": joined})
        if purpose == "screen":
            # 解析输入中出现的 item_id，默认返回高价值保留结果
            data: dict[str, Any] = {}
            for line in joined.splitlines():
                if "item-" in line:
                    for token in line.replace('"', " ").replace(",", " ").split():
                        if token.startswith("item-"):
                            iid = token.strip(":{}[]")
                            data[iid] = {
                                "item_id": iid,
                                "topics": ["AI 工程"],
                                "kind": "post",
                                "claim": f"云端初筛结论 {iid}",
                                "evidence": [
                                    {
                                        "url": _https_url("example.org", f"/posts/{iid}"),
                                        "locator": "原文",
                                        "basis": "firsthand",
                                    }
                                ],
                                "dimensions": {
                                    "long_term": 2,
                                    "evidence": 2,
                                    "novelty": 2,
                                    "utility_or_inspiration": 2,
                                    "format": 2,
                                    "temporary": 0,
                                },
                            }
            return LlmResult(
                data=data,
                raw_text=json.dumps(data, ensure_ascii=False),
                model="cloud-deep-model",
                provider="test",
                request_tokens=400,
                response_tokens=180,
            )

        # purpose == "deep"
        return LlmResult(
            data={
                "topics": ["AI 工程", "实测精析"],
                "kind": "post",
                "claim": "云端第二阶段精析结论",
                "brief": "这是第二阶段云端精析生成的详细摘要。",
                "evidence": [
                    {
                        "url": _https_url("example.org", "/deep"),
                        "locator": "精析证据",
                        "basis": "firsthand",
                    }
                ],
                "dimensions": {
                    "long_term": 3,
                    "evidence": 3,
                    "novelty": 2,
                    "utility_or_inspiration": 3,
                    "format": 2,
                    "temporary": 0,
                },
            },
            raw_text="{}",
            model="cloud-deep-model",
            provider="test",
            request_tokens=700,
            response_tokens=260,
        )

    def close(self) -> None:
        return None


def test_export_public_candidates_stratified_and_sanitized(tmp_path: Path) -> None:
    db_path = tmp_path / "radar.db"
    with RadarDatabase(db_path) as db:
        db.save_preferences(
            interests=["秘密个人偏好"], exclusions=["机密词"], compact=True
        )
        statuses = ("full", "summary", "meta", "title_only")
        sources = ("official-openai", "blog-simonw", "github-ai-agents", "v2ex-hot")
        for idx in range(40):
            st = statuses[idx % len(statuses)]
            sid = sources[idx % len(sources)]
            secret_body = (
                "Normal tech note with leaked token sk-1234567890abcdef1234567890 "
                "and api_key=supersecret999"
                if idx == 0
                else f"Public engineering content #{idx} " * (30 if st == "full" else 4)
            )
            db.save_item(
                _make_item(
                    f"item-{idx:03d}",
                    source_id=sid,
                    content_status=st,
                    title=f"Candidate {idx}",
                    body=secret_body,
                    extra_meta={
                        "likes": idx,
                        "api_key": "sk-should-never-export-1234567890",
                        "cookie": "session=private",
                    },
                )
            )

    out_full = tmp_path / "candidates_20.jsonl"
    out_sub = tmp_path / "candidates_8.jsonl"
    manifest = tmp_path / "manifest.json"
    report = export_public_candidates(
        db_path,
        out_full,
        subset_path=out_sub,
        manifest_path=manifest,
        limit=20,
        subset_limit=8,
    )
    assert report.exported_count == 20
    assert report.subset_count == 8
    assert set(report.by_content_status.keys()) == {"full", "summary", "meta", "title_only"}
    assert len(report.by_source_id) == 4
    assert manifest.is_file()

    exported_lines = [
        json.loads(line) for line in out_full.read_text(encoding="utf-8").splitlines() if line
    ]
    assert len(exported_lines) == 20
    for rec in exported_lines:
        assert verify_no_sensitive_leak(rec) == []
        assert "api_key" not in rec.get("public_metrics", {})
        assert "cookie" not in rec.get("public_metrics", {})
        assert "秘密个人偏好" not in json.dumps(rec, ensure_ascii=False)


def test_import_dcu_results_validates_aligns_and_persists_sqlite(tmp_path: Path) -> None:
    db_path = tmp_path / "radar.db"
    with RadarDatabase(db_path) as db:
        db.save_item(_make_item("item-keep"))
        db.save_item(_make_item("item-drop"))

    dcu_file = tmp_path / "dcu_out.jsonl"
    rows = [
        # 1. 合法保留
        json.dumps(
            {
                "item_id": "item-keep",
                "status": "ok",
                "model": "Qwen3.5-4B",
                "keep": True,
                "topics": ["AI Agent", "开源工具"],
                "claim": "提供可复现的 Agent 评测框架",
                "reason": "高信息密度工程文章",
                "dimensions": {
                    "long_term": 3,
                    "evidence": 2,
                    "novelty": 2,
                    "utility_or_inspiration": 3,
                    "format": 2,
                    "temporary": 0,
                },
                "latency_ms": 420.5,
                "input_tokens": 350,
                "output_tokens": 95,
            },
            ensure_ascii=False,
        ),
        # 2. 合法过滤
        json.dumps(
            {
                "item_id": "item-drop",
                "status": "ok",
                "model": "Qwen3.5-4B",
                "keep": False,
                "topics": ["闲聊"],
                "claim": "低价值水帖",
                "reason": "无实质技术信息",
                "dimensions": {
                    "long_term": 0,
                    "evidence": 0,
                    "novelty": 0,
                    "utility_or_inspiration": 0,
                    "format": 1,
                    "temporary": 0,
                },
                "latency_ms": 280.0,
                "input_tokens": 220,
                "output_tokens": 60,
            },
            ensure_ascii=False,
        ),
        # 3. 未知 item_id（未对齐）
        json.dumps(
            {
                "item_id": "item-ghost",
                "status": "ok",
                "keep": True,
                "claim": "幽灵条目",
                "dimensions": {
                    "long_term": 2,
                    "evidence": 2,
                    "novelty": 2,
                    "utility_or_inspiration": 2,
                    "format": 2,
                    "temporary": 0,
                },
            },
            ensure_ascii=False,
        ),
        # 4. 畸形 JSON 行
        "{broken json line",
    ]
    dcu_file.write_text("\n".join(rows) + "\n", encoding="utf-8")

    imp = import_dcu_screen_results(db_path, dcu_file)
    assert imp.persisted_count == 2
    assert imp.load_report.valid_count == 2
    assert imp.load_report.kept_count == 1
    assert imp.load_report.dropped_count == 1
    assert imp.load_report.unaligned_count == 1
    assert imp.load_report.invalid_count == 1

    with RadarDatabase(db_path) as db:
        saved_keep = db.get_analysis("item-keep")
        saved_drop = db.get_analysis("item-drop")
        assert saved_keep is not None
        assert saved_keep.model == "Qwen3.5-4B"
        assert saved_keep.claim == "提供可复现的 Agent 评测框架"
        assert saved_drop is not None
        assert any("DCU初筛过滤:" in u for u in saved_drop.unknowns)


def test_hybrid_dcu_controls_stage2_cloud_deep_and_falls_back(tmp_path: Path) -> None:
    src = Source(
        source_id="blog-simonw",
        platform="rss",
        name="Simon Blog",
        url=_https_url("example.org", "/feed.xml"),
        state="core",
    )
    items = [
        _make_item("item-keep-1", title="High-Value Agent Paper"),
        _make_item("item-drop-1", title="Random Noise Post"),
        _make_item("item-missing-dcu", title="Missing From DCU Output"),
    ]
    dcu_file = tmp_path / "dcu_screen.jsonl"
    dcu_file.write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "item_id": "item-keep-1",
                        "status": "ok",
                        "model": "Qwen3.5-4B",
                        "keep": True,
                        "topics": ["Agent"],
                        "claim": "值得精析的高价值工程文章",
                        "reason": "有可复现架构",
                        "dimensions": {
                            "long_term": 3,
                            "evidence": 2,
                            "novelty": 2,
                            "utility_or_inspiration": 3,
                            "format": 2,
                            "temporary": 0,
                        },
                        "latency_ms": 350.0,
                        "input_tokens": 310,
                        "output_tokens": 80,
                    },
                    ensure_ascii=False,
                ),
                json.dumps(
                    {
                        "item_id": "item-drop-1",
                        "status": "ok",
                        "model": "Qwen3.5-4B",
                        "keep": False,
                        "topics": ["水帖"],
                        "claim": "低价值内容",
                        "reason": "无关闲聊",
                        "dimensions": {
                            "long_term": 0,
                            "evidence": 0,
                            "novelty": 0,
                            "utility_or_inspiration": 0,
                            "format": 1,
                            "temporary": 0,
                        },
                        "latency_ms": 240.0,
                        "input_tokens": 180,
                        "output_tokens": 50,
                    },
                    ensure_ascii=False,
                ),
                # item-missing-dcu 故意缺失，验证自动回退云端 Stage-1
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    client = _RecordingModelClient()
    summary = run_radar(
        db_path=tmp_path / "radar.db",
        daily_path=tmp_path / "daily.json",
        sources=[src],
        adapters={"rss": _StubAdapter(items)},
        model_client=client,
        model_name="cloud-deep-model",
        use_llm=True,
        ranking_config=RankingConfig(today_limit=10),
        screen_backend="dcu_offline",
        dcu_screen_path=dcu_file,
    )

    # 1) 验证 item-drop-1 被 DCU 过滤，从未进入云端 screen 或 deep
    screen_calls = [c for c in client.calls if c["purpose"] == "screen"]
    deep_calls = [c for c in client.calls if c["purpose"] == "deep"]
    assert len(screen_calls) == 1
    assert "item-missing-dcu" in screen_calls[0]["content"]
    assert "item-keep-1" not in screen_calls[0]["content"]
    assert "item-drop-1" not in screen_calls[0]["content"]

    # 2) 只有 item-keep-1 和回退的 item-missing-dcu 进入云端 Stage-2 精析；item-drop-1 被跳过
    assert len(deep_calls) == 2
    assert all("item-drop-1" not in c["content"] for c in deep_calls)
    assert summary.rejected_count == 1
    assert summary.metrics["screen_backend"] == "dcu_offline"
    assert summary.metrics["dcu_screen"]["dcu_screen_drops"] == 1
    assert summary.metrics["dcu_screen"]["deep_analyzed_count"] == 2

    # 3) 验证 SQLite 中 item-drop-1 落入 rejected 且 drop_stage="dcu_screen"
    with RadarDatabase(tmp_path / "radar.db") as db:
        cands = {c.item_id: c for c in db.list_candidates(summary.run_id)}
        assert cands["item-drop-1"].stage == "rejected"
        assert cands["item-drop-1"].drop_stage == "dcu_screen"
        assert cands["item-keep-1"].stage != "rejected"


def test_missing_dcu_file_automatically_falls_back_to_cloud(tmp_path: Path) -> None:
    src = Source(
        source_id="blog-simonw",
        platform="rss",
        name="Simon Blog",
        url=_https_url("example.org", "/feed.xml"),
        state="core",
    )
    items = [_make_item("item-only-1")]
    client = _RecordingModelClient()
    summary = run_radar(
        db_path=tmp_path / "radar_fb.db",
        daily_path=tmp_path / "daily_fb.json",
        sources=[src],
        adapters={"rss": _StubAdapter(items)},
        model_client=client,
        model_name="cloud-deep-model",
        use_llm=True,
        ranking_config=RankingConfig(today_limit=10),
        screen_backend="dcu_offline",
        dcu_screen_path=tmp_path / "does_not_exist.jsonl",
    )
    assert summary.metrics["screen_backend"] == "cloud"
    assert summary.metrics["dcu_screen"]["fallback_to_cloud"] is True
    assert any(c["purpose"] == "screen" for c in client.calls)
    assert any(c["purpose"] == "deep" for c in client.calls)
    assert load_dcu_screen_results(tmp_path / "does_not_exist.jsonl").exists is False


def test_ab_benchmark_metrics_and_gold_precision_recall(tmp_path: Path) -> None:
    cands = tmp_path / "cands.jsonl"
    cloud = tmp_path / "cloud.jsonl"
    dcu = tmp_path / "dcu.jsonl"
    gold = tmp_path / "gold.jsonl"

    cands.write_text(
        "\n".join(json.dumps({"item_id": f"id-{i}"}) for i in range(4)) + "\n",
        encoding="utf-8",
    )

    def _rec(iid: str, keep: bool, lat: float, in_t: int, out_t: int) -> str:
        dims = (
            {
                "long_term": 2,
                "evidence": 2,
                "novelty": 2,
                "utility_or_inspiration": 2,
                "format": 2,
                "temporary": 0,
            }
            if keep
            else {
                "long_term": 0,
                "evidence": 0,
                "novelty": 0,
                "utility_or_inspiration": 0,
                "format": 1,
                "temporary": 0,
            }
        )
        return json.dumps(
            {
                "item_id": iid,
                "status": "ok",
                "keep": keep,
                "claim": f"claim {iid}",
                "reason": "reason",
                "dimensions": dims,
                "latency_ms": lat,
                "input_tokens": in_t,
                "output_tokens": out_t,
            }
        )

    cloud.write_text(
        "\n".join(
            [
                _rec("id-0", True, 900.0, 400, 120),
                _rec("id-1", True, 850.0, 380, 110),
                _rec("id-2", False, 800.0, 350, 90),
                _rec("id-3", False, 750.0, 320, 80),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    dcu.write_text(
        "\n".join(
            [
                _rec("id-0", True, 320.0, 400, 100),
                _rec("id-1", False, 290.0, 380, 90),
                _rec("id-2", False, 270.0, 350, 80),
                "{bad json}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    gold.write_text(
        "\n".join(
            [
                json.dumps({"item_id": "id-0", "keep": True}),
                json.dumps({"item_id": "id-1", "keep": True}),
                json.dumps({"item_id": "id-2", "keep": False}),
                json.dumps({"item_id": "id-3", "keep": False}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    rep = compare_screening_backends(
        cands,
        cloud,
        dcu,
        gold_labels_path=gold,
        test_conditions="Unit Test N=4",
    )
    assert rep["sample_size"] == 4
    assert rep["cloud"]["valid_output_rate"] == 1.0
    assert rep["dcu"]["valid_output_rate"] == 0.75
    assert rep["dcu"]["fallback_count"] == 1
    assert rep["cloud"]["gold_metrics"]["precision"] == 1.0
    assert rep["cloud"]["gold_metrics"]["recall"] == 1.0
    assert rep["dcu"]["gold_metrics"]["precision"] == 1.0
    assert rep["dcu"]["gold_metrics"]["recall"] == 0.5
    md = render_benchmark_markdown(rep)
    assert "Unit Test N=4" in md
    assert "人工基准准确率" in md
