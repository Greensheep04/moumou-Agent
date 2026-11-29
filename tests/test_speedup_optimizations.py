"""Focused offline unit tests for P0 & P1 runtime speedup optimizations."""

from __future__ import annotations

import asyncio
import json
import shlex
import sys
import time
from pathlib import Path

import httpx
import pytest

from moumou.adapters.llm import DeepSeekClient, FakeLLM, LLMResponse, ToolCall
from moumou.config import LLM_PROFILES, LLMSettings, normalize_reasoning_effort
from moumou.context.builder import AgentContext
from moumou.contracts import Budget, ToolContext, ToolResult
from moumou.eval.source_evidence import SourceEvidenceStore
from moumou.orchestrator import Engine, Settings
from moumou.sandbox.local import LocalJail
from moumou.sandbox.workspace import (
    requests_package_install,
    run_workspace_command,
    runtime_environment_summary,
    workspace_sandbox_available,
)
from moumou.tools import ToolRegistry, default_tools
from moumou.tools.artifact_quote import VerifyArtifactQuoteTool
from moumou.tools.execution import snapshot
from moumou.tools.filesystem import ApplyPatchTool, ReadFileTool, WriteFileTool
from moumou.tools.source import ReadSourceTool
from moumou.tools.source_quote import VerifySourceQuoteTool


# -- P0-1 & P0-2: Reasoning control, reasoning_content, streaming & timeout --


def test_deepseek_profile_defaults_to_low_reasoning_and_90s_timeout(monkeypatch):
    for var in ("MOUMOU_LLM_PROFILE", "MOUMOU_DEEPSEEK_REASONING_EFFORT",
                "MOUMOU_DEEPSEEK_TIMEOUT_S", "MOUMOU_HKGAI_REASONING_EFFORT"):
        monkeypatch.delenv(var, raising=False)

    ds = LLMSettings.public_from_env(profile="deepseek", dotenv=".env.missing")
    assert ds.timeout_s == 90.0 < 300.0
    assert ds.reasoning_effort == "low"
    assert LLM_PROFILES["deepseek"].reasoning_effort == "low"

    gw = LLMSettings.public_from_env(profile="hkgai", dotenv=".env.missing")
    assert gw.reasoning_effort is None

    monkeypatch.setenv("MOUMOU_DEEPSEEK_REASONING_EFFORT", "none")
    assert LLMSettings.public_from_env(profile="deepseek", dotenv=".env.missing").reasoning_effort == "none"

    monkeypatch.setenv("MOUMOU_DEEPSEEK_REASONING_EFFORT", "auto")
    assert LLMSettings.public_from_env(profile="deepseek", dotenv=".env.missing").reasoning_effort is None

    with pytest.raises(ValueError, match="reasoning_effort"):
        normalize_reasoning_effort("turbo")


async def test_deepseek_client_streaming_assembles_reasoning_content_tools_and_retries():
    payloads: list[dict] = []
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        payloads.append(json.loads(request.content))
        if attempts == 1:
            raise httpx.ReadTimeout("simulated idle stall")
        sse_lines = [
            'data: {"model":"deepseek-flash","choices":[{"delta":{"reasoning_content":"check "}}]}\n\n',
            'data: {"model":"deepseek-flash","choices":[{"delta":{"reasoning_content":"file"}}]}\n\n',
            'data: {"model":"deepseek-flash","choices":[{"delta":{"content":"Reading now."}}]}\n\n',
            'data: {"model":"deepseek-flash","choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"read_file","arguments":"{\\"path\\":"}}]}}]}\n\n',
            'data: {"model":"deepseek-flash","choices":[{"delta":{"tool_calls":[{"index":0,"function":{"arguments":"\\"a.txt\\"}"}}]}}]}\n\n',
            'data: {"model":"deepseek-flash","choices":[],"usage":{"prompt_tokens":100,"completion_tokens":20,"prompt_cache_hit_tokens":80}}\n\n',
            "data: [DONE]\n\n",
        ]
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content="".join(sse_lines).encode("utf-8"),
        )

    client = DeepSeekClient(
        api_key="sk-test",
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        timeout_s=10.0,
        max_retries=2,
        reasoning_effort="low",
        stream=True,
        idle_timeout_s=5.0,
        transport=httpx.MockTransport(handler),
    )
    diag: list[dict] = []
    try:
        resp = await client.chat([{"role": "user", "content": "hi"}], diag=diag)
    finally:
        await client.aclose()

    assert attempts == 2
    assert len(diag) == 2 and diag[0]["retrying"] is True and diag[1]["status"] == 200
    assert payloads[0]["reasoning_effort"] == "low"
    assert payloads[0]["stream"] is True
    assert resp.content == "Reading now."
    assert resp.reasoning_content == "check file"
    assert len(resp.tool_calls) == 1
    assert resp.tool_calls[0].name == "read_file"
    assert resp.tool_calls[0].args == {"path": "a.txt"}
    assert resp.tokens_in == 100 and resp.tokens_out == 20 and resp.cache_hit_tokens == 80


