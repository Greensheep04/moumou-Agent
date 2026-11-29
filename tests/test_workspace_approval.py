import asyncio
import json
import shlex
from pathlib import Path

import pytest

from moumou.adapters.llm import DeepSeekClient, ToolCall
from moumou.contracts import Acceptance
from moumou.eval.human import FileHuman
from moumou.orchestrator import Engine, Settings
from moumou.sandbox.workspace import workspace_sandbox_available


@pytest.fixture
def team(tmp_path):
    root = tmp_path / "run"
    client = DeepSeekClient(api_key="", model="deepseek-flash")
    execution_root = root if workspace_sandbox_available() else None
    human = FileHuman(root / "human", poll_interval_s=0.01)
    with Engine(client, human=human, settings=Settings(
        root=root, memory_enabled=False, role_review_enabled=False,
        approval={"fs_delete": False}, workspace_execution_root=execution_root,
    )) as engine:
        node = engine.submit("Exercise the workspace approval policy")
        engine.repo.transition(node.id, "RUNNING", "policy_test")
        role = engine.roles.get(node.project_id, node.role)
        agent = engine.runner._instance(node, role)
        yield engine, node, agent, Path(agent.workspace), human


async def invoke(team, name, args):
    engine, node, agent, workspace, _ = team
    return await asyncio.wait_for(
        engine.gate.execute(ToolCall(id=name, name=name, args=args), node, agent, workspace),
        timeout=10,
    )


@pytest.mark.asyncio
async def test_delete_executes_inside_workspace_and_rejects_actual_escapes(team):
    engine, node, _, workspace, human = team
    scratch = workspace / "chrome-profile"
    scratch.mkdir()
    (scratch / "Local State").write_text("temporary profile")
    database = workspace / "uitest.db"
    database.write_text("temporary database")
    for args in ({"path": "chrome-profile", "recursive": True}, {"path": "uitest.db"}):
        assert (await invoke(team, "delete_file", args)).ok
    assert not scratch.exists() and not database.exists()

    other = workspace.parent / "outside"
    other.mkdir()
    protected = other / "keep.txt"
    protected.write_text("retain")
    scratch.mkdir()
    (scratch / "linked").symlink_to(protected)
    for args in ({"path": str(protected)}, {"path": "chrome-profile", "recursive": True}):
        assert not (await invoke(team, "delete_file", args)).ok
    assert protected.read_text() == "retain"
    assert (scratch / "linked").is_symlink()
    assert not list((human.root / "pending").glob("*.json"))
    assert not any(event.kind == "approval" for event in engine.trace.query(node.id))


@pytest.mark.asyncio
async def test_shell_python_and_acceptance_use_real_workspace_isolation(team):
    engine, node, _, workspace, human = team
    if engine.gate.execution_root is None:
        pytest.skip("macOS sandbox-exec cannot load in this host session")
    outside = workspace.parent / "protected.txt"
    outside.write_text("retain")
    result = await invoke(team, "shell", {"command": "printf local > probe.txt; cat probe.txt"})
    assert result.ok, result.stderr
    assert result.stdout == "local"
    result = await invoke(team, "run_python", {"code": (
        "import os, socket, tempfile\n"
        "from pathlib import Path\n"
        "with tempfile.NamedTemporaryFile() as stream:\n"
        "    assert Path(stream.name).is_relative_to(Path.cwd())\n"
        "assert 'DEEPSEEK_API_KEY_OFFICIAL' not in os.environ\n"
        "with socket.socket() as server:\n"
        "    server.bind(('127.0.0.1', 0))\n"
        "    server.listen()\n"
        "    with socket.create_connection(server.getsockname()), server.accept()[0]:\n"
        "        print('loopback')\n"
    )})
    assert result.ok and result.stdout.strip() == "loopback", result.stderr
    blocked = await invoke(team, "shell", {"command": f"rm {shlex.quote(str(outside))}"})
    assert not blocked.ok and outside.read_text() == "retain"
    blocked = await invoke(team, "run_python", {
        "code": f"from pathlib import Path\nPath({str(outside)!r}).read_bytes()",
    })
    assert not blocked.ok
    node.acceptance = [Acceptance(
        kind="command", target=f"rm {shlex.quote(str(outside))}", expect="0",
    )]
    ok, _ = await engine.acceptance.check(node, workspace)
    assert not ok and outside.read_text() == "retain"
    assert not list((human.root / "pending").glob("*.json"))
    tool_spans = [event.payload for event in engine.trace.query(node.id) if event.kind == "tool"]
    assert tool_spans and all(event["approval"] == "automatic" for event in tool_spans)


@pytest.mark.asyncio
async def test_workspace_execution_denies_external_connections(team):
    if team[0].gate.execution_root is None:
        pytest.skip("macOS sandbox-exec cannot load in this host session")
    result = await invoke(team, "run_python", {"code": (
        "import errno, socket\n"
        "with socket.socket(type=socket.SOCK_DGRAM) as probe:\n"
        "    code = probe.connect_ex(('192.0.2.1', 9))\n"
        "    assert code in (errno.EPERM, errno.EACCES), code\n"
    )})
    assert result.ok, result.stderr


@pytest.mark.asyncio
@pytest.mark.parametrize(("name", "args", "action_class"), [
    ("shell", {"command": "python3 -m pip install example-package"}, "install"),
    ("run_python", {"code": "print('external operation')",
                    "approval_scope": "external_write"}, "external_write"),
])
async def test_sensitive_tool_call_waits_for_real_approval_and_respects_rejection(
    team, name, args, action_class,
):
    engine, node, _, _, human = team
    running = asyncio.create_task(invoke(team, name, args))
    try:
        async with asyncio.timeout(5):
            while not (files := list((human.root / "pending").glob("*.json"))):
                await asyncio.sleep(0.01)
        request = json.loads(files[0].read_text())["request"]
        assert engine.repo.get(node.id).status == "WAITING_HUMAN"
        assert request["action_class"] == action_class
        response = human.root / "responses" / files[0].name
        response.write_text(json.dumps({"request_id": request["id"], "decision": "reject"}))
        result = await running
        assert result.error == "rejected_by_human"
        assert not any(event.kind == "tool" for event in engine.trace.query(node.id))
    finally:
        if not running.done():
            running.cancel()
            await asyncio.gather(running, return_exceptions=True)
