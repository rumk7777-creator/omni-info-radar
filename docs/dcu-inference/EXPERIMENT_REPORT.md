# 实验报告：海光 BW DCU 64GB + Qwen3.5-4B 情报雷达第一阶段初筛接入

> **数据真实性声明**：本报告严格禁止使用模拟结果替代真实模型运行数据。下表中“评测数据集分布”为当前本地 SQLite（`data/radar.db`）的真实导出统计；“模型实测对比指标”均标明测试条件与样本量，海光 DCU 实测尚未回传的栏目明确标记为`[待海光 BW DCU 实测回填]`，待超算端运行 `scripts/dcu_qwen_screen.py` 并执行 `repo_courier.dcu_benchmark` 后直接回填真实数值。

## 1. 实验目标与分工架构

- **阶段一（AI 初筛）**：部署于 **海光 BW DCU 64GB** 试用算力的开源模型 **Qwen3.5-4B**，负责对公开候选情报进行低价值水帖过滤与初步六维评分，决定 `keep=true/false`。
- **阶段二（深度精析）**：原有云端大模型仅对通过阶段一筛选（`keep=true`）或阶段一缺失/畸形回退的候选条目执行深度证据精析，从而降低云端 API 调用次数与 Token 消耗。
- **降级与可靠性**：若 DCU 离线结果文件缺失、JSON 格式异常、`item_id` 无法对齐或核心维度自相矛盾，流水线自动回退至原有云端初筛/规则流程，不阻塞主链路。

## 2. 真实公开评测数据集（已脱敏导出）

数据来源：本地 `data/radar.db`（`unified_items` 表共 **432** 条真实公开情报，采集自 21 个核心信源）。导出过程严格采用白名单字段并执行密钥/偏好防泄漏扫描（`privacy_sanitized=true`, `leak_check_passed=true`），已剔除 `preferences`、`interests`、`exclusions`、`feedback`、`api_key`、`token`、`cookie`、`proxy` 等全部个人偏好与隐私字段。

| 评测集 | 文件路径 | 样本量 (N) | 覆盖信源数 | `full` | `summary` | `meta` | `title_only` |
| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: |
| 全量评测集 | `data/dcu_eval/candidates_100.jsonl` | **100** | 21 | 46 (长34 / 短12) | 31 (详15 / 简16) | 13 | 10 |
| 超算首测子集 | `data/dcu_eval/candidates_30.jsonl` | **30** | 19 | 14 (长11 / 短3) | 9 (详7 / 简2) | 4 | 3 |

完整信源与质量桶分布见 `data/dcu_eval/manifest.json`。

## 3. 实验条件记录

| 配置项 | 对照组（原有云端 API） | 实验组（海光 BW DCU + Qwen3.5-4B） |
| --- | --- | --- |
| 硬件环境 | 云端推理服务 | 海光 BW DCU 64GB（单卡） |
| 模型版本 | `[待填写真实云端模型名]` | `Qwen3.5-4B`（精度：`[待填写 bfloat16/fp16]`） |
| 推理框架 | OpenAI 兼容 API | `vLLM` / `PyTorch(DTK/ROCm)+Transformers` |
| 采样参数 | 默认生产配置 | `temperature=0.1, max_tokens=384` |
| 评测批次 | 首测 `N=30` / 全量 `N=100` | 同批 `N=30` / 全量 `N=100` |

## 4. 同批 A/B 实测对比结果

### 4.1 超算首测子集（测试条件：同批 `candidates_30.jsonl`，样本量 `N=30`）

| 指标 | 原有云端 API | 海光 BW DCU (Qwen3.5-4B) | 备注 |
| --- | ---: | ---: | --- |
| 有效输出率（合法 JSON 且通过契约校验） | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 分母 `N=30` |
| 筛选保留率（`keep=true` 占比） | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 分母为有效条数 |
| 异常/缺失自动回退条数 | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 自动回退云端流程 |
| 单条平均推理耗时 (ms) | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 端到端实测墙钟耗时 |
| P95 推理耗时 (ms) | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 反映长尾延迟 |
| 云端第二阶段精析调用量 | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | DCU 拦截后实际送精析数 |
| 云端 Token 消耗（输入 / 输出） | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 对比卸载前后的云端消耗 |
| 人工参考准确率 (Precision) | `[待人工标注后计算]` | `[待人工标注后计算]` | 需提供 `gold_30.jsonl` |
| 人工参考召回率 (Recall) | `[待人工标注后计算]` | `[待人工标注后计算]` | 需提供 `gold_30.jsonl` |

### 4.2 全量评测集（测试条件：同批 `candidates_100.jsonl`，样本量 `N=100`）

| 指标 | 原有云端 API | 海光 BW DCU (Qwen3.5-4B) | 备注 |
| --- | ---: | ---: | --- |
| 有效输出率 | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 分母 `N=100` |
| 筛选保留率 | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 分母为有效条数 |
| 单条平均推理耗时 / P95 (ms) | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 实测墙钟耗时 |
| 云端精析调用量与 Token 节省 | `[待实测回填]` | `[待海光 BW DCU 实测回填]` | 由 `dcu_benchmark` 自动汇总 |
| 人工参考准确率 / 召回率 / F1 | `[待人工标注后计算]` | `[待人工标注后计算]` | 需提供 `gold_100.jsonl` |

## 5. 端到端工程验证记录

- **自动化端到端测试**：`tests/test_dcu_inference_e2e.py` 覆盖分层脱敏导出、JSONL 结构化校验、`item_id` 对齐、SQLite `analyses` 持久化、DCU 阶段一拦截真实减少第二阶段云端调用、缺失/异常文件自动回退、以及 A/B 对比指标（含 Precision/Recall/F1）计算。
- **回填命令（超算实测完成后执行）**：

```cmd
uv run python -m repo_courier.dcu_benchmark ^
  --candidates data\dcu_eval\candidates_30.jsonl ^
  --cloud data\dcu_eval\cloud_screen_30.jsonl ^
  --dcu data\dcu_eval\dcu_screen_30.jsonl ^
  --conditions "Hygon BW DCU 64GB, Qwen3.5-4B bfloat16, N=30" ^
  --out-md data\dcu_eval\ab_report_30.md
```

## 6. 实测运行截图归档位

- 图 1（海光 DCU 节点推理与显存监控）：`docs/dcu-inference/screenshots/01_dcu_node_inference.png` `[待实测截图]`
- 图 2（本地导入对齐与 SQLite 持久化校验）：`docs/dcu-inference/screenshots/02_import_sqlite_verify.png` `[待实测截图]`
- 图 3（混合推理管线运行日志）：`docs/dcu-inference/screenshots/03_hybrid_pipeline_run.png` `[待实测截图]`
- 图 4（同批 A/B 实测对比输出）：`docs/dcu-inference/screenshots/04_ab_benchmark_report.png` `[待实测截图]`
