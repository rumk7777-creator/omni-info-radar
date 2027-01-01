# 实验报告：海光 BW DCU 64GB + Qwen3.5-4B 情报雷达第一阶段初筛接入

> **数据真实性声明**：本报告严格禁止使用模拟结果替代真实模型运行数据。所有已填数值均来自本地 `data/radar.db` 真实导出、海光 BW DCU 64GB 实机推理日志、现有云端 API（`DeepSeek-V4.1-Flash-1214-Event`）同批实测日志及真实混合管线运行记录（`run_id=40ea8f7f7c804f118d327e771528f49a`）。尚未运行的 `N=100` 全量批次与人工标注（`gold_*.jsonl`）显式保留为 `[待实测回填]` / `[待人工标注后计算]`。

## 1. 实验目标与分工架构

- **阶段一（AI 初筛）**：部署于 **海光 BW DCU 64GB** 试用算力的开源模型 **Qwen3.5-4B**，负责对公开候选情报进行低价值水帖过滤与初步六维评分，输出 `keep=true/false`。
- **阶段二（深度精析）**：原有云端大模型（`DeepSeek-V4.1-Flash-1214-Event`）仅对通过阶段一筛选（`keep=true`）或阶段一缺失/畸形回退的候选条目执行深度证据精析，从而降低云端 API 调用次数与 Token 消耗。
- **降级与可靠性**：若 DCU 离线结果文件缺失、JSON 格式异常、`item_id` 无法对齐或核心维度自相矛盾，流水线自动回退至原有云端初筛/规则流程，不阻塞主链路。

## 2. 真实公开评测数据集（已脱敏导出）

数据来源：本地 `data/radar.db`（`unified_items` 表共 **432** 条真实公开情报，采集自 21 个核心信源）。导出过程严格采用白名单字段并执行密钥/偏好防泄漏扫描（`privacy_sanitized=true`, `leak_check_passed=true`），已剔除 `preferences`、`interests`、`exclusions`、`feedback`、`api_key`、`token`、`cookie`、`proxy` 等全部个人偏好与隐私字段。

| 评测集 | 文件路径 | 样本量 (N) | 覆盖信源数 | `full` | `summary` | `meta` | `title_only` |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 全量评测集 | `data/dcu_eval/candidates_100.jsonl` | **100** | 21 | 46 (长34 / 短12) | 31 (详15 / 简16) | 13 | 10 |
| 超算首测子集 | `data/dcu_eval/candidates_30.jsonl` | **30** | 19 | 14 (长11 / 短3) | 9 (详7 / 简2) | 4 | 3 |

完整信源与质量桶分布见 `data/dcu_eval/manifest.json`。

## 3. 实验条件记录（实机确认）

| 配置项 | 对照组（原有云端 API） | 实验组（海光 BW DCU + Qwen3.5-4B） |
| --- | --- | --- |
| 硬件环境 | 云端推理服务 | 海光 BW DCU 单卡（实测显存 63.98 GB） |
| 软件栈 | `repo_courier.llm_client` | `torch 2.9.0+dtk2604`、`hip 6.3.26093`、`transformers 5.27.1` |
| 模型版本 | `DeepSeek-V4.1-Flash-1214-Event` | `Qwen3.5-4B`（`bfloat16`，`attn_implementation=eager`，`use_kernels=False`） |
| 采样与模板参数 | `prompt_version=cloud.screen.v1` | `temperature=0.1, max_tokens=384, enable_thinking=False` |
| 显存与加载实测 | — | 初始加载 7.93 GB，批处理峰值约 16.06 GB |
| 评测批次 | 已完成同批 `N=30`；`N=100` 待跑 | 已完成同批 `N=30`；`N=100` 待跑 |

## 4. 同批 A/B 实测对比结果

### 4.1 超算首测子集（测试条件：同批 `candidates_30.jsonl`，样本量 `N=30`，2027-01-01 实机运行）

| 指标 | 原有云端 API (`DeepSeek-V4.1-Flash-1214-Event`) | 海光 BW DCU (`Qwen3.5-4B`) | 对比与说明 |
| --- | ---: | ---: | --- |
| 有效输出率（合法 JSON 且通过契约校验） | **100.00% (30/30)** | **100.00% (30/30)** | 两侧均 0 解析错误、0 未对齐 |
| 筛选保留率（`keep=true` 占比） | **43.33% (13/30)** | **60.00% (18/30)** | DCU 偏保守，拦截 12 条（40.0%） |
| 异常/缺失自动回退条数 | **0** | **0** | 30/30 全部写入 SQLite `analyses` |
| 单条平均推理耗时 (ms) | **3,219.77 ms** | **9,000.27 ms** | 总耗时：云端 96.66s vs DCU 270.02s |
| P95 推理耗时 (ms) | **4,915.85 ms** | **12,680.22 ms** | DCU P50 为 8,297.65 ms（Transformers 单条串行） |
| 进入云端第二阶段精析候选数 | **13 条** | **18 条** | 相较无初筛全量 30 条，DCU 拦截 12 条（-40.0%） |
| 第一阶段 Token 消耗（输入 / 输出） | **18,111 / 7,826**（共 25,937） | **18,077 / 3,370**（共 21,447） | **卸载云端第一阶段 25,937 tokens** |
| 与云端判定一致率 / 混淆矩阵 | 基线 | **83.33% (25/30)** | `TP=13, FP=5, TN=12, FN=0`（对云端高价值条目 **100% 召回、0 漏召**，Precision 72.22%） |
| 人工参考准确率 / 召回率 | `[待人工标注后计算]` | `[待人工标注后计算]` | 提供 `gold_30.jsonl` 后可自动计算 |

