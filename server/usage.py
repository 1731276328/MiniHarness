"""Local token accounting from completed model calls, not per-turn totals."""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path


@dataclass
class TraceTokenUsage:
    total_tokens: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    cached_tokens: int = 0
    unclassified_tokens: int = 0
    model_calls: int = 0
    estimated_calls: int = 0
    incomplete: bool = False


def read_trace_usage(path: Path) -> TraceTokenUsage:
    usage = TraceTokenUsage()
    with path.open(encoding="utf-8") as source:
        for line in source:
            if not line.strip():
                continue
            try:
                event = json.loads(line)
                if not isinstance(event, dict):
                    raise ValueError("Expected a trace event object")
                if event.get("event") != "model.generate":
                    continue
                inputs = max(0, int(event.get("input_tokens") or 0))
                outputs = max(0, int(event.get("output_tokens") or 0))
                total = max(inputs + outputs, int(event.get("total_tokens") or 0))
                cached = max(0, int(event.get("cached_tokens") or 0))
            except (ValueError, TypeError, OverflowError):
                usage.incomplete = True
                continue
            usage.input_tokens += inputs
            usage.output_tokens += outputs
            usage.total_tokens += total
            usage.unclassified_tokens += total - inputs - outputs
            usage.cached_tokens += cached
            usage.model_calls += 1
            metadata = event.get("metadata")
            if isinstance(metadata, dict) and metadata.get("usage_estimated"):
                usage.estimated_calls += 1
    return usage
