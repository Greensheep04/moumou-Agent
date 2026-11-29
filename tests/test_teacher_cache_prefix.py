from copy import deepcopy

from moumou.adapters.llm import DeepSeekClient, ToolCall
from moumou.context.builder import AgentContext
from moumou.context.compactor import group_turns
from moumou.contracts import Budget, TaskNode, ToolResult
from moumou.eval.cli import _report
from moumou.eval.human import RecordingLLM
from moumou.orchestrator import Engine, Settings


def test_runtime_budget_extends_prefix_after_complete_tool_results(tmp_path):
    client = DeepSeekClient(api_key="", model="deepseek-flash")
    node = TaskNode(id="booking", project_id="booking", conversation_id="teacher",
                    goal="Build the booking system", role="qa",
                    budget=Budget(max_steps=10, max_tokens=1000, max_wall_s=100))
    opening = [
        {"role": "system", "content": "Coordinate QA using evidence from the published version."},
        {"role": "user", "content": "Confirmed requirement: weekends are closed."},
    ]
    ctx = AgentContext(deepcopy(opening))
    with Engine(client, settings=Settings(root=tmp_path)) as engine:
        append = engine.runner._append_budget_notice
        reported = append(node, ctx, step=1, tokens=0, seconds=90, wrapup_reported=False)
        assert not reported
        first = deepcopy(ctx.messages())
        assert first[:2] == opening
        assert first[-1]["role"] == "user"
        assert "10 steps, 1000 tokens, 90 seconds" in first[-1]["content"]
        assert "Finish now" not in first[-1]["content"]

        calls = [ToolCall(id=call_id, name="read_file", args={"path": f"{call_id}.py"})
                 for call_id in ("app", "tests")]
        ctx.add_assistant("", calls)
        for call in calls:
            ctx.add_tool_result(call.id, ToolResult(ok=True, stdout=call.id))
        ctx.inject_steering(["Use the confirmed opening hours."])
        reported = append(node, ctx, step=9, tokens=850, seconds=30, wrapup_reported=reported)
        second = deepcopy(ctx.messages())
        assert second[:len(first)] == first
        assert (3, 6) in group_turns(second, ctx.pinned)
        assert [message["tool_call_id"] for message in second[4:6]] == ["app", "tests"]
        assert "Use the confirmed opening hours." in second[-2]["content"]
        assert "2 steps, 150 tokens, 30 seconds" in second[-1]["content"]
        assert "Finish now" in second[-1]["content"]
        assert reported

        append(node, ctx, step=10, tokens=900, seconds=20, wrapup_reported=reported)
        assert ctx.messages()[:len(second)] == second
        events = [event for event in engine.trace.query(node.id) if event.name == "budget_wrapup"]
        assert [event.payload for event in events] == [{"steps": 2, "tokens": 150, "seconds": 30}]


def test_instructor_cache_report_uses_measured_tokens_and_marks_missing_usage(tmp_path):
    client = DeepSeekClient(api_key="", model="deepseek-flash")
    recorder = RecordingLLM(client, tmp_path / "dialogue.jsonl")
    samples = [
        ("task_1", 128, {"prompt_cache_hit_tokens": 0, "prompt_cache_miss_tokens": 128}),
        ("task_1", 384, {"prompt_cache_hit_tokens": 256, "prompt_cache_miss_tokens": 128}),
        ("task_2", 256, {}),
        ("task_2", 256, {"prompt_cache_hit_tokens": 128, "prompt_cache_miss_tokens": 64}),
    ]
    for index, (phase, tokens_in, cache) in enumerate(samples):
        response = client._parse({"usage": {"prompt_tokens": tokens_in, "completion_tokens": 4,
                                            **cache}})
        recorder._record_completed_call(phase, str(index), 0.1, response)

    summary = recorder.summary()
    expected = {"measured_calls": 2, "hit_tokens": 256, "miss_tokens": 256, "hit_rate": 0.5}
    assert summary["total"]["prompt_cache"] == expected
    assert summary["by_phase"]["task_1"]["prompt_cache"] == expected
    assert summary["by_phase"]["task_2"]["prompt_cache"] == {
        "measured_calls": 0, "hit_tokens": None, "miss_tokens": None, "hit_rate": None,
    }
    report = _report({"status": "running", "dataset_kind": "instructor", "scenarios": [
        {"scenario_id": "booking", "llm": summary},
        {"scenario_id": "future", "llm": {"total": summary["by_phase"]["task_2"]}},
    ]})
    assert "| booking | 2/4 | 256 | 256 | 50.0% |" in report
    assert "| future | 0/2 | unknown | unknown | unknown |" in report
