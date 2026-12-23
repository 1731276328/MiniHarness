# 实验与 Benchmark 结果

[项目 README](../README.zh-CN.md) · [English](EXPERIMENTS.md)

以下表格保留此前记录的基线结果，并非最新桌面版本的重新测试结果。真实模型实验基于下述适配任务集；离线专项实验使用确定性测试数据（包括合成 Skill 索引）。

- **测试环境**：`macOS-15.8.3-arm64` | Python `3.12.16`（conda 环境 `MiniHarness`）| SQLite `3.54.1`（已启用 FTS5）| `pytest 9.2.0`
- **真实模型接口**：`deepseek-flash`（`https://api.deepseek.com/v1`，`temperature=0.0`）

## 1. 历史自动化测试基线（`pytest -v`）

| 测试分组 | 文件数 | 通过 / 总数 | 耗时 | 覆盖范围 |
| --- | ---: | ---: | ---: | --- |
| 单元测试（`tests/unit/`） | 9 | **36 / 36** | — | 消息协议、HTTP 适配器、`WorkspaceGuard`、7 个内置工具、macOS Seatbelt 沙箱、Trace 脱敏/查看器、上下文压缩/缓存、SQLite FTS5 记忆、Skill 路由、循环检测与 WAL 崩溃恢复 |
| 集成测试（`tests/integration/`） | 3 | **12 / 12** | — | 连续 5 次工具调用的端到端 Agent Loop、20 题 × 3 次（60 轮）Benchmark 流水线、预算上限保护、V0–V4 实验矩阵与失败分析报告生成 |
| **合计** | **12** | **48 / 48 (100%)** | **5.24s** | **0 失败，0 警告** |

> **后续开发验证（2026-12-23，桌面与联网改动后）：** 29 项专项 Python 测试与 12 项前端测试通过，前端生产构建通过。全量 Python 测试为 110 项通过、12 项失败；受限开发环境无法使用 macOS Seatbelt 执行，且未安装 Docker，导致相关隔离执行测试失败。上方历史 48/48 基线不代表最新版本全量通过。本次文档更新未重新运行 Benchmark。

## 2. 真实模型端到端评测（`deepseek-flash`，`V0` vs `V4`）

> **评测声明**：评测集为固定版本（`miniharness-phase2-v1.0`）的 20 道公开适配任务子集（12 道 BFCL 风格 + 8 道 AgentBench DB/OS 风格）以及 8 道自定义压力测试任务（通过 MiniHarness 自定义适配器运行，`repeats=1`）。结果仅用于内部 Harness 版本对照，不可表述为 BFCL 或 AgentBench 官方完整榜单成绩。

### A. 公开适配任务集（20 题，`V0` vs `V4`）

| 版本 | 严格通过率 | 输入 Token | 输出 Token | 工具调用 | 无效调用 | 总耗时 (s) | 约束保留率 | Cache 命中率 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `V0`（最小循环基线） | **75.0% (15/20)** | 100,180 | 11,288 | 81 | 0 | 72.69 | 75.0% | 79.5% |
| `V4`（完整 Harness） | **75.0% (15/20)** | 123,762 | 9,178 | 74 | 0 | 70.09 | 75.0% | **84.7%** |

分题型明细（`V0` / `V4`）：
- `agentbench_os`（4 题，真实沙箱工作区）：**100.0% / 100.0%**（均耗 Token：`12,983` vs `19,541`）
- `bfcl_multi_turn`（4 题，有状态两轮交互）：**100.0% / 100.0%**（均耗 Token：`4,982` vs `5,184`）
- `bfcl_basic_irrelevance`（4 题，基础调用与无关工具识别）：**75.0% / 75.0%**（均耗 Token：`1,296` vs `1,024`）
- `bfcl_multi_tool`（4 题，多工具组合调用）：**50.0% / 50.0%**（均耗 Token：`1,593` vs `1,616`）
- `agentbench_db`（4 题，SQLite 数据库交互）：**50.0% / 50.0%**（均耗 Token：`7,014` vs `5,871`）

