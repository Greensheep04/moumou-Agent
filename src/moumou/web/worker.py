import argparse
import asyncio
import json
import os
from pathlib import Path

from moumou.adapters.llm import DeepSeekClient
from moumou.config import LLM_PROFILES, LLMSettings, normalize_reasoning_effort
from moumou.contracts import Budget, HumanRequest
from moumou.eval.artifacts import atomic_json, utc_now
from moumou.eval.human import FileHuman, RecordingLLM
from moumou.eval.session_evidence import capture_artifact_snapshot, sanitize_evidence
from moumou.orchestrator import Engine, Settings
from moumou.orchestrator.timing import ExecutionClock
from moumou.sandbox.workspace import runtime_environment_summary, workspace_sandbox_available
from moumou.tools import ToolRegistry, default_tools
from moumou.tools.filesystem import DeleteFileTool
from moumou.tools.search import WebSearchTool
from moumou.web import KEY_NAMES, runtime_config

SCENARIO = "scenario_1"
PHASE = "task_1"


async def run_until_stopped(root: Path, env_file: Path, approval_mode: str) -> None:
    execution = asyncio.create_task(execute(root, env_file, approval_mode))
    try:
        while not execution.done():
            await asyncio.wait({execution}, timeout=0.2)
            if not execution.done() and (root / ".stop").is_file():
                execution.cancel()
                break
        await execution
    finally:
        if not execution.done():
            execution.cancel()
            await asyncio.gather(execution, return_exceptions=True)


