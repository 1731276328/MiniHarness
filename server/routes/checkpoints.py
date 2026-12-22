"""Checkpoint listing and WAL ``action_journal`` inspection routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from harness.runtime.checkpoint import ActionJournalStatus
from harness.state import AgentState, RunStatus
from server.schemas import (
    CheckpointActionsResponse,
    CheckpointListItem,
    CheckpointListResponse,
)
from server.session_manager import SessionManager

router = APIRouter(prefix="/api/checkpoints", tags=["checkpoints"])


def _mgr(request: Request) -> SessionManager:
    return request.app.state.manager


@router.get("", response_model=CheckpointListResponse)
async def list_checkpoints(request: Request) -> CheckpointListResponse:
    mgr = _mgr(request)
    raw_runs = mgr.checkpoint_store.list_runs()
    items: list[CheckpointListItem] = []
    for row in raw_runs:
        rid = row["run_id"]
        actions = mgr.checkpoint_store.list_actions(rid)
        in_flight = sum(1 for a in actions if a.status == ActionJournalStatus.IN_FLIGHT)
        status = str(row["status"])
        resumable = status != RunStatus.COMPLETED.value and not mgr.is_run_active(rid)
        items.append(
            CheckpointListItem(
                run_id=rid,
                task=str(row["task"]),
                step=int(row["step"]),
                status=status,
                total_tokens=int(row["total_tokens"]),
                updated_at=str(row["updated_at"]),
                resumable=resumable,
                actions_count=len(actions),
                in_flight_count=in_flight,
            )
        )
    return CheckpointListResponse(checkpoints=items)


@router.get("/{run_id}", response_model=AgentState)
async def get_checkpoint(run_id: str, request: Request) -> AgentState:
    state = _mgr(request).checkpoint_store.load_state(run_id)
    if state is None:
        raise HTTPException(status_code=404, detail=f"Checkpoint '{run_id}' not found.")
    return state


@router.get("/{run_id}/actions", response_model=CheckpointActionsResponse)
async def get_checkpoint_actions(run_id: str, request: Request) -> CheckpointActionsResponse:
    mgr = _mgr(request)
    state = mgr.checkpoint_store.load_state(run_id)
    if state is None:
        raise HTTPException(status_code=404, detail=f"Checkpoint '{run_id}' not found.")
    actions = mgr.checkpoint_store.list_actions(run_id)
    return CheckpointActionsResponse(
        run_id=run_id,
        status=state.status,
        actions=actions,
    )
