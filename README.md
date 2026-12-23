<div align="center">
  <img src="desktop/src-tauri/icons/128x128.png" alt="MiniHarness logo" width="80" />
  <h1>MiniHarness</h1>
  <p><strong>A transparent Agent runtime and desktop experimentation lab.</strong></p>
  <p>Build, observe, control, and evaluate tool-using LLM agents — without an Agent framework.</p>
  <p>Python 3.12+ · Pydantic · FastAPI · Vue 3 · Tauri 2 · SQLite / FTS5</p>
  <p><a href="README.zh-CN.md">简体中文</a> · <a href="#quick-start">Quick start</a> · <a href="#architecture">Architecture</a> · <a href="docs/EXPERIMENTS.md">Experiments</a> · <a href="LICENSE">MIT License</a></p>
</div>

![MiniHarness execution trajectory and Trace inspector](docs/screenshots/trace.jpg)

*Real execution of a sample workspace task in the running local desktop development UI: model responses, tool calls, sandbox status, token usage, timings, and the selected tool's arguments and output. The sidebar is filtered to sample conversations.*

## Why MiniHarness?

An LLM is not an Agent by itself. The harness is the runtime surrounding the model: it decides how messages are assembled, exposes tools, executes and validates actions, manages context and memory, handles failures, and records what happened.

MiniHarness implements these mechanisms directly in Python, rather than relying on LangChain, LangGraph, AutoGen, CrewAI, or AgentScope. The goal is not simply to provide a chat application, but to make the execution layer inspectable and its design choices measurable.

- **Runtime:** a modular, iterative Agent loop with explicit model, tool, context, memory, and recovery interfaces.
- **Desktop lab:** a local workspace for conversations and projects, with streaming run events, execution inspection, and extension management.
- **Experiments:** repeatable benchmarks and ablations that compare a minimal Agent loop against the full Harness using the same model and tasks.

## Desktop experience

### Workspace

![MiniHarness task composer and workspace navigation](docs/screenshots/workspace.jpg)

Create independent conversations or organize them under project folders; choose a workspace, model, and Harness configuration directly from the composer. Inspect cumulative retained-conversation token usage, pin important constraints, and continue existing conversations.

### Extensions

![MiniHarness extension discovery and installation interface](docs/screenshots/extensions.jpg)

Discover and configure MCP servers, install a reviewed `SKILL.md` from a URL, or import an MCP JSON configuration. Connections and installed Skills are managed locally; selecting a catalog entry does not automatically install or authorize it.

### Controlled web access

![MiniHarness network permissions and provider selection](docs/screenshots/network.jpg)

Select disabled, per-call approval, or public-web-read access. Configure DeepSeek / Brave search, local HTTP / DeepSeek fetch, request limits, and timeouts. Downloads still require approval. Shell and Python sandbox permissions remain separate. Provider availability depends on configuration and credentials; the built-in web tools are disabled by default.

See the [extension guide](docs/EXTENSIONS.md) for configuration, credentials, and limitations.

## Core capabilities

| Component | What MiniHarness implements |
| --- | --- |
| **Agent loop & model adapter** | Pydantic message and tool-call schemas, asynchronous OpenAI-compatible HTTP integration, on-demand tool calling, finish-reason handling, and provider-reported cached-token accounting. |
| **Tool execution** | Seven core tools: `list_files`, `read_file`, `write_file`, `search_files`, `run_python`, `run_shell`, `calculate`. Workspace path validation, structured tool errors, and isolated execution via Docker or macOS Seatbelt. |
| **Context engineering** | Partitioned token budgets, non-destructive history archiving, sliding-window, summarization, structured and selective-retrieval compaction; pinned constraints and prompt-cache analysis. |
| **Long-term memory** | SQLite + FTS5, bilingual retrieval, five retrieval strategies, memory write admission, conflict resolution, and immutable entries. |
| **Skills & MCP** | Three-level progressive Skill loading and five routing strategies; dynamic registration of authorized stdio / Streamable HTTP MCP tools. |
| **Reliability** | Error classification, backoff and adaptive pacing, token/cost limits, permission gates, progress-aware loop detection, checkpointing, and an idempotency journal with guarded recovery. |
| **Observability** | Structured JSONL Trace with redaction; model requests, responses, tool arguments/results, timings, usage, and terminal/HTML viewers; desktop Run Inspector and SSE run events. |
| **Evaluation** | V0–V4 profiles, adapted public tasks, stress tests, subsystem benchmarks, and a controlled on-demand-tool-use prompt experiment. |

