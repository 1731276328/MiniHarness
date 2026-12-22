"""Prompt Cache optimization, prefix stability auditing, and cache-hit analysis (Phase 3)."""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from pydantic import BaseModel, Field

from harness.messages import Message, Role

_VOLATILE_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("iso_timestamp", re.compile(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}")),
    ("current_time_phrase", re.compile(r"(?i)\b(?:current\s+(?:local\s+)?time|timestamp\s*[:=]|now\s*[:=])")),
    ("uuid", re.compile(r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b")),
]


def _canonicalize_obj(obj: Any) -> Any:
    if isinstance(obj, dict):
        return {k: _canonicalize_obj(obj[k]) for k in sorted(obj.keys())}
    if isinstance(obj, list):
        return [_canonicalize_obj(item) for item in obj]
    return obj


def canonicalize_tools(tools: list[dict[str, Any]] | None) -> list[dict[str, Any]]:
    """Return a deterministically ordered, key-sorted copy of tool definitions.

    Stable tool ordering and canonical JSON serialization prevent spurious
    Prompt Cache misses across turns.
    """
    if not tools:
        return []
    ordered = sorted(
        tools,
        key=lambda t: str((t.get("function") or {}).get("name") or t.get("name") or ""),
    )
    return [_canonicalize_obj(tool) for tool in ordered]


def detect_volatile_prefix_patterns(system_prompt: str | None) -> list[str]:
    """Identify volatile patterns (timestamps, UUIDs) inside a static system prefix."""
    if not system_prompt:
        return []
    warnings: list[str] = []
    for label, pat in _VOLATILE_PATTERNS:
        if pat.search(system_prompt):
            warnings.append(label)
    return warnings


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


class TurnCacheSnapshot(BaseModel):
    """Per-turn Prompt Cache structural & provider-reported telemetry."""

    turn: int
    system_hash: str
    tools_hash: str
    prefix_hash: str
    message_count: int
    shared_prefix_messages: int = 0
    prefix_stable: bool = True
    break_reasons: list[str] = Field(default_factory=list)
    input_tokens: int = 0
    cached_tokens: int | None = None


class PromptCacheReport(BaseModel):
    """Aggregated Prompt Cache stability and provider hit-rate metrics."""

    turns: int = 0
    stable_prefix_turns: int = 0
    prefix_break_count: int = 0
    prefix_stability_rate: float = 1.0
    volatile_system_warnings: list[str] = Field(default_factory=list)
    total_input_tokens: int = 0
    total_cached_tokens: int = 0
    provider_reported_turns: int = 0
    observed_cache_hit_rate: float | None = None
    break_reasons: list[str] = Field(default_factory=list)


class PromptCacheOptimizer:
    """Enforces Prompt-Cache-friendly ordering of static prefix vs dynamic context.

    Rules enforced:
    1. Keep the static system prompt fixed at position 0 (never inject volatile
       timestamps or dynamic state into index 0).
    2. Keep tool schemas in deterministic canonical order.
    3. Place dynamic/compacted/retrieved context strictly *after* the static prefix.
    """

    def prepare(
        self,
        messages: list[Message],
        tools: list[dict[str, Any]] | None,
    ) -> tuple[list[Message], list[dict[str, Any]], str, str, str]:
        canonical_tools = canonicalize_tools(tools)

        # Ensure static system message stays first; any dynamic messages follow it
        if messages and messages[0].role == Role.SYSTEM:
            system_text = messages[0].content or ""
            ordered_messages = list(messages)
        else:
            system_text = ""
            ordered_messages = list(messages)

        system_hash = _sha256_text(system_text)
        tools_json = json.dumps(canonical_tools, ensure_ascii=False, sort_keys=True)
        tools_hash = _sha256_text(tools_json)
        prefix_hash = _sha256_text(f"{system_hash}:{tools_hash}")
        return ordered_messages, canonical_tools, system_hash, tools_hash, prefix_hash


class PromptCacheAnalyzer:
    """Tracks prefix stability and provider-reported cached token hits across turns."""

    def __init__(self) -> None:
        self._snapshots: list[TurnCacheSnapshot] = []
        self._prev_msg_fingerprints: list[str] = []
        self._volatile_warnings: list[str] = []

    def reset(self) -> None:
        self._snapshots.clear()
        self._prev_msg_fingerprints.clear()
        self._volatile_warnings.clear()

    def record_request(
        self,
        *,
        messages: list[Message],
        system_hash: str,
        tools_hash: str,
        prefix_hash: str,
        compacted: bool = False,
    ) -> TurnCacheSnapshot:
        if not self._snapshots and messages and messages[0].role == Role.SYSTEM:
            self._volatile_warnings = detect_volatile_prefix_patterns(messages[0].content)

        fingerprints = [
            _sha256_text(m.model_dump_json(exclude_none=True)) for m in messages
        ]

        shared_prefix = 0
        break_reasons: list[str] = []
        prefix_stable = True

        if self._snapshots:
            prev = self._snapshots[-1]
            if system_hash != prev.system_hash:
                prefix_stable = False
                break_reasons.append("system_prompt_changed")
            if tools_hash != prev.tools_hash:
                prefix_stable = False
                break_reasons.append("tool_definitions_changed")
            if compacted:
                break_reasons.append("history_compacted")

            for a, b in zip(self._prev_msg_fingerprints, fingerprints):
                if a == b:
                    shared_prefix += 1
                else:
                    break
            if shared_prefix == 0 and messages:
                prefix_stable = False

        snap = TurnCacheSnapshot(
            turn=len(self._snapshots) + 1,
            system_hash=system_hash,
            tools_hash=tools_hash,
            prefix_hash=prefix_hash,
            message_count=len(messages),
            shared_prefix_messages=shared_prefix,
            prefix_stable=prefix_stable,
            break_reasons=break_reasons,
        )
        self._snapshots.append(snap)
        self._prev_msg_fingerprints = fingerprints
        return snap

    def record_usage(self, *, input_tokens: int, cached_tokens: int | None) -> None:
        if not self._snapshots:
            return
        self._snapshots[-1].input_tokens = input_tokens
        self._snapshots[-1].cached_tokens = cached_tokens

    def report(self) -> PromptCacheReport:
        if not self._snapshots:
            return PromptCacheReport(volatile_system_warnings=list(self._volatile_warnings))

        turns = len(self._snapshots)
        # Turn 1 establishes the prefix; stability is evaluated from turn 2 onwards
        followup = self._snapshots[1:]
        stable_turns = sum(1 for s in followup if s.prefix_stable)
        break_count = len(followup) - stable_turns
        stability_rate = round(stable_turns / len(followup), 4) if followup else 1.0

        total_in = sum(s.input_tokens for s in self._snapshots)
        reported_snaps = [s for s in self._snapshots if s.cached_tokens is not None]
        total_cached = sum(s.cached_tokens or 0 for s in reported_snaps)
        reported_in = sum(s.input_tokens for s in reported_snaps)
        hit_rate = round(total_cached / reported_in, 4) if reported_in > 0 else None

        all_reasons: list[str] = []
        for s in followup:
            for r in s.break_reasons:
                if r not in all_reasons:
                    all_reasons.append(r)

        return PromptCacheReport(
            turns=turns,
            stable_prefix_turns=stable_turns,
            prefix_break_count=break_count,
            prefix_stability_rate=stability_rate,
            volatile_system_warnings=list(self._volatile_warnings),
            total_input_tokens=total_in,
            total_cached_tokens=total_cached,
            provider_reported_turns=len(reported_snaps),
            observed_cache_hit_rate=hit_rate,
            break_reasons=all_reasons,
        )


def analyze_dynamic_tool_tradeoff(
    *,
    turns: int,
    static_tool_tokens: int,
    dynamic_tool_tokens: int,
    avg_history_prefix_tokens: int,
    tool_change_frequency: int,
    cache_discount: float = 0.75,
) -> dict[str, Any]:
    """Analytical helper comparing static tool schemas (cache-preserving) vs dynamic loading.

    Answers the engineering question in ``project.md`` Section 6.4:
    When does dynamically loading fewer tools save more effective input cost
    than preserving a Prompt Cache hit on a stable static tool prefix?
    """
    if turns < 1:
        raise ValueError("turns must be >= 1")
    uncached_factor = 1.0
    cached_factor = max(0.0, 1.0 - cache_discount)

    # Static tools: turn 1 pays full cost; turns 2..N hit cache on tool + shared prefix
    static_effective = (
        static_tool_tokens * uncached_factor
        + max(0, turns - 1) * (static_tool_tokens + avg_history_prefix_tokens) * cached_factor
    )

    # Dynamic tools: every tool-set mutation invalidates cache on that turn
    cache_breaks = min(max(0, turns - 1), max(0, tool_change_frequency))
    cached_turns = max(0, turns - 1 - cache_breaks)
    dynamic_effective = (
        dynamic_tool_tokens * uncached_factor
        + cache_breaks * (dynamic_tool_tokens + avg_history_prefix_tokens) * uncached_factor
        + cached_turns * (dynamic_tool_tokens + avg_history_prefix_tokens) * cached_factor
    )

    winner = "dynamic_tools" if dynamic_effective < static_effective else "static_tools"
    return {
        "turns": turns,
        "static_effective_tokens": round(static_effective, 2),
        "dynamic_effective_tokens": round(dynamic_effective, 2),
        "token_savings_with_dynamic": round(static_effective - dynamic_effective, 2),
        "recommended": winner,
    }