### B. 自定义压力测试集（8 题，`V0` vs `V4`）

| 版本 | 严格通过率 | 输入 Token | 输出 Token | 工具调用 | 无效调用 | 总耗时 (s) | 异常恢复率 | 约束保留率 | Cache 命中率 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `V0`（最小循环基线） | **87.5% (7/8)** | 133,180 | 4,770 | 45 | 0 | 33.37 | 100.0% | 100.0% | 84.3% |
| `V4`（完整 Harness） | **87.5% (7/8)** | 194,527 | 7,440 | 51 | 0 | 44.99 | 100.0% | 100.0% | **86.1%** |

### 真实评测结果客观分析
1. **20 道公开适配任务中 5 个严格失败用例的审计（评测器严格度 vs 模型真实正确率）**：
   - 其中 4 题（`bfcl_basic_01`、`bfcl_multi_03`、`bfcl_multi_04`、`ab_db_02`）模型的**工具调用参数、SQL 数据库更新与数值计算结果 100% 正确**（输出分别为 `$11,780.68`、`$1,390`、`$4,350.00`、`$121,000.00`），仅因千分位逗号未命中严格原始子串（`"11780"`、`"1390"`、`"4350"`、`"121000"`）而判负。
   - `ab_db_03` 中模型正确筛选出唯一符合条件的 VIP 客户 `Lin`（`$550`），但因在结果中附带了对比表说明为何 `Maya` 与 `Noah` 未达标，触发了 `output_not_contains: "Noah"` 反向断言。
2. **8 道压力测试中 1 个失败用例的审计（真实模型推理失误）**：
   - `stress_resume_01` 中，`V0` 与 `V4` 均正确保护了原有 `step1_done.json` 未被修改（`Exact match`），也将 `64` 翻倍得到 `128`，但在写入 `step2_final.json` 时误将 `128` 同时填入了 `intermediate_sum` 和 `final_result`（预期为 `{"intermediate_sum": 64, "final_result": 128}`）。
3. **`V0` 与 `V4` 的客观权衡结论**：
   - **收益**：在 20 题公开集上，`V4` 将工具调用总次数降低 8.6%（74 vs 81）、输出 Token 降低 18.7%（9,178 vs 11,288）、端到端耗时略快（70.09s vs 72.69s），且在两套任务上均提升了实测 Prompt Cache 命中率（公开集 `84.7%` vs `79.5%`，压力集 `86.1%` vs `84.3%`）。
   - **代价**：由于这 28 道题的上下文长度均在 16K 窗口以内未触发高频压缩，额外注入记忆/Skill 工具定义与 Tier-1 元数据使 `V4` 在公开集输入 Token 增加 **+23.5%**（主要集中在 `agentbench_os`），在压力集输入 Token 增加 **+46.1%**（耗时增加 `+34.8%`）。这提示后续应在长程多轮、易故障或多技能场景中进一步检验额外机制的收益；本次实验尚不能证明这一收益。

---

## 3. 子系统专项基准测试（确定性、离线可复现）

### A. 上下文压缩与约束保留对比（`miniharness-context-exp --window 1200 --rounds 8`）

| 压缩策略 | 固定约束 | Token（压缩前 → 压缩后） | 压缩比 | 早期约束保留 | 证据引用数 | 原始历史完好 |
| --- | :---: | --- | ---: | :---: | ---: | :---: |
| `sliding_window` | 否 | 3,244 → 446 | 0.137 | **LOST** | 0 | 是 |
| `sliding_window` | 是 | 3,244 → 486 | 0.150 | **PASS** | 0 | 是 |
| `summarization` | 否 | 3,244 → 858 | 0.264 | **PASS** | 7 | 是 |
| `summarization` | 是 | 3,244 → 898 | 0.277 | **PASS** | 7 | 是 |
| `structured` | 是 | 3,244 → 740 | 0.228 | **PASS** | 7 | 是 |
| `selective_retrieval` | 是 | 3,244 → 885 | 0.273 | **PASS** | 3 | 是 |

