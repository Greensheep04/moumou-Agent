import asyncio
import hashlib
import json
import os
import re
import shutil
from collections import defaultdict
from pathlib import Path

import pytest

from moumou.adapters.llm import DeepSeekClient, ToolCall
from moumou.context.builder import AgentContext
from moumou.contracts import (
    Acceptance,
    Budget,
    ContextPolicy,
    HumanRequest,
    HumanResponse,
    Scope,
    TaskResult,
    ToolContext,
)
from moumou.eval.cases import load_cases
from moumou.eval.cli import _bind_phase_workspaces, _task_record
from moumou.eval.human import FileHuman
from moumou.eval.source_evidence import SourceEvidenceStore
from moumou.eval.team import configure_team, submit_teacher_task
from moumou.orchestrator import Engine, Settings
from moumou.orchestrator.delegation import DelegationError
from moumou.orchestrator.timing import ExecutionClock
from moumou.orchestrator.worker import (
    ContextCapacityError,
    HandoffError,
    InvalidResultFiles,
    _coerce_result,
)
from moumou.sandbox.process import run_process
from moumou.tools.artifact_quote import VerifyArtifactQuoteTool
from moumou.tools.builtin import python_command
from moumou.tools.source_audit import SourceAccessAuditTool
from moumou.tools.source_quote import VerifySourceQuoteTool


@pytest.fixture
def team(tmp_path, request):
    model = DeepSeekClient(api_key="", base_url="https://api.deepseek.com",
                           model="deepseek-flash", timeout_s=120)
    with Engine(model, settings=Settings(
        project_id="scenario_1", conversation_id="instructor-group", root=tmp_path / "run",
        memory_enabled=False, role_review_enabled=False,
    )) as engine:
        case = next(item for item in load_cases(Path(__file__).parents[1] / "eval/tasks")
                    if item.id == "scenario_1")
        state = configure_team(engine, case, enforce_collaboration=True,
                               require_declared_inputs=getattr(request, "param", False))
        root = submit_teacher_task(engine, case, case.tasks[0], Budget())
        engine.repo.transition(root.id, "RUNNING", "lead_started")
        yield engine, state, engine.repo.get(root.id)


def assignment(key, role, target, *, deps=(), replaces=None):
    return {
        "key": key, "role": role, "goal": f"Deliver {target}",
        "deps": list(deps), "replaces": replaces,
        "acceptance": [{"kind": "file_exists", "target": target}],
    }


def start(engine, node):
    engine.repo.promote()
    engine.repo.transition(node.id, "RUNNING", "dispatched")
    return engine.repo.get(node.id)


@pytest.mark.parametrize("team", [True], indirect=True)
@pytest.mark.asyncio
async def test_missing_declared_file_reaches_parent_before_consumer_model(team):
    engine, state, root = team
    producer, consumer = engine.delegation.apply(root, {"subtasks": [
        {**assignment("producer", "dev", "note.md"), "inputs": []},
        {**assignment("consumer", "qa", "report.md", deps=("producer",)),
         "inputs": [{"producer": "producer", "path": "required.md"}]},
    ]})
    producer = start(engine, producer)
    dev = state.workspaces["dev"]
    (dev / "note.md").write_text("Observed test run.\n", encoding="utf-8")
    await engine.runner._finish(producer, dev, TaskResult(files=["note.md"]))
    await engine.runner.run(start(engine, consumer))
    blocked = engine.repo.get(consumer.id)
    assert blocked.status == "BLOCKED"
    assert blocked.blocker["handoff"]["path"] == "required.md"
    assert blocked.blocker["handoff"]["producer"] == producer.id
    assert blocked.blocker["handoff"]["version"] == engine.repo.published_version(producer.id)[
        "version"
    ]
    assert not any(e.kind == "llm" for e in engine.trace.query(consumer.id))
    root = start(engine, root)
    role = engine.roles.get(root.project_id, root.role)
    agent = engine.runner._instance(root, role)
    prompt = engine.runner._opening(root, role, agent, {}, []).messages()
    assert "required.md" in json.dumps(prompt)
    with pytest.raises(DelegationError, match="required.md"):
        engine.delegation.apply(root, {"resume": {
            "task_id": consumer.id, "resolution": "Try unchanged input.",
        }})
    assert not engine.repo.get(consumer.id).recovery_used
    fixed, = engine.delegation.apply(root, {"reasoning": "Publish the missing required file.",
        "subtasks": [{**assignment("fix", "dev", "required.md", replaces=producer.id),
                      "inputs": []}],
    })
    assert engine.repo.get(consumer.id).status == "BLOCKED"
    assert engine.repo.get(consumer.id).deps == [fixed.id]
    fixed = start(engine, fixed)
    (dev / "required.md").write_text("Required evidence.\n", encoding="utf-8")
    await engine.runner._finish(fixed, dev, TaskResult(files=["required.md"]))
    root = start(engine, root)
    engine.delegation.apply(root, {"resume": {
        "task_id": consumer.id, "resolution": "Use the corrected producer publication.",
    }})
    consumer = start(engine, consumer)
    qa = state.workspaces["qa"]
    state.context.validate_inputs(consumer, qa)
    engine.runner._materialise_dependencies(consumer, qa)
    state.context.input_policy.verify_received(consumer, engine.roles.get(root.project_id, "qa"))
    assert (qa / "required.md").read_text(encoding="utf-8") == "Required evidence.\n"


@pytest.mark.parametrize("tracked", [True, False], ids=["attributed", "unattributed"])
@pytest.mark.asyncio
async def test_budget_failed_predecessor_draft_is_available_to_replacement(team, tracked):
    engine, state, root = team
    writer, editor = engine.delegation.apply(root, {"subtasks": [
        assignment("writer", "dev", "article.md"),
        assignment("edit", "qa", "article.md"),
    ]})
    writer = start(engine, writer)
    (state.workspaces["dev"] / "article.md").write_bytes(b"Published article\n")
    await engine.runner._finish(writer, state.workspaces["dev"], TaskResult(files=["article.md"]))
    editor = start(engine, editor)
    target = state.workspaces["qa"]
    role = engine.roles.get(editor.project_id, editor.role)
    agent = engine.runner._instance(editor, role)
    written = await engine.gate.execute(ToolCall(id="write-draft", name="write_file", args={
        "path": "article.md", "content": "Unsubmitted editorial draft\n",
    }), editor, agent, target)
    assert written.ok
    if tracked:
        engine.runner._record_draft_writes(editor, target, written)
    engine.runner._fail(editor.id, "budget:tokens")
    engine.scheduler._handle_failure(engine.repo.get(editor.id))
    root = start(engine, root)
    replacement, = engine.delegation.apply(root, {"reasoning": "Finish from the published input.",
        "subtasks": [assignment("repair", "qa", "article.md", deps=(writer.id,),
                                 replaces=editor.id)],
    })
    replacement = start(engine, replacement)
    if tracked:
        replacement = engine.runner._prepare_replacement(replacement, target)
        receipts = engine.runner._materialise_dependencies(replacement, target)
        saved = replacement.blocker["saved_drafts"]["article.md"]
        assert (target / saved).read_bytes() == b"Unsubmitted editorial draft\n"
        assert (target / "article.md").read_bytes() == b"Published article\n"
        assert engine.repo.published_version(editor.id) is None
        prompt = engine.runner._opening(replacement, role, agent, receipts, []).messages()
        assert saved in json.dumps(prompt)
        return

    await engine.runner.run(replacement)
    failed = engine.repo.get(replacement.id)
    assert failed.status == "BLOCKED" and failed.blocker["handoff"]["before_model"]
    assert (target / "article.md").read_bytes() == b"Unsubmitted editorial draft\n"
    root = start(engine, root)
    resume = {"resume": {"task_id": replacement.id, "resolution": "Archived the local file."}}
    with pytest.raises(DelegationError, match="workspace conflict"):
        engine.delegation.apply(root, resume)
    (target / "article.md").rename(target / "article.saved.md")
    engine.delegation.apply(root, resume)
    resumed = start(engine, replacement)
    assert resumed.blocker["admission_retry_used"]
    assert not resumed.blocker.get("escalated")

    (target / "article.md").write_bytes(b"Changed by another process before admission\n")
    await engine.runner.run(resumed)
    engine.scheduler._handle_failure(engine.repo.get(resumed.id))
    assert engine.repo.get(resumed.id).status == "DEAD"
    root = start(engine, root)
    assert engine.runner._stop_if_recovery_exhausted(root, "invalid resume", defaultdict(int))
    assert "recovery exhausted" in engine.repo.get(root.id).error


def test_closeout_preserves_required_edits_before_submission_reserve(team):
    engine, _, root = team
    ctx = AgentContext([{"role": "system", "content": "task"}])
    budget = root.budget.max_tokens
    assert engine.runner._append_budget_notice(
        root, ctx, step=2, tokens=budget // 2, seconds=0.9 * root.budget.max_wall_s,
        wrapup_reported=False, last_call_tokens=budget // 4,
    )
    permit = engine.runner._closeout_tool_error
    assert permit("web_search", True, False)
    assert permit("apply_patch", True, False) is None
    assert permit("apply_patch", True, True)
    assert permit("submit_result", True, True) is None


