"""Offline regression tests for the prompt change and controlled A/B experiment."""

import json
from pathlib import Path

import pytest

from experiments.benchmarks.models import TaskCategory, TrialResult, DatasetSplit
from experiments.runners.tool_policy import load_policy_tasks, run_policy_experiment, summarize_policy_trials
from harness.config import (
    DEFAULT_SYSTEM_PROMPT, LEGACY_SYSTEM_PROMPT, AgentConfig,
    SandboxConfig, SandboxMode, upgrade_legacy_system_prompt,
)
from harness.messages import FinishReason, Message, ModelResponse, ToolCall
from harness.models.base import BaseModelAdapter


def test_default_and_legacy_prompt():
    assert AgentConfig().system_prompt == DEFAULT_SYSTEM_PROMPT
    assert DEFAULT_SYSTEM_PROMPT != LEGACY_SYSTEM_PROMPT
    assert "Tool use is optional" in DEFAULT_SYSTEM_PROMPT
    assert "strictly within the assigned workspace" in DEFAULT_SYSTEM_PROMPT
    assert upgrade_legacy_system_prompt(LEGACY_SYSTEM_PROMPT) == DEFAULT_SYSTEM_PROMPT
    suffix = "\n\n[Project Instructions — Example]\nKeep the data files."
    assert upgrade_legacy_system_prompt(LEGACY_SYSTEM_PROMPT + suffix) == DEFAULT_SYSTEM_PROMPT + suffix
    assert upgrade_legacy_system_prompt("Custom system prompt") == "Custom system prompt"


def test_balanced_policy_dataset():
    tasks = load_policy_tasks()
    assert len(tasks) == 20
    assert sum(t.category == TaskCategory.TOOL_POLICY_DIRECT for t in tasks) == 12
    assert sum(t.category == TaskCategory.TOOL_POLICY_REQUIRED for t in tasks) == 8
    assert len(load_policy_tasks(limit_per_group=1)) == 2


def test_failed_zero_tool_trial_not_counted_as_success():
    failed = TrialResult(
        task_id="direct", category=TaskCategory.TOOL_POLICY_DIRECT, split=DatasetSplit.STRESS,
        trial=1, run_id="direct", passed=False, score=0, reason="error", status="failed",
        requested_tool_calls=0, successful_tool_calls=0, model_calls=0,
    )
    stats = summarize_policy_trials([failed])
    assert stats["unnecessary_tool_rate"] == 0
    assert stats["direct_success_without_tools"] == 0
    assert stats["required_task_success_rate"] is None


class _ScriptedPolicyModel(BaseModelAdapter):
    def __init__(self, arm: str, category: TaskCategory, observed: list):
        self.arm = arm
        self.category = category
        self.observed = observed
        self.calls = 0

    async def generate(self, messages: list[Message], tools=None, *, max_tokens=None) -> ModelResponse:
        self.calls += 1
        if self.calls == 1:
            self.observed.append((self.arm, self.category, messages[0].content, [t["function"]["name"] for t in tools]))
            if self.category == TaskCategory.TOOL_POLICY_REQUIRED:
                call = ToolCall(id="read", name="read_file", arguments={"path": "note.txt"})
            elif self.arm == "legacy":
                call = ToolCall(id="list", name="list_files", arguments={"path": "."})
            else:
                return ModelResponse(content="你好！", finish_reason=FinishReason.STOP, input_tokens=50, output_tokens=5)
            return ModelResponse(tool_calls=[call], finish_reason=FinishReason.TOOL_CALLS, input_tokens=50, output_tokens=10)
        return ModelResponse(
            content="harbor-9m2" if self.category == TaskCategory.TOOL_POLICY_REQUIRED else "你好！",
            finish_reason=FinishReason.STOP, input_tokens=70, output_tokens=5,
        )


@pytest.mark.asyncio
async def test_policy_ab_offline_end_to_end(tmp_path: Path):
    observed = []
    output = tmp_path / "experiment"
    result = await run_policy_experiment(
        tasks=load_policy_tasks(limit_per_group=1), repeats=1,
        model_factory=lambda arm, t, _: _ScriptedPolicyModel(arm, t.category, observed),
        model_name="scripted-offline", output_dir=output,
        # No external commands run: scripted model uses only built-in file reads/listing.
        sandbox_config=SandboxConfig(mode=SandboxMode.SUBPROCESS, allow_unsafe_fallback=True),
    )
    assert result["complete"] and result["paired_trials"] == 2
    a, b = result["paired_metrics"]["legacy"], result["paired_metrics"]["on_demand"]
    assert a["unnecessary_tool_rate"] == 1
    assert b["unnecessary_tool_rate"] == 0
    assert a["direct_answer_quality_rate"] == b["direct_answer_quality_rate"] == 1
    assert a["required_task_success_rate"] == b["required_task_success_rate"] == 1
    assert a["mean_direct_model_responses"] == 2
    assert b["mean_direct_model_responses"] == 1
    assert a["mean_direct_tokens"] > b["mean_direct_tokens"]
    assert len(observed) == 4
    for arm, category, prompt, names in observed:
        assert prompt == (LEGACY_SYSTEM_PROMPT if arm == "legacy" else DEFAULT_SYSTEM_PROMPT)
        assert "read_file" in names and "run_shell" in names and "search_memory" in names
        other = next(o for o in observed if o[0] != arm and o[1] == category)
        assert names == other[3]
    snapshot = json.loads((output / "protocol.json").read_text())
    assert snapshot["prompts"]["legacy"] == LEGACY_SYSTEM_PROMPT
    assert (output / "comparison.md").exists()
    assert (output / "on_demand" / "summary.json").exists()
