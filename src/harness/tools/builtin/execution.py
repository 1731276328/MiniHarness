"""Built-in isolated execution tools: ``run_python`` and ``run_shell``."""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel, Field

from harness.config import SandboxConfig
from harness.tools.base import BaseTool, ToolIdempotency, ToolResult, WorkspaceGuard
from harness.tools.sandbox import IsolationBackend


class RunPythonArgs(BaseModel):
    code: str = Field(..., min_length=1, description="Python source code to execute inside the workspace.")
    timeout: int = Field(default=15, ge=1, le=60, description="Execution timeout in seconds.")


class RunPythonTool(BaseTool):
    name: ClassVar[str] = "run_python"
    description: ClassVar[str] = (
        "Execute Python code with the workspace as current working directory under the configured execution backend."
    )
    args_schema: ClassVar[type[BaseModel]] = RunPythonArgs
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.NON_IDEMPOTENT

    def __init__(
        self,
        guard: WorkspaceGuard,
        sandbox: IsolationBackend,
        config: SandboxConfig | None = None,
    ) -> None:
        self.guard = guard
        self.sandbox = sandbox
        self.config = config or SandboxConfig()

    def to_schema(self) -> dict:
        schema = super().to_schema()
        schema["function"]["description"] = (
            f"Execute Python code with the workspace as current working directory. "
            f"Backend: {self.sandbox.capabilities_summary()}"
        )
        return schema

    async def execute(self, args: BaseModel) -> ToolResult:
        assert isinstance(args, RunPythonArgs)
        timeout = min(args.timeout, self.config.max_timeout_seconds)
        result = await self.sandbox.run_python(
            code=args.code,
            workspace=self.guard.root,
            timeout_seconds=timeout,
        )
        return result.to_tool_result(max_chars=self.config.max_output_chars)


class RunShellArgs(BaseModel):
    command: str = Field(..., min_length=1, description="Shell command to run inside the workspace.")
    timeout: int = Field(default=15, ge=1, le=60, description="Execution timeout in seconds.")


class RunShellTool(BaseTool):
    name: ClassVar[str] = "run_shell"
    description: ClassVar[str] = (
        "Execute a shell command with the workspace as current working directory under the configured execution backend."
    )
    args_schema: ClassVar[type[BaseModel]] = RunShellArgs
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.NON_IDEMPOTENT

    def __init__(
        self,
        guard: WorkspaceGuard,
        sandbox: IsolationBackend,
        config: SandboxConfig | None = None,
    ) -> None:
        self.guard = guard
        self.sandbox = sandbox
        self.config = config or SandboxConfig()

    def to_schema(self) -> dict:
        schema = super().to_schema()
        schema["function"]["description"] = (
            f"Execute a shell command with the workspace as current working directory. "
            f"Backend: {self.sandbox.capabilities_summary()}"
        )
        return schema

    async def execute(self, args: BaseModel) -> ToolResult:
        assert isinstance(args, RunShellArgs)
        timeout = min(args.timeout, self.config.max_timeout_seconds)
        result = await self.sandbox.run_shell(
            command=args.command,
            workspace=self.guard.root,
            timeout_seconds=timeout,
        )
        return result.to_tool_result(max_chars=self.config.max_output_chars)
