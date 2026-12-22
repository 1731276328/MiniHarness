# MiniHarness

**MiniHarness — 轻量级通用 Agent 运行时与实验平台**（不依赖第三方 Agent 框架，完整实现第一至第六阶段）。

## 项目核心模块（Phases 1–6 全部完成）

1. **第一阶段：最小通用 Agent**（`harness/messages.py`、`harness/models/`、`harness/agent.py`、`harness/tools/`）
   - 基于 Pydantic 定义统一消息协议与基于 `httpx` 的 `OpenAICompatibleAdapter`。
   - 框架无关异步 Agent Loop + 7 个安全隔离内置工具（`list_files`、`read_file`、`write_file`、`search_files`、`run_python`、`run_shell`、`calculate`），支持 `WorkspaceGuard` 路径与软链接隔离及 Docker / macOS Seatbelt 沙箱。
2. **第二阶段：Trace 与 V0 Benchmark 基线**（`harness/tracing/`、`benchmarks/`）
   - 结构化 `JSONLTraceRecorder`、`TraceRedactor` 密钥/PII 脱敏、终端与零外部依赖本地 HTML 查看器（`miniharness-trace`）。
   - 20 道固定版本公开适配任务（12 `dev` / 8 `test`：BFCL 12 题 + AgentBench DB/OS 8 题）+ 8 道压力测试任务及 V0 基线运行器（`miniharness-bench`）。
3. **第三阶段：上下文工程与 Prompt Cache**（`harness/context/`）
   - 分区域 `ContextBudget`、4 种无损压缩策略（`sliding_window` / `summarization` / `structured` / `selective_retrieval`）、`HistoryArchive`、`retrieve_history` 回查工具、不可压缩约束固定保护，以及 Prompt Cache 前缀稳定性与命中率分析（`miniharness-context-exp`）。
4. **第四阶段：长期记忆与 Skill 系统**（`harness/memory/`、`harness/skills/`、`skills/`）
   - 基于内置 SQLite + FTS5 的中英文长期记忆存储、写入准入、冲突解决与 5 种检索策略。
   - 4 个真实 Skill、三层渐进式加载与支持 10 万级索引的 5 策略 Skill 路由（`miniharness-skill-bench`）。
5. **第五阶段：Agent 执行可靠性**（`harness/runtime/`）
   - 8 类错误分类恢复（指数退避 + 429 动态降频 pacing）、工具权限与单次预算保护、4 类场景进度感知循环检测（区分合法轮询与无进展死循环）、SQLite 步级状态持久化 + WAL 幂等防重放与 `Agent.resume(run_id)` 断点续跑。
6. **第六阶段：综合对照、消融实验与 Trace 分析工具链**（`benchmarks/versions.py`、`metrics.py`、`experiments.py`、`experiments/`）
   - 预置 `V0`–`V4` 升级版本与 4 组 V4 消融配置（[v0_to_v4_progression.json](experiments/configs/v0_to_v4_progression.json)、[v4_ablations.json](experiments/configs/v4_ablations.json)）。
   - 自动采集全部 **10 项指标**（`Task Success Rate`、`Pass^3`、`Input/Output Tokens`、`Tool Calls`、`Invalid Calls`、`Wall Time`、`Recovery Rate`、`Constraint Retention`、`Cache Hit Rate`）并生成横向对比报告。
   - 内置实验预算计算器（支持从 5 题试跑结果自动标定完整预算）与 Trace 失败案例自动诊断草稿生成器（对齐 [TEMPLATE.md](experiments/notes/TEMPLATE.md)）。

## 环境配置

```bash
conda activate MiniHarness
cp .env.example .env
# 在 .env 中填入你的 MINIHARNESS_API_KEY / MINIHARNESS_BASE_URL / MINIHARNESS_MODEL
```

## 常用命令速查

```bash
# 1. 运行完整 Agent（支持 Trace + 上下文压缩 + 长期记忆 + 渐进 Skill + 可靠性检查点）
python main.py --workspace examples/sample_workspace \
  --reliable --checkpoint-db experiments/results/checkpoints.db --max-run-tokens 20000 \
  --context-strategy structured --memory-db experiments/results/memory.db \
  --skills-dir skills --trace-dir experiments/results/demo --show-trace \
  "分析 data.csv，绝对不能修改原始文件，按 group 统计均值并生成 summary.md"

# 2. 断点续跑
python main.py --workspace examples/sample_workspace \
  --reliable --checkpoint-db experiments/results/checkpoints.db --resume <run_id>

# 3. 估算完整 Benchmark 实验费用（支持直接参数估算或从 5 题试跑 summary.json 标定）
miniharness-exp --estimate-budget --tasks 20 --repeats 3 --versions 4 --avg-in 8000 --avg-out 1200 --in-price 4 --out-price 16
miniharness-exp --from-pilot experiments/results/pilot5/summary.json --tasks 20 --repeats 3 --versions 4 --in-price 4 --out-price 16

# 4. 运行 V0->V4 演进对照实验（开发集 12 题）与 V4 消融实验（保留测试集 8 题）
miniharness-exp --config experiments/configs/v0_to_v4_progression.json --max-total-cost 20.0
miniharness-exp --config experiments/configs/v4_ablations.json --max-total-cost 20.0

# 5. 从任意实验的 summary.json 自动生成 Trace 异常分析草稿
miniharness-exp --analyze-failures experiments/results/v0_to_v4_progression/V0/summary.json --notes-dir experiments/notes

# 6. 专项实验 & Trace 查看器
miniharness-context-exp --window 1200 --rounds 8
miniharness-skill-bench --scales 10 100 1000 10000 100000
miniharness-trace experiments/results/demo/<run_id>.jsonl --verbose --html trace.html
```

> **评测规范声明**：公开任务为固定版本（`miniharness-phase2-v1.0`）与自定义适配器构建的 20 题精选子集（12 `dev` / 8 `test`），实验结果仅用于 MiniHarness 内部版本对照与消融分析，不可表述为 BFCL / AgentBench 官方完整榜单成绩。

## 运行全部测试

```bash
conda activate MiniHarness
pytest -v
```
