<div align="center">
  <img src="desktop/src-tauri/icons/128x128.png" alt="MiniHarness 图标" width="80" />
  <h1>MiniHarness</h1>
  <p><strong>一个可观测的 Agent 运行时与桌面实验平台</strong></p>
  <p>不依赖 Agent 框架，从零实现工具调用、上下文管理、执行控制与实验评测。</p>
  <p>Python 3.12+ · Pydantic · FastAPI · Vue 3 · Tauri 2 · SQLite / FTS5</p>
  <p><a href="README.md">English</a> · <a href="#快速开始">快速开始</a> · <a href="#系统架构">系统架构</a> · <a href="docs/EXPERIMENTS.zh-CN.md">实验结果</a> · <a href="LICENSE">MIT License</a></p>
</div>

![MiniHarness 真实执行轨迹及 Trace 检查器](docs/screenshots/trace.jpg)

*真实运行截图：在本地桌面端开发界面执行示例工作区任务，展示模型响应、工具调用、沙箱状态、Token 用量、耗时及所选工具的参数与结果。侧边栏仅筛选显示示例会话。*

## 为什么开发 MiniHarness？

LLM 本身负责生成内容与工具调用意图，而 Harness 是围绕模型的运行时控制层：负责组织输入、暴露和执行工具、管理上下文与记忆、处理异常、恢复状态以及记录执行过程。

MiniHarness 使用原生 Python 实现这些机制，不依赖 LangChain、LangGraph、AutoGen、CrewAI 或 AgentScope。项目的目标不只是一个聊天客户端，而是让 Agent 的运行机制能够被观察、控制和量化评估。

- **Agent Runtime：** 模块化的 Agent Loop，独立的模型适配、工具、上下文、记忆与执行恢复接口。
- **Desktop Lab：** 面向本地工作区的桌面实验客户端，管理会话、项目、执行轨迹与扩展能力。
- **Experiments：** 通过同模型、同任务条件下的版本对照与消融实验，衡量 Harness 的功能收益和资源开销。

## 桌面客户端

### 工作区与会话

![MiniHarness 任务输入区与工作区导航](docs/screenshots/workspace.jpg)

支持独立对话与按项目文件夹组织会话，在输入区直接切换工作目录、模型与 Harness 配置；查看累计历史 Token 用量，固定重要约束，并继续已有对话。

### 扩展管理

![MiniHarness 扩展发现与安装界面](docs/screenshots/extensions.jpg)

支持 MCP 服务发现与配置、通过 URL 预览并安装 `SKILL.md`、导入 MCP JSON 配置。扩展在本地管理，发现页中的项目不会未经确认自动安装或授权。

### 受控联网

![MiniHarness 联网权限及 Provider 配置](docs/screenshots/network.jpg)

支持禁用联网、逐次审批和允许公开网页读取三种模式，可配置 DeepSeek / Brave 搜索、本地 HTTP / DeepSeek 网页抓取、请求次数及超时限制。下载仍需审批，Shell 和 Python 沙箱权限独立管理。内置联网工具默认禁用，Provider 可用性取决于配置及凭证。

详细配置、凭证要求和能力限制见[扩展使用指南](docs/EXTENSIONS.md)。

## 核心能力

| 模块 | 实现内容 |
| --- | --- |
| **Agent Loop 与模型适配** | Pydantic 消息和工具调用协议、异步 OpenAI-compatible HTTP 接口、按需调用工具、结束原因处理、Provider 返回的缓存 Token 统计。 |
| **工具与沙箱** | 7 个核心工具：`list_files`、`read_file`、`write_file`、`search_files`、`run_python`、`run_shell`、`calculate`；工作区路径校验、结构化异常与 Docker / macOS Seatbelt 隔离。 |
| **上下文工程** | 分区 Token 预算、原始历史归档、滑动窗口 / 摘要 / 结构化 / 选择性检索四种压缩策略；关键约束 Pin 保护与 Prompt Cache 分析。 |
| **长期记忆** | SQLite + FTS5、中英双语检索、五种检索策略、记忆写入准入、冲突解决和不可变记忆。 |
| **Skill 与 MCP** | 三层渐进式 Skill 加载、五种路由策略；授权后动态注册 stdio / Streamable HTTP MCP 工具。 |
| **执行可靠性** | 错误分类、重试退避、动态降频、Token 与成本预算、权限审批、进度感知循环检测、检查点和幂等执行日志。 |
| **可观测性** | JSONL Trace、脱敏、模型请求与响应、工具参数与结果、耗时与 Token 统计；终端 / HTML 查看器、桌面 Run Inspector 与 SSE 执行事件。 |
| **实验评测** | V0–V4 版本对照、公开适配任务、压力测试、专项实验与按需工具调用 Prompt A/B 实验。 |

