"""Global desktop token accounting, with historical and multi-turn traces."""

from __future__ import annotations

import json
from pathlib import Path

import httpx

from server.app import create_app
from server.session_manager import RunMetaRecord


def record(manager, run_id, workspace, total_tokens=0, project_id=None):
    manager._runs[run_id] = RunMetaRecord(
        run_id=run_id, title=run_id, task="hello", status="completed",
        workspace=str(workspace), model="mock", harness=manager.settings.harness,
        created_at="2026-12-23T08:00:00Z", updated_at="2026-12-23T08:00:00Z",
        total_tokens=total_tokens, project_id=project_id,
    )


def append_events(path, events):
    with path.open("a", encoding="utf-8") as target:
        for event in events:
            target.write(json.dumps(event) + "\n")


async def test_usage_counts_model_calls_across_turns_projects_and_restart(tmp_path: Path):
    app = create_app(data_dir=tmp_path / "data", default_workspace=tmp_path, auth_token="test")
    manager = app.state.manager
    headers = {"Authorization": "Bearer test"}
    data_path = manager.data_dir
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # Creation requires only name + location.
            created = await client.post("/api/projects", headers=headers, json={"name": "Backend", "workspace": str(tmp_path)})
            assert created.status_code == 201
            project = created.json()
            assert project["description"] == "" and project["instructions"] == ""
            assert (await client.get("/api/runs/usage")).status_code == 401
            assert (await client.get("/api/runs/usage", headers=headers)).json()["total_tokens"] == 0

            record(manager, "r1", tmp_path, total_tokens=40, project_id=project["project_id"])
            record(manager, "r2", tmp_path, total_tokens=30)
            record(manager, "legacy", tmp_path, total_tokens=7)

            # Two turns share one run_id; run.end totals must not be counted twice.
            append_events(manager._trace_path("r1"), [
                {"event": "run.start"},
                {"event": "model.generate", "input_tokens": 100, "output_tokens": 10, "cached_tokens": 60},
                {"event": "run.end", "total_tokens": 110},
                {"event": "run.start"},
                {"event": "model.generate", "input_tokens": 30, "output_tokens": 10, "metadata": {"usage_estimated": True}},
                {"event": "run.end", "total_tokens": 40},
            ])
            append_events(manager._trace_path("r2"), [
                {"event": "model.generate", "input_tokens": 20, "output_tokens": 10},
                {"event": "run.end", "total_tokens": 30},
            ])
            data = (await client.get("/api/runs/usage", headers=headers)).json()
            assert data == {
                "total_tokens": 187, "input_tokens": 150, "output_tokens": 30, "cached_tokens": 60,
                "unclassified_tokens": 7, "model_calls": 3, "estimated_calls": 1, "conversation_count": 3,
                "fallback_runs": 1, "incomplete_runs": 0,
            }

            # Cached files must be refreshed when another completed call is appended.
            append_events(manager._trace_path("r1"), [{"event": "model.generate", "input_tokens": 8, "output_tokens": 2}])
            refreshed = (await client.get("/api/runs/usage", headers=headers)).json()
            assert refreshed["total_tokens"] == 197 and refreshed["model_calls"] == 4
            assert manager.global_token_usage().total_tokens == 197
            manager._save_runs_meta()
    finally:
        manager.close()

    restarted = create_app(data_dir=data_path, default_workspace=tmp_path, auth_token="test")
    try:
        mgr = restarted.state.manager
        assert mgr.global_token_usage().total_tokens == 197
        mgr.delete_run("r2")
        assert mgr.global_token_usage().total_tokens == 167
        with mgr._trace_path("r1").open("a", encoding="utf-8") as target:
            target.write("malformed trace line\n")
        result = mgr.global_token_usage()
        assert result.total_tokens == 167
        assert result.incomplete_runs == 1
    finally:
        restarted.state.manager.close()