## Architecture

```mermaid
flowchart TD
    UI[Vue / Tauri desktop] --> API[FastAPI local sidecar]
    CLI[Python CLI] --> LOOP[Agent loop]
    API --> LOOP
    LOOP <--> LLM[OpenAI-compatible model adapter]
    LOOP --> CTX[Context budget and compaction]
    LOOP --> MEM[Memory and Skill routing]
    LOOP --> TOOLS[Tool registry and permission gate]
    TOOLS --> WS[Workspace tools / sandbox]
    TOOLS --> WEB[Controlled network gateway]
    TOOLS --> MCP[Authorized MCP servers]
    LOOP --> OBS[Trace and checkpoint journal]
    OBS --> API
    BENCH[Experiments / V0-V4] --> LOOP
```

The core library has no reverse dependency on the desktop server, experiments, or tests. The GUI, CLI, and benchmark runners consume the same runtime.

```text
MiniHarness/
├── src/harness/          # Agent loop, models, tools, context, memory, skills
│   ├── runtime/          # Budgets, permissions, recovery, checkpoints
│   ├── tracing/          # JSONL recording and viewers
│   ├── network/          # Public web gateway and providers
│   └── mcp/              # MCP client and tool integration
├── server/               # FastAPI sidecar, session and extension management
├── desktop/              # Vue 3 / TypeScript frontend and Tauri shell
├── skills/               # Built-in and installed SKILL.md directories
├── experiments/          # Datasets, adapters, profiles and experiment runners
├── tests/                # Runtime, server and extension tests
├── examples/             # Sample workspaces
├── docs/                 # Architecture, extension guide, results, screenshots
└── main.py               # CLI entry point
```

## Quick start

### 1. Python environment and model configuration

Use Python 3.12 or newer. The desktop development build additionally needs Node.js (20.19+ or 22.12+ recommended), npm, and the Rust/Tauri platform prerequisites. macOS is the current desktop development environment.

```bash
# From the repository root
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,desktop,mcp]'
test -f .env || cp .env.example .env
```

Edit `.env` with your provider's API key, base URL, and model name:

```dotenv
MINIHARNESS_API_KEY=your-api-key-here
MINIHARNESS_BASE_URL=https://api.deepseek.com/v1
MINIHARNESS_MODEL=deepseek-chat
```

Use a model identifier supported by your endpoint. OpenAI-compatible model endpoints can be configured without changing the runtime. The desktop also supports model configuration in **Settings**. Never commit `.env`.

### 2. Run the desktop client

```bash
# From the repository root, with the Python environment activated
export MINIHARNESS_PYTHON="$(command -v python)"
cd desktop
npm ci
npm run tauri dev
```

Tauri starts the local Python sidecar and the frontend. To develop in a browser instead, start both processes from the repository root in separate terminals:

```bash
# Terminal 1 (Python environment activated)
python -m uvicorn server.app:app --host 127.0.0.1 --port 8765
```

```bash
# Terminal 2
cd desktop
npm ci
npm run dev
```

Open `http://localhost:1420`. Keep the development API bound to loopback; the browser preview is not intended for remote deployment.

### 3. Run the CLI

```bash
python main.py --workspace examples/sample_workspace \
  --reliable --checkpoint-db experiments/results/checkpoints.db \
  --max-run-tokens 20000 --context-strategy structured \
  --memory-db experiments/results/memory.db --skills-dir skills \
  --trace-dir experiments/results/demo --show-trace \
  "Inspect data.csv without modifying it and summarize its key statistics."
```