async def test_booking_plan_requires_actual_reply_and_shares_it_with_qa(team, tmp_path):
    engine, state, root = team
    runner = engine.runner
    runner.scenario_clock = ExecutionClock("scenario", 1800)
    runner.phase_clock = ExecutionClock("phase", float("inf"))
    runner.later_tasks = 1
    targets = {"phase_time_target_s": 840, "later_tasks_time_target_s": 900}
    dev_spec = assignment("dev", "dev", "app.py")
    with pytest.raises(DelegationError, match="Unconfirmed booking rules"):
        runner._apply_plan(root, {**targets, "subtasks": [dev_spec]})
    with pytest.raises(InvalidResultFiles, match="Unconfirmed booking rules"):
        runner._preflight_submission(root, state.workspaces["lead"], TaskResult())

    prep, = runner._apply_plan(root, {**targets, "subtasks": [{
        **assignment("qa_prep", "qa", "checklist.md"),
        "booking_independent_preparation": True,
    }]})
    prep = start(engine, prep)
    (state.workspaces["qa"] / "checklist.md").write_text(
        "Check reservation overlap.", encoding="utf-8",
    )
    await runner._finish(prep, state.workspaces["qa"], TaskResult(files=["checklist.md"]))
    root = start(engine, root)
    human = runner.human = FileHuman(tmp_path / "human", poll_interval_s=0.002)
    human.waiting = runner.wait_for_human
    role = engine.roles.get(root.project_id, root.role)
    agent = runner._instance(root, role)
    call = ToolCall(id="rules", name="ask_human", args={
        "question": "What are the room names, operating hours and weekend policy?",
        "requirement_topics": ["room_names", "operating_hours", "weekend_policy"],
    })
    async with asyncio.TaskGroup() as pending:
        answer = pending.create_task(runner._ask_human(call, root, agent))
        async with asyncio.timeout(1):
            while not list((human.root / "pending").glob("*.json")):
                await asyncio.sleep(0.002)
        [file] = (human.root / "pending").glob("*.json")
        request = json.loads(file.read_text(encoding="utf-8"))["request"]
        assert runner._missing_booking_rules(root)
        assert {"dev", "qa"} <= set(request["payload"]["share_with_roles"])
        (human.root / "responses" / file.name).write_text(HumanResponse(
            request_id=request["id"], text="Use Maple, 08:30–17:30, weekdays only.",
        ).model_dump_json(), encoding="utf-8")
    assert answer.result().ok
    assert not runner._missing_booking_rules(root)
    dev, qa = runner._apply_plan(root, {**targets, "subtasks": [
        dev_spec, {
            **assignment("qa", "qa", "qa.md", deps=("dev",)),
            "acceptance": [{
                "kind": "command", "target": python_command(
                    "-c", "from pathlib import Path; assert Path('app.py').read_text()",
                ),
                "expect": "0",
            }],
        },
    ]})
    for specialist in (dev, qa):
        role = engine.roles.get(root.project_id, specialist.role)
        opening = runner._opening(specialist, role, runner._instance(specialist, role), {}, [])
        assert "Use Maple, 08:30–17:30, weekdays only." in opening.messages()[1]["content"]
    (state.workspaces["dev"] / "app.py").write_text("print('Maple')\n", encoding="utf-8")
    await runner._finish(start(engine, dev), state.workspaces["dev"], TaskResult(files=["app.py"]))
    assert not runner._root_closeout_ready(root)
    qa = start(engine, qa)
    runner._materialise_dependencies(qa, state.workspaces["qa"])
    (state.workspaces["qa"] / "qa.md").write_text("Reviewed Maple.", encoding="utf-8")
    await runner._finish(qa, state.workspaces["qa"], TaskResult(files=["qa.md"]))
    assert runner._root_closeout_ready(root)
    planned = [e for e in engine.trace.query(root.id) if e.name == "phase_time_planned"]
    assert len(planned) == 2 and planned[-1].payload["later_tasks_time_target_s"] == 900
    assert runner.phase_clock.paused_seconds > 0


async def test_extra_root_time_requires_real_specialist_publications_and_verdicts(tmp_path):
    model = DeepSeekClient(api_key="", model="deepseek-flash")
    with Engine(model, settings=Settings(root=tmp_path / "run", memory_enabled=False)) as engine:
        case = next(item for item in load_cases(Path(__file__).parents[1] / "eval/tasks")
                    if item.id == "scenario_2")
        state = configure_team(engine, case, enforce_collaboration=True)
        runner = engine.runner
        runner.scenario_clock = ExecutionClock("scenario", 1800)
        runner.phase_clock = ExecutionClock("phase", float("inf"))
        runner.later_tasks = 1
        root = start(engine, submit_teacher_task(engine, case, case.task1, Budget()))
        specs = [assignment("draft", "reporter", "article.md"),
                 assignment("audit", "fact_checker", "report.md")]
        with pytest.raises(DelegationError, match="phase_time_target_s"):
            runner._apply_plan(root, {"subtasks": specs})
        children = runner._apply_plan(root, {
            "subtasks": specs, "phase_time_target_s": 850, "later_tasks_time_target_s": 900,
        })
        assert not runner._root_closeout_ready(root)
        for spec, child in zip(specs, children, strict=True):
            assert not runner._root_closeout_ready(child)
            workspace = state.workspaces[child.role]
            path = spec["acceptance"][0]["target"]
            (workspace / path).write_text("Verified local evidence.", encoding="utf-8")
            await runner._finish(start(engine, child), workspace, TaskResult(files=[path]))
        assert runner._root_closeout_ready(root)
        limit = runner._closeout_tool_error
        assert limit("submit_plan", False, False, root_closeout=True)
        assert limit("web_search", False, False, root_closeout=True)
        assert limit("write_file", False, False, root_closeout=True) is None
        assert limit("submit_result", False, False, root_closeout=True) is None


async def test_frozen_candidate_is_versioned_and_applied_to_real_publication(team):
    engine, state, root = team
    child, = engine.delegation.apply(root, {"subtasks": [
        assignment("release", "release", "notes.md"),
    ]})
    child = start(engine, child)
    workspace = state.workspaces["release"]
    ctx = ToolContext(agent_id="release", task_id=child.id, workspace=workspace)
    args = {"files": ["notes.md"], "freeze_candidate": True, "open_required_items": []}
    path = workspace / "notes.md"
    path.write_text("First delivery.", encoding="utf-8")
    first = json.loads((await engine.runner._check_delivery(args, ctx)).stdout)
    same = json.loads((await engine.runner._check_delivery(args, ctx)).stdout)
    assert same["candidate_id"] == first["candidate_id"]
    assert engine.repo.published_version(child.id) is None
    assert not (await engine.runner._check_delivery(
        {**args, "open_required_items": ["Missing instructions"]}, ctx,
    )).ok
    path.write_text("First delivery with required instructions.", encoding="utf-8")
    revised = json.loads((await engine.runner._check_delivery(args, ctx)).stdout)
    assert revised["candidate_id"] != first["candidate_id"]
    assert revised["sha256"]["notes.md"] == hashlib.sha256(path.read_bytes()).hexdigest()
    await engine.runner._finish(child, workspace, TaskResult(files=["notes.md"]))
    events = engine.trace.query(child.id)
    assert sum(event.name == "candidate_frozen" for event in events) == 2
    assert sum(event.name == "candidate_invalidated" for event in events) == 1
    verdict = next(event for event in events if event.name == "verdict")
    assert verdict.payload["candidate_id"] == revised["candidate_id"]
    assert engine.repo.published_version(child.id)["files"][0]["sha256"] == (
        revised["sha256"]["notes.md"]
    )


@pytest.mark.parametrize("revision", ["corrected", "wrong", "unchanged"])
async def test_local_machine_check_correction_has_one_attempt(team, revision):
    engine, state, root = team
    child, = engine.delegation.apply(root, {"subtasks": [{
        **assignment("release", "release", "notes.md"),
        "acceptance": [{"kind": "file_contains", "target": "notes.md", "expect": "Usage"}],
    }]})
    child = start(engine, child)
    workspace = state.workspaces["release"]
    agent = engine.runner._instance(child, engine.roles.get(child.project_id, child.role))
    path = workspace / "notes.md"
    path.write_text("Release notes.", encoding="utf-8")
    args = {"files": ["notes.md"]}
    budget = {"steps": 3, "tokens": 10000, "seconds": 50}
    issue = await engine.runner._submit_result(
        child, agent, workspace, args, remaining=budget, repair_seconds=15,
    )
    assert "Correct this file and resubmit once" in issue.error
    assert "notes.md" in issue.error and "Usage" in issue.error
    assert engine.repo.get(child.id).status == "RUNNING"
    assert engine.repo.published_version(child.id) is None
    if revision == "corrected":
        path.write_text("Usage: follow the release instructions.", encoding="utf-8")
    elif revision == "wrong":
        path.write_text("Changed title.", encoding="utf-8")
    assert await engine.runner._submit_result(
        child, agent, workspace, args, remaining=budget, repair_seconds=15,
    ) is None
    assert engine.repo.get(child.id).status == ("DONE" if revision == "corrected" else "FAILED")
    events = engine.trace.query(child.id)
    verdicts = [e.payload["ok"] for e in events if e.name == "verdict"]
    if revision == "unchanged":
        assert verdicts == [False]
        assert any(e.name == "acceptance_repair_unchanged" for e in events)
    else:
        assert verdicts == [False, revision == "corrected"]
    assert sum(e.name == "acceptance_repair_requested" for e in events) == 1


