import asyncio
import json
import shlex
from pathlib import Path

import pytest

from moumou.adapters.llm import DeepSeekClient, ToolCall
from moumou.eval.human import FileHuman
from moumou.orchestrator import Engine, Settings
from moumou.sandbox.workspace import workspace_sandbox_available
from moumou.tools import ToolRegistry, default_tools
from moumou.tools.filesystem import DeleteFileTool


@pytest.mark.asyncio
async def test_scoped_tool_approvals(tmp_path):
    if not workspace_sandbox_available():
        pytest.skip("workspace sandbox unavailable in this environment")
    root = tmp_path / "run"
    external = tmp_path / "external.txt"
    external.write_text("retained outside", encoding="utf-8")
    human = FileHuman(root / "human", poll_interval_s=0.01)
    tools = ToolRegistry()
    tools.register_all(*(DeleteFileTool(protected_paths=(root,)) if tool.name == "delete_file"
                         else tool for tool in default_tools()))
    with Engine(DeepSeekClient(api_key=""), human=human, tools=tools, settings=Settings(
        root=root, workspace_execution_root=root, approval={"fs_delete": False},
        role_review_enabled=False, memory_enabled=False,
    )) as engine:
        node = engine.submit("Check the configured approval policy")
        engine.repo.transition(node.id, "RUNNING", "policy_test")
        agent = engine.runner._instance(node, engine.roles.get(node.project_id, node.role))
        workspace = Path(agent.workspace)
        await verify(engine, node, agent, workspace, human, external)


async def verify(engine, node, agent, workspace, human, external):
    async def invoke(name, args):
        return await asyncio.wait_for(engine.gate.execute(
            ToolCall(id=name, name=name, args=args), node, agent, workspace,
        ), timeout=10)

    async def answer(call, args, decision):
        action = asyncio.create_task(invoke(call, args))
        try:
            async with asyncio.timeout(5):
                while not (pending := list((human.root / "pending").glob("*.json"))):
                    await asyncio.sleep(0.01)
            record = json.loads(pending[0].read_text())["request"]
            assert record["payload"] == args
            assert engine.repo.get(node.id).status == "WAITING_HUMAN"
            assert external.exists()
            (human.root / "responses" / pending[0].name).write_text(json.dumps({
                "request_id": record["id"], "decision": decision,
            }))
            return record["action_class"], await action
        finally:
            if not action.done():
                action.cancel()
                await asyncio.gather(action, return_exceptions=True)

    result = await invoke("shell", {"command": "printf working > item.txt; cat item.txt"})
    assert result.ok and result.stdout == "working", result
    result = await invoke("run_python", {"code": (
        "from pathlib import Path\nprint(Path('item.txt').read_text())\n"
    )})
    assert result.ok and result.stdout.strip() == "working", result
    result = await invoke("shell", {"command": f"cat {shlex.quote(str(external))}"})
    assert result.ok and result.stdout == "retained outside", result
    assert (await invoke("delete_file", {"path": "item.txt"})).ok
    assert not (workspace / "item.txt").exists()
    result = await invoke("shell", {"command": "touch scratch.txt; rm scratch.txt"})
    assert result.ok and not (workspace / "scratch.txt").exists(), result
    result = await invoke("shell", {"command": f"rm {shlex.quote(str(external))}"})
    assert not result.ok and external.exists()
    assert not list((human.root / "pending").glob("*.json"))

    action, result = await answer(
        "shell", {"command": "python -m pip install example-package"}, "reject",
    )
    assert action == "install" and result.error == "rejected_by_human"
    action, result = await answer("delete_file", {"path": str(external)}, "reject")
    assert action == "external_write" and result.error == "rejected_by_human"
    assert external.exists()
    action, result = await answer("delete_file", {"path": str(external)}, "approve")
    assert action == "external_write" and result.ok and not external.exists()
