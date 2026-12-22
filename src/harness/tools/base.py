"""Base tool abstraction, tool result model, and workspace boundary guard."""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, Field, ValidationError

from harness.exceptions import ToolValidationError, WorkspaceSecurityError


class ToolIdempotency(StrEnum):
    """Explicit side-effect classification declared on tools for crash recovery (H-08)."""

    READ_ONLY = "read_only"
    IDEMPOTENT_WRITE = "idempotent_write"
    NON_IDEMPOTENT = "non_idempotent"


class ToolResult(BaseModel):
    """Structured result returned by tool execution."""

    ok: bool = True
    output: str = ""
    error: str | None = None
    duration_ms: float = 0.0
    metadata: dict[str, Any] = Field(default_factory=dict)

    def to_message_content(self) -> str:
        """Render the result as text for a Tool Message."""
        if self.ok:
            return self.output
        if self.output and self.error:
            return f"{self.output}\n\n[Error] {self.error}"
        return f"[Error] {self.error or 'Tool execution failed.'}"


class WorkspaceGuard:
    """Enforces that all file operations stay strictly inside a workspace root."""

    def __init__(self, workspace: Path | str) -> None:
        self.root = Path(workspace).resolve()
        if not self.root.exists():
            raise WorkspaceSecurityError(f"Workspace directory does not exist: {self.root}")
        if not self.root.is_dir():
            raise WorkspaceSecurityError(f"Workspace path is not a directory: {self.root}")

    def resolve_path(self, raw_path: str, *, allow_root: bool = True) -> Path:
        """Resolve a user/model path and ensure it cannot escape the workspace root.

        Blocks both ``..`` traversal and symlink escapes (including writing
        through a symlink whose target lies outside the workspace).
        """
        cleaned = raw_path.strip() if raw_path else "."
        candidate = Path(cleaned)
        if not candidate.is_absolute():
            candidate = self.root / candidate

        resolved = candidate.resolve(strict=False)
        if not resolved.is_relative_to(self.root):
            raise WorkspaceSecurityError(
                f"Access denied: path '{raw_path}' resolves outside workspace '{self.root}'."
            )
        if not allow_root and resolved == self.root:
            raise WorkspaceSecurityError(
                f"Access denied: path '{raw_path}' targets the workspace root directory itself."
            )
        return resolved

    def relative_posix(self, path: Path) -> str:
        """Return a POSIX-style path relative to the workspace root."""
        rel = path.resolve(strict=False).relative_to(self.root)
        return "." if str(rel) == "." else rel.as_posix()


class BaseTool(ABC):
    """Abstract base class for all MiniHarness tools.

    Every tool declares a Pydantic ``args_schema`` that is used both to emit
    JSON Schema for LLM Function Calling and to validate model-supplied
    arguments before execution.
    """

    name: ClassVar[str]
    description: ClassVar[str]
    args_schema: ClassVar[type[BaseModel]]
    # H-08: Safe default is NON_IDEMPOTENT; read-only or idempotent tools declare explicitly.
    idempotency: ClassVar[ToolIdempotency] = ToolIdempotency.NON_IDEMPOTENT

    def get_idempotency(self, arguments: dict[str, Any]) -> ToolIdempotency:
        """Return effective idempotency class for a specific invocation's arguments."""
        return self.idempotency

    def validate_args(self, raw_args: dict[str, Any]) -> BaseModel:
        """Validate raw dictionary arguments against ``args_schema``."""
        try:
            return self.args_schema.model_validate(raw_args)
        except ValidationError as exc:
            details = "; ".join(
                f"{'.'.join(str(p) for p in err['loc']) or 'root'}: {err['msg']}"
                for err in exc.errors()
            )
            raise ToolValidationError(details) from exc

    def to_schema(self) -> dict[str, Any]:
        """Export tool definition in standard OpenAI Function Calling format."""
        raw_schema = self.args_schema.model_json_schema()
        raw_schema.pop("title", None)
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": raw_schema,
            },
        }

    @abstractmethod
    async def execute(self, args: BaseModel) -> str | ToolResult:
        """Execute the tool using validated arguments and return text or a structured ToolResult."""