@pytest.mark.skipif(not os.getenv("MOUMOU_SCENARIO2_HISTORY"),
                    reason="场景二的历史发布保存在本机")
@pytest.mark.asyncio
async def test_newsroom_task_two_imports_new_article_without_touching_task_one(tmp_path):
    history = Path(os.environ["MOUMOU_SCENARIO2_HISTORY"])
    task_one = json.loads((history / "task_1-result.json").read_text(encoding="utf-8"))
    assert task_one["root_status"] == "DONE" and task_one["root_machine_accepted"] is True
    assert task_one["quality_status"] == "human_accepted"
    published = history / "workspaces/.framework"
    old = published / "editor/published/74e3fc25e8612447/final/web_article.md"
    new = published / "reporter/published/3059f1007ea53a21"
    original = published / "chief_editor/published/5b5991e3e50e0ccd"
    article = "final/web_article.md"
    model = DeepSeekClient(api_key="", model="deepseek-flash")
    with Engine(model, settings=Settings(
        project_id="scenario_2", conversation_id="instructor-group", root=tmp_path / "run",
    )) as engine:
        case = next(item for item in load_cases(Path(__file__).parents[1] / "eval/tasks")
                    if item.id == "scenario_2")
        state = configure_team(engine, case, enforce_collaboration=True)
        runner = engine.runner
        evidence = SourceEvidenceStore(tmp_path / "sources")
        quote = VerifySourceQuoteTool(evidence)
        artifact_quote = VerifyArtifactQuoteTool(evidence)
        audit = SourceAccessAuditTool(evidence)
        _bind_phase_workspaces(state.workspaces, quote, artifact_quote, audit, None,
                               phase_change=False)
        state.on_workspaces_changed = lambda paths: _bind_phase_workspaces(
            paths, quote, artifact_quote, audit, None, phase_change=True,
        )
        first = start(engine, submit_teacher_task(engine, case, case.task1, Budget()))
        first_paths = dict(state.workspaces)
        editor_old = first_paths["editor"] / article
        editor_old.parent.mkdir(parents=True)
        shutil.copy2(old, editor_old)
        shutil.copytree(original, first_paths["chief_editor"], dirs_exist_ok=True)
        files = sorted(path.relative_to(original).as_posix()
                       for path in original.rglob("*") if path.is_file())
        assert runner._publish_version(first, first_paths["chief_editor"], files) == original.name
        engine.repo.set_result(first.id, TaskResult(files=files))
        engine.repo.set_artifacts(first.id, files)
        engine.repo.transition(first.id, "DONE", "historical_publication_loaded")

        second = start(engine, submit_teacher_task(
            engine, case, case.task2, Budget(), previous_root=first.id,
        ))
        draft, channels, bytecheck = engine.delegation.apply(second, {"subtasks": [
            assignment("draft", "reporter", article, deps=(first.id,)),
            assignment("channels", "editor", "final/channels.md", deps=("draft", first.id)),
            assignment("bytecheck", "fact_checker", "final/channels.md", deps=("channels",)),
        ]})
        draft = start(engine, draft)
        reporter = state.workspaces["reporter"]
        inherited = runner._materialise_dependencies(draft, reporter)
        assert inherited[first.id]["version"] == original.name
        shutil.copytree(new, reporter, dirs_exist_ok=True)
        files = sorted(path.relative_to(new).as_posix()
                       for path in new.rglob("*") if path.is_file())
        await runner._finish(draft, reporter, TaskResult(files=files))
        assert engine.repo.published_version(draft.id)["version"] == new.name

        channels = start(engine, channels)
        editor = state.workspaces["editor"]
        assert runner._materialise_dependencies(channels, editor)[draft.id]["version"] == new.name
        assert editor != first_paths["editor"]
        assert editor_old.read_bytes() == old.read_bytes()
        assert (editor / article).read_bytes() == (new / article).read_bytes()
        chief = engine.roles.get(first.project_id, first.role)
        assert runner._instance(first, chief).workspace == str(first_paths["chief_editor"])
        ctx = ToolContext(agent_id="editor", task_id=channels.id, workspace=editor)
        old_ctx = ctx.model_copy(update={"workspace": first_paths["editor"]})
        assert (await audit.run({}, ctx)).ok
        assert not (await audit.run({}, old_ctx)).ok
        sha256 = hashlib.sha256((new / article).read_bytes()).hexdigest()
        request = {"path": article, "metadata_sha256": sha256, "start": 0, "end": 16}
        verified = json.loads((await artifact_quote.run(request, ctx)).stdout)
        assert verified["artifact"]["sha256"] == sha256
        assert verified["reason"] == "exact_version_not_retained_in_bound_store"
        rejected = json.loads((await artifact_quote.run(request, old_ctx)).stdout)
        assert rejected["reason"] == "outside_bound_workspace_scope"
        (editor / "final/channels.md").write_text(f"Source SHA-256 {sha256}\n", encoding="utf-8")
        await runner._finish(channels, editor, TaskResult(files=["final/channels.md"]))
        assert engine.repo.get(channels.id).status == "DONE"
        bytecheck = start(engine, bytecheck)
        reviewer = state.workspaces["fact_checker"]
        runner._materialise_dependencies(bytecheck, reviewer)
        assert sha256 in (reviewer / "final/channels.md").read_text(encoding="utf-8")
        await runner._finish(bytecheck, reviewer, TaskResult(files=[]))
        assert engine.repo.get(bytecheck.id).status == "DONE"


@pytest.mark.asyncio
async def test_unrepaired_workspace_conflict_keeps_child_blocked(team):
    engine, state, root = team
    draft, qa = engine.delegation.apply(root, {"subtasks": [
        assignment("draft", "dev", "app.py"),
        assignment("review", "qa", "report.md", deps=("draft",)),
    ]})
    draft = start(engine, draft)
    producer = state.workspaces["dev"]
    (producer / "app.py").write_text("print('published')\n", encoding="utf-8")
    await engine.runner._finish(draft, producer, TaskResult(files=["app.py"]))
    qa = start(engine, qa)
    target = state.workspaces["qa"] / "app.py"
    target.write_text("print('checked locally')\n", encoding="utf-8")
    await engine.runner.run(qa)
    blocked = engine.repo.get(qa.id)
    assert blocked.status == "BLOCKED"
    assert blocked.blocker["handoff"]["producer"] == draft.id
    assert blocked.blocker["handoff"]["path"] == "app.py"
    assert blocked.blocker["handoff"]["target_sha256"] == hashlib.sha256(
        target.read_bytes()).hexdigest()

    root = start(engine, root)
    payload = {"resume": {"task_id": qa.id, "resolution": "Use the published application."}}
    with pytest.raises(DelegationError, match="workspace conflict.*app.py"):
        engine.delegation.apply(root, payload)
    with pytest.raises(DelegationError, match="workspace conflict.*app.py"):
        engine.delegation.apply(root, {"reasoning": "Use the published application.", "subtasks": [
            assignment("recheck", "qa", "report.md", replaces=qa.id, deps=(draft.id,)),
        ]})
    assert engine.repo.get(qa.id).status == "BLOCKED"
    assert not engine.repo.get(qa.id).recovery_used
    assert engine.repo.get(qa.id).superseded_by is None
    assert target.read_text(encoding="utf-8") == "print('checked locally')\n"
    target.rename(target.with_name("app.saved.py"))
    engine.delegation.apply(root, payload)
    assert not target.exists()
    assert engine.repo.get(qa.id).recovery_used
    qa = start(engine, qa)
    engine.runner._materialise_dependencies(qa, state.workspaces["qa"])
    assert target.read_bytes() == (producer / "app.py").read_bytes()


def test_confirmed_requirements_are_pinned_only_for_selected_roles(team):
    engine, state, root = team
    shared = HumanRequest(task_id=root.id, agent_id="lead", kind="question",
                          summary="Which days can be booked?", project_id=root.project_id,
                          conversation_id=root.conversation_id, role="lead",
                          payload={"share_with_roles": ["dev", "qa"]})
    private = shared.model_copy(update={"id": "private-question", "payload": {}})
    for request, answer in ((shared, "Weekends are closed."), (private, "Private note")):
        engine.repo.record_human_request(root, request)
        engine.repo.record_human_response(root, HumanResponse(request_id=request.id, text=answer))
    dev, qa, release = engine.delegation.apply(root, {"subtasks": [
        assignment("dev", "dev", "app.py"), assignment("qa", "qa", "report.md"),
        assignment("release", "release", "release.md"),
    ]})
    for task in (dev, qa, release):
        role = engine.roles.get(task.project_id, task.role)
        agent = engine.runner._instance(task, role)
        ctx = engine.runner._opening(task, role, agent, {}, [])
        pinned = ctx.messages()[1]["content"]
        assert ("Weekends are closed." in pinned) == (task.id != release.id)
        assert (shared.id in pinned) == (task.id != release.id)
        assert "Private note" not in pinned
        assert "Weekends are closed." not in ctx.messages()[0]["content"]
    dev = start(engine, dev)
    engine.runner._fail(dev.id, "input incomplete")
    engine.scheduler._handle_failure(engine.repo.get(dev.id))
    root = start(engine, root)
    repair, = engine.delegation.apply(root, {"reasoning": "Complete current app", "subtasks": [
        assignment("repair", "dev", "app.py", replaces=dev.id),
    ]})
    role = engine.roles.get(repair.project_id, repair.role)
    agent = engine.runner._instance(repair, role)
    context = engine.runner._opening(repair, role, agent, {}, [])
    assert "Weekends are closed." in context.messages()[1]["content"]
    assert shared.id in context.messages()[1]["content"]


