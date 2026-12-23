"""Run lifecycle, SSE streaming, constraint pinning, and human-in-the-loop decision routes."""

from __future__ import annotations

import asyncio
from typing import AsyncIterator

from fastapi import APIRouter, HTTPException, Query, Request
from fastapi.responses import StreamingResponse

from server.bus import format_sse
from server.schemas import (
    ContextSnapshot,
    CreateRunRequest,
    GlobalTokenUsage,
    InteractiveDecisionRequest,
    PinConstraintRequest,
    RenameRunRequest,
    RunDetailResponse,
    RunListItem,
)
from server.session_manager import SessionManager

router = APIRouter(prefix="/api/runs", tags=["runs"])


def _mgr(request: Request) -> SessionManager:
    return request.app.state.manager


@router.get("", response_model=list[RunListItem])
async def list_runs(
    request: Request,
    project_id: str | None = Query(default=None),
) -> list[RunListItem]:
    return _mgr(request).list_runs(project_id=project_id)


@router.post("", response_model=RunDetailResponse, status_code=201)
async def create_run(payload: CreateRunRequest, request: Request) -> RunDetailResponse:
    mgr = _mgr(request)
    try:
        return await mgr.start_run(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.get("/usage", response_model=GlobalTokenUsage)
async def global_usage(request: Request) -> GlobalTokenUsage:
    return _mgr(request).global_token_usage()


@router.get("/{run_id}", response_model=RunDetailResponse)
async def get_run(run_id: str, request: Request) -> RunDetailResponse:
    try:
        return _mgr(request).get_run_detail(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/{run_id}", response_model=RunListItem)
async def rename_run(run_id: str, payload: RenameRunRequest, request: Request) -> RunListItem:
    try:
        return _mgr(request).update_run_meta(
            run_id,
            title=payload.title,
            project_id=payload.project_id,
            clear_project=payload.clear_project,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{run_id}")
async def delete_run(run_id: str, request: Request) -> dict[str, bool]:
    deleted = _mgr(request).delete_run(run_id)
    return {"deleted": deleted}


@router.post("/{run_id}/resume", response_model=RunDetailResponse)
async def resume_run(run_id: str, request: Request) -> RunDetailResponse:
    mgr = _mgr(request)
    try:
        return await mgr.resume_run(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc


@router.post("/{run_id}/stop")
async def stop_run(run_id: str, request: Request) -> dict[str, bool]:
    stopped = _mgr(request).stop_run(run_id)
    return {"stopped": stopped}


@router.post("/{run_id}/decision")
async def submit_decision(
    run_id: str,
    payload: InteractiveDecisionRequest,
    request: Request,
) -> dict[str, str]:
    mgr = _mgr(request)
    try:
        interaction = mgr.gate.resolve(
            run_id,
            payload.request_id,
            kind=payload.kind,
            decision=payload.decision,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    return {
        "status": "resolved",
        "request_id": interaction.request_id,
        "kind": interaction.kind,
        "decision": payload.decision,
    }


@router.post("/{run_id}/constraints", response_model=ContextSnapshot)
async def update_constraint(
    run_id: str,
    payload: PinConstraintRequest,
    request: Request,
) -> ContextSnapshot:
    try:
        return _mgr(request).update_pinned_constraint(
            run_id,
            payload.constraint,
            payload.action,
        )
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.get("/{run_id}/stream")
async def stream_run(run_id: str, request: Request) -> StreamingResponse:
    mgr = _mgr(request)
    try:
        detail = mgr.get_run_detail(run_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    queue = mgr.bus.subscribe(run_id)

    async def event_generator() -> AsyncIterator[str]:
        try:
            # Snapshot and subscription were captured synchronously. If the
            # run finished before the generator starts, use the final snapshot.
            if not mgr.is_run_active(run_id) and not mgr.gate.has_pending(run_id):
                current_detail = mgr.get_run_detail(run_id)
                yield format_sse("snapshot", current_detail.model_dump(mode="json"))
                yield format_sse("stream.end", {
                    "run_id": run_id,
                    "status": current_detail.run.status,
                    "resumable": current_detail.run.resumable,
                })
                return

            yield format_sse("snapshot", detail.model_dump(mode="json"))

            # 2. Stream live events until run closes or client disconnects
            while True:
                if await request.is_disconnected():
                    break
                try:
                    msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
                    if not mgr.is_run_active(run_id) and not mgr.gate.has_pending(run_id):
                        final_detail = mgr.get_run_detail(run_id)
                        yield format_sse("stream.end", {
                            "run_id": run_id,
                            "status": final_detail.run.status,
                            "resumable": final_detail.run.resumable,
                        })
                        break
                    continue

                if msg is None:
                    final_detail = mgr.get_run_detail(run_id)
                    yield format_sse(
                        "stream.end",
                        {
                            "run_id": run_id,
                            "status": final_detail.run.status,
                            "resumable": final_detail.run.resumable,
                        },
                    )
                    break

                yield format_sse(msg["event"], msg["data"])
        finally:
            mgr.bus.unsubscribe(run_id, queue)

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )
