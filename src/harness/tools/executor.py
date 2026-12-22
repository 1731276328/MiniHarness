"""Tool executor handling timeout enforcement and structured error capture."""

from __future__ import annotations

import asyncio
import time

from pydantic import BaseModel

from harness.exceptions import ToolExecutionError, WorkspaceSecurityError
from harness.tools.base import BaseTool, ToolResult


class ToolExecutor:
    """Executes validated tool invocations safely and measures execution duration."""

    def __init__(self, default_timeout_seconds: float = 30.0) -> None:
        self.default_timeout_seconds = default_timeout_seconds

    async def run(self, tool: BaseTool, validated_args: BaseModel) -> ToolResult:
        """Execute a validated tool call and normalize errors into ``ToolResult``."""
        start = time.perf_counter()
        try:
            output = await asyncio.wait_for(
                tool.execute(validated_args),
                timeout=self.default_timeout_seconds,
            )
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
            return ToolResult(ok=True, output=output, duration_ms=elapsed_ms)
        except asyncio.TimeoutError:
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
            return ToolResult(
                ok=False,
                error=f"Tool '{tool.name}' timed out after {self.default_timeout_seconds}s.",
                duration_ms=elapsed_ms,
            )
        except (WorkspaceSecurityError, ToolExecutionError) as exc:
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
            return ToolResult(ok=False, error=str(exc), duration_ms=elapsed_ms)
        except Exception as exc:  # pragma: no cover - defensive boundary
            elapsed_ms = round((time.perf_counter() - start) * 1000.0, 2)
            return ToolResult(
                ok=False,
                error=f"Unexpected error in tool '{tool.name}': {type(exc).__name__}: {exc}",
                duration_ms=elapsed_ms,
            )