def test_agent_context_preserves_and_clears_reasoning_content():
    ctx = AgentContext([
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "task"},
    ])
    ctx.add_assistant(
        "calling tool",
        [ToolCall(id="c1", name="read_file", args={"path": "a.txt"})],
        reasoning_content="step 1 thought",
    )
    assert ctx.messages()[-1]["reasoning_content"] == "step 1 thought"
    ctx.add_tool_result("c1", ToolResult(ok=True, stdout="ok"))
    # Still retained during the same turn's tool loop
    assert ctx.messages()[2]["reasoning_content"] == "step 1 thought"
    # Cleared when a new user steering message arrives
    ctx.inject_steering(["new direction"])
    assert "reasoning_content" not in ctx.messages()[2]


# -- P0-3: Intra-turn concurrent read-only tools & ReadSourceTool per-URL dedup --


class _SlowReadTool:
    name = "read_file"
    description = "slow read test double"
    action_class = "fs_read"
    timeout_s = 5.0
    params_schema = {"type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"]}

    def __init__(self, delay_s: float = 0.08):
        self.delay_s = delay_s
        self.events: list[str] = []

    async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        p = args["path"]
        self.events.append(f"start:{p}")
        await asyncio.sleep(self.delay_s)
        self.events.append(f"end:{p}")
        return ToolResult(ok=True, stdout=f"body:{p}")


async def test_intra_turn_concurrent_readonly_tools_preserve_order(tmp_path):
    slow = _SlowReadTool(delay_s=0.08)
    tools = ToolRegistry()
    tools.register_all(slow, *(t for t in default_tools() if t.name != "read_file"))
    seen_tool_results: list[list[str]] = []

    def responder(messages, _tools):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return LLMResponse(tool_calls=[
                ToolCall(id="r1", name="read_file", args={"path": "1.txt"}),
                ToolCall(id="r2", name="read_file", args={"path": "2.txt"}),
                ToolCall(id="r3", name="read_file", args={"path": "3.txt"}),
            ])
        seen_tool_results.append([m["tool_call_id"] for m in tool_msgs])
        return LLMResponse(tool_calls=[
            ToolCall(id="done", name="submit_result", args={"summary": "ok", "files": []})
        ])

    with Engine(
        FakeLLM(responder),
        tools=tools,
        settings=Settings(root=tmp_path, memory_enabled=False, role_review_enabled=False),
    ) as engine:
        engine.submit("Read 3 files concurrently")
        t0 = time.monotonic()
        await engine.run()
        elapsed = time.monotonic() - t0

    # All 3 started concurrently (~0.08s) instead of serially (~0.24s)
    assert elapsed < 0.20, f"expected parallel execution, took {elapsed:.3f}s"
    assert seen_tool_results == [["r1", "r2", "r3"]]
    assert slow.events[:3] == ["start:1.txt", "start:2.txt", "start:3.txt"]


async def test_read_source_fetches_distinct_urls_concurrently_and_coalesces_same_url(tmp_path):
    store = SourceEvidenceStore(tmp_path / "evidence")
    u1, u2 = "https://example.org/p1", "https://example.org/p2"
    ctx = ToolContext(agent_id="research@t1", task_id="t1", workspace=tmp_path)
    store.record_search(
        "q",
        ToolResult(ok=True, stdout=json.dumps([{"title": "1", "url": u1}, {"title": "2", "url": u2}])),
        ctx,
        request_id="req1",
    )

    active = 0
    max_active = 0
    fetch_counts: dict[str, int] = {}

    async def fake_fetch(url, provenance):
        nonlocal active, max_active
        active += 1
        max_active = max(max_active, active)
        fetch_counts[url] = fetch_counts.get(url, 0) + 1
        await asyncio.sleep(0.08)
        active -= 1
        body = f"content for {url}"
        meta = store.record_document(url, url, body.encode(), body, "text/plain", url, {}, provenance)
        return meta, body

    tool = ReadSourceTool(store)
    tool._fetch = fake_fetch  # type: ignore[method-assign]

    r1, r2, r1_dup = await asyncio.gather(
        tool.run({"url": u1}, ctx),
        tool.run({"url": u2}, ctx),
        tool.run({"url": u1}, ctx),
    )
    assert r1.ok and r2.ok and r1_dup.ok
    assert max_active == 2, "distinct URLs must fetch in parallel without global lock serialization"
    assert fetch_counts == {u1: 1, u2: 1}, "duplicate concurrent requests for same URL must coalesce"