def test_request_preserves_recent_evidence_above_compaction_trigger(team):
    engine, _state, root = team
    engine.compactor.policy = ContextPolicy(
        compact_trigger_tokens=600_000, compact_target_tokens=400_000,
        max_request_tokens=610_000,
    )
    role = engine.roles.get(root.project_id, root.role)
    agent = engine.runner._instance(root, role)
    opening = [{"role": "system", "content": "Current role"},
               {"role": "user", "content": "Confirmed rule: Weekends are closed."}]
    recent = []
    for index in range(4):
        identity = f"test-{index}"
        recent.extend([
            {"role": "assistant", "content": "Checking the current version", "tool_calls": [
                {"id": identity, "type": "function",
                 "function": {"name": "read_file", "arguments": '{"path":"app.py"}'}},
            ]},
            {"role": "tool", "tool_call_id": identity,
             "content": "Current test evidence\n" + "x" * 457_000},
        ])
    tool_bodies = [message["content"] for message in recent if message["role"] == "tool"]
    ctx = AgentContext([*opening, {"role": "assistant", "content": "old" * 20_000}, *recent])

    sent = engine.runner._ensure_request_fits(root, role, agent, ctx, [])

    assert 600_000 < sent < 610_000
    assert ctx.messages()[:2] == opening and ctx.messages()[-8:] == recent
    assert [message["content"] for message in ctx.messages() if message["role"] == "tool"] == (
        tool_bodies
    )
    events = [event for event in engine.trace.query(root.id) if event.name == "compacted"]
    assert len(events) == 1 and events[0].payload["after"] == sent
    assert events[0].payload["target_met"] is False
    with pytest.raises(ContextCapacityError):
        engine.runner._ensure_request_fits(root, role, agent, ctx, [
            {"type": "function", "function": {"name": "read_file", "description": "x" * 30_000}},
        ])
    assert [message["content"] for message in ctx.messages() if message["role"] == "tool"] == (
        tool_bodies
    )


def test_tool_definitions_participate_in_the_full_request_threshold(team):
    engine, _state, root = team
    engine.compactor.policy = ContextPolicy(
        compact_trigger_tokens=600_000, compact_target_tokens=400_000,
        max_request_tokens=610_000,
    )
    role = engine.roles.get(root.project_id, root.role)
    agent = engine.runner._instance(root, role)
    ctx = AgentContext([{"role": "system", "content": "Current role"},
                        {"role": "user", "content": "Current task"}] + [
        {"role": "assistant", "content": "x" * 150_000} for _ in range(12)
    ])
    tools = [{"type": "function", "function": {"name": "read_file", "description": "x" * 25_000}}]
    assert engine.runner._ensure_request_fits(root, role, agent, ctx, []) < 600_000
    assert ctx.compactions == 0
    assert 600_000 < engine.budget.estimate_request(ctx.messages(), tools) < 610_000

    assert engine.runner._ensure_request_fits(root, role, agent, ctx, tools) <= 400_000
    events = [event for event in engine.trace.query(root.id) if event.name == "compacted"]
    assert len(events) == 1 and events[0].payload["trigger"] == "threshold"


@pytest.mark.asyncio
async def test_release_checks_require_declared_script_before_command_runs(team):
    engine, state, root = team
    release_spec = assignment("release", "release", "release/LAUNCH_NOTES.md", deps=("dev",))
    release_spec["acceptance"] = [{
        "kind": "command", "target": "python3 release/check_install.py", "expect": "0",
    }]
    dev, release = engine.delegation.apply(root, {"subtasks": [
        assignment("dev", "dev", "app.py"), release_spec,
    ]})
    dev = start(engine, dev)
    dev_dir = state.workspaces["dev"]
    (dev_dir / "app.py").write_text("print('ready')\n", encoding="utf-8")
    await engine.runner._finish(dev, dev_dir, TaskResult(files=["app.py"]))

    release = start(engine, release)
    release_dir = state.workspaces["release"]
    (release_dir / "release").mkdir()
    notes = "release/LAUNCH_NOTES.md"
    script = "release/check_install.py"
    (release_dir / notes).write_text("Launch notes\n", encoding="utf-8")
    (release_dir / script).write_text(
        "from pathlib import Path\nassert Path('app.py').is_file()\n", encoding="utf-8",
    )
    (release_dir / script).chmod(0o755)
    result = TaskResult(files=[notes])
    agent = engine.runner._instance(release, engine.roles.get(release.project_id, release.role))

    async def preview():
        return await engine.gate.execute(
            ToolCall(id="delivery", name="check_delivery", args=result.model_dump()),
            release, agent, release_dir, handler=engine.runner._check_delivery,
        )

    rejected = await preview()
    assert not rejected.ok and script in rejected.error and "acceptance_files" in rejected.error
    with pytest.raises(InvalidResultFiles, match=r"release/check_install.py.*acceptance_files"):
        await engine.runner._finish(release, release_dir, result)
    assert engine.repo.get(release.id).status == "RUNNING"
    assert not any(event.kind == "acceptance" for event in engine.trace.query(release.id))
    assert not (engine.runner._scratch_root(release_dir) / "acceptance").exists()

    result.acceptance_files = [script]
    preflight = await preview()
    assert preflight.ok
    assert json.loads(preflight.stdout)["acceptance_paths"] == ["app.py", notes, script]
    assert not (engine.runner._scratch_root(release_dir) / "acceptance").exists()
    await engine.runner._finish(release, release_dir, result)
    assert engine.repo.get(release.id).status == "DONE"
    assert [item["path"] for item in engine.repo.published_version(release.id)["files"]] == [notes]
    verdict = next(event.payload for event in engine.trace.query(release.id)
                   if event.name == "verdict")
    assert verdict["checked_execute_bits"][script] == (release_dir / script).stat().st_mode & 0o111


def test_malformed_acceptance_files_are_rejected_instead_of_discarded():
    with pytest.raises(InvalidResultFiles, match="acceptance_files"):
        _coerce_result({"files": ["release.md"], "acceptance_files": "check.py"})


@pytest.mark.parametrize(("kind", "expect", "message"), [
    ("command", "success", "integer process exit code"),
    ("pytest", "ok", "integer process exit code"),
    ("file_contains", "[", "invalid regex"),
])
def test_invalid_acceptance_configuration_is_rejected_at_planning(team, kind, expect, message):
    engine, _, root = team
    spec = assignment("dev", "dev", "app.py")
    spec["acceptance"] = [{"kind": kind, "target": "app.py", "expect": expect}]
    with pytest.raises(DelegationError, match=message):
        engine.delegation.apply(root, {"subtasks": [spec]})
    assert not engine.repo.children(root.id)


@pytest.mark.skipif(os.name == "nt", reason="POSIX executable script")
@pytest.mark.asyncio
async def test_isolated_acceptance_and_publications_preserve_execute_permissions(team):
    engine, state, root = team
    spec = assignment("dev", "dev", "app.sh")
    spec["acceptance"] = [{"kind": "command", "target": "./app.sh", "expect": "0"}]
    dev, release = engine.delegation.apply(root, {"subtasks": [
        spec, assignment("release", "release", "release.md", deps=("dev",)),
    ]})
    dev = start(engine, dev)
    dev_dir = state.workspaces["dev"]
    (dev_dir / "working-notes.txt").write_text("private", encoding="utf-8")
    script = dev_dir / "app.sh"
    script.write_text("#!/bin/sh\ntest ! -e working-notes.txt\n", encoding="utf-8")
    script.chmod(0o751)
    await engine.runner._finish(dev, dev_dir, TaskResult(files=["app.sh"]))
    assert engine.repo.get(dev.id).status == "DONE"
    verdict = next(event.payload for event in engine.trace.query(dev.id)
                   if event.name == "verdict")
    assert Path(verdict["workspace"]) != dev_dir
    assert verdict["checked_execute_bits"] == {"app.sh": 0o111}
    frozen, version = engine.runner._published_source(dev_dir, dev.id)
    release_dir = state.workspaces["release"]
    script.chmod(0o644)
    engine.runner._materialise_dependencies(release, release_dir)
    assert (release_dir / "app.sh").stat().st_mode & 0o111 == 0o111
    (frozen / "app.sh").chmod(0o644)
    with pytest.raises(HandoffError, match=f"{version}.*app.sh.*execute permissions mismatch"):
        engine.runner._materialise_dependencies(release, release_dir)


@pytest.mark.asyncio
@pytest.mark.parametrize(("code", "kind", "expected_error"), [
    ("import time; time.sleep(5)", "execution_timeout", "timeout after 1"),
    ("assert False, 'business requirement'", "check_failed", "exit code 1"),
])
async def test_failed_acceptance_retains_process_error_without_publishing(
    team, code, kind, expected_error
):
    engine, state, root = team
    spec = assignment("dev", "dev", "app.py")
    spec["acceptance"] = [{
        "kind": "command", "target": python_command("-c", code), "expect": "0", "timeout_s": 1,
    }]
    dev, = engine.delegation.apply(root, {"subtasks": [spec]})
    dev = start(engine, dev)
    work = state.workspaces["dev"]
    (work / "app.py").write_text("print(42)\n", encoding="utf-8")
    await engine.runner._finish(dev, work, TaskResult(files=["app.py"]))
    task = engine.repo.get(dev.id)
    assert task.status == "FAILED" and engine.repo.published_version(dev.id) is None
    failure, = json.loads(task.error)
    assert failure["failure_kind"] == kind and expected_error in failure["error"]
    if kind == "check_failed":
        assert "business requirement" in failure["stderr"]


