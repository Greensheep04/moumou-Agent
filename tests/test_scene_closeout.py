import asyncio
import json

import pytest

from moumou.adapters import DeepSeekClient
from moumou.contracts import HumanRequest, HumanResponse
from moumou.eval.cli import _execution_policy, parse_args
from moumou.eval.human import FileHuman
from moumou.orchestrator import Engine, Settings
from moumou.orchestrator.timing import ExecutionClock, ExecutionDeadline


@pytest.mark.parametrize("kind", ["question", "approval", "review"])
async def test_file_human_wait_pauses_active_execution_deadlines(tmp_path, kind):
    human = FileHuman(tmp_path / "human", poll_interval_s=0.002)
    request = HumanRequest(task_id="reporter", agent_id="reporter", kind=kind, summary=kind)
    client = DeepSeekClient(api_key="", model="deepseek-flash")
    with Engine(client, human=human, settings=Settings(root=tmp_path / "run")) as engine:
        runner = engine.runner
        scene = runner.scenario_clock = ExecutionClock("scenario", 0.18)
        phase = runner.phase_clock = ExecutionClock("phase", float("inf"))
        node = ExecutionClock("node", 0.12)
        runner._node_clocks[request.task_id] = node
        human.waiting = runner.wait_for_human

        async def answer_pending():
            pending = human.root / "pending" / f"{request.id}.json"
            while not pending.exists():
                await asyncio.sleep(0.002)
            active = [clock.active_seconds for clock in (scene, phase, node)]
            await asyncio.sleep(0.20)
            assert [clock.active_seconds for clock in (scene, phase, node)] == active
            answer = HumanResponse(
                request_id=request.id,
                decision=None if kind == "question" else "approve",
                text="Keep the original scope.",
            )
            (human.root / "responses" / pending.name).write_text(
                answer.model_dump_json(), encoding="utf-8",
            )

        with pytest.raises(ExecutionDeadline, match="node execution"):
            async with scene.enforce(), node.enforce():
                async with asyncio.TaskGroup() as inputs:
                    inputs.create_task(answer_pending())
                    response = await human.ask(request)
                    assert response.request_id == request.id
                assert all(clock.paused_seconds >= 0.20 for clock in (scene, phase, node))
                await asyncio.sleep(0.20)
        assert not (human.root / "pending" / f"{request.id}.json").exists()
        assert human.summary()["answered_by_kind"][kind] == 1


async def test_overlapping_waits_pause_shared_budget_until_both_are_answered(tmp_path):
    human = FileHuman(tmp_path / "human", poll_interval_s=0.002)
    clock = ExecutionClock("scenario", 0.20)
    first = HumanRequest(task_id="writer", agent_id="writer", kind="question", summary="Scope?")
    second = HumanRequest(task_id="editor", agent_id="editor", kind="question", summary="Length?")
    client = DeepSeekClient(api_key="", model="deepseek-flash")
    with Engine(client, human=human, settings=Settings(root=tmp_path / "run")) as engine:
        runner = engine.runner
        runner.scenario_clock = clock
        writer = runner._node_clocks[first.task_id] = ExecutionClock("node", 1)
        editor = runner._node_clocks[second.task_id] = ExecutionClock("node", 1)
        human.waiting = runner.wait_for_human
        async with clock.enforce(), asyncio.TaskGroup() as tasks:
            replies = [tasks.create_task(human.ask(req)) for req in (first, second)]
            while not all((human.root / "pending" / f"{req.id}.json").exists()
                          for req in (first, second)):
                await asyncio.sleep(0.002)
            active = clock.active_seconds
            await asyncio.sleep(0.055)
            (human.root / "responses" / f"{first.id}.json").write_text(
                json.dumps({"request_id": first.id, "text": "Campus"}), encoding="utf-8",
            )
            await replies[0]
            await asyncio.sleep(0.04)
            assert clock.active_seconds == active
            assert editor.active_seconds < writer.active_seconds
            (human.root / "responses" / f"{second.id}.json").write_text(
                json.dumps({"request_id": second.id, "text": "900 words"}), encoding="utf-8",
            )
            await replies[1]
        assert clock.active_seconds > active
        assert clock.paused_seconds < writer.paused_seconds + editor.paused_seconds


async def test_soft_closeout_allows_current_step_and_required_writes():
    clock = ExecutionClock("scenario", 0.24, closeout_s=0.04)
    phase = ExecutionClock("phase", float("inf"))
    from moumou.orchestrator.worker import TaskRunner

    with pytest.raises(ExecutionDeadline, match="scenario execution"):
        async with clock.enforce():
            assert not clock.closing
            await asyncio.sleep(0.075)
            assert clock.closing
            assert phase.active_seconds >= 0.04 and not phase.closing
            permit = TaskRunner._closeout_tool_error
            assert permit("web_search", clock.closing, False)
            assert permit("write_file", clock.closing, False) is None
            assert permit("apply_patch", clock.closing, False) is None
            await asyncio.sleep(0.24)


def test_formal_cli_reports_soft_phase_plan_and_hard_scenario_deadline():
    args = parse_args([])
    assert args.task_timeout == 300
    assert args.scenario_timeout == 1800
    policy = _execution_policy(args.scenario_timeout)
    assert policy["phase_time_policy"] == "lead_estimate"
    assert "phase_timeout_s" not in policy
    assert policy["root_closeout_allowance_s"] == 60
    assert policy["scenario_closeout_s"] == 1500
    assert policy["scenario_timeout_excludes_human_wait"]
