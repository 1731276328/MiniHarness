"""Desktop settings read/update and LLM model auto-discovery routes."""

from __future__ import annotations

from typing import Any

import httpx
from fastapi import APIRouter, HTTPException, Request

from server.schemas import (
    FetchModelsRequest,
    FetchModelsResponse,
    SettingsResponse,
    SettingsUpdateRequest,
)
from server.session_manager import SessionManager

router = APIRouter(prefix="/api/settings", tags=["settings"])


def _mgr(request: Request) -> SessionManager:
    return request.app.state.manager


def _extract_model_ids(payload: Any) -> list[str]:
    """Extract model IDs from OpenAI-compatible (``data``) or Ollama (``models``) responses."""
    ids: list[str] = []
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            for item in data:
                if isinstance(item, dict) and isinstance(item.get("id"), str):
                    val = item["id"].strip()
                    if val:
                        ids.append(val)
                elif isinstance(item, str) and item.strip():
                    ids.append(item.strip())
        models = payload.get("models")
        if not ids and isinstance(models, list):
            for item in models:
                if isinstance(item, dict):
                    val = item.get("id") or item.get("name") or item.get("model")
                    if isinstance(val, str) and val.strip():
                        ids.append(val.strip())
                elif isinstance(item, str) and item.strip():
                    ids.append(item.strip())
    elif isinstance(payload, list):
        for item in payload:
            if isinstance(item, dict) and isinstance(item.get("id"), str):
                ids.append(item["id"].strip())
            elif isinstance(item, str) and item.strip():
                ids.append(item.strip())

    # Deduplicate preserving order, then sort alphabetically for clean dropdown UX
    return sorted(dict.fromkeys(ids))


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


@router.post("/models/fetch", response_model=FetchModelsResponse)
async def fetch_available_models(
    payload: FetchModelsRequest,
    request: Request,
) -> FetchModelsResponse:
    """Attempt to query ``{base_url}/models`` on the configured OpenAI-compatible API."""
    mgr = _mgr(request)
    raw_base = (payload.base_url or mgr.settings.base_url or "").strip().rstrip("/")
    api_key = (
        payload.api_key.strip()
        if payload.api_key is not None and payload.api_key.strip()
        else mgr.settings.api_key
    )

    if not raw_base:
        return FetchModelsResponse(
            ok=False,
            models=list(mgr.settings.available_models),
            source_url="",
            message="Please enter an API Base URL first.",
        )

    candidate_urls = [f"{raw_base}/models"]
    if not raw_base.endswith("/v1") and not raw_base.endswith("/api/tags"):
        candidate_urls.append(f"{raw_base}/v1/models")

    headers: dict[str, str] = {"Accept": "application/json"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"

    transport = getattr(request.app.state, "http_transport", None)
    client_kwargs: dict[str, Any] = {"timeout": 12.0, "follow_redirects": True}
    if transport is not None:
        client_kwargs["transport"] = transport

    last_error = "Unable to fetch model list."
    last_url = candidate_urls[0]

    try:
        async with httpx.AsyncClient(**client_kwargs) as client:
            for idx, url in enumerate(candidate_urls):
                last_url = url
                resp = await client.get(url, headers=headers)
                if resp.status_code == 404 and idx + 1 < len(candidate_urls):
                    continue
                if resp.status_code == 401 or resp.status_code == 403:
                    return FetchModelsResponse(
                        ok=False,
                        models=list(mgr.settings.available_models),
                        source_url=url,
                        message=f"Authentication failed ({resp.status_code}). Check your API Key.",
                    )
                if resp.status_code >= 400:
                    last_error = f"Endpoint returned HTTP {resp.status_code}."
                    continue

                body = resp.json()
                models = _extract_model_ids(body)
                if not models:
                    return FetchModelsResponse(
                        ok=False,
                        models=list(mgr.settings.available_models),
                        source_url=url,
                        message="Connected, but the endpoint returned an empty model list.",
                    )

                if payload.save:
                    mgr.settings.available_models = models
                    if not mgr.settings.model:
                        mgr.settings.model = models[0]
                    mgr._save_settings(mgr.settings)

                return FetchModelsResponse(
                    ok=True,
                    models=models,
                    source_url=url,
                    message=f"Fetched {len(models)} models from endpoint.",
                )
    except httpx.TimeoutException:
        last_error = "Request timed out while querying /models."
    except httpx.HTTPError as exc:
        last_error = f"Network error: {exc}"
    except Exception as exc:
        last_error = f"Failed to parse model response: {exc}"

    return FetchModelsResponse(
        ok=False,
        models=list(mgr.settings.available_models),
        source_url=last_url,
        message=last_error,
    )
