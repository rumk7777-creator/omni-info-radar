# 国产开源大模型（海光 BW DCU 64GB + Qwen3.5-4B）情报雷达初筛接入

本分支（`feature/dcu-inference`）独立于 `v1.1` 主线并行开发，完成 **海光 BW DCU 64GB + Qwen3.5-4B** 作为情报雷达 **第一阶段 AI 初筛**、原有云端模型承担 **第二阶段证据精析** 的混合推理架构改造。第一版采用离线 JSONL 文件交换完成真实业务联调，后续可直接平滑切换为在线 OpenAI 兼容接口。

## 系统架构图

```mermaid
flowchart LR
    DB[(SQLite data/radar.db<br/>unified_items / analyses / run_metrics)]
    EXP[dcu_inference.py export<br/>分层脱敏导出<br/>100条全量 / 30条首测]
    J_IN[candidates_30.jsonl /<br/>candidates_100.jsonl<br/>零偏好/零密钥公开数据]

    subgraph DCU[海光 BW DCU 64GB 超算节点]
        SCRIPT[scripts/dcu_qwen_screen.py<br/>vLLM / Transformers]
        MODEL[Qwen3.5-4B<br/>阶段一 AI 初筛 + 六维评分]
        SCRIPT --> MODEL
    end

    J_OUT[dcu_screen_output.jsonl<br/>item_id / keep / dimensions / latency_ms / tokens]
    IMP[dcu_inference.py import<br/>结构化校验 + item_id 对齐 + SQLite 持久化]
    PIPE[radar_runner.py + AnalysisPipeline<br/>screen_backend = cloud | dcu_offline]

    KEEP{DCU keep 判定 &<br/>校验状态}
    DROP[阶段一拦截<br/>stage=rejected, drop_stage=dcu_screen<br/>跳过云端精析，零云端 Token]
    CLOUD_DEEP[第二阶段云端精析<br/>deep_analyze 生成深度摘要与证据]
    FALLBACK[自动回退原有云端初筛<br/>缺失/畸形/文件不可用时不阻塞]
    RANK[S3 排序 + daily.json + 本地 Web 展示]
    BENCH[dcu_benchmark.py<br/>同批 A/B 实测对比报告]

    DB --> EXP --> J_IN --> SCRIPT
    MODEL --> J_OUT --> IMP --> DB
    J_OUT --> PIPE
    PIPE --> KEEP
    KEEP -->|keep=false 且合法| DROP --> RANK
    KEEP -->|keep=true 且合法| CLOUD_DEEP --> RANK
    KEEP -->|缺失 / 格式异常 / 文件不可用| FALLBACK --> CLOUD_DEEP
    RANK --> DB
    J_OUT --> BENCH
```

## 快速联调步骤（Windows CMD + 海光 DCU）

### 1. 导出脱敏公开候选集（已随本分支生成）

仓库内已基于当前真实 `data/radar.db`（432 条公开情报）分层导出：

- 全量评测集：`data/dcu_eval/candidates_100.jsonl`（100 条）
- 超算端首测子集：`data/dcu_eval/candidates_30.jsonl`（30 条）
- 分布与脱敏审计清单：`data/dcu_eval/manifest.json`

如需重新导出（Windows CMD）：

```cmd
uv run python -m repo_courier.dcu_inference export --db data\radar.db --out data\dcu_eval\candidates_100.jsonl --subset-out data\dcu_eval\candidates_30.jsonl --manifest data\dcu_eval\manifest.json
```

### 2. 在海光 BW DCU 64GB 节点执行 Qwen3.5-4B 实测初筛

将 `scripts/dcu_qwen_screen.py` 与 `data/dcu_eval/candidates_30.jsonl` 上传至海光 DCU 节点。

**方式 A（推荐）：通过本机 vLLM 服务运行**（脚本默认连接本机 8000 端口 `/v1/chat/completions`，也可用 `--endpoint` 指定自定义地址）

```bash
python3 dcu_qwen_screen.py \
  --mode vllm \
  --model Qwen/Qwen3.5-4B \
  --input candidates_30.jsonl \
  --output dcu_screen_30.jsonl \
  --summary-out dcu_summary_30.json
```

**方式 B：直接通过 PyTorch (DTK/ROCm) + Transformers 加载本地权重**

```bash
python3 dcu_qwen_screen.py \
  --mode transformers \
  --model /path/to/Qwen3.5-4B \
  --dtype bfloat16 \
  --input candidates_30.jsonl \
  --output dcu_screen_30.jsonl \
  --summary-out dcu_summary_30.json
```

### 3. 将 DCU 真实结果导回本地并验证持久化

将超算生成的 `dcu_screen_30.jsonl` 下载到本地 `data\dcu_eval\dcu_screen_30.jsonl`，执行校验与 SQLite 持久化：

```cmd
uv run python -m repo_courier.dcu_inference import --db data\radar.db --input data\dcu_eval\dcu_screen_30.jsonl
```

### 4. 切换初筛后端执行混合推理（DCU 初筛 + 云端精析）

```cmd
uv run repo-courier-radar --screen-backend dcu_offline --dcu-screen-file data\dcu_eval\dcu_screen_30.jsonl
```

也支持环境变量切换（Windows CMD）：

```cmd
set RADAR_SCREEN_BACKEND=dcu_offline
set RADAR_DCU_SCREEN_PATH=data\dcu_eval\dcu_screen_30.jsonl
uv run repo-courier-radar
```

切换回原有纯云端流程只需设置 `--screen-backend cloud`（默认值）。若指定的 DCU 文件不存在、为空或部分条目格式异常，系统会自动回退到原有云端/规则流程。

### 5. 运行同批 A/B 实测对比

```cmd
uv run python -m repo_courier.dcu_benchmark ^
  --candidates data\dcu_eval\candidates_30.jsonl ^
  --cloud data\dcu_eval\cloud_screen_30.jsonl ^
  --dcu data\dcu_eval\dcu_screen_30.jsonl ^
  --conditions "Hygon BW DCU 64GB, Qwen3.5-4B bfloat16, N=30" ^
  --out-json data\dcu_eval\ab_report_30.json ^
  --out-md data\dcu_eval\ab_report_30.md
```

如提供人工参考判断（每行 `{"item_id": "...", "keep": true}`），追加 `--gold data\dcu_eval\gold_30.jsonl` 即可自动计算准确率（Precision）、召回率（Recall）与 F1。

## 展示截图清单（实测完成后归档至 `docs/dcu-inference/screenshots/`）

1. `01_dcu_node_inference.png`：海光 BW DCU 64GB 节点上 `dcu_qwen_screen.py` 运行日志与显存占用（`rocm-smi` / `hy-smi`）。
2. `02_import_sqlite_verify.png`：本地执行 `repo_courier.dcu_inference import` 的对齐与持久化统计输出。
3. `03_hybrid_pipeline_run.png`：`repo-courier-radar --screen-backend dcu_offline` 混合推理运行日志（展示 DCU 初筛命中与拦截条数、云端精析调用量）。
4. `04_ab_benchmark_report.png`：`dcu_benchmark` 输出的同批 A/B 实测对比表。
5. `05_web_metrics_panel.png`：本地 Web 页面「设置 -> 运行统计」面板截图。