@pytest.mark.asyncio
async def test_command_verdict_distinguishes_http_output_from_process_exit(team):
    engine, state, root = team
    target = python_command("-c", "print(400)")
    for expected in ("400", "0"):
        node = root.model_copy(update={"acceptance": [
            Acceptance(kind="command", target=target, expect=expected),
        ]})
        ok, [check] = await engine.runner._run_acceptance(node, state.workspaces["lead"], None)
        assert ok == (expected == "0")
        assert check["expected_exit_code"] == int(expected)
        assert check["exit_code"] == 0 and check["stdout"].strip() == "400"


@pytest.mark.asyncio
@pytest.mark.parametrize("qa_passes", [True, False])
async def test_renamed_qa_requires_replacement_and_releases_its_waiter(team, qa_passes):
    engine, state, root = team
    dev, qa, release = engine.delegation.apply(root, {"subtasks": [
        assignment("dev", "dev", "app.py"),
        assignment("qa", "qa", "review.md", deps=("dev",)),
        assignment("release", "release", "release.md", deps=("dev", "qa")),
    ]})
    dev = start(engine, dev)
    dev_dir = state.workspaces["dev"]
    (dev_dir / "app.py").write_text("print(42)\n", encoding="utf-8")
    await engine.runner._finish(dev, dev_dir, TaskResult(files=["app.py"]))
    qa = start(engine, qa)
    engine.runner._fail(qa.id, "budget:tokens")
    engine.scheduler._handle_failure(engine.repo.get(qa.id))
    root = start(engine, root)
    renamed = assignment("qa_final_check", "qa", "review.md", deps=(dev.id,))
    waiting = r't1\.release \[PENDING\].*t1\.qa \[DEAD\].*replaces'
    with pytest.raises(DelegationError, match=waiting):
        engine.delegation.apply(root, {"subtasks": [
            assignment("new_release", "release", "release.md", replaces=release.id),
        ], "reasoning": "Try to recover release"})
    with pytest.raises(DelegationError, match=waiting):
        engine.delegation.apply(root, {"resume": {
            "task_id": release.id, "resolution": "Try to resume release",
        }})
    with pytest.raises(DelegationError, match=r't1\.qa \[DEAD\].*t1\.release.*replaces'):
        engine.delegation.apply(root, {"subtasks": [renamed]})
    with pytest.raises(InvalidResultFiles, match="active dependencies are incomplete"):
        await engine.runner._finish(root, state.workspaces["lead"], TaskResult())
    assert not any(event.kind == "acceptance" for event in engine.trace.query(root.id))

    retry, = engine.delegation.apply(root, {
        "reasoning": "Verify the same candidate after QA consumed its budget",
        "subtasks": [dict(renamed, replaces=qa.id)],
    })
    assert engine.repo.get(qa.id).superseded_by == retry.id
    assert engine.repo.get(release.id).deps == [dev.id, retry.id]
    retry = start(engine, retry)
    qa_dir = state.workspaces["qa"]
    receipts = engine.runner._materialise_dependencies(retry, qa_dir)
    path, versions, hint = engine.runner._qa_progress_context(retry, qa_dir, receipts)
    assert "after context compaction" in hint
    check = qa_dir / "verify.py"
    expected = 42 if qa_passes else 99
    check.write_text(f"import subprocess, sys\n"
                     f"assert int(subprocess.check_output([sys.executable, 'app.py'])) "
                     f"== {expected}\n", encoding="utf-8")
    old = qa_dir / "qa" / f"{qa.id}-progress.json"
    old.parent.mkdir()
    earlier = await run_process(python_command("app.py"), qa_dir, 5)
    assert earlier.exit_code == 0 and earlier.stdout.strip() == "42"
    (qa_dir / "earlier-result.txt").write_text(earlier.stdout, encoding="utf-8")
    old.write_text(json.dumps({"input_versions": versions, "checks": [
        {"command": "python app.py", "exit_code": earlier.exit_code,
         "evidence": "earlier-result.txt"},
    ], "pending": []}), encoding="utf-8")
    assert old.relative_to(qa_dir).as_posix() in engine.runner._qa_progress_context(
        retry, qa_dir, receipts
    )[2]
    assert engine.runner._read_qa_progress(qa_dir, str(old.relative_to(qa_dir)),
                                           {dev.id: "other-version"}) is None
    assert path.endswith("-progress.json")
    engine.repo.set_acceptance(retry.id, [
        Acceptance(kind="command", target=python_command("verify.py"), expect="0"),
    ])
    (qa_dir / "review.md").write_text("QA evidence\n", encoding="utf-8")
    await engine.runner._finish(retry, qa_dir,
                                TaskResult(files=["review.md"], acceptance_files=["verify.py"]))
    if not qa_passes:
        engine.scheduler._handle_failure(engine.repo.get(retry.id))
        engine.repo.promote()
        assert engine.repo.get(release.id).status == "PENDING"
        assert not engine._subtree_verdict(root.id)[0]
        return

    release = start(engine, release)
    assert release.status == "RUNNING"
    release_dir = state.workspaces["release"]
    engine.runner._materialise_dependencies(release, release_dir)
    (release_dir / "release.md").write_text("Launch with python app.py\n", encoding="utf-8")
    await engine.runner._finish(release, release_dir, TaskResult(files=["release.md"]))
    assert engine._subtree_verdict(root.id)[0]


def test_pending_recovery_feedback_identifies_indirect_failed_dependency(team):
    engine, _state, root = team
    dev, qa, release = engine.delegation.apply(root, {"subtasks": [
        assignment("dev", "dev", "app.py"),
        assignment("qa", "qa", "review.md", deps=("dev",)),
        assignment("release", "release", "release.md", deps=("qa",)),
    ]})
    dev = start(engine, dev)
    engine.runner._fail(dev.id, "budget:tokens")
    engine.scheduler._handle_failure(engine.repo.get(dev.id))
    root = start(engine, root)
    assert engine.repo.get(qa.id).status == "PENDING"
    with pytest.raises(DelegationError, match=r'release \[PENDING\].*qa \[PENDING\].*'
                                            r'dev \[DEAD\].*replaces: "t1.dev"'):
        engine.delegation.apply(root, {"resume": {
            "task_id": release.id, "resolution": "Recover the waiting release",
        }})


