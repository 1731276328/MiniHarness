"""Long-term memory CRUD, bilingual FTS5 BM25 search, and conflict chain routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Query, Request

from harness.memory.store import MemoryEntry, MemoryType, MemoryWriteDecision
from server.schemas import (
    MemoryChainResponse,
    MemoryCreateRequest,
    MemoryItemResponse,
    MemoryListResponse,
    MemoryUpdateRequest,
)
from server.session_manager import SessionManager

router = APIRouter(prefix="/api/memory", tags=["memory"])


def _mgr(request: Request) -> SessionManager:
    return request.app.state.manager


@router.get("", response_model=MemoryListResponse)
async def list_or_search_memory(
    request: Request,
    q: str | None = Query(default=None),
    memory_type: MemoryType | None = Query(default=None),
    scope: str | None = Query(default=None),
    include_inactive: bool = Query(default=False),
    limit: int = Query(default=50, ge=1, le=200),
) -> MemoryListResponse:
    store = _mgr(request).memory_store

    if q and q.strip():
        types = [memory_type] if memory_type is not None else None
        hits = store.search_fts5(q.strip(), limit=limit, scope=scope, memory_types=types)
        items = [
            MemoryItemResponse(entry=entry, relevance_score=score)
            for entry, score in hits
        ]
        return MemoryListResponse(items=items, total=len(items), query=q.strip())

    entries = store.list_entries(
        active_only=not include_inactive,
        scope=scope,
        memory_type=memory_type,
    )
    items = [MemoryItemResponse(entry=e, relevance_score=None) for e in entries[:limit]]
    return MemoryListResponse(items=items, total=len(entries), query=None)


@router.get("/{memory_id}/chain", response_model=MemoryChainResponse)
async def get_memory_conflict_chain(memory_id: str, request: Request) -> MemoryChainResponse:
    store = _mgr(request).memory_store
    target = store.get_entry(memory_id)
    if target is None:
        raise HTTPException(status_code=404, detail=f"Memory '{memory_id}' not found.")

    all_entries = store.list_entries(active_only=False)
    by_id = {e.id: e for e in all_entries}

    # Walk backward to predecessors (entries superseded_by current) and forward via superseded_by
    chain_ids: set[str] = {target.id}
    frontier = [target.id]
    while frontier:
        curr_id = frontier.pop()
        curr = by_id.get(curr_id)
        if curr is None:
            continue
        if curr.superseded_by and curr.superseded_by not in chain_ids:
            chain_ids.add(curr.superseded_by)
            frontier.append(curr.superseded_by)
        for other in all_entries:
            if other.superseded_by == curr_id and other.id not in chain_ids:
                chain_ids.add(other.id)
                frontier.append(other.id)
        for conflict_id in curr.metadata.get("conflicts_with") or []:
            if conflict_id in by_id and conflict_id not in chain_ids:
                chain_ids.add(conflict_id)
                frontier.append(conflict_id)

    chain = [by_id[mid] for mid in chain_ids if mid in by_id]
    chain.sort(key=lambda e: e.created_at)
    return MemoryChainResponse(memory_id=memory_id, chain=chain)


@router.post("", response_model=MemoryWriteDecision, status_code=201)
async def create_memory(
    payload: MemoryCreateRequest,
    request: Request,
) -> MemoryWriteDecision:
    store = _mgr(request).memory_store
    entry = MemoryEntry(
        content=payload.content,
        memory_type=payload.memory_type,
        key=payload.key.strip() if payload.key and payload.key.strip() else None,
        confidence=payload.confidence,
        scope=payload.scope.strip() or "global",
        mutable=payload.mutable,
        source=payload.source,
    )
    decision = store.add_entry(
        entry,
        bypass_policy=payload.bypass_policy,
        conflict_strategy=payload.conflict_strategy,
    )
    if not decision.accepted:
        raise HTTPException(status_code=422, detail=decision.reason)
    return decision


@router.patch("/{memory_id}", response_model=MemoryEntry)
async def update_memory(
    memory_id: str,
    payload: MemoryUpdateRequest,
    request: Request,
) -> MemoryEntry:
    store = _mgr(request).memory_store
    try:
        return store.update_entry(
            memory_id,
            content=payload.content,
            confidence=payload.confidence,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc


@router.delete("/{memory_id}")
async def delete_memory(memory_id: str, request: Request) -> dict[str, bool]:
    store = _mgr(request).memory_store
    try:
        deleted = store.delete_entry(memory_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc)) from exc
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Memory '{memory_id}' not found.")
    return {"deleted": True}
