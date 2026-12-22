"""SQLite + FTS5 long-term memory storage, write policy, and conflict resolution (Phase 4).

Implements ``harness.interfaces.MemoryStore`` using Python's built-in ``sqlite3``
with FTS5 full-text indexing (no Redis, PostgreSQL, or external vector DB).
"""

from __future__ import annotations

import json
import re
import sqlite3
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, Field

_WORD_RE = re.compile(r"[A-Za-z0-9_.\-]+")
_CJK_RUN_RE = re.compile(r"[\u4e00-\u9fff]+")

_TRIVIAL_CONTENT_PATTERNS = (
    re.compile(r"(?i)^\s*(?:ok|okay|thanks|thank you|hello|hi|bye|got it|yes|no)\s*[.!]*\s*$"),
    re.compile(r"^\s*(?:好的|谢谢|你好|明白|收到|嗯|是的)\s*[。！!]*\s*$"),
)


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def check_fts5_available() -> bool:
    """Verify whether the local Python SQLite build has FTS5 enabled."""
    try:
        conn = sqlite3.connect(":memory:")
        conn.execute("CREATE VIRTUAL TABLE _fts5_probe USING fts5(content)")
        conn.close()
        return True
    except sqlite3.OperationalError:
        return False


def build_bilingual_search_tokens(text: str) -> str:
    """Tokenize English/alphanumeric words plus CJK unigrams & bigrams for SQLite FTS5.

    SQLite's default ``unicode61`` tokenizer does not segment Chinese runs; emitting
    space-separated CJK unigrams and bigrams enables accurate FTS5 BM25 search for
    both English and Chinese queries with zero external dependencies.
    """
    tokens: list[str] = []
    for word in _WORD_RE.findall(text.lower()):
        if len(word) >= 1:
            tokens.append(word)
    for run in _CJK_RUN_RE.findall(text):
        for ch in run:
            tokens.append(ch)
        for i in range(len(run) - 1):
            tokens.append(run[i : i + 2])
    return " ".join(tokens)


def build_fts5_or_query(query: str, *, max_terms: int = 24) -> str:
    """Build a safe FTS5 MATCH query string from free-form bilingual text."""
    raw_tokens = build_bilingual_search_tokens(query).split()
    deduped: list[str] = []
    seen: set[str] = set()
    for tok in raw_tokens:
        if tok not in seen:
            seen.add(tok)
            deduped.append(tok)
        if len(deduped) >= max_terms:
            break
    if not deduped:
        return ""
    # Quote every token so punctuation (., -, /) never breaks FTS5 syntax
    return " OR ".join(f'"{t.replace(chr(34), "")}"' for t in deduped)


class MemoryType(StrEnum):
    """Four memory tiers defined in ``project.md`` Section 7.1."""

    WORKING = "working"
    SEMANTIC = "semantic"
    EPISODIC = "episodic"
    PROCEDURAL = "procedural"


class ConflictStrategy(StrEnum):
    """Policies for handling conflicts between new and existing long-term memories."""

    NEWEST_WINS = "newest_wins"
    HIGHEST_CONFIDENCE = "highest_confidence"
    KEEP_BOTH_FLAGGED = "keep_both_flagged"


class MemoryEntry(BaseModel):
    """Structured long-term memory record containing all fields from ``project.md``."""

    id: str = Field(default_factory=lambda: f"mem_{uuid4().hex[:10]}")
    content: str = Field(..., min_length=1)
    memory_type: MemoryType = MemoryType.SEMANTIC
    created_at: str = Field(default_factory=utc_now_iso)
    source: str = "agent"
    confidence: float = Field(default=0.8, ge=0.0, le=1.0)
    last_accessed_at: str = Field(default_factory=utc_now_iso)
    scope: str = "global"
    mutable: bool = True

    # Optional structured key for deterministic conflict detection (e.g. "user.preferred_unit")
    key: str | None = None
    access_count: int = 0
    active: bool = True
    superseded_by: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class MemoryWriteDecision(BaseModel):
    """Outcome of evaluating and persisting a candidate memory."""

    accepted: bool
    memory_id: str | None = None
    reason: str
    conflicted_ids: list[str] = Field(default_factory=list)
    superseded_ids: list[str] = Field(default_factory=list)