@pytest.mark.asyncio
@pytest.mark.parametrize(("team", "outcome"), [
    (False, "pass"), (False, "fail"), (False, "already_checked"), (True, "pass"),
], indirect=["team"])
async def test_replacement_updates_nested_waiters_and_keeps_old_acceptance_scoped(team, outcome):
    engine, state, root = team
    repo = engine.repo
    policy = state.context.input_policy
    dev, qa, prepare = engine.delegation.apply(root, {"subtasks": [
        dict(assignment("dev", "dev", "app.py"), inputs=[]),
        dict(assignment("qa", "qa", "review.md", deps=("dev",)),
             inputs=[{"producer": "dev", "path": "app.py"}]),
        dict(assignment("prepare", "release", "release.md"), inputs=[]),
    ]})
    dev = start(engine, dev)
    source = state.workspaces["dev"] / "app.py"
    source.write_text("print(42)\n", encoding="utf-8")
    await engine.runner._finish(dev, source.parent, TaskResult(files=["app.py"]))
    qa = start(engine, qa)
    qa_dir = state.workspaces["qa"]
    state.context.validate_inputs(qa, qa_dir)
    engine.runner._materialise_dependencies(qa, qa_dir)
    qa_role = engine.roles.get(qa.project_id, qa.role)
    if policy:
        policy.verify_received(qa, qa_role)
        schema = engine.tools.get("submit_plan").params_schema
        subtask_schema = schema["properties"]["subtasks"]["items"]
        producer = subtask_schema["properties"]["inputs"]["items"]["properties"]["producer"]
        assert re.fullmatch(producer["pattern"], dev.id)
    leaf, = engine.delegation.apply(qa, {"subtasks": [
        dict(assignment("install_check", "release", "install.md", deps=(dev.id,)),
             inputs=[{"producer": dev.id, "path": "app.py"}]),
    ]})
    leaf_dir = state.workspaces["release"]
    if outcome == "already_checked":
        leaf = start(engine, leaf)
        engine.runner._materialise_dependencies(leaf, leaf_dir)
        (leaf_dir / "install.md").write_text("Old version checked\n", encoding="utf-8")
        await engine.runner._finish(leaf, leaf_dir, TaskResult(files=["install.md"]))

    prepare = start(engine, prepare)
    engine.runner._fail(prepare.id, "release preparation found an upstream defect")
    engine.scheduler._handle_failure(repo.get(prepare.id))
    root = start(engine, root)
    fix = dict(assignment("fix", "dev", "app.py", replaces=dev.id), inputs=[])
    fix["acceptance"] = [{"kind": "file_contains", "target": "app.py", "expect": r"print\(43\)"}]
    repair = {"reasoning": "Repair the defect found during release preparation", "subtasks": [fix]}
    if outcome == "already_checked":
        with pytest.raises(DelegationError, match=r'install_check \[DONE\].*t1\.qa'):
            engine.delegation.apply(root, repair)
        assert repo.get(dev.id).superseded_by is None
        assert repo.get(leaf.id).deps == [dev.id]
        qa = start(engine, qa)
        repo.set_acceptance(qa.id, [
            Acceptance(kind="command", target=python_command("app.py"), expect="0"),
        ])
        qa = repo.get(qa.id)
        (qa_dir / "review.md").write_text("Previous candidate reviewed\n", encoding="utf-8")
        await engine.runner._finish(qa, qa_dir, TaskResult(files=["review.md"]))
        assert repo.get(qa.id).status == "DONE"
        fresh_dev, fresh_qa = engine.delegation.apply(root, {
            "reasoning": repair["reasoning"],
            "subtasks": [fix, assignment("new_qa", "qa", "review.md",
                                          deps=("fix",), replaces=qa.id)],
        })
        assert repo.get(fresh_qa.id).deps == [fresh_dev.id]
        assert repo.get(leaf.id).status == "DONE" and repo.get(leaf.id).deps == [dev.id]
        assert leaf.id not in {node.id for node in repo.active_descendants(root.id)}
        assert not engine._subtree_verdict(root.id)[0]
        return

    assert repo.get(leaf.id).status == "READY"
    replacement, = engine.delegation.apply(root, repair)
    repo.promote()
    assert repo.get(qa.id).deps == [replacement.id, leaf.id]
    assert repo.get(leaf.id).deps == [replacement.id]
    assert repo.get(leaf.id).status == "PENDING"
    replacement = start(engine, replacement)
    if outcome == "fail":
        await engine.runner._finish(replacement, source.parent, TaskResult(files=["app.py"]))
        assert repo.get(replacement.id).status == "FAILED"
        engine.scheduler._handle_failure(repo.get(replacement.id))
        repo.promote()
        assert repo.get(replacement.id).status == "DEAD"
        assert repo.get(leaf.id).status in {"PENDING", "DEAD"}
        assert not engine._subtree_verdict(root.id)[0]
        result = _task_record(engine, root, 0, "task_1")
        failed = next(node for node in result["nodes"] if node["id"] == replacement.id)
        assert failed["exit_reason"] == "node_failure_requires_repair"
        assert failed["budget"]["max_tokens"] == 12_000_000
        assert failed["llm"]["calls"] == failed["llm"]["budget_tokens_used"] == 0
        return

    revised = b"print(43)\n"
    source.write_bytes(revised)
    await engine.runner._finish(replacement, source.parent, TaskResult(files=["app.py"]))
    publication = repo.published_version(replacement.id)
    leaf = start(engine, leaf)
    state.context.validate_inputs(leaf, leaf_dir)
    receipt = engine.runner._materialise_dependencies(leaf, leaf_dir)
    if policy:
        policy.verify_received(leaf, engine.roles.get(leaf.project_id, leaf.role))
        admission = next(event for event in engine.trace.query(leaf.id)
                         if event.name == "declared_inputs_received")
        assert admission.payload["observed"][0]["source_id"] == replacement.id
    assert receipt[replacement.id]["version"] == publication["version"]
    assert (leaf_dir / "app.py").read_bytes() == revised
    assert publication["files"][0]["sha256"] == hashlib.sha256(revised).hexdigest()
    (leaf_dir / "install.md").write_text("New version checked\n", encoding="utf-8")
    await engine.runner._finish(leaf, leaf_dir, TaskResult(files=["install.md"]))
    qa = start(engine, qa)
    state.context.validate_inputs(qa, qa_dir)
    engine.runner._materialise_dependencies(qa, qa_dir)
    if policy:
        policy.verify_received(qa, qa_role)
        admissions = [event for event in engine.trace.query(qa.id)
                      if event.name == "declared_inputs_received"]
        assert [event.payload["observed"][0]["source_id"] for event in admissions] == [
            dev.id, replacement.id,
        ]
    assert (qa_dir / "app.py").read_bytes() == revised


@pytest.mark.asyncio
async def test_published_bytes_drive_same_and_cross_role_acceptance(team):
    engine, state, root = team
    dev, followup, qa = engine.delegation.apply(root, {"subtasks": [
        assignment("core", "dev", "dashboard.py"),
        assignment("ui", "dev", "dashboard.py", deps=("core",)),
        assignment("qa", "qa", "review.md", deps=("core",)),
    ]})
    dev = start(engine, dev)
    original = b"def usage(minutes):\n    return minutes / 600\n"
    product = state.workspaces["dev"] / "dashboard.py"
    product.write_bytes(original)
    await engine.runner._finish(dev, product.parent, TaskResult(files=["dashboard.py"]))
    version = engine.repo.published_version(dev.id)["version"]

    product.write_text("raise RuntimeError('working copy changed')\n", encoding="utf-8")
    receipts = engine.runner._materialise_dependencies(followup, product.parent)
    assert receipts[dev.id]["version"] == version
    assert product.read_bytes() == original

    review_dir = state.workspaces["qa"]
    panel = review_dir / "dashboard.py"
    panel.write_text("an unrelated draft", encoding="utf-8")
    with pytest.raises(HandoffError, match=f"{version}.*workspace conflict.*dashboard.py"):
        engine.runner._materialise_dependencies(qa, review_dir)
    panel.unlink()
    engine.runner._materialise_dependencies(qa, review_dir)
    checked, isolated = engine.runner._prepare_acceptance_root(qa, review_dir, TaskResult())
    assert isolated and (checked / "dashboard.py").read_bytes() == original

    frozen, _ = engine.runner._published_source(product.parent, dev.id)
    broken = frozen / "dashboard.py"
    for damaged in (b"changed", None):
        if damaged is None:
            broken.unlink()
        else:
            broken.write_bytes(damaged)
        with pytest.raises(HandoffError, match=f"{version}.*dashboard.py"):
            await engine.runner._finish(qa, review_dir, TaskResult())
    assert not any(event.kind == "acceptance" for event in engine.trace.query(qa.id))


@pytest.mark.asyncio
async def test_blocker_wakes_lead_while_independent_work_continues(team):
    engine, state, root = team
    dev, release = engine.delegation.apply(root, {"subtasks": [
        assignment("core", "dev", "dashboard.py"),
        assignment("prepare", "release", "release.md"),
    ]})
    dev = start(engine, dev)
    start(engine, release)
    (state.workspaces["dev"] / "draft.py").write_text("value = 1\n", encoding="utf-8")
    agent = engine.runner._instance(dev, engine.roles.get(dev.project_id, dev.role))
    blocker = dict(reason="opening hours unknown", required_input="confirmed opening hours",
                   progress="draft saved", evidence_refs=["draft.py"])
    await engine.runner._report_blocked(dev, agent, blocker)
    assert engine.repo.get(dev.id).status == "BLOCKED"
    engine.repo.promote()
    assert engine.repo.get(root.id).status == "READY"
    assert engine.repo.get(release.id).status == "RUNNING"
    lead = start(engine, root)
    reports = engine.runner._dep_reports(lead)
    prompt = state.context.build(lead, engine.roles.get(lead.project_id, lead.role), reports)
    assert "opening hours unknown" in prompt.messages()[1]["content"]
    helper, = engine.delegation.apply(lead, {"subtasks": [
        assignment("rules", "qa", "rules.md"),
    ]})
    helper = start(engine, helper)
    (state.workspaces["qa"] / "rules.md").write_text("08:00 to 18:00", encoding="utf-8")
    await engine.runner._finish(helper, state.workspaces["qa"], TaskResult(files=["rules.md"]))
    lead = start(engine, lead)
    assert engine.repo.event_log(root.id)[-2]["reason"] == "new_handoff_for_blocker"
    engine.delegation.apply(lead, {"resume": {
        "task_id": dev.id, "resolution": "08:00 to 18:00", "deps": [helper.id],
    }})
    dev = start(engine, dev)
    assert dev.recovery_used
    engine.runner._materialise_dependencies(dev, state.workspaces["dev"])
    assert (state.workspaces["dev"] / "draft.py").is_file()
    assert (state.workspaces["dev"] / "rules.md").read_text() == "08:00 to 18:00"
    context = state.context.build(dev, engine.roles.get(dev.project_id, dev.role))
    assert "08:00 to 18:00" in context.messages()[0]["content"]
    await engine.runner._report_blocked(dev, agent, blocker)
    engine.scheduler._handle_failure(engine.repo.get(dev.id))
    assert engine.repo.get(dev.id).status == "DEAD"
    reports = engine.bus.history(Scope(kind="dm", project_id=lead.project_id,
                                       conversation_id=lead.conversation_id,
                                       members=["dev", "lead"]))
    assert sum(message.kind == "report" for message in reports) == 1


