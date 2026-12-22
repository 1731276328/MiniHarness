"""Context compaction strategies, history archive, and constraint preservation (Phase 3).

Implements all four compaction strategies specified in ``project.md`` Section 6.2:
1. ``sliding_window``       — Keep only the most recent interaction turns.
2. ``summarization``        — Summarize dropped history via LLM (or extractive fallback).
3. ``structured``           — Compress history into a typed ``StructuredTaskState`` JSON.
4. ``selective_retrieval``  — Archive raw execution records and retrieve relevant evidence on demand.

All strategies follow the non-destructive rule: raw messages remain intact in
``Agent.messages`` and ``HistoryArchive``; compaction only constructs the
working message list passed to the next ``model.generate(...)`` call.
"""

from __future__ import annotations

import json
import math
import re
from abc import ABC, abstractmethod
from collections import Counter
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field

from harness.context.budget import TokenEstimator
from harness.messages import Message, Role
from harness.models.base import BaseModelAdapter

_CONSTRAINT_PATTERNS: list[re.Pattern[str]] = [
    re.compile(r"(?i)\b(?:must\s+not|never|do\s+not|don't|cannot|forbidden|constraint|important\s+constraint|rule)\b"),
    re.compile(r"(?:不得|不能|绝对不能|禁止|严禁|切勿|不要修改|不可覆盖|约束|务必)"),
]

_FILE_PATH_PATTERN = re.compile(
    r"(?:[\w.\-]+/)*[\w.\-]+\.(?:csv|json|jsonl|py|md|txt|ini|conf|log|yaml|yml|sql|db|java|ts|js)"
)
_TOKEN_SPLIT_PATTERN = re.compile(r"[A-Za-z0-9_.\-/]+|[\u4e00-\u9fff]")


class CompactionStrategyType(StrEnum):
    NONE = "none"
    SLIDING_WINDOW = "sliding_window"
    SUMMARIZATION = "summarization"
    STRUCTURED = "structured"
    SELECTIVE_RETRIEVAL = "selective_retrieval"


class StructuredTaskState(BaseModel):
    """Structured working task state separated from ordinary dialogue history.

    Matches the schema in ``project.md`` Section 6.2.
    """

    goal: str = ""
    constraints: list[str] = Field(default_factory=list)
    completed_steps: list[str] = Field(default_factory=list)
    pending_steps: list[str] = Field(default_factory=list)
    known_facts: dict[str, Any] = Field(default_factory=dict)
    artifacts: list[str] = Field(default_factory=list)
    unresolved_errors: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)

    def render_message_text(self) -> str:
        payload = self.model_dump(mode="json")
        return (
            "[Structured Task State — compacted working state; raw records remain archived]\n"
            + json.dumps(payload, ensure_ascii=False, indent=2)
        )


class ArchivedRecord(BaseModel):
    """Immutable raw history/tool-result record stored for evidence lookup."""

    evidence_id: str
    role: Role
    tool_name: str | None = None
    tool_call_id: str | None = None
    content: str
    step_hint: int = 0


