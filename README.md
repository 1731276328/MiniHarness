# MiniHarness

轻量级通用 Agent 运行时与实验平台（不依赖第三方 Agent 框架）。

> 当前版本：**第一至第五阶段已全部实现**（最小通用 Agent、Trace 与 V0 Benchmark、上下文工程与 Prompt Cache、长期记忆与 Skill 系统、执行可靠性与断点续跑）。**第六阶段（V0–V4 综合对照与消融实验体系）**暂未实现，下一步即可直接基于现有模块化 Hook 开展。

## 当前已实现能力（第一至第五阶段）

### 第一阶段：最小通用 Agent
- 统一消息协议（`harness/messages.py`）与基于 `httpx` 的 `OpenAICompatibleAdapter`（`harness/models/`）。
- 最小框架无关 Agent Loop（`harness/agent.py`）及 7 个内置安全隔离工具（`harness/tools/`）。

### 第二阶段：Trace 与 V0 Benchmark 基线
- `JSONLTraceRecorder`、`TraceRedactor` 与终端 / 本地 HTML Trace 查看器（`harness/tracing/`）。
- 20 道固定版本公开适配任务（12 `dev` / 8 `test`）+ 8 道压力测试任务及 V0 基线运行器（`benchmarks/`）。

### 第三阶段：上下文工程与 Prompt Cache
- 分区域 `ContextBudget`、四种无损压缩策略（`sliding_window` / `summarization` / `structured` / `selective_retrieval`）、`HistoryArchive`、`retrieve_history` 工具与不可压缩约束固定保护（`harness/context/`）。
- Prompt Cache 前缀稳定性优化与命中率分析（`miniharness-context-exp`）。

### 第四阶段：长期记忆与 Skill 系统
- 基于 SQLite + FTS5 的中英文长期记忆系统、写入准入、冲突解决与 5 种检索策略（`harness/memory/`）。
- 4 个真实 Skill（`skills/`）、三层渐进式加载与支持 10 万级索引的 5 策略 Skill 路由（`harness/skills/`、`miniharness-skill-bench`）。

### 第五阶段：Agent 执行可靠性（`harness/runtime/`）
1. **错误分类与退避恢复**（`policy.py`、`recovery.py`）：明确区分 API 超时、API 限流（429 指数退避 + 动态请求降频 pacing）、无效 JSON 参数、工具不存在（自动刷新可用工具列表）、工具执行失败、重复循环、预算耗尽与权限不足 8 类错误。
2. **权限控制与单次运行预算保护**（`ToolPermissionPolicy`、`RunBudgetGuard`）：支持工具黑名单、审批回调以及 Token/费用上限触发“保存状态并安全终止”。
3. **进度感知循环检测**（`ExecutionLoopDetector`）：准确区分“合法轮询（结果有进展）”与“无进展重复调用”、“多工具来回交替死循环（A->B->A->B）”及“不断重试已失败方案”，触发重规划并在持续无效时安全中止。
4. **步级状态持久化、WAL 幂等日志与断点续跑**（`SQLiteCheckpointStore`、`Agent.resume(run_id)`）：
   - 按步保存 `AgentState`，并通过 SQLite `action_journal` 实现写前日志（`IN_FLIGHT -> COMMITTED`）。
   - 若工具执行成功后状态保存失败，重启后直接复用已提交结果避免重复执行；若非幂等工具在提交前崩溃（处于 `IN_FLIGHT` 不确定窗口），严禁盲目重放，交由 `reconcile_handler` 状态核对或暂停等待人工确认（`RecoveryConflictError`）。

## 环境配置

```bash
conda activate MiniHarness
cp .env.example .env
```

## 快速运行

```bash
# 启用完整可靠性运行时（重试退避 + 循环检测 + 步级持久化 + 预算上限）
python main.py --workspace examples/sample_workspace \
  --reliable --checkpoint-db experiments/results/checkpoints.db --max-run-tokens 20000 \
  --context-strategy structured --trace-dir experiments/results/phase5 --show-trace \
  "分析 data.csv，按 group 统计均值并生成 summary.md"

# 从断点恢复中断的运行
python main.py --workspace examples/sample_workspace \
  --reliable --checkpoint-db experiments/results/checkpoints.db --resume <run_id>

# 运行阶段 3 / 阶段 4 / 阶段 2 内置实验与评测命令
miniharness-context-exp --window 1200 --rounds 8
miniharness-skill-bench --scales 10 100 1000 10000 100000
miniharness-bench --suite public --repeats 3 --max-total-cost 20.0 --output-dir experiments/results/v0_baseline
```

## 运行测试

```bash
conda activate MiniHarness
pytest -v
```
