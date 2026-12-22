# MiniHarness

轻量级通用 Agent 运行时与实验平台。

> 当前版本：**第一阶段（最小通用 Agent）**。第二至第六阶段（Trace/Benchmark、上下文工程、长期记忆与 Skill、执行可靠性、消融评测）严格暂未实现，仅在 [harness/interfaces.py](harness/interfaces.py) 与 [docs/architecture.md](docs/architecture.md) 中预留接口协议和架构规范。

## 当前已实现能力

1. **统一模型调用协议与适配器**（`harness/messages.py`、`harness/models/`）
   - 基于 Pydantic 定义 `Message`（System / User / Assistant / Tool）、`ToolCall`、`TokenUsage`、`FinishReason`、`ModelResponse`。
   - 基于 `httpx` 实现 `OpenAICompatibleAdapter`，兼容 OpenAI、DeepSeek、Qwen（DashScope）、OpenRouter、vLLM、Ollama 等支持 Function Calling 的接口。
2. **最小 Agent Loop**（`harness/agent.py`）
   - 完整的 `Model -> Tool Call -> Tool Result -> Model` 异步迭代循环与 `MaxStepsExceeded` 步数保护。
   - 仅保留面向 Phase 2 (`TraceSink`) 与 Phase 3 (`ContextManager`) 的可选协议注入点（默认 `None`）。
3. **工具注册、Schema 校验与隔离执行**（`harness/tools/`）
   - 基于 Pydantic 自动生成 Function Calling JSON Schema（按工具名确定性排序），执行前严格校验参数。
   - **7 个内置工具**：`list_files`、`read_file`、`write_file`、`search_files`、`run_python`、`run_shell`、`calculate`。
   - **安全隔离**：文件工具通过 `WorkspaceGuard` 锁定在指定工作目录（防御 `..` 路径穿越与软链接逃逸）；`run_python` 与 `run_shell` 通过 `IsolationBackend` 执行（优先 Docker 容器，其次 macOS Seatbelt `sandbox-exec` 禁止网络与工作区外写入，并清理环境变量中的密钥）。

## 环境配置

```bash
conda activate MiniHarness
cp .env.example .env
# 在 .env 中填入你的 MINIHARNESS_API_KEY / MINIHARNESS_BASE_URL / MINIHARNESS_MODEL
```

## 快速运行

```bash
# 示例 1：分析示例实验数据 CSV 并生成报告（多步工具调用）
python main.py --workspace examples/sample_workspace \
  "查看工作目录中的 data.csv，按 group 统计 capacity_mah_g 和 retention_pct 的均值并生成 summary.md"

# 示例 2：定位并修复 buggy_calc.py 中的错误并运行验证
python main.py --workspace examples/sample_workspace \
  "检查 buggy_calc.py 并运行它，修复其中的错误后再次运行验证"

# 交互模式
python main.py --workspace examples/sample_workspace
```

## 运行测试

```bash
conda activate MiniHarness
pytest -v
```

详细架构设计与后续阶段接口规范见 [docs/architecture.md](docs/architecture.md)。