class HistoryArchive:
    """Append-only archive of raw tool results and messages indexed by ``evidence_id``."""

    def __init__(self) -> None:
        self._records: dict[str, ArchivedRecord] = {}
        self._order: list[str] = []
        self._tool_counter = 0
        self._msg_counter = 0
        self._seen_keys: set[tuple[str, str, str]] = set()

    def clear(self) -> None:
        self._records.clear()
        self._order.clear()
        self._tool_counter = 0
        self._msg_counter = 0
        self._seen_keys.clear()

    def add_tool_result(
        self,
        tool_name: str,
        output: str,
        *,
        tool_call_id: str | None = None,
        step_hint: int = 0,
    ) -> str:
        dedup_key = ("tool", tool_call_id or tool_name, output[:256])
        if dedup_key in self._seen_keys:
            for eid in reversed(self._order):
                rec = self._records[eid]
                if rec.tool_call_id == tool_call_id and rec.tool_name == tool_name:
                    return eid
        self._tool_counter += 1
        eid = f"tool_result_{self._tool_counter:03d}"
        self._records[eid] = ArchivedRecord(
            evidence_id=eid,
            role=Role.TOOL,
            tool_name=tool_name,
            tool_call_id=tool_call_id,
            content=output,
            step_hint=step_hint,
        )
        self._order.append(eid)
        self._seen_keys.add(dedup_key)
        return eid

    def add_message(self, message: Message, *, step_hint: int = 0) -> str:
        if message.role == Role.TOOL:
            return self.add_tool_result(
                message.name or "tool",
                message.content or "",
                tool_call_id=message.tool_call_id,
                step_hint=step_hint,
            )
        text = message.content or ""
        if message.tool_calls:
            calls_desc = ", ".join(
                f"{tc.name}({json.dumps(tc.arguments, ensure_ascii=False, sort_keys=True)})"
                for tc in message.tool_calls
            )
            text = f"{text}\n[tool_calls: {calls_desc}]".strip()
        dedup_key = (message.role.value, str(step_hint), text[:256])
        if dedup_key in self._seen_keys:
            for eid in reversed(self._order):
                rec = self._records[eid]
                if rec.role == message.role and rec.content == text:
                    return eid
        self._msg_counter += 1
        eid = f"msg_{self._msg_counter:03d}"
        self._records[eid] = ArchivedRecord(
            evidence_id=eid,
            role=message.role,
            content=text,
            step_hint=step_hint,
        )
        self._order.append(eid)
        self._seen_keys.add(dedup_key)
        return eid

    def get(self, evidence_id: str) -> ArchivedRecord | None:
        return self._records.get(evidence_id)

    def all_records(self) -> list[ArchivedRecord]:
        return [self._records[eid] for eid in self._order]

    def list_ids(self) -> list[str]:
        return list(self._order)

    def __len__(self) -> int:
        return len(self._records)

    def export_state(self) -> dict[str, Any]:
        """Serialize complete archive contents for checkpoint persistence (H-05)."""
        return {
            "tool_counter": self._tool_counter,
            "msg_counter": self._msg_counter,
            "order": list(self._order),
            "records": [self._records[eid].model_dump(mode="json") for eid in self._order],
        }

    def restore_state(self, state: dict[str, Any]) -> None:
        """Restore archive contents and counters from a checkpoint snapshot (H-05)."""
        self.clear()
        self._tool_counter = int(state.get("tool_counter") or 0)
        self._msg_counter = int(state.get("msg_counter") or 0)
        for raw in state.get("records") or []:
            rec = ArchivedRecord.model_validate(raw)
            self._records[rec.evidence_id] = rec
            self._order.append(rec.evidence_id)
            if rec.role == Role.TOOL:
                self._seen_keys.add(("tool", rec.tool_call_id or rec.tool_name or "tool", rec.content[:256]))
            else:
                self._seen_keys.add((rec.role.value, str(rec.step_hint), rec.content[:256]))

    def search(self, query: str, *, top_k: int = 3) -> list[ArchivedRecord]:
        """Retrieve the most relevant archived records using TF-IDF-weighted token overlap."""
        records = self.all_records()
        if not records or not query.strip():
            return []

        q_tokens = _tokenize(query)
        if not q_tokens:
            return []
        q_set = set(q_tokens)

        doc_tokens: list[list[str]] = [
            _tokenize(f"{r.evidence_id} {r.tool_name or ''} {r.content}") for r in records
        ]
        n_docs = len(records)
        df: Counter[str] = Counter()
        for toks in doc_tokens:
            for tok in set(toks):
                df[tok] += 1

        scored: list[tuple[float, int, ArchivedRecord]] = []
        for idx, (rec, toks) in enumerate(zip(records, doc_tokens)):
            if not toks:
                continue
            tf = Counter(toks)
            score = 0.0
            for q_tok in q_set:
                if q_tok in tf:
                    idf = math.log((n_docs + 1.0) / (df[q_tok] + 1.0)) + 1.0
                    score += (1.0 + math.log(tf[q_tok])) * idf
            if score > 0.0:
                scored.append((score, idx, rec))

        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [rec for _, _, rec in scored[:top_k]]