@pytest.mark.asyncio
async def test_replacement_and_executable_qa_bind_the_final_version(team):
    engine, state, root = team
    with pytest.raises(InvalidResultFiles, match="two specialist roles"):
        await engine.runner._finish(root, state.workspaces["lead"], TaskResult())
    first, qa, release = engine.delegation.apply(root, {"subtasks": [
        assignment("core", "dev", "app.py"),
        assignment("qa", "qa", "review.md", deps=("core",)),
        assignment("prepare", "release", "release.md"),
    ]})
    first = start(engine, first)
    await engine.runner._finish(first, state.workspaces["dev"], TaskResult())
    engine.scheduler._handle_failure(engine.repo.get(first.id))
    release = start(engine, release)
    (state.workspaces["release"] / "release.md").write_text("Run python app.py\n")
    await engine.runner._finish(release, state.workspaces["release"],
                                TaskResult(files=["release.md"]))
    root = start(engine, root)
    fixed, = engine.delegation.apply(root, {"reasoning": "correct output paths", "subtasks": [
        assignment("fix", "dev", "app.py", replaces=first.id),
    ]})
    assert engine.repo.get(first.id).superseded_by == fixed.id
    assert engine.repo.get(qa.id).deps == [fixed.id]
    fixed = start(engine, fixed)
    (state.workspaces["dev"] / "app.py").write_text("print(42)\n")
    await engine.runner._finish(fixed, state.workspaces["dev"], TaskResult(files=["app.py"]))

    qa = start(engine, qa)
    review_dir = state.workspaces["qa"]
    engine.runner._materialise_dependencies(qa, review_dir)
    (review_dir / "review.md").write_text("Validated the expected application output.\n")
    (review_dir / "verify.py").write_text(
        "import subprocess\nimport sys\n"
        "assert subprocess.check_output([sys.executable, 'app.py']).strip() == b'42'\n"
    )
    engine.repo.set_acceptance(qa.id, [
        Acceptance(kind="command", target=python_command("verify.py"), expect="0"),
    ])
    await engine.runner._finish(qa, review_dir,
                                TaskResult(files=["review.md"], acceptance_files=["verify.py"]))
    root = start(engine, root)
    target = state.workspaces["lead"]
    engine.runner._materialise_dependencies(root, target)
    result = TaskResult(files=["app.py", "release.md"])
    (target / "app.py").write_text("print(0)\n")
    with pytest.raises(InvalidResultFiles, match="conflicts"):
        await engine.runner._finish(root, target, result)
    (target / "app.py").write_text("print(42)\n")
    (target / "untested.py").write_text("print(99)\n")
    version = engine.repo.published_version(fixed.id)["version"]
    candidate = re.escape(f"{fixed.id}/{version}")
    message = rf"final product bytes.*untested\.py.*{candidate}.*acceptance_files"
    with pytest.raises(InvalidResultFiles, match=message):
        await engine.runner._finish(
            root, target, TaskResult(files=["app.py", "release.md", "untested.py"])
        )
    await engine.runner._finish(root, target, result)
    assert engine.repo.get(root.id).status == "DONE"
    assert engine._subtree_verdict(root.id)[0]
    assert engine.repo.get(first.id).status == "DEAD"
    assert [item for item in engine.repo.children(root.id) if item.role == "release"] == [
        engine.repo.get(release.id),
    ]
    new_root = submit_teacher_task(engine, state.context.scenario, state.context.scenario.tasks[1],
                                   Budget(), previous_root=root)
    assert new_root.deps == [root.id]
    new_root = start(engine, new_root)
    next_dev, next_qa, next_release = engine.delegation.apply(new_root, {"subtasks": [
        assignment("dashboard", "dev", "app.py"),
        assignment("qa", "qa", "review.md", deps=("dashboard",)),
        assignment("release", "release", "release.md", deps=(root.id, "dashboard", "qa")),
    ]})
    next_dev = start(engine, next_dev)
    dev_dir = state.workspaces["dev"]
    draft = b"print(43)\n"
    (dev_dir / "app.py").write_bytes(draft)
    result_args = {"files": ["app.py"]}
    agent = engine.runner._instance(next_dev, engine.roles.get(next_dev.project_id, "dev"))
    preview = await engine.gate.execute(
        ToolCall(id="dashboard-preflight", name="check_delivery", args=result_args),
        next_dev, agent, dev_dir, handler=engine.runner._check_delivery,
    )
    assert not preview.ok
    issue = json.loads(preview.stdout)
    assert issue["kind"] == "missing_base_dependency"
    assert issue["base_task"] == root.id and issue["paths"] == ["app.py"]
    assert engine.repo.get(next_dev.id).status == "RUNNING"
    assert await engine.runner._submit_result(next_dev, agent, dev_dir, result_args) is None
    assert engine.repo.get(next_dev.id).status == "BLOCKED"
    assert engine.repo.published_version(next_dev.id) is None
    assert engine.repo.get(next_qa.id).status == "PENDING"

    new_root = start(engine, new_root)
    engine.delegation.apply(new_root, {"resume": {
        "task_id": next_dev.id, "resolution": "Use the accepted previous version.",
        "deps": [root.id],
    }})
    next_dev = start(engine, next_dev)
    inherited = engine.runner._materialise_dependencies(next_dev, dev_dir)
    assert inherited[root.id]["version"] == engine.repo.published_version(root.id)["version"]
    assert (dev_dir / "app.py").read_text() == "print(42)\n"
    saved = inherited[root.id]["saved_drafts"]["app.py"]
    assert (dev_dir / saved).read_bytes() == draft
    (dev_dir / "app.py").write_bytes((dev_dir / saved).read_bytes())
    await engine.runner._finish(next_dev, dev_dir, TaskResult(files=["app.py"]))
    next_qa = start(engine, next_qa)
    engine.runner._materialise_dependencies(next_qa, review_dir)
    assert (review_dir / "app.py").read_text() == "print(43)\n"
    check = review_dir / "verify.py"
    check.write_text(check.read_text().replace("42", "43"))
    engine.repo.set_acceptance(next_qa.id, [
        Acceptance(kind="command", target=python_command("verify.py"), expect="0"),
    ])
    await engine.runner._finish(next_qa, review_dir,
                                TaskResult(files=["review.md"], acceptance_files=["verify.py"]))
    next_release = start(engine, next_release)
    release_dir = state.workspaces["release"]
    deliveries = engine.runner._materialise_dependencies(next_release, release_dir)
    release_role = engine.roles.get(next_release.project_id, "release")
    release_agent = engine.runner._instance(next_release, release_role)
    opening = engine.runner._opening(next_release, release_role, release_agent, deliveries, [])
    assert "complete draft" in opening.messages()[0]["content"]
    brief = opening.messages()[1]["content"]
    assert "## Release verification evidence" in brief
    assert f"{next_dev.id}/{deliveries[next_dev.id]['version']}" in brief
    assert hashlib.sha256(draft).hexdigest() in brief
    assert "review.md" in brief and "exit_code=0" in brief
    (release_dir / "release.md").write_text("Run python app.py for the dashboard.\n")
    await engine.runner._finish(next_release, release_dir, TaskResult(files=["release.md"]))
    new_root = start(engine, new_root)
    engine.runner._materialise_dependencies(new_root, target)
    assert (target / "app.py").read_text() == "print(43)\n"
    await engine.runner._finish(new_root, target, result)
    assert engine.repo.get(new_root.id).status == "DONE"


@pytest.mark.asyncio
async def test_root_conflict_feedback_names_both_publications_and_dependents(team):
    engine, state, root = team
    first, second, review = engine.delegation.apply(root, {"subtasks": [
        assignment("first", "dev", "app.py"),
        assignment("second", "dev", "app.py"),
        assignment("review", "release", "review.md", deps=("second",)),
    ]})
    work = state.workspaces["dev"]
    for index, node in enumerate((first, second)):
        node = start(engine, node)
        (work / "app.py").write_text(f"print({index})\n")
        await engine.runner._finish(node, work, TaskResult(files=["app.py"]))
    review = start(engine, review)
    release_dir = state.workspaces["release"]
    (release_dir / "review.md").write_text("Installation notes.\n")
    await engine.runner._finish(review, release_dir, TaskResult(files=["review.md"]))
    root = start(engine, root)
    lead_dir = state.workspaces["lead"]
    (lead_dir / "app.py").write_text("print(1)\n")
    agent = engine.runner._instance(root, engine.roles.get(root.project_id, "lead"))
    rejected = await engine.runner._submit_result(root, agent, lead_dir, {"files": ["app.py"]})
    assert not rejected.ok
    issue = json.loads(rejected.stdout)
    assert issue["kind"] == "conflicting_input"
    assert issue["path"] == "app.py"
    assert issue["publishers"] == {
        node.id: engine.repo.published_version(node.id)["version"] for node in (first, second)
    }
    assert issue["affected_tasks"] == [review.id]
    assert engine.repo.get(root.id).status == "RUNNING"
    assert engine.repo.published_version(root.id) is None
    fixed, recheck = engine.delegation.apply(root, {
        "reasoning": "Use the first publication as the base for the revised application.",
        "subtasks": [
            assignment("fixed", "dev", "app.py", deps=(first.id,), replaces=second.id),
            assignment("recheck", "release", "review.md", deps=("fixed",),
                       replaces=review.id),
        ],
    })
    updated = engine.repo.get(root.id)
    assert updated.deps == [first.id, fixed.id, recheck.id]
    assert engine.repo.get(second.id).superseded_by == fixed.id
    assert engine.repo.get(review.id).superseded_by == recheck.id
    assert engine.repo.published_version(second.id)["version"] == issue["publishers"][second.id]
    fixed = start(engine, fixed)
    fixed = engine.runner._prepare_replacement(fixed, work)
    draft = work / fixed.blocker["saved_drafts"]["app.py"]
    engine.runner._materialise_dependencies(fixed, work)
    assert draft.read_bytes() == b"print(1)\n"
    assert (work / "app.py").read_bytes() == b"print(0)\n"