## 系统架构

```mermaid
flowchart TD
    UI[Vue / Tauri 桌面客户端] --> API[FastAPI 本地 Sidecar]
    CLI[Python CLI] --> LOOP[Agent Loop]
    API --> LOOP
    LOOP <--> LLM[OpenAI-compatible 模型适配器]
    LOOP --> CTX[上下文预算与压缩]
    LOOP --> MEM[长期记忆与 Skill 路由]
    LOOP --> TOOLS[工具注册与权限控制]
    TOOLS --> WS[工作区工具 / 沙箱]
    TOOLS --> WEB[受控联网网关]
    TOOLS --> MCP[授权 MCP 服务]
    LOOP --> OBS[Trace 与检查点日志]
    OBS --> API
    BENCH[Experiments / V0-V4] --> LOOP
```

核心运行时不反向依赖桌面服务端、实验代码或测试代码；GUI、CLI 和实验运行器复用同一套 Agent Runtime。

```text
MiniHarness/
├── src/harness/          # Agent Loop、模型、工具、上下文、记忆、技能
│   ├── runtime/          # 预算、权限、错误恢复、检查点
│   ├── tracing/          # JSONL Trace 记录与查看器
│   ├── network/          # 公开网页网关与 Provider
│   └── mcp/              # MCP 客户端与工具集成
├── server/               # FastAPI Sidecar、会话与扩展管理
├── desktop/              # Vue 3 / TypeScript 前端与 Tauri 桌面外壳
├── skills/               # 内置及已安装的 SKILL.md 技能目录
├── experiments/          # 数据集、适配器、版本配置与实验运行器
├── tests/                # 运行时、服务端及扩展测试
├── examples/             # 示例工作区
├── docs/                 # 架构、扩展指南、实验结果与截图
└── main.py               # CLI 入口
```

## 快速开始

### 1. 安装 Python 环境与配置模型

需要 Python 3.12 或以上。桌面端开发还需要 Node.js（建议 20.19+ 或 22.12+）、npm、Rust 及 Tauri 对应平台的构建依赖。目前主要桌面开发环境为 macOS。

```bash
# 在项目根目录中执行
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,desktop,mcp]'
test -f .env || cp .env.example .env
```

在 `.env` 中设置 API Key、Base URL 与模型名称，例如：

```dotenv
MINIHARNESS_API_KEY=your-api-key-here
MINIHARNESS_BASE_URL=https://api.deepseek.com/v1
MINIHARNESS_MODEL=deepseek-chat
```

模型名称需与你实际使用的 API 服务兼容。也可以在桌面端 **Settings** 中配置模型。不要将 `.env` 提交至 Git。

### 2. 启动桌面客户端

```bash
# 在项目根目录，且已激活 Python 环境
export MINIHARNESS_PYTHON="$(command -v python)"
cd desktop
npm ci
npm run tauri dev
```

Tauri 会启动本地 Python Sidecar 和前端。若只需要浏览器开发预览，可在项目根目录开启两个终端：

```bash
# 终端 1（已激活 Python 环境）
python -m uvicorn server.app:app --host 127.0.0.1 --port 8765
```

```bash
# 终端 2
cd desktop
npm ci
npm run dev
```

访问 `http://localhost:1420`。开发 API 应仅监听本机回环地址，不应将浏览器开发模式直接用于远程部署。

### 3. 使用 CLI

```bash
python main.py --workspace examples/sample_workspace \
  --reliable --checkpoint-db experiments/results/checkpoints.db \
  --max-run-tokens 20000 --context-strategy structured \
  --memory-db experiments/results/memory.db --skills-dir skills \
  --trace-dir experiments/results/demo --show-trace \
  "Inspect data.csv without modifying it and summarize its key statistics."
```

恢复中断任务与检查 Trace：