class MemoryWritePolicy:
    """Admission filter preventing raw conversation chatter from polluting long-term memory."""

    def __init__(
        self,
        *,
        min_confidence: float = 0.5,
        min_content_chars: int = 6,
    ) -> None:
        self.min_confidence = min_confidence
        self.min_content_chars = min_content_chars

    def evaluate(self, entry: MemoryEntry) -> tuple[bool, str]:
        text = entry.content.strip()
        if entry.memory_type == MemoryType.WORKING:
            return False, "Working context is transient and should not be persisted to long-term memory."
        if len(text) < self.min_content_chars:
            return False, f"Content too short (< {self.min_content_chars} chars) to be worth remembering."
        if any(pat.match(text) for pat in _TRIVIAL_CONTENT_PATTERNS):
            return False, "Trivial conversational acknowledgment rejected by write policy."
        if entry.confidence < self.min_confidence:
            return (
                False,
                f"Confidence {entry.confidence:.2f} below write threshold {self.min_confidence:.2f}.",
            )
        return True, "Accepted for long-term storage."


class SQLiteMemoryStore:
    """Persistent long-term memory backed by SQLite + FTS5.

    Satisfies ``harness.interfaces.MemoryStore`` (``retrieve`` and ``write``)
    while also offering typed CRUD, write-policy gating, and conflict resolution.
    """

    def __init__(
        self,
        db_path: Path | str = ":memory:",
        *,
        conflict_strategy: ConflictStrategy = ConflictStrategy.NEWEST_WINS,
        write_policy: MemoryWritePolicy | None = None,
    ) -> None:
        self.db_path = str(db_path)
        self.conflict_strategy = conflict_strategy
        self.write_policy = write_policy or MemoryWritePolicy()
        self._fts5_enabled = check_fts5_available()
        if not self._fts5_enabled:
            raise RuntimeError("SQLite FTS5 extension is required for Phase 4 SQLiteMemoryStore.")

        if self.db_path != ":memory:":
            Path(self.db_path).parent.mkdir(parents=True, exist_ok=True)
        self._conn = sqlite3.connect(self.db_path)
        self._conn.row_factory = sqlite3.Row
        self._init_schema()

    def close(self) -> None:
        self._conn.close()

    def _init_schema(self) -> None:
        self._conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS memories (
                id TEXT PRIMARY KEY,
                content TEXT NOT NULL,
                memory_type TEXT NOT NULL,
                created_at TEXT NOT NULL,
                source TEXT NOT NULL,
                confidence REAL NOT NULL,
                last_accessed_at TEXT NOT NULL,
                scope TEXT NOT NULL,
                mutable INTEGER NOT NULL,
                mem_key TEXT,
                access_count INTEGER NOT NULL DEFAULT 0,
                active INTEGER NOT NULL DEFAULT 1,
                superseded_by TEXT,
                metadata_json TEXT NOT NULL DEFAULT '{}'
            );

            CREATE INDEX IF NOT EXISTS idx_memories_scope_type_key
                ON memories(scope, memory_type, mem_key, active);

            CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                memory_id UNINDEXED,
                content,
                search_tokens,
                mem_key,
                scope UNINDEXED,
                memory_type UNINDEXED
            );
            """
        )
        self._conn.commit()

    def _row_to_entry(self, row: sqlite3.Row) -> MemoryEntry:
        return MemoryEntry(
            id=row["id"],
            content=row["content"],
            memory_type=MemoryType(row["memory_type"]),
            created_at=row["created_at"],
            source=row["source"],
            confidence=float(row["confidence"]),
            last_accessed_at=row["last_accessed_at"],
            scope=row["scope"],
            mutable=bool(row["mutable"]),
            key=row["mem_key"],
            access_count=int(row["access_count"]),
            active=bool(row["active"]),
            superseded_by=row["superseded_by"],
            metadata=json.loads(row["metadata_json"] or "{}"),
        )

    def _index_fts(self, entry: MemoryEntry) -> None:
        self._conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (entry.id,))
        if entry.active:
            tokens = build_bilingual_search_tokens(f"{entry.content} {entry.key or ''}")
            self._conn.execute(
                """
                INSERT INTO memories_fts(memory_id, content, search_tokens, mem_key, scope, memory_type)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    entry.id,
                    entry.content,
                    tokens,
                    entry.key or "",
                    entry.scope,
                    entry.memory_type.value,
                ),
            )

    def _find_conflicts(self, entry: MemoryEntry) -> list[MemoryEntry]:
        if not entry.key:
            return []
        rows = self._conn.execute(
            """
            SELECT * FROM memories
            WHERE active = 1 AND scope = ? AND memory_type = ? AND mem_key = ?
            ORDER BY created_at DESC
            """,
            (entry.scope, entry.memory_type.value, entry.key),
        ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def add_entry(
        self,
        entry: MemoryEntry,
        *,
        bypass_policy: bool = False,
        conflict_strategy: ConflictStrategy | None = None,
    ) -> MemoryWriteDecision:
        """Evaluate write policy, resolve conflicts, and persist a ``MemoryEntry``."""
        if not bypass_policy:
            ok, reason = self.write_policy.evaluate(entry)
            if not ok:
                return MemoryWriteDecision(accepted=False, reason=reason)

        strategy = conflict_strategy or self.conflict_strategy
        conflicts = self._find_conflicts(entry)
        conflicted_ids = [c.id for c in conflicts]
        superseded_ids: list[str] = []

        # Respect immutability: if an active immutable entry holds the same key, reject overwrite
        immutable_conflicts = [c for c in conflicts if not c.mutable]
        if immutable_conflicts and strategy != ConflictStrategy.KEEP_BOTH_FLAGGED:
            return MemoryWriteDecision(
                accepted=False,
                reason=(
                    f"Conflict with immutable memory {immutable_conflicts[0].id} "
                    f"(key={entry.key!r}); overwrite blocked."
                ),
                conflicted_ids=conflicted_ids,
            )

        if conflicts:
            if strategy == ConflictStrategy.NEWEST_WINS:
                for old in conflicts:
                    self._conn.execute(
                        "UPDATE memories SET active = 0, superseded_by = ? WHERE id = ?",
                        (entry.id, old.id),
                    )
                    self._conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (old.id,))
                    superseded_ids.append(old.id)
            elif strategy == ConflictStrategy.HIGHEST_CONFIDENCE:
                highest_old = max(conflicts, key=lambda c: c.confidence)
                if entry.confidence < highest_old.confidence:
                    return MemoryWriteDecision(
                        accepted=False,
                        reason=(
                            f"Rejected by highest_confidence policy: new confidence {entry.confidence:.2f} "
                            f"< existing {highest_old.confidence:.2f} ({highest_old.id})."
                        ),
                        conflicted_ids=conflicted_ids,
                    )
                for old in conflicts:
                    self._conn.execute(
                        "UPDATE memories SET active = 0, superseded_by = ? WHERE id = ?",
                        (entry.id, old.id),
                    )
                    self._conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (old.id,))
                    superseded_ids.append(old.id)
            elif strategy == ConflictStrategy.KEEP_BOTH_FLAGGED:
                entry.metadata = {**entry.metadata, "conflicts_with": conflicted_ids}

        self._conn.execute(
            """
            INSERT INTO memories(
                id, content, memory_type, created_at, source, confidence,
                last_accessed_at, scope, mutable, mem_key, access_count,
                active, superseded_by, metadata_json
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                entry.id,
                entry.content,
                entry.memory_type.value,
                entry.created_at,
                entry.source,
                entry.confidence,
                entry.last_accessed_at,
                entry.scope,
                int(entry.mutable),
                entry.key,
                entry.access_count,
                int(entry.active),
                entry.superseded_by,
                json.dumps(entry.metadata, ensure_ascii=False),
            ),
        )
        self._index_fts(entry)
        self._conn.commit()
        return MemoryWriteDecision(
            accepted=True,
            memory_id=entry.id,
            reason="Stored in SQLite+FTS5 memory.",
            conflicted_ids=conflicted_ids,
            superseded_ids=superseded_ids,
        )

    def get_entry(self, memory_id: str) -> MemoryEntry | None:
        row = self._conn.execute("SELECT * FROM memories WHERE id = ?", (memory_id,)).fetchone()
        return self._row_to_entry(row) if row else None

    def update_entry(
        self,
        memory_id: str,
        *,
        content: str | None = None,
        confidence: float | None = None,
    ) -> MemoryEntry:
        existing = self.get_entry(memory_id)
        if existing is None:
            raise KeyError(f"Memory '{memory_id}' not found.")
        if not existing.mutable:
            raise PermissionError(f"Memory '{memory_id}' is immutable and cannot be updated.")
        if content is not None:
            existing.content = content
        if confidence is not None:
            existing.confidence = confidence
        existing.last_accessed_at = utc_now_iso()
        self._conn.execute(
            "UPDATE memories SET content = ?, confidence = ?, last_accessed_at = ? WHERE id = ?",
            (existing.content, existing.confidence, existing.last_accessed_at, existing.id),
        )
        self._index_fts(existing)
        self._conn.commit()
        return existing

    def delete_entry(self, memory_id: str) -> bool:
        existing = self.get_entry(memory_id)
        if existing is None:
            return False
        if not existing.mutable:
            raise PermissionError(f"Memory '{memory_id}' is immutable and cannot be deleted.")
        self._conn.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
        self._conn.execute("DELETE FROM memories_fts WHERE memory_id = ?", (memory_id,))
        self._conn.commit()
        return True

    def list_entries(
        self,
        *,
        active_only: bool = True,
        scope: str | None = None,
        memory_type: MemoryType | None = None,
    ) -> list[MemoryEntry]:
        clauses: list[str] = []
        params: list[Any] = []
        if active_only:
            clauses.append("active = 1")
        if scope is not None:
            clauses.append("(scope = ? OR scope = 'global')")
            params.append(scope)
        if memory_type is not None:
            clauses.append("memory_type = ?")
            params.append(memory_type.value)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        rows = self._conn.execute(
            f"SELECT * FROM memories {where} ORDER BY created_at DESC",
            params,
        ).fetchall()
        return [self._row_to_entry(r) for r in rows]

    def touch_entries(self, memory_ids: list[str]) -> None:
        if not memory_ids:
            return
        now = utc_now_iso()
        for mid in memory_ids:
            self._conn.execute(
                "UPDATE memories SET last_accessed_at = ?, access_count = access_count + 1 WHERE id = ?",
                (now, mid),
            )
        self._conn.commit()

    def search_fts5(
        self,
        query: str,
        *,
        limit: int = 10,
        scope: str | None = None,
        memory_types: list[MemoryType] | None = None,
    ) -> list[tuple[MemoryEntry, float]]:
        """Run SQLite FTS5 BM25 keyword search returning ``(entry, relevance_score)`` pairs.

        SQLite's ``bm25()`` returns negative values where more negative means better;
        we transform it to a positive monotonic score in ``(0, 1]`` via ``1 / (1 + exp(bm25))``
        or ``abs(bm25) / (1 + abs(bm25))`` for intuitive thresholding.
        """
        fts_query = build_fts5_or_query(query)
        if not fts_query:
            return []

        clauses = ["m.active = 1"]
        params: list[Any] = [fts_query]
        if scope is not None:
            clauses.append("(m.scope = ? OR m.scope = 'global')")
            params.append(scope)
        if memory_types:
            placeholders = ",".join("?" for _ in memory_types)
            clauses.append(f"m.memory_type IN ({placeholders})")
            params.extend(mt.value for mt in memory_types)
        params.append(limit)

        sql = f"""
            SELECT m.*, bm25(memories_fts, 1.0, 2.0, 1.5) AS raw_bm25
            FROM memories_fts f
            JOIN memories m ON m.id = f.memory_id
            WHERE memories_fts MATCH ? AND {' AND '.join(clauses)}
            ORDER BY raw_bm25 ASC
            LIMIT ?
        """
        rows = self._conn.execute(sql, params).fetchall()
        results: list[tuple[MemoryEntry, float]] = []
        for row in rows:
            raw_bm25 = float(row["raw_bm25"])
            magnitude = abs(raw_bm25)
            # Monotonic relevance score in (0, 1)
            relevance = round(magnitude / (1.0 + magnitude), 4) if magnitude > 0 else 0.05
            results.append((self._row_to_entry(row), relevance))
        return results

    # ------------------------------------------------------------------
    # harness.interfaces.MemoryStore Protocol methods
    # ------------------------------------------------------------------

    async def write(self, entry: dict[str, Any]) -> str:
        """Persist a memory dictionary via ``MemoryStore`` Protocol."""
        model = MemoryEntry.model_validate(entry)
        decision = self.add_entry(model)
        if not decision.accepted or decision.memory_id is None:
            raise ValueError(decision.reason)
        return decision.memory_id

    async def retrieve(self, query: str, *, limit: int = 5) -> list[dict[str, Any]]:
        """Retrieve relevant memories as dicts via ``MemoryStore`` Protocol."""
        hits = self.search_fts5(query, limit=limit)
        self.touch_entries([e.id for e, _ in hits])
        return [
            {
                **entry.model_dump(mode="json"),
                "score": score,
            }
            for entry, score in hits
        ]
