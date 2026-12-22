"""Base benchmark adapter interface and isolated task environment."""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from experiments.benchmarks.models import BenchmarkTask
from harness.tools.registry import ToolRegistry


@dataclass
class TaskEnvironment:
    """Isolated per-trial environment prepared for a single benchmark task."""

    workspace: Path
    registry: ToolRegistry
    state: dict[str, Any] = field(default_factory=dict)


class BaseBenchmarkAdapter(ABC):
    """Prepares the tool registry and isolated workspace state for a benchmark task."""

    @abstractmethod
    def prepare(self, task: BenchmarkTask, workspace: Path) -> TaskEnvironment:
        """Build an isolated ``TaskEnvironment`` for ``task`` inside ``workspace``."""
