# 实验报告：海光 BW DCU 64GB + Qwen3.5-4B 情报雷达第一阶段初筛接入

> **数据真实性声明**：本报告严格禁止使用模拟结果替代真实模型运行数据。所有已填数值均来自本地 `data/radar.db` 真实导出与海光 BW DCU 64GB 实机推理日志；尚未完成实测的对照组（云端同批初筛）与 N=100 全量批次均显式标记为 `[待实测回填]`。

## 1. 实验目标与分工架构

- **阶段一（AI 初筛）**：部署于 **海光 BW DCU 64GB** 试用算力的开源模型 **Qwen3.5-4B**，负责对公开候选情报进行低价值水帖过滤与初步六维评分，输出 `keep=true/false`。
- **阶段二（深度精析）**：原有云端大模型仅对通过阶段一筛选（`keep=true`）或阶段一缺失/畸形回退的候选条目执行深度证据精析，从而降低云端 API 调用次数与 Token 消耗。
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
| 模型版本 | `[待云端实测脚本回填]` | `Qwen3.5-4B`（`bfloat16`，`attn_implementation=eager`，`use_kernels=False`） |
| 采样与模板参数 | `temperature=0.1` | `temperature=0.1, max_tokens=384, enable_thinking=False` |
| 显存与加载实测 | — | 初始加载 7.93 GB，批处理峰值约 16.06 GB |
| 评测批次 | 首测 `N=30` / 全量 `N=100` | 已完成 `N=30` 实测；`N=100` 待跑 |

## 4. 同批 A/B 实测对比结果

### 4.1 超算首测子集（测试条件：同批 `candidates_30.jsonl`，样本量 `N=30`，2027-01-01 实机运行）

| 指标 | 原有云端 API | 海光 BW DCU (Qwen3.5-4B) | 备注 |
| --- | ---: | ---: | --- |
| 有效输出率（合法 JSON 且通过契约校验） | `[待实测回填]` | **100.00% (30/30)** | `invalid=0`, `unaligned=0` |
| 筛选保留率（`keep=true` 占比） | `[待实测回填]` | **60.00% (18/30)** | 阶段一拦截 12 条（40.00%） |
| 异常/缺失自动回退条数 | `[待实测回填]` | **0** | 30/30 全部成功入库 SQLite |
| 单条平均推理耗时 (ms) | `[待实测回填]` | **9,000.27 ms** | 30 条总墙钟耗时 270.02 s |
| P50 / P95 推理耗时 (ms) | `[待实测回填]` | **8,297.65 / 12,680.22 ms** | 范围 6,443.41 – 14,430.88 ms |
| 进入云端第二阶段精析候选数 | `[待实测回填]` | **18 条**（拦截 12 条） | 相较全量送精析减少 40.00% |
| 第一阶段 Token 消耗（输入 / 输出） | `[待实测回填]` | **18,077 / 3,370**（共 21,447） | 本地 DCU 承担，0 云端初筛 Token |
| 人工参考准确率 (Precision) | `[待人工标注后计算]` | `[待人工标注后计算]` | 需提供 `gold_30.jsonl` |
| 人工参考召回率 (Recall) | `[待人工标注后计算]` | `[待人工标注后计算]` | 需提供 `gold_30.jsonl` |

> **关键工程发现（N=30 实测）**：Qwen3.5-4B 默认开启思考链（`enable_thinking=True`）时，在 `max_tokens=384` 下 30/30 均耗尽输出额度（11,520 tokens，总耗时 894.63s，平均 29.8s/条）且无合法 JSON 输出；在模板中显式设置 `enable_thinking=False` 后，输出 Token 降至 3,370（降幅 70.7%），总耗时降至 270.02s（提速 3.31 倍），有效输出率由 0% 提升至 **100.0%（30/30）**。同时在 `transformers 5.27.1` + 海光 DTK 离线环境下，需设置 `attn_implementation="eager"`、`use_kernels=False` 与 `local_files_only=True` 以避免远程内核下载 503 报错。

### 4.2 全量评测集（测试条件：同批 `candidates_100.jsonl`，样本量 `N=100`）

| 指标 | 原有云端 API | 海光 BW DCU (Qwen3.5-4B) | 备注 |
| --- | ---: | ---: | --- |
| 有效输出率 | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 分母 `N=100` |
| 筛选保留率 | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 分母为有效条数 |
| 单条平均推理耗时 / P95 (ms) | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 实测墙钟耗时 |
| 云端精析调用量与 Token 节省 | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 由 `dcu_benchmark` 自动汇总 |
| 人工参考准确率 / 召回率 / F1 | `[待人工标注后计算]` | `[待人工标注后计算]` | 需提供 `gold_100.jsonl` |

## 5. 端到端工程验证记录

- **自动化端到端测试**：`uv run --extra dev --extra web pytest -q` 实测 **225 passed in 9.68s**；前端 `node --test tests/web/radar-core.test.mjs` **12/12 passed**；`ruff` **0 errors**。
- **真实数据导入与持久化验证**：`uv run python -m repo_courier.dcu_inference import --db data\radar.db --input data\dcu_eval\dcu_screen_30.jsonl` 实测 `total_lines=30, valid_count=30, invalid_count=0, unaligned_count=0, kept_count=18, dropped_count=12, persisted_count=30`。
- **云端对照组与同批 A/B 评测命令（Windows CMD）**：

```cmd
uv run python scripts\cloud_screen_eval.py --input data\dcu_eval\candidates_30.jsonl --output data\dcu_eval\cloud_screen_30.jsonl --summary-out data\dcu_eval\cloud_summary_30.json
uv run python -m repo_courier.dcu_benchmark --candidates data\dcu_eval\candidates_30.jsonl --cloud data\dcu_eval\cloud_screen_30.jsonl --dcu data\dcu_eval\dcu_screen_30.jsonl --conditions "Hygon BW DCU 64GB, Qwen3.5-4B bfloat16 eager enable_thinking=False, N=30" --out-md data\dcu_eval\ab_report_30.md
```

## 6. 实测运行截图归档位

- 图 1（海光 DCU 节点 N=30 实测推理完成日志）：已获取截图，待归档至 `docs/dcu-inference/screenshots/01_dcu_node_inference.png`
- 图 2（本地 225 项测试全过 + `dcu_inference import` 30/30 入库日志）：已获取截图，待归档至 `docs/dcu-inference/screenshots/02_import_sqlite_verify.png`
- 图 3（混合推理管线 `repo-courier-radar --screen-backend dcu_offline` 运行日志）：待归档至 `docs/dcu-inference/screenshots/03_hybrid_pipeline_run.png`
- 图 4（同批 A/B 实测对比输出）：待归档至 `docs/dcu-inference/screenshots/04_ab_benchmark_report.png`
