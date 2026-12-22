# MiniHarness

轻量级通用 Agent 运行时与实验平台（不依赖第三方 Agent 框架）。

> 当前版本：**第一阶段（最小通用 Agent）+ 第二阶段（Trace 与 V0 Benchmark 基线）+ 第三阶段（上下文工程与 Prompt Cache）**。第四至第六阶段（长期记忆与 Skill、执行可靠性、V1–V4 综合消融对比）严格暂未实现，仅在 [harness/interfaces.py](harness/interfaces.py) 与 [docs/architecture.md](docs/architecture.md) 中预留接口协议与架构规范。

## 当前已实现能力

### 第一阶段：最小通用 Agent
1. **统一模型调用协议与适配器**（`harness/messages.py`、`harness/models/`）：Pydantic 统一消息模型 + 基于 `httpx` 的 `OpenAICompatibleAdapter`。
2. **最小 Agent Loop**（`harness/agent.py`）：框架无关的异步迭代循环与 `MaxStepsExceeded` 步数保护。
3. **工具注册、Schema 校验与隔离执行**（`harness/tools/`）：7 个内置工具（`list_files`、`read_file`、`write_file`、`search_files`、`run_python`、`run_shell`、`calculate`），工作目录防穿越/软链接隔离 + Docker / macOS Seatbelt 沙箱。

### 第二阶段：Trace 与 V0 Benchmark 基线
1. **结构化 Agent Trace 系统**（`harness/tracing/`）：`JSONLTraceRecorder` 实时记录全链路事件，`TraceRedactor` 自动脱敏密钥与 PII。
2. **Trace 查看器**（`harness/tracing/viewer.py`）：支持终端时间线视图与零外部依赖的本地单文件 HTML 可交互查看器。
3. **固定版本 Benchmark 与 V0 基线运行器**（`benchmarks/`）：20 道固定版本公开适配任务（12 `dev` / 8 `test`）+ 8 道压力测试任务，支持 `Pass^3`、费用/Token 预算上限与 Markdown/JSON 报告输出。

### 第三阶段：上下文工程与 Prompt Cache
1. **分区域 Context Budget**（`harness/context/budget.py`）：支持 32K 默认预算分区（系统指令 / 工具定义 / 记忆与技能预留 / 任务历史 / 当前输入 / 输出预留）及任意窗口按比例缩放（`ContextBudget.for_window`），内置离线中英文 Token 估算器。
2. **四种无损压缩策略**（`harness/context/compaction.py`）：
   - `sliding_window`：保留最近原子交互轮次（保证 `tool_calls` 与 `tool` 响应成对不孤立）。
   - `summarization`：LLM 摘要 + 离线抽取式兜底。
   - `structured`：将历史压缩为结构化 `StructuredTaskState`（`goal`、`constraints`、`completed_steps`、`pending_steps`、`known_facts`、`artifacts`、`unresolved_errors`、`evidence_refs`），与普通对话历史分离。
   - `selective_retrieval`：将原始历史归档到 `HistoryArchive`，按需检索高相关历史证据并支持通过 `retrieve_history` 工具回查原始记录。
   - 压缩**绝不删除** `Agent.messages` 原始历史，仅改变下一次模型调用的工作上下文，并在 Trace 中记录 `context.modify` 事件。
3. **压缩后信息丢失防护**：自动提取并固定不可压缩用户约束（`mark_non_compressible`、`preserve_constraints=True`），提供一键对比实验 `miniharness-context-exp`。
4. **Prompt Cache 优化与分析**（`harness/context/cache.py`）：固定 System Prompt 前缀、检测动态时间戳破坏缓存的风险、确定性工具 Schema 排序、跨轮次前缀稳定性与厂商返回 `cached_tokens` 命中率统计，以及静态/动态工具加载的缓存收益分析器。

## 环境配置

```bash
conda activate MiniHarness
cp .env.example .env
# 在 .env 中填入你的 MINIHARNESS_API_KEY / MINIHARNESS_BASE_URL / MINIHARNESS_MODEL
```

## 快速运行

### 1. 运行 Agent（可开启 Trace 与 Phase 3 上下文压缩）

```bash
python main.py --workspace examples/sample_workspace \
  --trace-dir experiments/results/manual_traces --show-trace \
  --context-strategy structured --context-window 16000 \
  "查看工作目录中的 data.csv，绝对不能修改原始文件，按 group 统计均值并生成 summary.md"
```

### 2. 查看 Trace（终端 / 本地 HTML）

```bash
miniharness-trace experiments/results/manual_traces/<run_id>.jsonl --verbose --html trace.html
```

### 3. 运行 Phase 3 压缩策略与约束保留对比实验（离线即可运行）

```bash
miniharness-context-exp --window 1200 --rounds 8
```

### 4. 运行 V0 Benchmark 基线

```bash
miniharness-bench --suite all --list
miniharness-bench --suite public --limit 5 --repeats 1
miniharness-bench --suite public --repeats 3 --max-total-cost 20.0 --output-dir experiments/results/v0_baseline
```

> 说明：公开任务为固定版本与自定义适配器构建的精选子集，结果仅用于 MiniHarness 内部版本对照与消融实验，不可表述为 BFCL / AgentBench 官方完整榜单成绩。

## 运行测试

```bash
conda activate MiniHarness
pytest -v
```