class CompactionOutcome(BaseModel):
    """Metadata describing a single compaction pass (recorded in Trace)."""

    strategy: CompactionStrategyType
    compacted: bool = False
    messages_before: int = 0
    messages_after: int = 0
    tokens_before: int = 0
    tokens_after: int = 0
    dropped_blocks: int = 0
    preserved_constraints: list[str] = Field(default_factory=list)
    evidence_refs: list[str] = Field(default_factory=list)
    summarizer_tokens_used: int = 0
    structured_state: StructuredTaskState | None = None
    secondary_compaction: bool = False
    post_total_input_tokens: int | None = None
    within_budget: bool = True


def _tokenize(text: str) -> list[str]:
    return [tok.lower() for tok in _TOKEN_SPLIT_PATTERN.findall(text) if len(tok) >= 1]


def mark_non_compressible(message: Message, *, constraints: list[str] | None = None) -> Message:
    """Tag a message as non-compressible in its passive ``metadata`` dictionary."""
    message.metadata["non_compressible"] = True
    if constraints:
        existing = list(message.metadata.get("constraints") or [])
        for c in constraints:
            if c not in existing:
                existing.append(c)
        message.metadata["constraints"] = existing
    return message


def extract_constraints(messages: list[Message]) -> list[str]:
    """Extract explicit user/tagged constraints that should survive compaction."""
    constraints: list[str] = []
    seen: set[str] = set()

    def _add(text: str) -> None:
        cleaned = " ".join(text.strip().split())
        if not cleaned or len(cleaned) < 4:
            return
        key = cleaned.lower()
        if key not in seen:
            seen.add(key)
            constraints.append(cleaned)

    for msg in messages:
        for tagged in msg.metadata.get("constraints") or []:
            _add(str(tagged))
        if msg.role == Role.USER and msg.content:
            # Split into sentences/lines
            chunks = re.split(r"[\n。！？!?]+|(?<=\.)\s+", msg.content)
            for chunk in chunks:
                s = chunk.strip()
                if s and any(pat.search(s) for pat in _CONSTRAINT_PATTERNS):
                    _add(s)
    return constraints


def group_into_atomic_blocks(messages: list[Message]) -> list[list[Message]]:
    """Group messages into atomic interaction blocks so tool_calls stay paired with tool outputs."""
    blocks: list[list[Message]] = []
    idx = 0
    n = len(messages)
    while idx < n:
        msg = messages[idx]
        if msg.role == Role.ASSISTANT and msg.tool_calls:
            block = [msg]
            idx += 1
            while idx < n and messages[idx].role == Role.TOOL:
                block.append(messages[idx])
                idx += 1
            blocks.append(block)
        else:
            blocks.append([msg])
            idx += 1
    return blocks


def _split_prefix_and_body(messages: list[Message]) -> tuple[list[Message], list[Message]]:
    """Separate the stable leading system message from conversation history."""
    if messages and messages[0].role == Role.SYSTEM:
        return [messages[0]], messages[1:]
    return [], list(messages)


def _select_recent_blocks(
    blocks: list[list[Message]],
    *,
    token_budget: int,
    estimator: TokenEstimator,
    keep_recent_blocks: int,
) -> tuple[list[list[Message]], list[list[Message]]]:
    """Split blocks into (dropped_blocks, kept_blocks) respecting token budget & min recency."""
    if not blocks:
        return [], []

    kept: list[list[Message]] = []
    used = 0
    for block in reversed(blocks):
        block_tokens = sum(estimator.count_message(m) for m in block)
        must_keep = len(kept) == 0
        within_count = len(kept) < keep_recent_blocks
        if must_keep or (used + block_tokens <= token_budget and (within_count or used + block_tokens <= token_budget)):
            kept.append(block)
            used += block_tokens
        else:
            break

    kept.reverse()
    drop_count = len(blocks) - len(kept)
    return blocks[:drop_count], kept


