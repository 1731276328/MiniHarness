"""Typed exception hierarchy for MiniHarness.

Having fine-grained exception types in Phase 1 keeps error handling clean now
and allows Phase 5 (Error Recovery Policy) to classify failures without
refactoring Phase 1 adapters or tools.
"""

from __future__ import annotations


class HarnessError(Exception):
    """Base exception for all MiniHarness errors."""


class MaxStepsExceeded(HarnessError):
    """Raised when the Agent Loop reaches max_steps without a final response."""

    def __init__(self, max_steps: int, message: str | None = None) -> None:
        self.max_steps = max_steps
        super().__init__(message or f"Agent exceeded maximum allowed steps ({max_steps}).")


# ---------------------------------------------------------------------------
# Model Adapter Errors
# ---------------------------------------------------------------------------


class ModelError(HarnessError):
    """Base error for LLM API invocation failures."""


class ModelTimeoutError(ModelError):
    """Raised when an LLM API request times out."""


class ModelRateLimitError(ModelError):
    """Raised when an LLM provider returns HTTP 429 rate-limit response."""


class ModelAPIError(ModelError):
    """Raised for non-2xx API responses or malformed payloads."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        self.status_code = status_code
        super().__init__(message)


# ---------------------------------------------------------------------------
# Tool & Sandbox Errors
# ---------------------------------------------------------------------------


class ToolError(HarnessError):
    """Base error for tool registration, validation, or execution failures."""


class ToolNotFoundError(ToolError):
    """Raised when the model requests a tool that is not registered."""


class ToolValidationError(ToolError):
    """Raised when tool arguments fail Pydantic schema validation."""


class ToolExecutionError(ToolError):
    """Raised when a tool fails during execution."""


class WorkspaceSecurityError(ToolError):
    """Raised when a tool attempts to access a path outside the workspace root."""


class SandboxUnavailableError(ToolError):
    """Raised when no authorized isolation sandbox backend is available."""


# ---------------------------------------------------------------------------
# Phase 5: Execution Reliability Errors
# ---------------------------------------------------------------------------


class RuntimeReliabilityError(HarnessError):
    """Base exception for Phase 5 runtime reliability controls."""


class BudgetExceededError(RuntimeReliabilityError):
    """Raised when a run exhausts its configured token or cost budget."""


class ContextBudgetExceededError(RuntimeReliabilityError):
    """Raised when a prompt still exceeds the model context window after compaction (H-06)."""


class PermissionDeniedError(RuntimeReliabilityError):
    """Raised when a tool invocation is rejected by ToolPermissionPolicy."""


class LoopAbortError(RuntimeReliabilityError):
    """Raised when the Agent remains stuck in a non-progressive loop after replanning."""


class RecoveryConflictError(RuntimeReliabilityError):
    """Raised when an ambiguous in-flight non-idempotent action requires reconciliation."""
