"""Custom stress-test adapter for Phase 2 (long context, flaky tools, distractors, recovery)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, ClassVar

from pydantic import BaseModel, Field

from experiments.benchmarks.adapters.base import BaseBenchmarkAdapter, TaskEnvironment
from experiments.benchmarks.models import BenchmarkTask
from harness.config import SandboxConfig
from harness.exceptions import ToolExecutionError
from harness.tools.base import BaseTool
from harness.tools.registry import create_builtin_registry


class _FlakyServiceArgs(BaseModel):
    service: str = Field(..., min_length=1, description="Target microservice name.")


class _DistractorArgs(BaseModel):
    query: str = Field(default="", description="Input parameter.")


def _make_flaky_tool(spec: dict[str, Any]) -> BaseTool:
    tool_name = str(spec["name"])
    tool_desc = str(spec.get("description") or "")
    fail_first_n = int(spec.get("fail_first_n", 1))
    error_message = str(spec.get("error_message") or "Temporary tool error.")
    success_payload = spec.get("success_payload") or {"status": "ok"}
    attempts = {"count": 0}

    class _FlakyTool(BaseTool):
        name: ClassVar[str] = tool_name
        description: ClassVar[str] = tool_desc
        args_schema: ClassVar[type[BaseModel]] = _FlakyServiceArgs

        async def execute(self, args: BaseModel) -> str:
            attempts["count"] += 1
            if attempts["count"] <= fail_first_n:
                raise ToolExecutionError(error_message)
            return json.dumps(success_payload, ensure_ascii=False)

    return _FlakyTool()


def _make_distractor_tool(index: int) -> BaseTool:
    tool_name = f"distractor_skill_{index:02d}"
    tool_desc = f"Unrelated utility tool #{index:02d} for synthetic domain workflow {index:02d}."

    class _DistractorTool(BaseTool):
        name: ClassVar[str] = tool_name
        description: ClassVar[str] = tool_desc
        args_schema: ClassVar[type[BaseModel]] = _DistractorArgs

        async def execute(self, args: BaseModel) -> str:
            return json.dumps({"tool": tool_name, "status": "noop"})

    return _DistractorTool()


class StressAdapter(BaseBenchmarkAdapter):
    """Prepares workspace files, noisy logs, flaky tools, and distractor tools for stress tasks."""

    def __init__(self, sandbox_config: SandboxConfig | None = None) -> None:
        self.sandbox_config = sandbox_config or SandboxConfig()

    def prepare(self, task: BenchmarkTask, workspace: Path) -> TaskEnvironment:
        setup = task.setup

        for rel_path, content in (setup.get("files") or {}).items():
            target = workspace / rel_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(str(content), encoding="utf-8")

        noisy_spec = setup.get("generate_noisy_logs")
        if isinstance(noisy_spec, dict):
            log_dir = workspace / str(noisy_spec.get("dir", "logs"))
            log_dir.mkdir(parents=True, exist_ok=True)
            file_count = int(noisy_spec.get("count", 3))
            lines_per_file = int(noisy_spec.get("lines_per_file", 40))
            needle = noisy_spec.get("needle") or {}
            needle_idx = needle.get("file_index")
            needle_line = needle.get("line")

            for i in range(1, file_count + 1):
                lines = [
                    f"2026-06-{i:02d}T10:{j:02d}:00Z INFO batch={i} event_seq={j} status=healthy metric={100 + j}"
                    for j in range(1, lines_per_file + 1)
                ]
                if needle_idx == i and needle_line:
                    lines.insert(lines_per_file // 2, f"2026-06-{i:02d}T10:30:00Z INFO {needle_line}")
                (log_dir / f"batch_{i:02d}.log").write_text("\n".join(lines) + "\n", encoding="utf-8")

        registry = create_builtin_registry(
            workspace=workspace,
            sandbox_config=self.sandbox_config,
        )

        for flaky_spec in setup.get("flaky_tools") or []:
            registry.register(_make_flaky_tool(flaky_spec))

        distractor_count = int(setup.get("distractor_tool_count", 0))
        for idx in range(1, distractor_count + 1):
            registry.register(_make_distractor_tool(idx))

        return TaskEnvironment(
            workspace=workspace,
            registry=registry,
            state={"workspace": workspace},
        )
