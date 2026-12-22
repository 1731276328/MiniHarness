"""Tool registry: registration, deterministic schema export, validation, and dispatch."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from harness.config import SandboxConfig
from harness.exceptions import ToolNotFoundError, ToolValidationError
from harness.messages import ToolCall
from harness.tools.base import BaseTool, ToolResult, WorkspaceGuard
from harness.tools.builtin import (
    CalculateTool,
    ListFilesTool,
    ReadFileTool,
    RunPythonTool,
    RunShellTool,
    SearchFilesTool,
    WriteFileTool,
)
from harness.tools.executor import ToolExecutor
from harness.tools.sandbox import IsolationBackend, create_sandbox


class ToolRegistry:
    """Manages available tools, deterministic JSON schemas, and validated execution."""

    def __init__(self, executor: ToolExecutor | None = None) -> None:
        self._tools: dict[str, BaseTool] = {}
        self._executor = executor or ToolExecutor()

    def register(self, tool: BaseTool, *, overwrite: bool = False) -> None:
        if not overwrite and tool.name in self._tools:
            raise ValueError(f"Tool '{tool.name}' is already registered.")
        self._tools[tool.name] = tool

    def get(self, name: str) -> BaseTool:
        tool = self._tools.get(name)
        if tool is None:
            raise ToolNotFoundError(f"Tool '{name}' is not registered.")
        return tool

    def list_names(self) -> list[str]:
        return sorted(self._tools.keys())

    def schemas(self) -> list[dict[str, Any]]:
        """Return tool JSON schemas in deterministic alphabetical order.

        Deterministic ordering keeps tool definitions byte-stable across turns,
        which also prepares cleanly for Phase 3 Prompt Cache prefix stability.
        """
        return [self._tools[name].to_schema() for name in sorted(self._tools.keys())]

    async def execute(self, call: ToolCall) -> ToolResult:
        """Validate a ``ToolCall`` and execute it through ``ToolExecutor``."""
        if call.parse_error:
            return ToolResult(ok=False, error=call.parse_error)

        tool = self._tools.get(call.name)
        if tool is None:
            available = ", ".join(self.list_names()) or "(none)"
            return ToolResult(
                ok=False,
                error=f"Tool '{call.name}' not found. Available tools: {available}.",
            )

        try:
            validated_args = tool.validate_args(call.arguments)
        except ToolValidationError as exc:
            return ToolResult(
                ok=False,
                error=f"Invalid arguments for tool '{call.name}': {exc}",
            )

        return await self._executor.run(tool, validated_args)


def create_builtin_registry(
    workspace: Path | str,
    *,
    sandbox_config: SandboxConfig | None = None,
    sandbox: IsolationBackend | None = None,
    tool_timeout_seconds: float = 30.0,
) -> ToolRegistry:
    """Create a ``ToolRegistry`` pre-populated with all 7 Phase 1 built-in tools."""
    guard = WorkspaceGuard(workspace)
    sb_cfg = sandbox_config or SandboxConfig()
    sb_backend = sandbox or create_sandbox(sb_cfg)

    registry = ToolRegistry(executor=ToolExecutor(default_timeout_seconds=tool_timeout_seconds))
    registry.register(ListFilesTool(guard))
    registry.register(ReadFileTool(guard))
    registry.register(WriteFileTool(guard))
    registry.register(SearchFilesTool(guard))
    registry.register(RunPythonTool(guard, sb_backend, sb_cfg))
    registry.register(RunShellTool(guard, sb_backend, sb_cfg))
    registry.register(CalculateTool())
    return registry