# -- P0-4: Runtime env summary & package install detector --


def test_requests_package_install_and_runtime_env_summary():
    assert requests_package_install("pip install flask")
    assert requests_package_install("python -m pip install flask pytest")
    assert requests_package_install("python3 -m ensurepip --upgrade")
    assert requests_package_install("uv pip install httpx")
    assert not requests_package_install("# pip install flask")
    assert not requests_package_install('echo "do not run pip install flask"')
    assert not requests_package_install("python -m pytest -q")

    summary = runtime_environment_summary()
    assert "pip" in summary.lower()


# -- Tool-layer extra: fast snapshot skipping cache directories --


def test_execution_snapshot_detects_writes_and_skips_cache_dirs(tmp_path):
    jail = LocalJail(tmp_path)
    (tmp_path / "app.py").write_text("print(1)\n", encoding="utf-8")
    (tmp_path / "__pycache__").mkdir()
    (tmp_path / "__pycache__" / "app.cpython-311.pyc").write_bytes(b"bytecode")
    (tmp_path / ".evaluation").mkdir()
    (tmp_path / ".evaluation" / "note.json").write_text("{}", encoding="utf-8")

    before = snapshot(jail)
    assert "app.py" in before
    assert not any("__pycache__" in k or ".evaluation" in k for k in before)

    time.sleep(0.005)
    (tmp_path / "app.py").write_text("print(2)\n", encoding="utf-8")
    (tmp_path / "new.txt").write_text("hello", encoding="utf-8")
    after = snapshot(jail)
    changed = sorted(k for k in before.keys() | after.keys() if before.get(k) != after.get(k))
    assert changed == ["app.py", "new.txt"]


# -- P1-1 & P1-2: Tool registry caching, default tool cleanup, batch patch & stats --


def test_default_tools_and_registry_cache():
    names = {t.name for t in default_tools()}
    assert "echo" not in names
    assert "submit_revision" not in names
    assert {"read_file", "write_file", "apply_patch", "shell", "run_python", "submit_plan"} <= names

    reg = ToolRegistry()
    reg.register_all(*default_tools())
    s1 = reg.subset(["read_file"])
    s1[0]["function"]["description"] = "mutated"
    s2 = reg.subset(["read_file"])
    assert s2[0]["function"]["description"] != "mutated"


async def test_filesystem_batch_patch_and_stats(tmp_path):
    ctx = ToolContext(agent_id="dev@t1", task_id="t1", workspace=tmp_path)
    writer, reader, patcher = WriteFileTool(), ReadFileTool(), ApplyPatchTool()

    w = await writer.run({"path": "doc.md", "content": "alpha one\nbeta two\ngamma three\n"}, ctx)
    assert w.ok and "words=6" in w.stdout and "lines=3" in w.stdout and "sha256=" in w.stdout

    # Default read_file keeps stderr empty for backward compatibility
    r_plain = await reader.run({"path": "doc.md"}, ctx)
    assert r_plain.ok and r_plain.stderr == ""

    r_stats = await reader.run({"path": "doc.md", "include_stats": True}, ctx)
    meta = json.loads(r_stats.stderr)
    assert meta["words"] == 6 and meta["lines"] == 3 and len(meta["sha256"]) == 64

    # Batch edits apply atomically
    p_ok = await patcher.run({
        "path": "doc.md",
        "edits": [
            {"old": "alpha one", "new": "ALPHA ONE"},
            {"old": "gamma three", "new": "GAMMA THREE"},
        ],
    }, ctx)
    assert p_ok.ok and "patched 2 edit(s)" in p_ok.stdout
    assert (tmp_path / "doc.md").read_text(encoding="utf-8") == "ALPHA ONE\nbeta two\nGAMMA THREE\n"

    # Atomic rollback if any edit in batch fails
    p_fail = await patcher.run({
        "path": "doc.md",
        "edits": [
            {"old": "beta two", "new": "BETA TWO"},
            {"old": "NON_EXISTENT", "new": "X"},
        ],
    }, ctx)
    assert not p_fail.ok
    assert (tmp_path / "doc.md").read_text(encoding="utf-8") == "ALPHA ONE\nbeta two\nGAMMA THREE\n"