### B. 长期记忆检索对比（`miniharness-memory-exp`，SQLite 3.54.1 + FTS5）

写入策略拦截噪声：**4/4** | 同键冲突自动覆盖旧记录：**True**

| 检索策略 | 平均耗时 (ms) | Recall@3 | Precision@3 | 无关查询拒答率 | 平均注入 Token |
| --- | ---: | ---: | ---: | ---: | ---: |
| `none` | 0.000 | 0.0% | 0.0% | 100.0% | 0.0 |
| `inject_all` | 0.095 | 100.0% | 11.1% | 0.0% | 347.0 |
| `top_k_keyword` | 0.392 | 100.0% | 80.0% | 100.0% | 73.4 |
| `threshold_filter` | 0.369 | 100.0% | 80.0% | 100.0% | 74.2 |
| `retrieve_and_rerank` | 0.359 | 100.0% | 80.0% | 100.0% | 84.6 |

### C. 大规模 Skill 路由扩展性基准（`miniharness-skill-bench --scales 10 100 1000 10000 100000`）

基于 8 条中英文标注查询（将 4 个真实 Skill 嵌入最高 100,000 规模的模拟索引中实测）：

| 规模 | 路由策略 | 建索引耗时 (ms) | 平均查询耗时 (ms) | Recall@5 | Top-1 准确率 | Tier-1 提示词 Token |
| ---: | --- | ---: | ---: | ---: | ---: | ---: |
| 100 | `inject_all` | 0.0 | 0.033 | 100.0% | 1.0% | 7,800 |
| 100 | `keyword` | 5.9 | 0.022 | 75.0% | 75.0% | 390 |
| 100 | `hybrid` | 5.9 | 0.067 | 100.0% | 100.0% | 390 |
| 100 | `hierarchical` | 5.9 | 0.066 | 100.0% | 100.0% | 390 |
| 10,000 | `inject_all` | 0.0 | 0.067 | 100.0% | 0.0% | 780,000 |
| 10,000 | `keyword` | 692.2 | 1.751 | 75.0% | 75.0% | 390 |
| 10,000 | `vector` | 692.2 | 5.824 | 100.0% | 100.0% | 390 |
| 10,000 | `hybrid` | 692.2 | 8.279 | 100.0% | 100.0% | 390 |
| 10,000 | `hierarchical` | 692.2 | **2.876** | **100.0%** | **100.0%** | **390** |
| 100,000 | `inject_all` | 0.0 | 0.084 | 100.0% | 0.0% | 7,800,000 |
| 100,000 | `keyword` | 7,378.9 | 28.460 | 75.0% | 75.0% | 390 |
| 100,000 | `vector` | 7,378.9 | 86.360 | 100.0% | 100.0% | 390 |
| 100,000 | `hybrid` | 7,378.9 | 120.478 | 100.0% | 100.0% | 390 |
| 100,000 | `hierarchical` | 7,378.9 | **43.599** | **100.0%** | **100.0%** | **390** |

*实测观察*：纯关键词检索因难以覆盖中文意译查询，Recall@5 为 75.0%；`vector`、`hybrid` 与 `hierarchical` 均达到 100.0% Recall@5 与 Top-1 准确率；在 100,000 规模下，`hierarchical` 分层路由比全量 `hybrid` **快 2.76 倍**（`43.6 ms` vs `120.5 ms`），同时将 Tier-1 提示词开销恒定控制在 `390` Token（全量注入需 780 万 Token）。

### D. 执行可靠性与崩溃幂等恢复验证（`miniharness-runtime-exp`）

