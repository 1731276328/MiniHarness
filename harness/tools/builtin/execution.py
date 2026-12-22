"""Built-in isolated execution tools: ``run_python`` and ``run_shell``."""

from __future__ import annotations

from typing import ClassVar

from pydantic import BaseModel, Field

from harness.config import SandboxConfig
from harness.tools.base import BaseTool, WorkspaceGuard
from harness.tools.sandbox import IsolationBackend


class RunPythonArgs(BaseModel):
    code: str = Field(..., min_length=1, description="Python source code to execute inside the workspace sandbox.")
    timeout: int = Field(default=15, ge=1, le=60, description="Execution timeout in seconds.")


class RunPythonTool(BaseTool):
    name: ClassVar[str] = "run_python"
    description: ClassVar[str] = (
        "Execute Python code in an isolated sandbox with the workspace as current working directory. "
        "Network access and writes outside the workspace are blocked."
    )
    args_schema: ClassVar[type[BaseModel]] = RunPythonArgs

    def __init__(
        self,
        guard: WorkspaceGuard,
        sandbox: IsolationBackend,
        config: SandboxConfig | None = None,
    ) -> None:
        self.guard = guard
        self.sandbox = sandbox
        self.config = config or SandboxConfig()

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, RunPythonArgs)
        timeout = min(args.timeout, self.config.max_timeout_seconds)
        result = await self.sandbox.run_python(
            code=args.code,
            workspace=self.guard.root,
            timeout_seconds=timeout,
        )
        return result.format_output(max_chars=self.config.max_output_chars)


class RunShellArgs(BaseModel):
    command: str = Field(..., min_length=1, description="Shell command to run inside the isolated workspace sandbox.")
    timeout: int = Field(default=15, ge=1, le=60, description="Execution timeout in seconds.")


class RunShellTool(BaseTool):
    name: ClassVar[str] = "run_shell"
    description: ClassVar[str] = (
        "Execute a shell command in an isolated sandbox with the workspace as current working directory. "
        "Network access and writes outside the workspace are blocked."
    )
    args_schema: ClassVar[type[BaseModel]] = RunShellArgs

    def __init__(
        self,
        guard: WorkspaceGuard,
        sandbox: IsolationBackend,
        config: SandboxConfig | None = None,
    ) -> None:
        self.guard = guard
        self.sandbox = sandbox
        self.config = config or SandboxConfig()

    async def execute(self, args: BaseModel) -> str:
        assert isinstance(args, RunShellArgs)
        timeout = min(args.timeout, self.config.max_timeout_seconds)
        result = await self.sandbox.run_shell(
            command=args.command,
            workspace=self.guard.root,
            timeout_seconds=timeout,
        )
        return result.format_output(max_chars=self.config.max_output_chars)