@pytest.mark.asyncio
async def test_release_evidence_uses_only_effective_candidate_files(team):
    engine, state, root = team
    qa_spec = assignment("old_check", "qa", "review.md", deps=("old",))
    qa_spec["acceptance"] = [{
        "kind": "command",
        "target": python_command("-c", "from pathlib import Path; "
                                 "assert Path('app.py').read_text().strip() == 'print(1)'"),
        "expect": "0",
    }]
    old, new, qa, release = engine.delegation.apply(root, {"subtasks": [
        assignment("old", "dev", "app.py"),
        assignment("new", "dev", "app.py", deps=("old",)),
        qa_spec,
        assignment("release", "release", "notes.md", deps=("old", "new", "old_check")),
    ]})
    dev_dir = state.workspaces["dev"]
    old = start(engine, old)
    (dev_dir / "app.py").write_text("print(1)\n")
    await engine.runner._finish(old, dev_dir, TaskResult(files=["app.py"]))
    new = start(engine, new)
    engine.runner._materialise_dependencies(new, dev_dir)
    (dev_dir / "app.py").write_text("print(2)\n")
    await engine.runner._finish(new, dev_dir, TaskResult(files=["app.py"]))
    qa = start(engine, qa)
    qa_dir = state.workspaces["qa"]
    (qa_dir / "review.md").write_text("Checked the initial application.\n")
    await engine.runner._finish(qa, qa_dir, TaskResult(files=["review.md"]))
    assert engine.repo.get(qa.id).status == "DONE"
    release = start(engine, release)
    release_dir = state.workspaces["release"]
    deliveries = engine.runner._materialise_dependencies(release, release_dir)
    deps = engine.runner._dep_reports(release, deliveries)
    brief = state.context._release_evidence(deps)
    assert f"{old.id}/{deliveries[old.id]['version']}" not in brief
    assert f"{new.id}/{deliveries[new.id]['version']}" in brief
    assert "Same-version QA evidence is pending" in brief
    assert "review.md" not in brief


@pytest.mark.skipif(not os.getenv("MOUMOU_HISTORICAL_LINEAGE"),
                    reason="historical evaluation publications are local")
@pytest.mark.parametrize("team,nested", [(False, False), (True, False), (False, True)],
                         indirect=["team"])
@pytest.mark.asyncio
async def test_historical_dashboard_lineage_reaches_root_acceptance(team, nested):
    engine, state, root = team
    history = Path(os.environ["MOUMOU_HISTORICAL_LINEAGE"])
    runner, repo = engine.runner, engine.repo
    lead_dir = state.workspaces["lead"]
    baseline = history / "lead/published/dbf84c40cdb6e2c1"
    base_files = sorted(path.relative_to(baseline).as_posix()
                        for path in baseline.rglob("*") if path.is_file())
    shutil.copytree(baseline, lead_dir, dirs_exist_ok=True)
    version = runner._publish_version(root, lead_dir, base_files)
    assert version == baseline.name
    repo.set_artifacts(root.id, base_files)
    repo.set_result(root.id, TaskResult(files=base_files))
    repo.transition(root.id, "DONE", "historical_accepted_snapshot")

    app = "app/room_booking.py"
    script = "tests/qa_dashboard_suite.py"
    report = "DASHBOARD_QA_REPORT.md"
    t2 = start(engine, submit_teacher_task(
        engine, state.context.scenario, state.context.scenario.tasks[1],
        Budget(), previous_root=root.id,
    ))
    runner._materialise_dependencies(t2, lead_dir)
    strict = state.context.input_policy is not None
    qa_spec = assignment("dashboard_qa", "qa", report, deps=() if nested else ("dashboard",))
    qa_spec["acceptance"] = [{"kind": "command", "target": python_command(script), "expect": "0"}]
    dev_spec = {**assignment("dashboard", "dev", app), "inputs": []}
    if strict:
        dev_spec["deps"] = ["prepare"]
        dev_spec["inputs"] = [{"producer": "prepare", "path": "plan.md"}]
        prep_spec = {**assignment("prepare", "release", "plan.md"), "inputs": []}
        prep, dev, qa = engine.delegation.apply(t2, {"subtasks": [
            prep_spec, dev_spec,
            {**qa_spec, "inputs": [{"producer": "dashboard", "path": app}]},
        ]})
        prep = start(engine, prep)
        prep_dir = state.workspaces["release"]
        (prep_dir / "plan.md").write_text("Initial installation plan.\n")
        await runner._finish(prep, prep_dir, TaskResult(files=["plan.md"]))
    elif nested:
        qa, = engine.delegation.apply(t2, {"subtasks": [qa_spec]})
        qa = start(engine, qa)
        dev, = engine.delegation.apply(qa, {"subtasks": [dev_spec]})
        assert root.id not in repo.get(qa.id).deps
    else:
        dev, qa = engine.delegation.apply(t2, {"subtasks": [dev_spec, qa_spec]})
    dev = start(engine, dev)
    dev_dir = state.workspaces["dev"]
    candidate = history / "dev/published/6964ec2a089b1e6b"
    product = sorted(path.relative_to(candidate).as_posix()
                     for path in candidate.rglob("*") if path.is_file())
    shutil.copytree(candidate, dev_dir, dirs_exist_ok=True)
    args = {"files": product}
    dev_role = engine.roles.get(dev.project_id, dev.role)
    agent = runner._instance(dev, dev_role)
    state.context.validate_inputs(dev, dev_dir)
    admitted = runner._materialise_dependencies(dev, dev_dir)
    runner._opening(dev, dev_role, agent, admitted, [])
    if strict:
        (dev_dir / "plan.md").write_text("Saved installation draft.\n")
    await runner._submit_result(dev, agent, dev_dir, args)
    assert repo.get(dev.id).status == "BLOCKED"
    assert repo.published_version(dev.id) is None
    parent = start(engine, qa if nested else t2)
    engine.delegation.apply(parent, {"resume": {
        "task_id": dev.id, "resolution": "Admit the actual accepted booking publication.",
        "deps": [root.id],
    }})
    dev = start(engine, dev)
    state.context.validate_inputs(dev, dev_dir)
    imports = runner._materialise_dependencies(dev, dev_dir)
    runner._opening(dev, dev_role, agent, imports, [])
    assert (dev_dir / app).read_bytes() == (baseline / app).read_bytes()
    if strict:
        assert (dev_dir / "plan.md").read_text() == "Initial installation plan.\n"
    for path, draft in imports[root.id]["saved_drafts"].items():
        shutil.copy2(dev_dir / draft, dev_dir / path)
    if strict:
        assert (dev_dir / "plan.md").read_text() == "Saved installation draft.\n"
    await runner._submit_result(dev, agent, dev_dir, args)
    assert repo.published_version(dev.id)["version"] == candidate.name

    qa = start(engine, qa)
    qa_dir = state.workspaces["qa"]
    qa_publication = history / "qa/published/ce37f2d7c1590ace"
    (qa_dir / script).parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(qa_publication / script, qa_dir / script)
    shutil.copy2(qa_publication / report, qa_dir / report)
    state.context.validate_inputs(qa, qa_dir)
    receipts = runner._materialise_dependencies(qa, qa_dir)
    qa_role = engine.roles.get(qa.project_id, qa.role)
    runner._opening(qa, qa_role, runner._instance(qa, qa_role), receipts, [])
    qa_result = TaskResult(files=[report, *product] if nested else [report],
                           acceptance_files=[script])
    await runner._finish(qa, qa_dir, qa_result)
    assert repo.get(qa.id).status == "DONE", repo.get(qa.id).error

    t2 = start(engine, t2)
    runner._materialise_dependencies(t2, lead_dir)
    assert (lead_dir / app).read_bytes() == (candidate / app).read_bytes()
    await runner._finish(t2, lead_dir, TaskResult(files=product))
    assert repo.get(t2.id).status == "DONE"
    assert engine._subtree_verdict(t2.id)[0]


@pytest.mark.skipif(not os.getenv("MOUMOU_HISTORICAL_SNAPSHOT"),
                    reason="historical evaluation artifact is local")
def test_historical_dashboard_publication_is_imported(team):
    engine, state, root = team
    snapshot = Path(os.environ["MOUMOU_HISTORICAL_SNAPSHOT"]).resolve(strict=True)
    dev, qa = engine.delegation.apply(root, {"subtasks": [
        assignment("dashboard", "dev", "roombook/dashboard.py"),
        assignment("qa", "qa", "review.md", deps=("dashboard",)),
    ]})
    dev = start(engine, dev)
    destination = engine.runner._scratch_root(state.workspaces["dev"]) / "published" / snapshot.name
    shutil.copytree(snapshot, destination)
    paths = sorted(path.relative_to(destination).as_posix()
                   for path in destination.rglob("*") if path.is_file())
    engine.repo.publish_version(dev.id, snapshot.name, [
        {"path": path, "bytes": (destination / path).stat().st_size,
         "sha256": hashlib.sha256((destination / path).read_bytes()).hexdigest()}
        for path in paths
    ])
    engine.repo.set_artifacts(dev.id, paths)
    engine.repo.transition(dev.id, "DONE", "historical_publication_loaded")
    qa = start(engine, qa)
    engine.runner._materialise_dependencies(qa, state.workspaces["qa"])
    actual = state.workspaces["qa"] / "roombook/dashboard.py"
    assert actual.read_bytes() == (snapshot / "roombook/dashboard.py").read_bytes()