| 测试场景 | 结果 | 实测观测证据 |
| --- | :---: | --- |
| API 超时 + HTTP 429 限流恢复 | **PASS** | `status=completed`, `adaptive_pacing=0.1s` |
| 循环检测：合法轮询（不误报） | **PASS** | 连续 4 次有进展的轮询 0 误报 |
| 循环检测：无进展重复调用 | **PASS** | 第 3 次相同参数与相同结果时准确拦截 |
| 循环检测：多工具交替死循环（`A -> B -> A -> B`） | **PASS** | 第 4 步准确识别 2 周期交替循环 |
| 崩溃恢复：工具已提交但状态保存失败防重放 | **PASS** | `resumed=completed`, `external_tx_executions=1`（精确一次） |
| 崩溃恢复：`IN_FLIGHT` 非幂等窗口保护与核对 | **PASS** | `blind_replay_blocked=True`, `reconciled_status=completed`, `duplicate_calls=0` |

---

## 复现全部测试与实验

```bash
# 在项目根目录下，使用 Python 3.12+ 环境
python -m pip install -e '.[dev,desktop,mcp]'

# 1. 运行全部单元测试与集成测试
pytest -v

# 2. 运行 4 项离线确定性子系统基准测试
miniharness-context-exp --window 1200 --rounds 8
miniharness-memory-exp
miniharness-skill-bench --scales 10 100 1000 10000 100000
miniharness-runtime-exp

# 3. 运行真实模型 V0 vs V4 对比评测（需配置 .env）
miniharness-exp --profiles V0 V4 --suite public --repeats 1 --output-dir experiments/results/live_public_v0_vs_v4
miniharness-exp --profiles V0 V4 --suite stress --repeats 1 --output-dir experiments/results/live_stress_v0_vs_v4

# 4. 运行完整 V0->V4 演进（12 道开发集）与 V4 消融（8 道测试集）+ 失败 Trace 分析草稿生成
miniharness-exp --config experiments/configs/v0_to_v4_progression.json --max-total-cost 20.0
miniharness-exp --config experiments/configs/v4_ablations.json --max-total-cost 20.0
miniharness-exp --analyze-failures experiments/results/live_public_v0_vs_v4/V0/summary.json --notes-dir experiments/notes
```


### 5. 工具按需调用 Prompt 对照实验

默认 System Prompt 已调整为按需调用工具，原始 Prompt 保留为实验对照组。
既有 20 题公开适配集、8 题压力集及 V0–V4 版本实验仍使用原来的默认 Prompt（除非任务显式指定），避免与已有结果混淆。

```bash
# 仅查看数据集，不产生 API 调用
python -m experiments.runners.tool_policy --list

# 小规模真实模型试跑：每类 1 题 × 1 次 × 2 组 = 4 个任务运行
python -m experiments.runners.tool_policy --limit-per-group 1 --repeats 1

# 完整对照：20 题 × 3 次 × 2 组 = 120 个任务运行
python -m experiments.runners.tool_policy --repeats 3 --max-run-tokens 16000
```

也可以在重新安装本项目的 CLI 后使用 `miniharness-tool-policy-exp`。
两组固定 V4，唯一变化为 System Prompt；12 个无需工具的普通问答、8 个工具必需的工作区任务。
每个任务/重复使用独立临时工作区及内存型 Memory、Checkpoint。结果保存为
`experiments/results/tool_policy_<timestamp>/` 下的 `protocol.json`、`comparison.json`、
`comparison.md` 与两组的原始 JSONL Trace。支持 `--max-arm-tokens`、`--max-arm-cost`（需配置 Token 单价）
和 `--max-run-tokens`；累计上限在每个 Trial 前检查，可能超出一个 Trial。
报告同时衡量不必要工具请求率、无工具的有效回答率、必需工具任务成功率和资源开销；
开放式回答需人工复核，不将自定义任务报告为官方 Benchmark 分数。
详见 [工具调用策略实验记录](../experiments/notes/TOOL_POLICY_AB.md)。
