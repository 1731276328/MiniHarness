"""Project CRUD routes binding WorkspaceGuard directories, project instructions, and memory scopes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from server.schemas import ProjectCreateRequest, ProjectItem, ProjectUpdateRequest
from server.session_manager import SessionManager

router = APIRouter(prefix="/api/projects", tags=["projects"])


def _mgr(request: Request) -> SessionManager:
    return request.app.state.manager


@router.get("", response_model=list[ProjectItem])
async def list_projects(request: Request) -> list[ProjectItem]:
    return _mgr(request).list_projects()


@router.post("", response_model=ProjectItem, status_code=201)
async def create_project(payload: ProjectCreateRequest, request: Request) -> ProjectItem:
    try:
        return _mgr(request).create_project(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.get("/{project_id}", response_model=ProjectItem)
async def get_project(project_id: str, request: Request) -> ProjectItem:
    try:
        return _mgr(request).get_project(project_id)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.patch("/{project_id}", response_model=ProjectItem)
async def update_project(
    project_id: str,
    payload: ProjectUpdateRequest,
    request: Request,
) -> ProjectItem:
    try:
        return _mgr(request).update_project(project_id, payload)
    except KeyError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc


@router.delete("/{project_id}")
async def delete_project(project_id: str, request: Request) -> dict[str, bool]:
    deleted = _mgr(request).delete_project(project_id)
    if not deleted:
        raise HTTPException(status_code=404, detail=f"Project '{project_id}' not found.")
    return {"deleted": True}