def _build_pinned_constraints_message(constraints: list[str]) -> Message | None:
    if not constraints:
        return None
    lines = ["[Pinned Non-Compressible Constraints — MUST ALWAYS BE FOLLOWED]"]
    lines.extend(f"- {c}" for c in constraints)
    msg = Message.user("\n".join(lines))
    msg.metadata["non_compressible"] = True
    msg.metadata["context_zone"] = "pinned_constraints"
    return msg


def _extract_pinned_messages(dropped_blocks: list[list[Message]]) -> list[Message]:
    pinned: list[Message] = []
    for block in dropped_blocks:
        for msg in block:
            if msg.metadata.get("non_compressible") and msg.role != Role.TOOL:
                pinned.append(msg)
    return pinned


class BaseCompactionStrategy(ABC):
    """Abstract interface for Phase 3 context compaction strategies."""

    strategy_type: CompactionStrategyType

    @abstractmethod
    async def compact(
        self,
        messages: list[Message],
        *,
        history_token_budget: int,
        estimator: TokenEstimator,
        archive: HistoryArchive,
        preserve_constraints: bool = True,
        keep_recent_blocks: int = 4,
    ) -> tuple[list[Message], CompactionOutcome]:
        """Produce a compacted working message list without mutating ``messages``."""


class SlidingWindowCompactor(BaseCompactionStrategy):
    """Keep system prompt + (optional pinned constraints) + most recent turns fitting budget."""

    strategy_type = CompactionStrategyType.SLIDING_WINDOW

    async def compact(
        self,
        messages: list[Message],
        *,
        history_token_budget: int,
        estimator: TokenEstimator,
        archive: HistoryArchive,
        preserve_constraints: bool = True,
        keep_recent_blocks: int = 4,
    ) -> tuple[list[Message], CompactionOutcome]:
        before_tokens = estimator.count_messages(messages)
        prefix, body = _split_prefix_and_body(messages)
        blocks = group_into_atomic_blocks(body)

        constraints = extract_constraints(body) if preserve_constraints else []
        pinned_msg = _build_pinned_constraints_message(constraints) if preserve_constraints else None
        reserve = estimator.count_message(pinned_msg) if pinned_msg else 0
        effective_budget = max(64, history_token_budget - reserve)

        # Keep up to keep_recent_blocks recent blocks that fit the budget
        kept_blocks: list[list[Message]] = []
        used = 0
        for block in reversed(blocks):
            if len(kept_blocks) >= keep_recent_blocks:
                break
            cost = sum(estimator.count_message(m) for m in block)
            if not kept_blocks or used + cost <= effective_budget:
                kept_blocks.append(block)
                used += cost
            else:
                break
        kept_blocks.reverse()
        dropped = blocks[: len(blocks) - len(kept_blocks)]

        for b_idx, block in enumerate(dropped, start=1):
            for m in block:
                archive.add_message(m, step_hint=b_idx)

        result: list[Message] = list(prefix)
        if dropped and pinned_msg is not None:
            result.append(pinned_msg)
        for m in _extract_pinned_messages(dropped) if preserve_constraints else []:
            if m not in result:
                result.append(m)
        for block in kept_blocks:
            result.extend(block)

        after_tokens = estimator.count_messages(result)
        return result, CompactionOutcome(
            strategy=self.strategy_type,
            compacted=len(dropped) > 0,
            messages_before=len(messages),
            messages_after=len(result),
            tokens_before=before_tokens,
            tokens_after=after_tokens,
            dropped_blocks=len(dropped),
            preserved_constraints=constraints if dropped else [],
        )


