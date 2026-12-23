"""Pydantic v2 request and response schemas for the MiniHarness Desktop server.

Reuses and composes models directly from ``src/harness/`` without introducing
any dependency on ``experiments/``.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field, field_validator

from harness.config import SandboxMode
from harness.context.budget import BudgetReport
from harness.context.cache import PromptCacheReport
from harness.context.compaction import CompactionStrategyType, StructuredTaskState
from harness.memory.retrieval import MemoryRetrievalStrategy
from harness.memory.store import ConflictStrategy, MemoryEntry, MemoryType
from harness.runtime.checkpoint import ActionJournalRecord, ReconcileDecision
from harness.skills.models import SkillMetadata, SkillRoutingStrategy
from harness.tracing.events import TraceEvent, TraceSummary


def _normalize_sandbox_mode(value: Any) -> SandboxMode:
    if isinstance(value, SandboxMode):
        return value
    raw = str(value).strip().lower()
    alias_map = {
        "seatbelt": SandboxMode.MACOS_SANDBOX,
        "macos_seatbelt": SandboxMode.MACOS_SANDBOX,
        "none": SandboxMode.SUBPROCESS,
        "local": SandboxMode.SUBPROCESS,
    }
    if raw in alias_map:
        return alias_map[raw]
    return SandboxMode(raw)


# ---------------------------------------------------------------------------
# Settings & Harness Run Options
# ---------------------------------------------------------------------------


class HarnessOptions(BaseModel):
    """Per-run or default Harness configuration (zero-intrusion parameters)."""

    context_strategy: CompactionStrategyType = CompactionStrategyType.STRUCTURED
    context_window: int = Field(default=32_000, ge=512, le=2_000_000)
    preserve_constraints: bool = True

    memory_enabled: bool = True
    memory_strategy: MemoryRetrievalStrategy = MemoryRetrievalStrategy.RETRIEVE_AND_RERANK
    memory_top_k: int = Field(default=5, ge=1, le=20)

    skills_enabled: bool = True
    skill_strategy: SkillRoutingStrategy = SkillRoutingStrategy.HYBRID
    skill_top_k: int = Field(default=3, ge=1, le=20)

    sandbox_mode: SandboxMode = SandboxMode.AUTO
    reliable_mode: bool = True
    max_steps: int = Field(default=15, ge=1, le=200)
    max_run_tokens: int | None = Field(default=None, gt=0)

    @field_validator("sandbox_mode", mode="before")
    @classmethod
    def _coerce_sandbox(cls, v: Any) -> SandboxMode:
        return _normalize_sandbox_mode(v)


class DesktopSettings(BaseModel):
    """Persisted settings for MiniHarness Desktop."""

    # Model / API settings
    base_url: str = "https://api.openai.com/v1"
    model: str = "gpt-4o-mini"
    available_models: list[str] = Field(
        default_factory=lambda: [
            "gpt-4o-mini",
            "gpt-4o",
            "claude-3-7-sonnet-latest",
            "deepseek-chat",
            "qwen-plus",
        ]
    )
    api_key: str = Field(default="", repr=False)
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, gt=0)
    timeout_seconds: float = Field(default=60.0, gt=0.0)

    # Workspace & Sandbox
    default_workspace: str = ""
    sandbox_mode: SandboxMode = SandboxMode.AUTO
    docker_image: str = "python:3.12-slim"

    # Harness defaults
    harness: HarnessOptions = Field(default_factory=HarnessOptions)

    # Permission policy lists
    denied_tools: list[str] = Field(default_factory=list)
    approval_required_tools: list[str] = Field(default_factory=lambda: ["run_shell"])
    disabled_skills: list[str] = Field(default_factory=list)

    @field_validator("sandbox_mode", mode="before")
    @classmethod
    def _coerce_sandbox(cls, v: Any) -> SandboxMode:
        return _normalize_sandbox_mode(v)


class SettingsResponse(BaseModel):
    """Public settings payload returned to frontend with masked API key."""

    base_url: str
    model: str
    available_models: list[str]
    has_api_key: bool
    api_key_masked: str
    temperature: float
    max_tokens: int | None = None
    timeout_seconds: float

    default_workspace: str
    sandbox_mode: SandboxMode
    detected_sandbox_backend: str
    docker_image: str

    harness: HarnessOptions
    denied_tools: list[str]
    approval_required_tools: list[str]
    disabled_skills: list[str]
    available_tools: list[str]


class SettingsUpdateRequest(BaseModel):
    """Partial update for desktop settings."""

    base_url: str | None = None
    model: str | None = None
    available_models: list[str] | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    temperature: float | None = Field(default=None, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, gt=0)
    clear_max_tokens: bool = False
    timeout_seconds: float | None = Field(default=None, gt=0.0)

    default_workspace: str | None = None
    sandbox_mode: SandboxMode | None = None
    docker_image: str | None = None

    harness: HarnessOptions | None = None
    denied_tools: list[str] | None = None
    approval_required_tools: list[str] | None = None
    disabled_skills: list[str] | None = None

    @field_validator("sandbox_mode", mode="before")
    @classmethod
    def _coerce_sandbox(cls, v: Any) -> SandboxMode | None:
        if v is None:
            return None
        return _normalize_sandbox_mode(v)


class FetchModelsRequest(BaseModel):
    """Probe an OpenAI-compatible endpoint to discover available models."""

    base_url: str | None = None
    api_key: str | None = None
    save: bool = True


class FetchModelsResponse(BaseModel):
    """Result of auto-fetching models from the configured LLM endpoint."""

    ok: bool
    models: list[str] = Field(default_factory=list)
    source_url: str = ""
    message: str = ""


# ---------------------------------------------------------------------------
# Projects
# ---------------------------------------------------------------------------


class ProjectCreateRequest(BaseModel):
    """Create a MiniHarness Project binding a WorkspaceGuard directory and project context."""

    name: str = Field(..., min_length=1, max_length=120)
    workspace: str = Field(..., min_length=1)
    description: str = Field(default="", max_length=500)
    instructions: str = Field(default="", max_length=8000)
    color: Literal["blue", "purple", "green", "orange", "teal", "red"] = "blue"
    default_model: str | None = None
    default_harness: HarnessOptions | None = None


class ProjectUpdateRequest(BaseModel):
    """Partial update for an existing Project."""

    name: str | None = Field(default=None, min_length=1, max_length=120)
    workspace: str | None = Field(default=None, min_length=1)
    description: str | None = Field(default=None, max_length=500)
    instructions: str | None = Field(default=None, max_length=8000)
    color: Literal["blue", "purple", "green", "orange", "teal", "red"] | None = None
    default_model: str | None = None
    clear_default_model: bool = False
    default_harness: HarnessOptions | None = None


class ProjectItem(BaseModel):
    """Persisted Project summary returned to the desktop client."""

    project_id: str
    name: str
    workspace: str
    description: str = ""
    instructions: str = ""
    color: Literal["blue", "purple", "green", "orange", "teal", "red"] = "blue"
    memory_scope: str
    default_model: str | None = None
    default_harness: HarnessOptions | None = None
    run_count: int = 0
    created_at: str
    updated_at: str


# ---------------------------------------------------------------------------
# Runs, Execution Stream & Context Snapshots
# ---------------------------------------------------------------------------


class CreateRunRequest(BaseModel):
    """Start a new task or continue an existing task with a follow-up prompt."""

    task: str = Field(..., min_length=1)
    title: str | None = None
    project_id: str | None = None
    workspace: str | None = None
    model: str | None = None
    harness: HarnessOptions | None = None
    pinned_constraints: list[str] = Field(default_factory=list)
    pin_message: bool = False
    # Optional existing run_id to append a follow-up user turn in the same session
    continue_run_id: str | None = None


class RenameRunRequest(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=200)
    project_id: str | None = None
    clear_project: bool = False


class PinConstraintRequest(BaseModel):
    constraint: str = Field(..., min_length=1)
    action: Literal["pin", "unpin"] = "pin"


class InteractiveDecisionRequest(BaseModel):
    """User decision submitted from ToolApprovalSheet or ReconcileConflictSheet."""

    request_id: str = Field(..., min_length=1)
    kind: Literal["approval", "reconcile"]
    decision: str = Field(..., min_length=1)


class PendingInteraction(BaseModel):
    """Active blocking user prompt awaiting resolution via /decision."""

    request_id: str
    run_id: str
    kind: Literal["approval", "reconcile"]
    created_at: str
    payload: dict[str, Any] = Field(default_factory=dict)


class ContextSnapshot(BaseModel):
    """Live or persisted snapshot powering the Right Inspector Context tab & Toolbar ring."""

    budget_report: BudgetReport | None = None
    context_window: int = 32_000
    compaction_trigger_ratio: float = 0.85
    strategy: str = CompactionStrategyType.STRUCTURED.value
    cache_report: PromptCacheReport | None = None
    pinned_constraints: list[str] = Field(default_factory=list)
    structured_state: StructuredTaskState | None = None
    compaction_count: int = 0
    injected_memories: list[dict[str, Any]] = Field(default_factory=list)
    injected_skills: list[dict[str, Any]] = Field(default_factory=list)


class RunListItem(BaseModel):
    """Sidebar summary entry for a task run."""

    run_id: str
    title: str
    task: str
    status: str
    project_id: str | None = None
    workspace: str
    model: str
    steps: int = 0
    tool_calls_count: int = 0
    total_tokens: int = 0
    created_at: str
    updated_at: str
    resumable: bool = False
    has_pending_interaction: bool = False


class GlobalTokenUsage(BaseModel):
    """Observed usage across all retained local conversations."""

    total_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    unclassified_tokens: int = 0
    model_calls: int = 0
    estimated_calls: int = 0
    conversation_count: int = 0
    fallback_runs: int = 0
    incomplete_runs: int = 0


class LiveModelSnapshot(BaseModel):
    """Transient, cumulative, redacted content for one model attempt."""

    run_id: str
    step: int
    attempt_id: str
    revision: int
    content: str
    messages: list[dict[str, Any]] = Field(default_factory=list)


class RunDetailResponse(BaseModel):
    """Complete run state, trace events, context snapshot, and touched files."""

    run: RunListItem
    harness: HarnessOptions
    events: list[TraceEvent] = Field(default_factory=list)
    summary: TraceSummary | None = None
    context: ContextSnapshot = Field(default_factory=ContextSnapshot)
    pending_interactions: list[PendingInteraction] = Field(default_factory=list)
    touched_files: list[str] = Field(default_factory=list)
    sandbox_backend: str = "subprocess"
    live_model: LiveModelSnapshot | None = None
    output: str | None = None
    error: str | None = None


# ---------------------------------------------------------------------------
# Workspace Files
# ---------------------------------------------------------------------------


class WorkspaceFileEntry(BaseModel):
    path: str
    name: str
    is_dir: bool
    size: int = 0
    modified_at: str | None = None
    touched: bool = False
    depth: int = 0


class WorkspaceFilesResponse(BaseModel):
    workspace: str
    files: list[WorkspaceFileEntry] = Field(default_factory=list)


class WorkspaceFileContentResponse(BaseModel):
    workspace: str
    path: str
    absolute_path: str
    size: int
    language: str
    truncated: bool = False
    binary: bool = False
    content: str = ""


# ---------------------------------------------------------------------------
# Memory
# ---------------------------------------------------------------------------


class MemoryItemResponse(BaseModel):
    entry: MemoryEntry
    relevance_score: float | None = None


class MemoryListResponse(BaseModel):
    items: list[MemoryItemResponse] = Field(default_factory=list)
    total: int = 0
    query: str | None = None


class MemoryCreateRequest(BaseModel):
    content: str = Field(..., min_length=1)
    memory_type: MemoryType = MemoryType.SEMANTIC
    key: str | None = None
    confidence: float = Field(default=0.85, ge=0.0, le=1.0)
    scope: str = "global"
    mutable: bool = True
    source: str = "user"
    conflict_strategy: ConflictStrategy = ConflictStrategy.NEWEST_WINS
    bypass_policy: bool = False


class MemoryUpdateRequest(BaseModel):
    content: str | None = Field(default=None, min_length=1)
    confidence: float | None = Field(default=None, ge=0.0, le=1.0)


class MemoryChainResponse(BaseModel):
    memory_id: str
    chain: list[MemoryEntry] = Field(default_factory=list)


# ---------------------------------------------------------------------------
# Skills
# ---------------------------------------------------------------------------


class SkillListItem(BaseModel):
    metadata: SkillMetadata
    enabled: bool = True
    score: float | None = None


class SkillListResponse(BaseModel):
    skills_dir: str
    skills: list[SkillListItem] = Field(default_factory=list)


class SkillScriptContent(BaseModel):
    relative_path: str
    absolute_path: str
    content: str


class SkillDetailResponse(BaseModel):
    metadata: SkillMetadata
    enabled: bool = True
    instructions: str
    scripts: list[SkillScriptContent] = Field(default_factory=list)


class SkillToggleRequest(BaseModel):
    enabled: bool


class SkillCreateRequest(BaseModel):
    """Manually author a new progressive ``SKILL.md`` entry under ``skills/``."""

    name: str = Field(..., min_length=1, max_length=64)
    description: str = Field(..., min_length=1, max_length=500)
    domain: str = Field(default="general", min_length=1, max_length=64)
    use_cases: list[str] = Field(default_factory=list)
    required_tools: list[str] = Field(default_factory=list)
    instructions: str = Field(..., min_length=1)


class SkillUpdateRequest(BaseModel):
    """Update frontmatter metadata and/or Markdown body of an existing skill."""

    description: str | None = Field(default=None, min_length=1, max_length=500)
    domain: str | None = Field(default=None, min_length=1, max_length=64)
    use_cases: list[str] | None = None
    required_tools: list[str] | None = None
    instructions: str | None = Field(default=None, min_length=1)


# ---------------------------------------------------------------------------
# Checkpoints & WAL
# ---------------------------------------------------------------------------


class CheckpointListItem(BaseModel):
    run_id: str
    task: str
    step: int
    status: str
    total_tokens: int
    updated_at: str
    resumable: bool = False
    actions_count: int = 0
    in_flight_count: int = 0


class CheckpointListResponse(BaseModel):
    checkpoints: list[CheckpointListItem] = Field(default_factory=list)


class CheckpointActionsResponse(BaseModel):
    run_id: str
    status: str
    actions: list[ActionJournalRecord] = Field(default_factory=list)


__all__ = [
    "ActionJournalRecord",
    "BudgetReport",
    "CheckpointActionsResponse",
    "CheckpointListItem",
    "CheckpointListResponse",
    "CompactionStrategyType",
    "ConflictStrategy",
    "ContextSnapshot",
    "CreateRunRequest",
    "DesktopSettings",
    "FetchModelsRequest",
    "FetchModelsResponse",
    "HarnessOptions",
    "InteractiveDecisionRequest",
    "MemoryChainResponse",
    "MemoryCreateRequest",
    "MemoryEntry",
    "MemoryItemResponse",
    "MemoryListResponse",
    "MemoryRetrievalStrategy",
    "MemoryType",
    "MemoryUpdateRequest",
    "PendingInteraction",
    "PinConstraintRequest",
    "ProjectCreateRequest",
    "ProjectItem",
    "ProjectUpdateRequest",
    "PromptCacheReport",
    "ReconcileDecision",
    "RenameRunRequest",
    "RunDetailResponse",
    "RunListItem",
    "SandboxMode",
    "SettingsResponse",
    "SettingsUpdateRequest",
    "SkillCreateRequest",
    "SkillDetailResponse",
    "SkillListItem",
    "SkillListResponse",
    "SkillMetadata",
    "SkillRoutingStrategy",
    "SkillScriptContent",
    "SkillToggleRequest",
    "SkillUpdateRequest",
    "StructuredTaskState",
    "TraceEvent",
    "TraceSummary",
    "WorkspaceFileContentResponse",
    "WorkspaceFileEntry",
    "WorkspaceFilesResponse",
]