Resume an interrupted run and inspect a recorded Trace:

```bash
python main.py --workspace examples/sample_workspace \
  --reliable --checkpoint-db experiments/results/checkpoints.db --resume RUN_ID

miniharness-trace experiments/results/demo/RUN_ID.jsonl --verbose --html trace.html
```

Replace `RUN_ID` with the actual run ID. Running shell/Python tools requires a supported isolation backend (macOS Seatbelt or Docker). Automatic sandbox selection does not silently fall back to unisolated execution.

## Local data and persistence

Desktop sessions are persisted by the Python sidecar in **`~/.miniharness/`** by default, not inside the repository. Override the location with `MINIHARNESS_DESKTOP_DATA_DIR` before starting the client or server.

| File / folder | Contents |
| --- | --- |
| `memory.db` | Long-term memory entries and SQLite FTS5 search index. |
| `checkpoints.db` | Serialized Agent state, conversation messages, step checkpoints, and action journal for guarded resume. |
| `runs_meta.json` | Conversation/run catalog: titles, task summaries, latest output, status, usage, workspace and project associations. |
| `traces/` | Per-run JSONL execution traces, including model requests/responses and tool outputs. |
| `projects.json` | Project definitions and workspace locations. |
| `desktop_settings.json` | Desktop settings, model connection configuration, and API key if saved. |
| `extensions.json` | Desktop network policy and MCP server configuration. |

Skills are stored separately in the repository's `skills/` directory by default. User-created output files remain in the selected workspace. The CLI uses the explicitly provided `--memory-db`, `--checkpoint-db`, `--trace-dir`, and `--skills-dir` paths; it does not automatically share the desktop databases.

To migrate or back up a desktop installation, stop both the client and sidecar, then copy the entire data directory (including any SQLite `-wal` / `-shm` files present), the Skills directory, and any user workspaces you need. **Do not publish or commit the local data directory:** model settings store credentials locally, and traces and databases may contain private conversation data even when trace redaction is enabled.

## Experiments and results

The experiment suite evaluates whether additional Harness mechanisms improve execution, and what their token, latency, and complexity costs are. These are the previously recorded live-model results with `deepseek-flash` (`repeats=1`):

| Adapted public suite (20 tasks) | V0 · Minimal loop | V4 · Full Harness |
| --- | ---: | ---: |
| Strict task success | 15/20 (75%) | 15/20 (75%) |
| Tool calls | 81 | 74 |
| Input tokens | 100,180 | 123,762 |
| Output tokens | 11,288 | 9,178 |
| Provider cache hit rate | 79.5% | 84.7% |
| Wall time | 72.69 s | 70.09 s |

V4 reduced tool calls and output tokens here, but increased input tokens; strict success did not improve. On the eight-task stress suite, both profiles passed 7/8 tasks, while V4 consumed more input tokens (194,527 vs 133,180) and time (44.99 s vs 33.37 s). The small, single-repeat adapted sets are internal comparisons, not official BFCL or AgentBench leaderboard results.

The separate experiments document retains the original baseline tables, failure audits, context compaction, memory retrieval, synthetic-index Skill routing through 100,000 entries, recovery tests, and reproduction commands. It also describes the tool-policy prompt A/B protocol; no measured A/B outcome is claimed here.

**[Full benchmark results and reproduction guide →](docs/EXPERIMENTS.md)**

```bash
# Local automated checks
python -m pytest -q
(cd desktop && npm test && npm run build)

# Inspect the tool-policy A/B dataset without an API call
python -m experiments.runners.tool_policy --list
```

Live benchmarks require model credentials and may incur API charges. Sandboxed execution tests require the appropriate isolation backend.

## Documentation

- [MCP, online Skills and public-web gateway](docs/EXTENSIONS.md)
- [Experiment results and reproduction](docs/EXPERIMENTS.md)
- [Tool-policy A/B protocol](experiments/notes/TOOL_POLICY_AB.md)

## License

[MIT](LICENSE)