async def execute(root: Path, env_file: Path, approval_mode: str) -> None:
    manifest_file = root / "test.json"
    manifest = json.loads(manifest_file.read_text(encoding="utf-8"))
    entry = manifest["scenarios"][0]
    scenario = root / SCENARIO
    secrets = ()
    status = "error"
    try:
        if (root / ".stop").is_file():
            raise asyncio.CancelledError
        profile = LLMSettings.public_from_env(dotenv=env_file)
        limits = LLM_PROFILES[profile.profile]
        values = runtime_config(env_file)
        key_name = next((name for name in limits.api_key_env if values[name]), "")
        profile = profile.model_copy(update={"api_key": values.get(key_name, "")})
        secrets = tuple(values[name] for name in KEY_NAMES if values[name])
        profile.require_key()
        for name in KEY_NAMES:
            os.environ.pop(name, None)
        search = WebSearchTool(provider=values["MOUMOU_SEARCH_PROVIDER"] or "tavily")
        search.api_key = values[search.key_env]
        deletion = DeleteFileTool(protected_paths=(root.parent, env_file))
        tools = ToolRegistry()
        replacements = {"web_search": search, "delete_file": deletion}
        tools.register_all(*(replacements.get(tool.name, tool) for tool in default_tools()))
        policy = {
            "compact_trigger_tokens": 600_000,
            "compact_target_tokens": 400_000,
            "max_request_tokens": 610_000,
            "max_tool_result_chars": 8_192,
        } if profile.profile == "deepseek" else {}
        bounded = approval_mode != "manual" and workspace_sandbox_available()
        if approval_mode == "workspace" and not bounded:
            raise RuntimeError("无法启用工作区沙箱。请从本机 Terminal 启动网页服务。")
        manifest["approval_mode"] = "workspace" if bounded else "manual"
        manifest["model"] = profile.model
        requested_effort = manifest.get("reasoning_effort")
        reasoning_effort = (
            normalize_reasoning_effort(requested_effort)
            if requested_effort is not None
            else profile.reasoning_effort
        )
        manifest["reasoning_effort"] = reasoning_effort
        dialogue = scenario / "dialogue.jsonl"
        human = FileHuman(
            scenario / "human", secrets=secrets, transcript_path=dialogue, retry_invalid=True,
        )
        human.set_phase(PHASE)
        llm = RecordingLLM(DeepSeekClient(
            api_key=profile.api_key, model=profile.model,
            base_url=profile.base_url, timeout_s=profile.timeout_s,
            max_retries=4 if profile.profile == "deepseek" else 2,
            reasoning_effort=reasoning_effort,
            stream=(profile.profile == "deepseek"),
        ), dialogue, secrets=secrets)
        llm.set_phase(PHASE)
        try:
            with Engine(
                llm, human=human, tools=tools,
                settings=Settings(
                    root=scenario, project_id=SCENARIO, conversation_id="web",
                    workspace_execution_root=root.parent if bounded else None,
                    approval={"git_commit": not bounded, "fs_delete": not bounded},
                    execution_progress_enabled=True,
                    role_review_enabled=False, context_window=limits.context_window,
                    max_output_tokens=limits.max_output_tokens, opening_budget_tokens=96_000,
                    **policy,
                ),
            ) as engine:
                engine.background_reflection = True
                engine.gate.record_tool_starts = True
                engine.runner.scenario_clock = ExecutionClock("scenario", 1800)
                human.waiting = engine.runner.wait_for_human
                max_revisions = 2
                revisions_used = 0
                revision_history: list[dict] = []
                current_goal = entry["goal"]
                prev_root_id: str | None = None
                while True:
                    node = engine.submit(
                        current_goal,
                        budget=Budget(max_steps=80),
                        deps=[prev_root_id] if prev_root_id else None,
                    )
                    lead = engine.roles.get(SCENARIO, node.role)
                    if lead is not None and runtime_environment_summary() not in lead.description:
                        engine.roles.revise(
                            SCENARIO, lead.name,
                            lead.description + "\n\n" + runtime_environment_summary(),
                        )
                    atomic_json(root / "active.json", {
                        "scenario_id": SCENARIO, "phase": PHASE, "scenario_root": str(scenario),
                        "human_pending": str(scenario / "human" / "pending"),
                        "manifest": str(manifest_file),
                    })
                    manifest["status"] = "running"
                    atomic_json(manifest_file, manifest)
                    async with engine.runner.scenario_clock.enforce():
                        await engine.run()
                    final = engine.repo.get(node.id)
                    if final.status != "DONE":
                        entry["error"] = final.error
                        status = "agent_incomplete"
                        return
                    role = engine.roles.get(SCENARIO, final.role)
                    workspace = Path(engine.runner._instance(final, role).workspace)
                    publication = engine.repo.published_version(final.id)
                    if publication and publication["files"]:
                        workspace, _ = engine.runner._published_source(workspace, final.id)
                    if revisions_used > 0:
                        old_art = scenario / f"{PHASE}-artifacts"
                        if old_art.exists():
                            old_art.replace(scenario / f"{PHASE}-artifacts-rev{revisions_used - 1}")
                    snapshot = capture_artifact_snapshot(
                        scenario, workspace, final, PHASE, secrets=secrets,
                    )
                    verdicts = [record for record in engine.trace.query(final.id)
                                if record.kind == "acceptance" and record.name == "verdict"]
                    result = {
                        "root_task_id": final.id, "root_status": final.status,
                        "result": final.result.model_dump(mode="json"), "artifact_snapshot": snapshot,
                        "root_machine_accepted": (
                            verdicts[-1].payload.get("ok") if verdicts and final.acceptance else None
                        ),
                        "quality_status": "pending", "acceptance": [
                            {"name": record.name, "status": record.status,
                             "ok": record.payload.get("ok")}
                            for record in engine.trace.query(final.id) if record.kind == "acceptance"
                        ],
                    }
                    if revision_history:
                        result["review_revisions"] = list(revision_history)
                    atomic_json(scenario / "task_1-result.json", sanitize_evidence(result, secrets))
                    can_revise = revisions_used < max_revisions
                    decision = await human.ask(HumanRequest(
                        kind="review", task_id=final.id, agent_id="web-review",
                        project_id=SCENARIO, conversation_id="web", role=final.role,
                        summary=(
                            "请查看交付结果，再决定是否接受、打回修改或拒绝。"
                            if can_revise else "请查看修订后的交付结果，再决定是否接受。"
                        ),
                        context=(
                            "选择“打回修改”时请在备注框写明需要补充或修正的要求。"
                            if can_revise else ""
                        ),
                        options=["approve", "revise", "reject"] if can_revise else ["approve", "reject"],
                    ))
                    if decision.decision == "revise" and can_revise:
                        feedback = (decision.text or "").strip()
                        revision_history.append({
                            "round": revisions_used + 1,
                            "root_task_id": final.id,
                            "feedback": feedback,
                            "summary": final.result.summary if final.result else "",
                        })
                        revisions_used += 1
                        prev_root_id = final.id
                        current_goal = (
                            f"{entry['goal']}\n\n"
                            f"## 人工审阅打回修改（第 {revisions_used} 轮）\n"
                            "上一版交付文件已在工作区中。请做最小增量修改（优先使用 apply_patch），"
                            "保留未受影响的已验证文件，仅针对以下审阅意见修正后尽快提交：\n"
                            f"{feedback}"
                        )
                        continue
                    status = "human_accepted" if decision.decision == "approve" else "quality_rejected"
                    result["quality_status"] = status
                    atomic_json(scenario / "task_1-result.json", sanitize_evidence(result, secrets))
                    break
        finally:
            try:
                await llm.aclose()
            finally:
                await search.aclose()
    except (asyncio.CancelledError, KeyboardInterrupt):
        status = "interrupted"
        raise
    except Exception as exc:
        entry["error"] = f"{type(exc).__name__}: {str(exc)[:800]}"
        raise
    finally:
        manifest.update(status=status, finished_at=utc_now())
        entry["status"] = status
        atomic_json(manifest_file, sanitize_evidence(manifest, secrets))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("root", type=Path)
    parser.add_argument("env_file", type=Path)
    parser.add_argument("--approval-mode", choices=("auto", "workspace", "manual"), default="auto")
    args = parser.parse_args()
    try:
        asyncio.run(run_until_stopped(args.root.resolve(strict=True), args.env_file,
                                      args.approval_mode))
    except (KeyboardInterrupt, asyncio.CancelledError):
        raise SystemExit(130) from None


if __name__ == "__main__":
    main()
