"""Structural extension interfaces (Protocols) for MiniHarness runtime components.

All runtime extensions plug into ``Agent`` through these Protocols rather than
concrete class checks (H-09), so alternative storage, recovery, context, loop
detection, and tracing implementations can be swapped without modifying
``Agent`` core loop code.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Awaitable, Callable, Protocol, runtime_checkable

if TYPE_CHECKING:
    from harness.messages import Message, ModelResponse, ToolCall
    from harness.state import RunResult
    from harness.tools.base import ToolResult


# ---------------------------------------------------------------------------
# Stateful Runtime Persistence Contract (H-05 & H-09)
# ---------------------------------------------------------------------------


@runtime_checkable
class StatefulComponent(Protocol):
    """Optional capability for runtime components that persist/restore state in checkpoints."""

    def export_state(self) -> dict[str, Any]: ...

    def restore_state(self, state: dict[str, Any]) -> None: ...


# ---------------------------------------------------------------------------
# Trace & Observability Contracts (H-10)
# ---------------------------------------------------------------------------


@runtime_checkable
class TraceSink(Protocol):
    """Contract for structured execution trace recorders."""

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


@runtime_checkable
class ContextTraceSink(Protocol):
    """Optional trace capability for recording context compaction events."""

    def on_context_modify(self, run_id: str, step: int, info: dict[str, Any]) -> None: ...


@runtime_checkable
class RecoveryTraceSink(Protocol):
    """Optional trace capability for recording structured exception recovery events (H-10)."""

    def on_recovery(self, run_id: str, step: int, info: dict[str, Any]) -> None: ...


# ---------------------------------------------------------------------------
# Context Engineering Contracts
# ---------------------------------------------------------------------------


@runtime_checkable
class ContextManager(Protocol):
    """Contract for context budgeting, truncation, and compaction."""

    async def prepare_messages(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]],
    ) -> list[Message]: ...

    def truncate_tool_result(self, tool_name: str, output: str) -> str: ...


@runtime_checkable
class ObservableContextManager(Protocol):
    """Optional context capabilities for compaction metadata & cache-usage reporting."""

    def last_compaction_metadata(self) -> dict[str, Any] | None: ...

    def observe_model_usage(self, *, input_tokens: int, cached_tokens: int | None) -> None: ...


# ---------------------------------------------------------------------------
# Memory & Skill Contracts
# ---------------------------------------------------------------------------


@runtime_checkable
class MemoryStore(Protocol):
    """Contract for long-term memory persistence & retrieval."""

    async def retrieve(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]: ...

    async def write(self, entry: dict[str, Any]) -> str: ...


@runtime_checkable
class SkillProvider(Protocol):
    """Contract for progressive Skill discovery and on-demand loading."""

    async def discover(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]: ...

    async def load(self, skill_name: str) -> str: ...


# ---------------------------------------------------------------------------
# Execution Reliability Contracts (H-08 & H-09)
# ---------------------------------------------------------------------------


@runtime_checkable
class LoopDetector(Protocol):
    """Contract for detecting non-progressive repetitive tool calls."""

    def observe(self, step: int, call: ToolCall, result: ToolResult) -> str | None:
        """Observe a tool execution and optionally return a replanning directive."""
        ...


@runtime_checkable
class AbortableLoopDetector(LoopDetector, Protocol):
    """Optional LoopDetector capability supporting reset and hard-abort escalation."""

    def reset(self) -> None: ...

    @property
    def should_abort(self) -> bool: ...


@runtime_checkable
class ErrorRecoveryPolicy(Protocol):
    """Contract for error classification, retry/backoff, and recovery."""

    async def decide(self, step: int, error: Exception) -> dict[str, Any]: ...


@runtime_checkable
class ModelCallRecoveryPolicy(ErrorRecoveryPolicy, Protocol):
    """Extended recovery contract decoupling Agent from concrete recovery classes (H-09)."""

    async def execute_model_call(
        self,
        step: int,
        call_coro_factory: Callable[[], Awaitable[Any]],
        *,
        on_recovery_event: Callable[[dict[str, Any]], None] | None = None,
    ) -> Any: ...

    def format_tool_error_feedback(
        self,
        call: ToolCall,
        result: ToolResult,
        available_tools: list[str],
    ) -> str: ...


@runtime_checkable
class StateCheckpointStore(Protocol):
    """Contract for step-level state persistence and crash recovery."""

    async def save(self, run_id: str, state: dict[str, Any]) -> None: ...

    async def load(self, run_id: str) -> dict[str, Any] | None: ...


@runtime_checkable
class ActionJournalStore(StateCheckpointStore, Protocol):
    """Transactional WAL action-journal contract decoupling Agent from SQLite (H-08 & H-09)."""

    def make_action_key(self, run_id: str, step: int, call: ToolCall) -> str: ...

    def get_action(self, action_key: str) -> Any | None: ...

    def begin_action(
        self,
        action_key: str,
        *,
        run_id: str,
        step: int,
        call: ToolCall,
        idempotency_class: Any | None = None,
    ) -> Any: ...

    def commit_action(self, action_key: str, result: ToolResult) -> None: ...

    def mark_reconciled(self, action_key: str, result: ToolResult, *, note: str) -> None: ...

    async def resolve_inflight(self, record: Any, *, tool: Any | None = None) -> Any: ...
