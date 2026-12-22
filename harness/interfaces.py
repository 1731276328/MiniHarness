"""Reserved extension interfaces (Protocols) for Phases 2–5.

IMPORTANT:
    This module defines ONLY abstract structural contracts (``typing.Protocol``)
    and lightweight specification docstrings aligned with ``project.md``.
    NO concrete implementations for Phases 2–5 belong in Phase 1.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from harness.messages import Message, ModelResponse, ToolCall
    from harness.state import RunResult
    from harness.tools.base import ToolResult


# ---------------------------------------------------------------------------
# Phase 2: Trace & Observability (Deferred)
# ---------------------------------------------------------------------------


@runtime_checkable
class TraceSink(Protocol):
    """Contract for structured execution trace recorders (Phase 2).

    Implementations (e.g., JSONLTraceRecorder) will be added in Phase 2 to
    record model calls, tool executions, context mutations, errors, and final
    run outcomes with redaction support.
    """

    def on_run_start(self, run_id: str, task: str, metadata: dict[str, Any] | None = None) -> None: ...

    def on_step_start(self, run_id: str, step: int) -> None: ...

    def on_model_response(
        self,
        run_id: str,
        step: int,
        messages: list[Message],
        tools: list[dict[str, Any]],
        response: ModelResponse,
    ) -> None: ...

    def on_tool_call(self, run_id: str, step: int, call: ToolCall) -> None: ...

    def on_tool_result(
        self,
        run_id: str,
        step: int,
        call: ToolCall,
        result: ToolResult,
    ) -> None: ...

    def on_error(self, run_id: str, step: int, error: Exception) -> None: ...

    def on_run_end(self, run_id: str, result: RunResult) -> None: ...


# ---------------------------------------------------------------------------
# Phase 3: Context Engineering (Deferred)
# ---------------------------------------------------------------------------


@runtime_checkable
class ContextManager(Protocol):
    """Contract for context budgeting, truncation, and compaction (Phase 3).

    Implementations will manage token budgets, sliding-window / summarization /
    structured compaction / selective retrieval strategies, and Prompt Cache
    prefix stability without deleting raw message history.
    """

    async def prepare_messages(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
    ) -> list[Message]: ...

    def truncate_tool_result(self, tool_name: str, output: str) -> str: ...


# ---------------------------------------------------------------------------
# Phase 4: Long-Term Memory & Skill System (Deferred)
# ---------------------------------------------------------------------------


@runtime_checkable
class MemoryStore(Protocol):
    """Contract for SQLite/FTS5 long-term memory persistence & retrieval (Phase 4)."""

    async def retrieve(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]: ...

    async def write(self, entry: dict[str, Any]) -> str: ...


@runtime_checkable
class SkillProvider(Protocol):
    """Contract for progressive Skill discovery and on-demand loading (Phase 4)."""

    async def discover(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]: ...

    async def load(self, skill_name: str) -> str: ...


# ---------------------------------------------------------------------------
# Phase 5: Execution Reliability (Deferred)
# ---------------------------------------------------------------------------


@runtime_checkable
class LoopDetector(Protocol):
    """Contract for detecting non-progressive repetitive tool calls (Phase 5)."""

    def observe(self, step: int, call: ToolCall, result: ToolResult) -> str | None:
        """Observe a tool execution and optionally return a replanning directive."""
        ...


@runtime_checkable
class ErrorRecoveryPolicy(Protocol):
    """Contract for error classification, retry/backoff, and recovery (Phase 5)."""

    async def decide(self, step: int, error: Exception) -> dict[str, Any]: ...


@runtime_checkable
class StateCheckpointStore(Protocol):
    """Contract for step-level state persistence and crash recovery (Phase 5)."""

    async def save(self, run_id: str, state: dict[str, Any]) -> None: ...

    async def load(self, run_id: str) -> dict[str, Any] | None: ...
