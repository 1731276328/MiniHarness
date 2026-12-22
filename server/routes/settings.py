"""Desktop settings read/update routes."""

from __future__ import annotations

from fastapi import APIRouter, HTTPException, Request

from server.schemas import SettingsResponse, SettingsUpdateRequest
from server.session_manager import SessionManager

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _mgr(request: Request) -> SessionManager:
    return request.app.state.manager


@router.get("", response_model=SettingsResponse)
async def get_settings(request: Request) -> SettingsResponse:
    return _mgr(request).get_settings_response()


@router.patch("", response_model=SettingsResponse)
async def update_settings(
    payload: SettingsUpdateRequest,
    request: Request,
) -> SettingsResponse:
    try:
        return _mgr(request).update_settings(payload)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
