# MiniHarness

轻量级通用 Agent 运行时与实验平台（不依赖第三方 Agent 框架）。

> 当前版本：**第一阶段（最小通用 Agent）+ 第二阶段（Trace 与 V0 Benchmark 基线）+ 第三阶段（上下文工程与 Prompt Cache）+ 第四阶段（长期记忆与 Skill 系统）**。第五至第六阶段（执行可靠性与断点续跑、V1–V4 综合消融实验）严格暂未实现，仅在 [harness/interfaces.py](harness/interfaces.py) 与 [docs/architecture.md](docs/architecture.md) 中预留接口契约。

## 当前已实现能力

### 第一阶段：最小通用 Agent
- 统一消息协议（`harness/messages.py`）与基于 `httpx` 的 `OpenAICompatibleAdapter`（`harness/models/`）。
- 最小框架无关 Agent Loop（`harness/agent.py`）及 7 个内置安全隔离工具（`harness/tools/`）。

### 第二阶段：Trace 与 V0 Benchmark 基线
- `JSONLTraceRecorder`、`TraceRedactor` 与终端 / 本地 HTML Trace 查看器（`harness/tracing/`）。
- 20 道固定版本公开适配任务（12 `dev` / 8 `test`）+ 8 道压力测试任务及 V0 基线运行器（`benchmarks/`）。

### 第三阶段：上下文工程与 Prompt Cache
- 分区域 `ContextBudget`（`harness/context/budget.py`）、四种无损压缩策略（`sliding_window` / `summarization` / `structured` / `selective_retrieval`）、`HistoryArchive`、`retrieve_history` 回查工具及不可压缩约束保护（`harness/context/compaction.py`、`manager.py`）。
- Prompt Cache 前缀稳定性优化与命中率分析（`harness/context/cache.py`），以及一键约束保留对比实验（`miniharness-context-exp`）。

### 第四阶段：长期记忆与 Skill 系统
1. **长期记忆系统（SQLite + FTS5）**（`harness/memory/`）
   - 基于 Python 内置 SQLite + FTS5（支持中英文双语分词 BM25 检索，无外部数据库依赖）。
   - 完整记录 8 项元数据（内容、类型 `semantic`/`episodic`/`procedural`、创建时间、来源、可信度、最后访问时间、作用范围、是否可变 `mutable`）。
   - **写入准入策略**（`MemoryWritePolicy`）过滤寒暄与低可信度噪声；**冲突解决机制**（`newest_wins`、`highest_confidence`、`keep_both_flagged` + 不可变记忆保护）。
   - **五种检索策略**：`none`、`inject_all`、`top_k_keyword`、`threshold_filter`、`retrieve_and_rerank`（融合 FTS5、词重叠、可信度、时间新鲜度与作用域，并输出检索理由）；配套 `save_memory` / `search_memory` 工具。
2. **渐进式 Skill 系统**（`skills/` + `harness/skills/`）
   - 内置 4 个真实 Skill：`csv-analysis`（含脚本）、`code-review`（含 AST 脚本）、`research-summary`、`data-visualization`。
   - **三层渐进加载**：Tier-1 仅索引紧凑元数据 -> Tier-2 按需通过 `load_skill` 加载详细说明 -> Tier-3 暴露 `scripts/` 路径。
   - **五种路由与检索方案**：`inject_all`、`keyword`（BM25 倒排索引）、`vector`（稀疏语义概念 + 3-gram 余弦相似度）、`hybrid`、`hierarchical`（先领域路由再域内排序），可扩展至 **100,000** 级模拟 Skill 索引（提供 `miniharness-skill-bench` 基准测试）。

## 环境配置

```bash
conda activate MiniHarness
cp .env.example .env
```

## 快速运行

```bash
# 1. 运行 Agent（同时启用 Trace、Structured 上下文压缩、SQLite 记忆与渐进 Skill）
python main.py --workspace examples/sample_workspace \
  --trace-dir experiments/results/phase4 --show-trace \
  --context-strategy structured --context-window 16000 \
  --memory-db experiments/results/memory.db --memory-strategy retrieve_and_rerank \
  --skills-dir skills --skill-strategy hybrid \
  "分析 data.csv，按 group 统计均值并生成 summary.md"

# 2. 运行 Phase 4 大规模 Skill 路由扩展性实验（10 ~ 100,000 模拟索引 + 4 个真实 Skill）
miniharness-skill-bench --scales 10 100 1000 10000 100000

# 3. 运行 Phase 3 压缩策略与约束保留对比实验
miniharness-context-exp --window 1200 --rounds 8

# 4. 运行 Phase 2 V0 Benchmark 基线
miniharness-bench --suite public --repeats 3 --max-total-cost 20.0 --output-dir experiments/results/v0_baseline

# 5. 查看任意 JSONL Trace（终端 / 本地 HTML）
miniharness-trace experiments/results/phase4/<run_id>.jsonl --verbose --html trace.html
```

## 运行测试

```bash
conda activate MiniHarness
pytest -v
```