class SummarizationCompactor(BaseCompactionStrategy):
    """Summarize dropped historical turns using an LLM or deterministic extractive fallback."""

    strategy_type = CompactionStrategyType.SUMMARIZATION

    def __init__(self, summarizer_model: BaseModelAdapter | None = None) -> None:
        self._summarizer_model = summarizer_model

    async def compact(
        self,
        messages: list[Message],
        *,
        history_token_budget: int,
        estimator: TokenEstimator,
        archive: HistoryArchive,
        preserve_constraints: bool = True,
        keep_recent_blocks: int = 3,
    ) -> tuple[list[Message], CompactionOutcome]:
        before_tokens = estimator.count_messages(messages)
        prefix, body = _split_prefix_and_body(messages)
        blocks = group_into_atomic_blocks(body)

        constraints = extract_constraints(body) if preserve_constraints else []
        summary_reserve = max(120, history_token_budget // 4)
        recent_budget = max(64, history_token_budget - summary_reserve)

        kept_blocks: list[list[Message]] = []
        used = 0
        for block in reversed(blocks):
            if len(kept_blocks) >= keep_recent_blocks:
                break
            cost = sum(estimator.count_message(m) for m in block)
            if not kept_blocks or used + cost <= recent_budget:
                kept_blocks.append(block)
                used += cost
            else:
                break
        kept_blocks.reverse()
        dropped = blocks[: len(blocks) - len(kept_blocks)]

        if not dropped:
            return list(messages), CompactionOutcome(
                strategy=self.strategy_type,
                compacted=False,
                messages_before=len(messages),
                messages_after=len(messages),
                tokens_before=before_tokens,
                tokens_after=before_tokens,
            )

        evidence_refs: list[str] = []
        dropped_lines: list[str] = []
        for b_idx, block in enumerate(dropped, start=1):
            for m in block:
                eid = archive.add_message(m, step_hint=b_idx)
                if m.role == Role.TOOL:
                    evidence_refs.append(eid)
                dropped_lines.append(_format_message_brief(m, evidence_id=eid))

        summarizer_tokens = 0
        if self._summarizer_model is not None:
            summary_prompt = (
                "Summarize the following earlier agent execution history concisely. "
                "Preserve the user's goal, key findings, file paths, errors, and all constraints.\n\n"
                + "\n".join(dropped_lines)
            )
            resp = await self._summarizer_model.generate(
                messages=[
                    Message.system("You summarize agent execution history faithfully and concisely."),
                    Message.user(summary_prompt),
                ],
                tools=None,
            )
            summarizer_tokens = resp.usage.total_tokens
            summary_body = (resp.content or "").strip() or _extractive_summary(dropped_lines)
        else:
            summary_body = _extractive_summary(dropped_lines)

        summary_msg = Message.user(
            f"[Conversation Summary of {len(dropped)} earlier turn(s)]\n{summary_body}"
        )
        summary_msg.metadata["context_zone"] = "compacted_summary"

        result: list[Message] = list(prefix)
        if preserve_constraints and constraints:
            pinned_msg = _build_pinned_constraints_message(constraints)
            if pinned_msg is not None:
                result.append(pinned_msg)
        result.append(summary_msg)
        for block in kept_blocks:
            result.extend(block)

        after_tokens = estimator.count_messages(result)
        return result, CompactionOutcome(
            strategy=self.strategy_type,
            compacted=True,
            messages_before=len(messages),
            messages_after=len(result),
            tokens_before=before_tokens,
            tokens_after=after_tokens,
            dropped_blocks=len(dropped),
            preserved_constraints=constraints,
            evidence_refs=evidence_refs,
            summarizer_tokens_used=summarizer_tokens,
        )


class StructuredCompactor(BaseCompactionStrategy):
    """Compress earlier history into a typed ``StructuredTaskState`` with evidence refs."""

    strategy_type = CompactionStrategyType.STRUCTURED

    def __init__(self, state_model: BaseModelAdapter | None = None) -> None:
        self._state_model = state_model

    async def compact(
        self,
        messages: list[Message],
        *,
        history_token_budget: int,
        estimator: TokenEstimator,
        archive: HistoryArchive,
        preserve_constraints: bool = True,
        keep_recent_blocks: int = 3,
    ) -> tuple[list[Message], CompactionOutcome]:
        before_tokens = estimator.count_messages(messages)
        prefix, body = _split_prefix_and_body(messages)
        blocks = group_into_atomic_blocks(body)

        state_reserve = max(180, history_token_budget // 3)
        recent_budget = max(64, history_token_budget - state_reserve)

        kept_blocks: list[list[Message]] = []
        used = 0
        for block in reversed(blocks):
            if len(kept_blocks) >= keep_recent_blocks:
                break
            cost = sum(estimator.count_message(m) for m in block)
            if not kept_blocks or used + cost <= recent_budget:
                kept_blocks.append(block)
                used += cost
            else:
                break
        kept_blocks.reverse()
        dropped = blocks[: len(blocks) - len(kept_blocks)]

        if not dropped:
            return list(messages), CompactionOutcome(
                strategy=self.strategy_type,
                compacted=False,
                messages_before=len(messages),
                messages_after=len(messages),
                tokens_before=before_tokens,
                tokens_after=before_tokens,
            )

        # Archive dropped history and extract deterministic baseline state
        evidence_refs: list[str] = []
        for b_idx, block in enumerate(dropped, start=1):
            for m in block:
                eid = archive.add_message(m, step_hint=b_idx)
                if m.role == Role.TOOL:
                    evidence_refs.append(eid)

        state = _build_structured_state_heuristic(body, dropped, evidence_refs)
        constraints = extract_constraints(body) if preserve_constraints else []
        for c in constraints:
            if c not in state.constraints:
                state.constraints.append(c)

        summarizer_tokens = 0
        if self._state_model is not None:
            state, summarizer_tokens = await _refine_structured_state_with_llm(
                self._state_model,
                state,
                dropped,
                preserve_constraints=preserve_constraints,
            )

        state_msg = Message.user(state.render_message_text())
        state_msg.metadata["context_zone"] = "structured_state"
        state_msg.metadata["non_compressible"] = True

        result: list[Message] = list(prefix)
        result.append(state_msg)
        for block in kept_blocks:
            result.extend(block)

        after_tokens = estimator.count_messages(result)
        return result, CompactionOutcome(
            strategy=self.strategy_type,
            compacted=True,
            messages_before=len(messages),
            messages_after=len(result),
            tokens_before=before_tokens,
            tokens_after=after_tokens,
            dropped_blocks=len(dropped),
            preserved_constraints=list(state.constraints),
            evidence_refs=list(state.evidence_refs),
            summarizer_tokens_used=summarizer_tokens,
            structured_state=state,
        )


class SelectiveRetrievalCompactor(BaseCompactionStrategy):
    """Archive earlier turns and selectively re-inject top-K relevant records on demand."""

    strategy_type = CompactionStrategyType.SELECTIVE_RETRIEVAL

    def __init__(self, top_k: int = 3, max_snippet_chars: int = 600) -> None:
        self.top_k = top_k
        self.max_snippet_chars = max_snippet_chars

    async def compact(
        self,
        messages: list[Message],
        *,
        history_token_budget: int,
        estimator: TokenEstimator,
        archive: HistoryArchive,
        preserve_constraints: bool = True,
        keep_recent_blocks: int = 3,
    ) -> tuple[list[Message], CompactionOutcome]:
        before_tokens = estimator.count_messages(messages)
        prefix, body = _split_prefix_and_body(messages)
        blocks = group_into_atomic_blocks(body)

        constraints = extract_constraints(body) if preserve_constraints else []
        retrieval_reserve = max(160, history_token_budget // 3)
        recent_budget = max(64, history_token_budget - retrieval_reserve)

        kept_blocks: list[list[Message]] = []
        used = 0
        for block in reversed(blocks):
            if len(kept_blocks) >= keep_recent_blocks:
                break
            cost = sum(estimator.count_message(m) for m in block)
            if not kept_blocks or used + cost <= recent_budget:
                kept_blocks.append(block)
                used += cost
            else:
                break
        kept_blocks.reverse()
        dropped = blocks[: len(blocks) - len(kept_blocks)]

        if not dropped:
            return list(messages), CompactionOutcome(
                strategy=self.strategy_type,
                compacted=False,
                messages_before=len(messages),
                messages_after=len(messages),
                tokens_before=before_tokens,
                tokens_after=before_tokens,
            )

        dropped_ids: set[str] = set()
        for b_idx, block in enumerate(dropped, start=1):
            for m in block:
                eid = archive.add_message(m, step_hint=b_idx)
                dropped_ids.add(eid)

        # Build retrieval query from initial user goal + latest retained block
        query_parts: list[str] = []
        for m in body:
            if m.role == Role.USER and m.content:
                query_parts.append(m.content)
                break
        for block in kept_blocks[-2:]:
            for m in block:
                if m.content:
                    query_parts.append(m.content[:300])
        query = "\n".join(query_parts)

        retrieved = [r for r in archive.search(query, top_k=self.top_k + 2) if r.evidence_id in dropped_ids][
            : self.top_k
        ]
        evidence_refs = [r.evidence_id for r in retrieved]

        result: list[Message] = list(prefix)
        if preserve_constraints and constraints:
            pinned_msg = _build_pinned_constraints_message(constraints)
            if pinned_msg is not None:
                result.append(pinned_msg)

        if retrieved:
            blocks_txt = ["[Selectively Retrieved Historical Evidence]"]
            for rec in retrieved:
                snippet = rec.content.strip()
                if len(snippet) > self.max_snippet_chars:
                    snippet = snippet[: self.max_snippet_chars] + "... [truncated]"
                header = f"- ({rec.evidence_id}, role={rec.role.value}"
                if rec.tool_name:
                    header += f", tool={rec.tool_name}"
                header += f"): {snippet}"
                blocks_txt.append(header)
            ret_msg = Message.user("\n".join(blocks_txt))
            ret_msg.metadata["context_zone"] = "retrieved_evidence"
            result.append(ret_msg)

        for block in kept_blocks:
            result.extend(block)

        after_tokens = estimator.count_messages(result)
        return result, CompactionOutcome(
            strategy=self.strategy_type,
            compacted=True,
            messages_before=len(messages),
            messages_after=len(result),
            tokens_before=before_tokens,
            tokens_after=after_tokens,
            dropped_blocks=len(dropped),
            preserved_constraints=constraints,
            evidence_refs=evidence_refs,
        )


def _format_message_brief(msg: Message, *, evidence_id: str) -> str:
    if msg.role == Role.TOOL:
        content = (msg.content or "").replace("\n", " ").strip()[:180]
        return f"[{evidence_id}] tool:{msg.name or 'tool'} -> {content}"
    if msg.role == Role.ASSISTANT and msg.tool_calls:
        calls = ", ".join(f"{tc.name}({json.dumps(tc.arguments, ensure_ascii=False)})" for tc in msg.tool_calls)
        return f"[{evidence_id}] assistant calls: {calls[:180]}"
    content = (msg.content or "").replace("\n", " ").strip()[:180]
    return f"[{evidence_id}] {msg.role.value}: {content}"


def _extractive_summary(lines: list[str], max_lines: int = 10) -> str:
    if len(lines) <= max_lines:
        return "\n".join(lines)
    head = lines[: max_lines // 2]
    tail = lines[-(max_lines - len(head)) :]
    omitted = len(lines) - len(head) - len(tail)
    return "\n".join(head + [f"... ({omitted} intermediate entries archived) ..."] + tail)


def _build_structured_state_heuristic(
    all_body: list[Message],
    dropped_blocks: list[list[Message]],
    evidence_refs: list[str],
) -> StructuredTaskState:
    goal = ""
    for m in all_body:
        if m.role == Role.USER and m.content:
            goal = m.content.strip().splitlines()[0][:240]
            break

    completed_steps: list[str] = []
    artifacts: list[str] = []
    unresolved_errors: list[str] = []
    known_facts: dict[str, Any] = {}

    def _add_unique(target: list[str], item: str) -> None:
        if item and item not in target:
            target.append(item)

    for block in dropped_blocks:
        call_map: dict[str, tuple[str, dict[str, Any]]] = {}
        for m in block:
            if m.role == Role.ASSISTANT:
                for tc in m.tool_calls:
                    call_map[tc.id] = (tc.name, tc.arguments)
                    path_arg = tc.arguments.get("path")
                    if isinstance(path_arg, str) and path_arg != ".":
                        _add_unique(artifacts, path_arg)
            elif m.role == Role.TOOL:
                text = m.content or ""
                tool_name = m.name or "tool"
                args_info = call_map.get(m.tool_call_id or "", (tool_name, {}))[1]
                for match in _FILE_PATH_PATTERN.findall(text):
                    _add_unique(artifacts, match)

                if text.startswith("[Error]"):
                    _add_unique(unresolved_errors, f"{tool_name}: {text[:160]}")
                else:
                    summary_arg = ""
                    if "path" in args_info:
                        summary_arg = f"({args_info['path']})"
                    elif "query" in args_info:
                        summary_arg = f"(query={args_info['query']!r})"
                    _add_unique(completed_steps, f"{tool_name}{summary_arg}")
                    # Extract simple key=value or key: value facts
                    for kv_match in re.finditer(r"\b([A-Za-z_][A-Za-z0-9_]{2,24})\s*[:=]\s*([0-9]+(?:\.[0-9]+)?|[A-Za-z0-9_\-\.]+)", text):
                        k, v = kv_match.group(1), kv_match.group(2)
                        if len(known_facts) < 12 and k.lower() not in {"exit_code", "backend", "lines"}:
                            known_facts[k] = v

    return StructuredTaskState(
        goal=goal,
        constraints=[],
        completed_steps=completed_steps[:12],
        pending_steps=[],
        known_facts=known_facts,
        artifacts=artifacts[:12],
        unresolved_errors=unresolved_errors[:6],
        evidence_refs=evidence_refs[-12:],
    )


async def _refine_structured_state_with_llm(
    model: BaseModelAdapter,
    baseline_state: StructuredTaskState,
    dropped_blocks: list[list[Message]],
    *,
    preserve_constraints: bool,
) -> tuple[StructuredTaskState, int]:
    transcript = "\n".join(
        _format_message_brief(m, evidence_id=f"hist_{i}")
        for i, block in enumerate(dropped_blocks, start=1)
        for m in block
    )
    prompt = (
        "Update the following structured task state JSON using the dropped execution history. "
        "Return ONLY valid JSON matching the exact schema keys: "
        "goal, constraints, completed_steps, pending_steps, known_facts, artifacts, unresolved_errors, evidence_refs.\n\n"
        f"Baseline State:\n{baseline_state.model_dump_json(indent=2)}\n\n"
        f"Dropped History:\n{transcript}"
    )
    resp = await model.generate(
        messages=[
            Message.system("Return strictly valid JSON representing StructuredTaskState."),
            Message.user(prompt),
        ],
        tools=None,
    )
    tokens_used = resp.usage.total_tokens
    raw = (resp.content or "").strip()
    # Strip optional markdown code fences
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*|\s*```$", "", raw, flags=re.DOTALL).strip()

    try:
        parsed = StructuredTaskState.model_validate_json(raw)
    except Exception:
        return baseline_state, tokens_used

    # Never allow LLM compaction to drop pinned constraints or evidence refs
    if preserve_constraints:
        for c in baseline_state.constraints:
            if c not in parsed.constraints:
                parsed.constraints.insert(0, c)
    for ref in baseline_state.evidence_refs:
        if ref not in parsed.evidence_refs:
            parsed.evidence_refs.append(ref)
    if not parsed.goal:
        parsed.goal = baseline_state.goal
    return parsed, tokens_used


def create_compactor(
    strategy: CompactionStrategyType,
    *,
    helper_model: BaseModelAdapter | None = None,
) -> BaseCompactionStrategy | None:
    """Factory creating one of the four Phase 3 compaction strategies."""
    if strategy == CompactionStrategyType.NONE:
        return None
    if strategy == CompactionStrategyType.SLIDING_WINDOW:
        return SlidingWindowCompactor()
    if strategy == CompactionStrategyType.SUMMARIZATION:
        return SummarizationCompactor(summarizer_model=helper_model)
    if strategy == CompactionStrategyType.STRUCTURED:
        return StructuredCompactor(state_model=helper_model)
    if strategy == CompactionStrategyType.SELECTIVE_RETRIEVAL:
        return SelectiveRetrievalCompactor()
    raise ValueError(f"Unsupported compaction strategy: {strategy}")