```bash
python main.py --workspace examples/sample_workspace \
  --reliable --checkpoint-db experiments/results/checkpoints.db --resume RUN_ID

miniharness-trace experiments/results/demo/RUN_ID.jsonl --verbose --html trace.html
```

将 `RUN_ID` 替换为实际运行 ID。执行 Shell/Python 工具需要可用的隔离后端（macOS Seatbelt 或 Docker），自动选择模式不会静默降级为无隔离执行。

## 本地数据与持久化

桌面客户端由 Python Sidecar 负责持久化，默认保存在 **`~/.miniharness/`**，而非项目源码目录。可以在启动客户端或服务端前设置环境变量 `MINIHARNESS_DESKTOP_DATA_DIR` 自定义数据路径。

| 文件 / 目录 | 保存内容 |
| --- | --- |
| `memory.db` | 长期记忆条目及 SQLite FTS5 检索索引。 |
| `checkpoints.db` | 序列化 Agent 状态、对话消息、步骤检查点和用于恢复的执行日志。 |
| `runs_meta.json` | 会话 / 运行列表，包括标题、任务摘要、最近一次输出、状态、用量、工作区与项目关联。 |
| `traces/` | 每个 Run 对应的 JSONL 执行轨迹，包括模型请求与响应、工具结果。 |
| `projects.json` | 项目定义与工作目录位置。 |
| `desktop_settings.json` | 客户端配置、模型连接配置与已保存的 API Key。 |
| `extensions.json` | 联网权限策略与 MCP 服务配置。 |

Skill 默认存放在项目下的 `skills/` 目录；任务产出文件留在所选工作区中。CLI 则通过 `--memory-db`、`--checkpoint-db`、`--trace-dir` 和 `--skills-dir` 显式指定路径，不会自动共用桌面端数据库。

迁移或备份时，先退出客户端并停止 Sidecar，再复制整个数据目录（如存在 SQLite `-wal` / `-shm` 文件，也一并复制）、Skill 目录及需要保留的工作区。**不要将本地数据目录上传 Git 或公开分享。** 模型配置会在本地存储凭证，即使 Trace 有脱敏机制，数据库和轨迹仍可能包含私人对话内容。

## 实验与评测

实验体系主要检验增加 Harness 机制是否能提升 Agent 任务执行质量，以及它所带来的 Token、时延和复杂度开销。以下为此前使用 `deepseek-flash` 真实模型得到的基线（`repeats=1`）：

| 公开适配任务集（20 题） | V0 · 极简 Loop | V4 · 完整 Harness |
| --- | ---: | ---: |
| 严格任务成功率 | 15/20（75%） | 15/20（75%） |
| 工具调用次数 | 81 | 74 |
| 输入 Token | 100,180 | 123,762 |
| 输出 Token | 11,288 | 9,178 |
| Provider 缓存命中率 | 79.5% | 84.7% |
| 总耗时 | 72.69 s | 70.09 s |

本次 V4 对比中工具调用次数和输出 Token 有所减少，但输入 Token 增加，严格成功率并未提升。在 8 题压力测试集中，V0 和 V4 均通过 7/8 题，V4 的输入 Token（194,527 vs 133,180）及耗时（44.99 s vs 33.37 s）均更高。小规模单次重复的适配任务仅用于项目内部比较，不是 BFCL 或 AgentBench 的官方排行榜成绩。

完整实验文档保留原有测试基线、全部结果及失败案例分析，包含上下文压缩、长期记忆检索、10 万规模合成索引的 Skill 路由、运行恢复，以及复现命令。同时保留按需调用工具的 Prompt A/B 实验设计，此处不宣称尚未获得的实测 A/B 结果。

**[查看完整实验结果及复现指南 →](docs/EXPERIMENTS.zh-CN.md)**

```bash
# 本地自动化验证
python -m pytest -q
(cd desktop && npm test && npm run build)

# 仅查看工具调用策略 A/B 数据集，不触发 API 调用
python -m experiments.runners.tool_policy --list
```

真实模型评测需要 API 凭证，可能产生费用。涉及隔离执行的测试需要对应沙箱后端可用。

## 相关文档

- [MCP、在线 Skill 和受控联网指南](docs/EXTENSIONS.md)
- [实验结果及复现命令](docs/EXPERIMENTS.zh-CN.md)
- [工具调用策略 A/B 实验协议](experiments/notes/TOOL_POLICY_AB.md)

## 开源许可

[MIT](LICENSE)
