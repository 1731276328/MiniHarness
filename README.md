# MiniHarness

轻量级通用 Agent 运行时与实验平台（不依赖第三方 Agent 框架）。

> 当前版本：**第一阶段（最小通用 Agent）+ 第二阶段（Trace 与 V0 Benchmark 基线）**。第三至第六阶段（上下文工程、长期记忆与 Skill、执行可靠性、V1–V4 消融对比）严格暂未实现，仅在 [harness/interfaces.py](harness/interfaces.py) 与 [docs/architecture.md](docs/architecture.md) 中预留接口协议与架构规范。

## 当前已实现能力

### 第一阶段：最小通用 Agent
1. **统一模型调用协议与适配器**（`harness/messages.py`、`harness/models/`）
   - 基于 Pydantic 定义 `Message`（System / User / Assistant / Tool）、`ToolCall`、`TokenUsage`、`FinishReason`、`ModelResponse`。
   - 基于 `httpx` 实现 `OpenAICompatibleAdapter`，兼容 OpenAI、DeepSeek、Qwen（DashScope）、OpenRouter、vLLM、Ollama 等支持 Function Calling 的接口。
2. **最小 Agent Loop**（`harness/agent.py`）
   - 完整的 `Model -> Tool Call -> Tool Result -> Model` 异步迭代循环与 `MaxStepsExceeded` 步数保护。
3. **工具注册、Schema 校验与隔离执行**（`harness/tools/`）
   - 基于 Pydantic 自动生成确定性排序的 Function Calling JSON Schema，执行前严格校验参数。
   - **7 个内置工具**：`list_files`、`read_file`、`write_file`、`search_files`、`run_python`、`run_shell`、`calculate`。
   - **安全隔离**：文件工具通过 `WorkspaceGuard` 锁定在工作目录内；`run_python` / `run_shell` 通过 `IsolationBackend` 执行（优先 Docker，其次 macOS Seatbelt `sandbox-exec` 禁网与禁写工作区外路径，并清理密钥环境变量）。

### 第二阶段：Trace 与 V0 Benchmark 基线
1. **结构化 Agent Trace 系统**（`harness/tracing/`）
   - `JSONLTraceRecorder` 实现 `TraceSink` 协议，逐条刷盘记录模型输入消息、工具定义、可见输出、工具参数与结果、Token 消耗、延迟、错误及最终状态。
   - `TraceRedactor` 自动对 API Key、Bearer Token、敏感字段、邮箱与手机号进行脱敏。
2. **Trace 查看器**（`harness/tracing/viewer.py`）
   - 支持终端时间线视图（`--verbose` 可展开详情）以及零外部依赖的本地单文件 HTML 可交互查看器（`--html`）。
3. **固定版本 Benchmark 与 V0 基线运行器**（`benchmarks/`）
   - **20 道固定版本公开适配任务**（`miniharness-phase2-v1.0`，含 12 `dev` / 8 `test` 划分）：BFCL 基础与无关工具识别（4）、BFCL 多工具调用（4）、BFCL 多轮工具调用（4）、AgentBench SQLite 数据库（4）、AgentBench OS 工作区（4）。
   - **8 道压力测试任务**：覆盖长上下文约束保持、工具异常恢复、循环倾向、冲突记忆、大量干扰工具与中断恢复 6 类场景。
   - `BenchmarkRunner` 支持 V0 基线（20 题 × 3 次 = 60 次运行）、`Pass^k`（如 `Pass^3`）统计、Token/费用累计预算上限，以及 `summary.json`、`report.md` 与逐次 JSONL Trace 落盘。

## 环境配置

```bash
conda activate MiniHarness
cp .env.example .env
# 在 .env 中填入你的 MINIHARNESS_API_KEY / MINIHARNESS_BASE_URL / MINIHARNESS_MODEL
```

## 快速运行

### 1. 运行 Agent 并记录 Trace

```bash
python main.py --workspace examples/sample_workspace \
  --trace-dir experiments/results/manual_traces --show-trace \
  "查看工作目录中的 data.csv，按 group 统计 capacity_mah_g 和 retention_pct 的均值并生成 summary.md"
```

### 2. 查看 Trace（终端 / 本地 HTML）

```bash
python -m harness.tracing.viewer experiments/results/manual_traces/<run_id>.jsonl --verbose
python -m harness.tracing.viewer experiments/results/manual_traces/<run_id>.jsonl --html trace.html
```

### 3. 运行 V0 Benchmark 基线

```bash
# 查看固定的 20 道公开适配任务与 8 道压力测试任务目录（不调用模型）
python -m benchmarks.runner --suite all --list

# 先跑前 5 题评估平均 Token 消耗与预算
python -m benchmarks.runner --suite public --limit 5 --repeats 1 \
  --input-price-per-m 1.0 --output-price-per-m 2.0

# 运行完整 V0 基线（20 题 x 3 次 = 60 次运行，可设置累计费用上限）
python -m benchmarks.runner --suite public --repeats 3 \
  --max-total-cost 20.0 \
  --output-dir experiments/results/v0_baseline

# 运行 8 道自定义压力测试
python -m benchmarks.runner --suite stress --repeats 1 \
  --output-dir experiments/results/v0_stress
```

> 说明：公开任务为固定版本与自定义适配器构建的精选子集，结果仅用于 MiniHarness 内部版本对照与消融实验，不可表述为 BFCL / AgentBench 官方完整榜单成绩。

## 运行测试

```bash
conda activate MiniHarness
pytest -v
```