### 4.2 关键工程发现与分析（基于 N=30 实测）

1. **适合作为第一阶段粗筛守门员（0 漏召 + 40% 拦截）**：以原有云端模型 `DeepSeek-V4.1-Flash-1214-Event` 的 13 条保留结果为参考，海光 DCU 上的 `Qwen3.5-4B` 实现了 **100% 召回（13/13，FN=0）**，5 条分歧全部表现为 DCU 放行而云端拦截（FP=5），同时直接过滤掉 12 条低价值/无关内容（40%），并将第一阶段 **25,937 个云端 Token** 完整卸载到本地 DCU。
2. **Qwen3.5 思考模式开关对结构化初筛的决定性影响**：在 `max_tokens=384` 下，默认开启思考链（`enable_thinking=True`）时 30/30 条均耗尽输出额度（11,520 tokens，总耗时 894.63s，平均 29.8s/条）且有效 JSON 率为 0%；在模板中显式设置 `enable_thinking=False` 后，输出 Token 降至 3,370（-70.7%），总耗时降至 270.02s（提速 3.31 倍），有效输出率升至 **100.0%（30/30）**。
3. **海光 DTK 2604 + `transformers 5.27.1` 离线适配**：必须启用 `attn_implementation="eager"`、`use_kernels=False` 与 `local_files_only=True`，避免 `transformers 5.x` 尝试访问远程 Hub 下载内核触发 503 报错。当前单条约 9s 的延迟来自 `transformers` 单条串行推理，后续切到 vLLM 连续批处理可进一步压缩延迟。

### 4.3 全量评测集（测试条件：同批 `candidates_100.jsonl`，样本量 `N=100`）

| 指标 | 原有云端 API | 海光 BW DCU (Qwen3.5-4B) | 备注 |
| --- | ---: | ---: | --- |
| 有效输出率 | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 分母 `N=100` |
| 筛选保留率 | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 分母为有效条数 |
| 单条平均推理耗时 / P95 (ms) | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 实测墙钟耗时 |
| 云端精析调用量与 Token 节省 | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 由 `dcu_benchmark` 自动汇总 |
| 人工参考准确率 / 召回率 / F1 | `[待人工标注后计算]` | `[待人工标注后计算]` | 需提供 `gold_100.jsonl` |

## 5. 真实业务混合联调与端到端工程验证记录

- **自动化端到端测试**：`uv run --extra dev --extra web pytest -q` 实测 **225 passed in 9.68s**；前端 `node --test tests/web/radar-core.test.mjs` **12/12 passed**；`ruff` **0 errors**。
- **离线结果校验与 SQLite 持久化**：`uv run python -m repo_courier.dcu_inference import --db data\radar.db --input data\dcu_eval\dcu_screen_30.jsonl` 实测 `total_lines=30, valid_count=30, invalid_count=0, unaligned_count=0, kept_count=18, dropped_count=12, persisted_count=30`。
- **真实生产管线混合联调**（`uv run repo-courier-radar --screen-backend dcu_offline --dcu-screen-file data\dcu_eval\dcu_screen_30.jsonl`，`run_id=40ea8f7f7c804f118d327e771528f49a`）：
  - 采集 21 个信源（成功 19 / 失败 2），合并候选 258 条；
  - `run_metrics.dcu_screen` 实测记录：`active_backend="dcu_offline"`、`fallback_to_cloud=false`、本轮候选窗口内对齐命中 22 条（其中 20 条在阶段一直接消费 DCU 初筛结果，3 条被 DCU 拦截并跳过云端精析，其余 2 条为 `title_only` 待补抓），阶段二云端精析执行 10 条（达 `RADAR_DEEP_LIMIT=10` 上限）；
  - 最终产出今日精选 20 条、待补抓 27 条、过滤 7 条，完整写入 `data\radar.db` 与 `data\daily.json`。

## 6. 实测运行截图归档位

- 图 1（海光 DCU 节点 N=30 实测推理完成日志）：已获取截图，待归档至 `docs/dcu-inference/screenshots/01_dcu_node_inference.png`
- 图 2（本地 225 项测试全过 + `dcu_inference import` 30/30 入库日志）：已获取截图，待归档至 `docs/dcu-inference/screenshots/02_import_sqlite_verify.png`
- 图 3（混合推理管线 `run_id=40ea8f7f7c804f118d327e771528f49a` 运行日志）：已跑通，可截 CMD 日志归档至 `docs/dcu-inference/screenshots/03_hybrid_pipeline_run.png`
- 图 4（同批 A/B 实测对比输出 `ab_report_30.md`）：已生成，可截 CMD 输出归档至 `docs/dcu-inference/screenshots/04_ab_benchmark_report.png`
