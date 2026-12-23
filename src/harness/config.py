"""Configuration models for MiniHarness (Phase 1)."""

from __future__ import annotations

import os
from enum import StrEnum
from pathlib import Path

from pydantic import BaseModel, Field

LEGACY_SYSTEM_PROMPT = (
    "You are MiniHarness, a careful and methodical general-purpose AI assistant.\n"
    "Use the provided tools to inspect the workspace, run calculations or code, "
    "and verify your work before presenting the final answer.\n"
    "Rules:\n"
    "- Never assume file contents without reading them first.\n"
    "- Keep all file operations strictly within the assigned workspace.\n"
    "- If a tool returns an error, inspect the error message and adjust your approach.\n"
    "- Once the task is verified and complete, provide a concise, clear final response."
)


# Keep the original prompt verbatim as the control for reproducible experiments.
DEFAULT_SYSTEM_PROMPT = (
    "You are MiniHarness, a careful general-purpose AI assistant.\n"
    "- Tool use is optional. Answer greetings, explanations and self-contained questions directly.\n"
    "- Use tools only for necessary information, file tasks, calculations, actions or verification. "
    "Reuse results; avoid redundant calls and irrelevant workspace, memory or skill searches.\n"
    "- Save memory only for durable relevant facts, preferences or procedures, not casual exchanges.\n"
    "- Read files before assuming contents; keep file operations strictly within the assigned workspace.\n"
    "- On tool error, inspect the error and adjust. Never claim unverified work.\n"
    "- Give a clear, concise final answer."
)


def upgrade_legacy_system_prompt(prompt: str) -> str:
    """Upgrade only the known legacy default, retaining saved project instructions."""
    if prompt == LEGACY_SYSTEM_PROMPT:
        return DEFAULT_SYSTEM_PROMPT
    prefix = LEGACY_SYSTEM_PROMPT + "\n\n[Project Instructions — "
    if prompt.startswith(prefix):
        return DEFAULT_SYSTEM_PROMPT + prompt[len(LEGACY_SYSTEM_PROMPT):]
    return prompt


class SandboxMode(StrEnum):
    """Isolation backend selection for run_python and run_shell."""

    AUTO = "auto"
    DOCKER = "docker"
    MACOS_SANDBOX = "macos_sandbox"
    SUBPROCESS = "subprocess"


class ModelConfig(BaseModel):
    """Configuration for an OpenAI-compatible LLM endpoint."""

    api_key: str = Field(default="", repr=False)
    base_url: str = Field(default="https://api.openai.com/v1")
    model: str = Field(default="gpt-4o-mini")
    temperature: float = Field(default=0.0, ge=0.0, le=2.0)
    max_tokens: int | None = Field(default=None, gt=0)
    timeout_seconds: float = Field(default=60.0, gt=0.0)
    extra_headers: dict[str, str] = Field(default_factory=dict)

    @classmethod
    def from_env(cls) -> ModelConfig:
        """Load model configuration from environment variables."""
        api_key = (
            os.getenv("MINIHARNESS_API_KEY")
            or os.getenv("OPENAI_API_KEY")
            or ""
        )
        base_url = (
            os.getenv("MINIHARNESS_BASE_URL")
            or os.getenv("OPENAI_BASE_URL")
            or "https://api.openai.com/v1"
        )
        model = (
            os.getenv("MINIHARNESS_MODEL")
            or os.getenv("OPENAI_MODEL")
            or "gpt-4o-mini"
        )
        temperature = float(os.getenv("MINIHARNESS_TEMPERATURE", "0.0"))
        max_tokens_raw = os.getenv("MINIHARNESS_MAX_TOKENS")
        max_tokens = int(max_tokens_raw) if max_tokens_raw else None
        timeout = float(os.getenv("MINIHARNESS_TIMEOUT", "60.0"))
        return cls(
            api_key=api_key,
            base_url=base_url,
            model=model,
            temperature=temperature,
            max_tokens=max_tokens,
            timeout_seconds=timeout,
        )


class SandboxConfig(BaseModel):
    """Execution isolation settings for code and shell tools."""

    mode: SandboxMode = SandboxMode.AUTO
    allow_unsafe_fallback: bool = Field(
        default=False,
        description=(
            "Explicitly authorize falling back to or selecting the unisolated local "
            "subprocess backend (NO filesystem or network isolation)."
        ),
    )
    docker_image: str = "python:3.12-slim"
    default_timeout_seconds: int = Field(default=15, ge=1, le=300)
    max_timeout_seconds: int = Field(default=60, ge=1, le=600)
    max_output_chars: int = Field(default=16_000, ge=256)
    docker_memory_limit: str = "512m"
    docker_cpus: str = "1.0"
    max_file_size_bytes: int = Field(default=64 * 1024 * 1024, ge=1024 * 1024)
    max_open_files: int = Field(default=256, ge=32)

    @classmethod
    def from_env(cls) -> SandboxConfig:
        mode_raw = os.getenv("MINIHARNESS_SANDBOX_MODE", SandboxMode.AUTO.value).strip().lower()
        mode = SandboxMode(mode_raw)
        allow_unsafe = os.getenv("MINIHARNESS_ALLOW_UNSAFE_SANDBOX", "").strip().lower() in {
            "1",
            "true",
            "yes",
        }
        docker_image = os.getenv("MINIHARNESS_DOCKER_IMAGE", "python:3.12-slim")
        return cls(
            mode=mode,
            allow_unsafe_fallback=allow_unsafe,
            docker_image=docker_image,
        )


class AgentConfig(BaseModel):
    """Runtime configuration for the Phase 1 Agent Loop."""

    system_prompt: str = DEFAULT_SYSTEM_PROMPT
    max_steps: int = Field(default=15, ge=1, le=200)
    workspace: Path = Field(default_factory=lambda: Path.cwd())
    tool_timeout_seconds: float = Field(default=30.0, gt=0.0)

    @classmethod
    def from_env(cls, workspace: Path | str | None = None) -> AgentConfig:
        max_steps = int(os.getenv("MINIHARNESS_MAX_STEPS", "15"))
        ws = Path(workspace) if workspace is not None else Path.cwd()
        return cls(max_steps=max_steps, workspace=ws)