# -- P1-4: Batch verify_source_quote & single-read batch verify_artifact_quote --


async def test_batch_source_quote_and_artifact_quote_single_read(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    ws.mkdir()
    store = SourceEvidenceStore(tmp_path / "ev")
    ctx = ToolContext(agent_id="editor@t1", task_id="t1", workspace=ws)
    url = "https://example.org/report"
    store.record_search(
        "q",
        ToolResult(ok=True, stdout=json.dumps([{"title": "R", "url": url}])),
        ctx,
        request_id="r1",
    )
    source_text = "Alpha finding is 42%. Beta finding is 99%."
    meta = store.record_document(url, url, source_text.encode(), source_text, "text/plain", "R", {}, {})
    key = meta["metadata_sha256"]

    doc_calls = 0
    orig_doc_version = store.document_version

    def counted_doc_version(k):
        nonlocal doc_calls
        doc_calls += 1
        return orig_doc_version(k)

    monkeypatch.setattr(store, "document_version", counted_doc_version)
    sq = VerifySourceQuoteTool(store, workspaces=[ws])
    batch_res = await sq.run({
        "checks": [
            {"metadata_sha256": key, "quote": "Alpha finding is 42%."},
            {"metadata_sha256": key, "quote": "Beta finding is 99%."},
        ]
    }, ctx)
    assert batch_res.ok
    data = json.loads(batch_res.stdout)
    assert len(data["checks"]) == 2 and all(c["lexical_match"] for c in data["checks"])
    assert doc_calls == 1, "batch source quote should load each metadata_sha256 once"

    # Artifact batch quote reads file once instead of 4x per check
    art_path = ws / "article.md"
    art_text = 'Quote 1: "Alpha finding is 42%." and Quote 2: "Beta finding is 99%."'
    art_path.write_text(art_text, encoding="utf-8")
    import hashlib
    art_sha = hashlib.sha256(art_text.encode("utf-8")).hexdigest()

    from moumou.tools import artifact_quote as aq_mod
    snap_calls = 0
    orig_snap = aq_mod._snapshot

    def counted_snap(root, rel):
        nonlocal snap_calls
        snap_calls += 1
        return orig_snap(root, rel)

    monkeypatch.setattr(aq_mod, "_snapshot", counted_snap)
    aq = VerifyArtifactQuoteTool(store, workspaces=[ws])
    s1 = art_text.index("Alpha finding is 42%.")
    s2 = art_text.index("Beta finding is 99%.")
    aq_res = await aq.run({
        "checks": [
            {"metadata_sha256": key, "path": "article.md", "start": s1, "end": s1 + 21,
             "expected_artifact_sha256": art_sha},
            {"metadata_sha256": key, "path": "article.md", "start": s2, "end": s2 + 20,
             "expected_artifact_sha256": art_sha},
        ]
    }, ctx)
    assert aq_res.ok
    assert snap_calls == 1, f"expected 1 file snapshot for batch on same file, got {snap_calls}"


# -- P0-5: Browser UI controls & worker policy alignment --


def test_web_ui_reasoning_selector_and_worker_alignment():
    html = Path("src/moumou/web/static/index.html").read_text(encoding="utf-8")
    js = Path("src/moumou/web/static/app.js").read_text(encoding="utf-8")
    worker_src = Path("src/moumou/web/worker.py").read_text(encoding="utf-8")

    assert 'id="reasoning-effort"' in html
    assert "reasoning_effort" in js and "TERMINAL_STREAM_STOP" in js
    assert '"fs_delete": not bounded' in worker_src
    assert "engine.background_reflection = True" in worker_src
    assert "execution_progress_enabled=True" in worker_src
    assert "stream=(profile.profile == \"deepseek\")" in worker_src
    assert "max_retries=4 if profile.profile == \"deepseek\" else 2" in worker_src


# -- Retest root-cause fixes: sandbox SQLite, connect-retry reset, wall-clock wrapup --


@pytest.mark.skipif(not workspace_sandbox_available(), reason="macOS sandbox-exec unavailable")
async def test_sandbox_exec_allows_sqlite_and_cd_without_exposing_siblings(tmp_path):
    private_root = tmp_path / "run_root"
    work = private_root / "scenario_1" / "workspaces" / "dev"
    sibling = private_root / "scenario_1" / "workspaces" / "qa"
    work.mkdir(parents=True)
    sibling.mkdir(parents=True)
    (sibling / "secret.txt").write_text("top-secret", encoding="utf-8")

    py = shlex.quote(sys.executable)
    sqlite_cmd = (
        f'cd {shlex.quote(str(work))} && '
        f'{py} -c "import sqlite3; c=sqlite3.connect(\'test.db\'); '
        f'c.execute(\'create table t(x int)\'); c.execute(\'insert into t values (42)\'); '
        f'c.commit(); print(c.execute(\'select x from t\').fetchone()[0])"'
    )
    res = await run_workspace_command(sqlite_cmd, work, timeout=15.0, private_root=private_root)
    assert res.ok, f"SQLite inside sandbox failed: stdout={res.stdout!r} stderr={res.stderr!r}"
    assert res.stdout.strip() == "42"

    # Ancestor directory listing under private_root must STILL be denied
    list_cmd = f'{py} -c "import os; os.listdir({str(private_root)!r})"'
    list_res = await run_workspace_command(list_cmd, work, timeout=10.0, private_root=private_root)
    assert not list_res.ok

    # Sibling workspace file read must STILL be denied
    secret_path = str(sibling / "secret.txt")
    sibling_cmd = f'{py} -c "open({secret_path!r}).read()"'
    sib_res = await run_workspace_command(sibling_cmd, work, timeout=10.0, private_root=private_root)
    assert not sib_res.ok


async def test_deepseek_client_recovers_from_connect_timeouts_and_resets_http_client(monkeypatch):
    sleeps: list[float] = []

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    monkeypatch.setattr(asyncio, "sleep", fake_sleep)

    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts <= 3:
            raise httpx.ConnectTimeout("simulated connect timeout")
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'data: {"model":"deepseek-flash","choices":[{"delta":{"content":"recovered"}}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        )

    client = DeepSeekClient(
        api_key="sk-test",
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        timeout_s=30.0,
        max_retries=4,
        reasoning_effort="low",
        stream=True,
        transport=httpx.MockTransport(handler),
    )
    first_http = client._http()
    assert first_http.timeout.connect == 5.0
    diag: list[dict] = []
    try:
        resp = await client.chat([{"role": "user", "content": "ping"}], diag=diag)
        final_http = client._client
    finally:
        await client.aclose()

    assert attempts == 4
    assert resp.content == "recovered"
    assert final_http is not None and final_http is not first_http
    assert [d["status"] for d in diag] == ["transport_error", "transport_error", "transport_error", 200]
    assert sleeps == [0.5, 1.0, 2.0]


async def test_wall_clock_wrapup_and_submission_guard(tmp_path):
    budget = Budget(max_steps=40, max_tokens=200_000, max_wall_s=300)
    seen_notices: list[str] = []
    seen_tool_errors: list[str] = []

    def responder(messages, _tools):
        for m in messages:
            if m.get("role") == "user" and "[Framework runtime notice." in str(m.get("content", "")):
                seen_notices.append(str(m["content"]))
            if m.get("role") == "tool" and "Final budget reserved" in str(m.get("content", "")):
                seen_tool_errors.append(str(m["content"]))
        step = sum(1 for m in messages if m.get("role") == "assistant") + 1
        if step == 1:
            return LLMResponse(tool_calls=[
                ToolCall(id="c1", name="list_files", args={}),
            ])
        if step == 2:
            # Attempt a non-submission tool under low_wall_submit; should be deferred
            return LLMResponse(tool_calls=[
                ToolCall(id="c2", name="shell", args={"command": "echo hi"}),
            ])
        return LLMResponse(tool_calls=[
            ToolCall(id="c3", name="submit_result", args={"summary": "done", "files": []}),
        ])

    with Engine(
        FakeLLM(responder),
        settings=Settings(root=tmp_path, memory_enabled=False, role_review_enabled=False),
    ) as engine:
        engine.repo.targeted_recovery = True
        # Simulate wall clock dropping from 50s (<20% of 300s) to 20s (<=10% of 300s)
        remaining_seq = iter([50.0, 20.0, 15.0, 15.0, 15.0])
        engine.runner.execution_remaining = lambda _clock=None: next(remaining_seq, 15.0)
        task = engine.submit("Test wall-clock wrapup", budget=budget)
        await engine.run()
        events = engine.trace.query(task.id)

    assert any("Finish now" in n for n in seen_notices), "wall_clock < 20% must emit wrapup notice"
    assert any(e.name == "budget_wrapup" for e in events)
    assert any(e.name == "budget_tool_deferred" and e.payload.get("tool") == "shell" for e in events)
    assert seen_tool_errors, "low_wall_submit must reserve final calls for submission/blocker"
