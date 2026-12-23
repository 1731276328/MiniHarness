# MiniHarness Extensions

The desktop **Extensions** page has Discover, Installed, and Network tabs.
The bundled catalog is a local starter catalog, not a remote registry or a
verified marketplace. Adding a catalog item does not contact or launch its
server until you explicitly test or enable it.

## Install dependencies

With the Python interpreter used by the Tauri sidecar:

    conda activate MiniHarness
    python -m pip install -e '.[desktop,mcp]'

Restart the desktop application (or its Python sidecar). MCP is an optional
extra for non-desktop installations; without it the remaining harness works
and the MCP connection test provides an installation error. Python SDK 1.x
and JSON Schema validation are used; no agent orchestration framework is added.
If the project-local .venv is already provisioned, Tauri prefers its Python
automatically unless MINIHARNESS_PYTHON explicitly selects another interpreter.

## MCP host

Use **Extensions → Discover → MCP Server** or **Import JSON**. Import accepts
an object keyed by server ID, optionally wrapped in 'mcpServers' or 'servers'.
The two transports are 'stdio' and 'streamable_http'; legacy SSE-only transport
is not implemented.

Example JSON for a remote GitHub connection:

    {
      "mcpServers": {
        "github": {
          "url": "https://api.githubcopilot.com/mcp/",
          "headers": {
            "Authorization": "Bearer ${GITHUB_TOKEN}"
          }
        }
      }
    }

Define GITHUB_TOKEN in the backend environment (the project .env is loaded by
the sidecar). Do not paste literal credentials into JSON or command arguments.
The GitHub template in the catalog already uses the proper reference.

A local stdio config is a command and argument array, e.g. executable 'npx'
with one argument '@playwright/mcp@latest'. Review the package and preferably
pin the version. Use an absolute executable path if the GUI's PATH cannot find
it. Set 'trusted_local' to true only after reviewing the executable. A trusted
stdio process runs with the desktop OS account's permissions **outside the
Shell/Python execution sandbox**; it is not a security sandbox for arbitrary
third-party code. Import is always disabled, and a local test requires trust.

Enable a server after testing. A fresh connection is established for each
Agent run or resumed run; sessions close on completion or cancellation. The
registry exposes deterministic, namespaced tool names. MCP tools are treated
as non-idempotent for WAL recovery. By default each invocation requires
approval; explicitly configuring permission 'allow' permits calls without
per-call approval. Use the installed server's tool list to block individual
remote tools. Config changes affect subsequent runs, not in-flight calls.
MCP discovery is capped at eight enabled servers, 200 tools per server,
64 registered MCP tools and 128 KB of aggregate schemas per run.

MCP connection tests only list tools; they do not call tools. A failed server
does not prevent other tools from running. Tool results include source/server
metadata in JSONL and SSE traces. The initial implementation provides MCP
tools rather than a separate UI for MCP prompts/resources, and supports
environment-reference HTTP credentials rather than OAuth login.

## Network gateway

Network mode defaults to Disabled. Ask mode presents the existing approval
dialog before each operation. Public reads mode enables search/fetch while
downloads still require approval. Shell and Python isolation is unchanged.

- `web_fetch`: public HTTP(S) page content, via the local HTTP provider
  (default) or DeepSeek Fetch API (Markdown).
- `web_search`: structured search results via DeepSeek or Brave Search.
  Accepts one `query` or up to five `queries`; queries are deduplicated,
  dispatched with bounded concurrency, and merged/deduplicated by URL.
  `max_results` caps the combined results (10 maximum), and partial batch
  failures are reported explicitly.
- 'download_file': HTTPS file to a new workspace-relative path. The parent
  must already exist, and existing files are never overwritten.

The gateway rejects non-public addresses and nonstandard ports, pins the
validated DNS address for the actual connection, verifies TLS, checks each
redirect (at most three, never downgrade HTTPS or forward credential headers),
ignores ambient proxy settings and limits
requests and response sizes. Only the two fixed DeepSeek Search/Fetch API
endpoints may use authenticated POST internally; redirects are disallowed
for these requests, and there is no general POST/PUT or arbitrary-header
tool exposed to the model. With remote Fetch, the submitted target is
validated locally but the remote provider controls its own retrieval.
Network policy applies only to built-in public web tools; MCP servers
are separately authorized and may have their own network and data access.
Treat external results as untrusted data and do not send private information
or credentials in query/URL/arguments.

### Select a provider

Open **Extensions → Network**, choose the network permission and providers,
then save the policy. Changes apply to subsequent runs. The search provider
options are:

| Search provider | Credential / behavior |
| --- | --- |
| Automatic (default for new settings) | DeepSeek if a credential is configured; otherwise Brave if configured |
| DeepSeek Search API | `DEEPSEEK_API_KEY`, or the model API key if its base URL is the official HTTPS `api.deepseek.com` origin |
| Brave Search | `BRAVE_SEARCH_API_KEY` in the backend environment |
| MCP tools only | Hide native `web_search`; independently configure and enable a search MCP server |

Fetching can use **Local HTTP** (no API key) or **DeepSeek Fetch API** (same
credential resolution as DeepSeek search). Set environment variables in
the project `.env` or backend launch environment before starting the
sidecar. No credential values are returned to the GUI; provider indicators
check configuration, not live connectivity or balance. An explicitly
selected provider missing its key is not silently replaced, and unavailable
native tools are omitted from the next run's tool registry. Existing settings
that explicitly selected Brave keep that choice.

DeepSeek uses the direct [Search/Fetch API](https://api-docs.deepseek.com/zh-cn/guides/search/)
at `/v1/tools/search` and `/v1/tools/fetch`, not a second model request.
These APIs are separately billed by the provider. The existing request budget
is shared by search queries, fetch, and downloads; no automatic provider
fallback is attempted after a request fails. MCP servers retain their own
permission and execution model and do not consume this native web budget.

## Online Skill installation

Select **Skill URL**, paste an HTTPS URL or a simple curl -fsSL URL command.
The app only extracts the URL and retrieves Markdown — it never executes curl
or any installation scripts. Preview the full document and confirm installation.
The server saves exactly the reviewed Markdown, verified by SHA-256, and marks
it disabled. Review before enabling it in Installed or Skills. Existing
directories are not overwritten. Only a single SKILL.md is imported, not
arbitrary linked scripts, Git repositories, or packages. A deliberate user
preview is separate from Agent network permission.

## Reproducible tests

    python -m pytest -q tests/test_extensions.py tests/test_web_providers.py
    cd desktop && npm test && npm run build

The tests use mock public network responses and actual SDK stdio/Streamable
HTTP fixtures; no commercial API calls are required. Previous benchmark
profiles remain unchanged because extensions are disabled by default.
