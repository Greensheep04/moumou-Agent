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


def test_deepseek_profile_defaults_to_none_reasoning_and_180s_timeout(monkeypatch):
    for var in ("MOUMOU_LLM_PROFILE", "MOUMOU_DEEPSEEK_REASONING_EFFORT",
                "MOUMOU_DEEPSEEK_TIMEOUT_S", "MOUMOU_HKGAI_REASONING_EFFORT"):
        monkeypatch.delenv(var, raising=False)

    ds = LLMSettings.public_from_env(profile="deepseek", dotenv=".env.missing")
    assert ds.timeout_s == 180.0 < 300.0
    assert ds.reasoning_effort == "none"
    assert LLM_PROFILES["deepseek"].reasoning_effort == "none"

    gw = LLMSettings.public_from_env(profile="hkgai", dotenv=".env.missing")
    assert gw.reasoning_effort is None

    monkeypatch.setenv("MOUMOU_DEEPSEEK_REASONING_EFFORT", "low")
    assert LLMSettings.public_from_env(profile="deepseek", dotenv=".env.missing").reasoning_effort == "low"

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
    assert "max_retries=5 if profile.profile == \"deepseek\" else 2" in worker_src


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
    assert first_http.timeout.connect == 10.0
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
    assert sleeps == [1.0, 2.0, 4.0]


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


# -- Round-2 retest root-cause fixes: per-attempt timeout, open options, FileHuman recovery, review revise --


async def test_deepseek_per_attempt_timeout_gives_fresh_budget_to_retries(monkeypatch):
    real_sleep = asyncio.sleep

    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    attempts = 0

    class _SlowThenOkTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                await real_sleep(0.25)  # exceeds per-attempt timeout_s=0.10
                raise AssertionError("should have timed out before returning")
            await real_sleep(0.04)  # succeeds within its OWN fresh 0.10s window
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=(
                    b'data: {"model":"deepseek-flash","choices":[{"delta":{"content":"fresh-ok"}}]}\n\n'
                    b"data: [DONE]\n\n"
                ),
            )

    client = DeepSeekClient(
        api_key="sk-test",
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        timeout_s=0.10,
        max_retries=2,
        reasoning_effort="low",
        stream=True,
        idle_timeout_s=0.10,
        transport=_SlowThenOkTransport(),
    )
    diag: list[dict] = []
    try:
        resp = await client.chat([{"role": "user", "content": "long"}], diag=diag)
    finally:
        await client.aclose()

    assert attempts == 2
    assert resp.content == "fresh-ok"
    assert diag[0]["status"] == "timeout" and diag[0]["retrying"] is True
    assert diag[1]["status"] == 200 and diag[1]["retrying"] is False


async def test_question_with_options_accepts_free_text_and_extra_constraints(tmp_path):
    from moumou.contracts import HumanRequest, HumanResponse
    from moumou.eval.human import FileHuman
    from moumou.ui.session import validate_response

    req = HumanRequest(
        id="q_opts", task_id="t1", agent_id="fund_manager@t1", kind="question",
        summary="Risk tolerance?",
        options=["Aggressive", "Balanced"],
    )
    augmented = HumanResponse(
        request_id="q_opts",
        text="Aggressive\nExclusions: no tobacco, alcohol, weapons, gambling; single holding <=25%.",
    )
    assert validate_response(req, augmented).text == augmented.text

    human = FileHuman(tmp_path / "human", poll_interval_s=0.005, retry_invalid=True)
    task = asyncio.create_task(human.ask(req))
    pending_file = tmp_path / "human" / "pending" / "q_opts.json"
    for _ in range(100):
        if pending_file.exists():
            break
        await asyncio.sleep(0.005)
    assert pending_file.is_file()
    (tmp_path / "human" / "responses" / "q_opts.json").write_text(
        json.dumps(augmented.model_dump(mode="json")), encoding="utf-8",
    )
    ans = await asyncio.wait_for(task, 3)
    assert "no tobacco" in (ans.text or "")

    js = Path("src/moumou/web/static/app.js").read_text(encoding="utf-8")
    assert "打回修改" in js and "补充约束或直接输入自定义答复" in js


async def test_file_human_retry_invalid_quarantines_bad_reply_and_recovers(tmp_path):
    from moumou.contracts import HumanRequest
    from moumou.eval.human import FileHuman

    observed: list[str] = []
    human = FileHuman(
        tmp_path / "human",
        poll_interval_s=0.005,
        retry_invalid=True,
        on_response=lambda _req, resp: observed.append(resp.text or ""),
    )
    req = HumanRequest(
        id="q_retry", task_id="t1", agent_id="lead@t1", kind="question",
        summary="Confirm rules", options=["Default", "Custom"],
    )
    task = asyncio.create_task(human.ask(req))
    pending_file = tmp_path / "human" / "pending" / "q_retry.json"
    resp_file = tmp_path / "human" / "responses" / "q_retry.json"
    for _ in range(100):
        if pending_file.exists():
            break
        await asyncio.sleep(0.005)

    # 1) Malformed JSON is quarantined without crashing the waiter
    resp_file.write_text("{not valid json", encoding="utf-8")
    for _ in range(100):
        if not resp_file.exists():
            break
        await asyncio.sleep(0.005)
    assert not task.done()
    assert pending_file.is_file()
    assert observed == []
    assert list((tmp_path / "human" / "rejected").glob("q_retry-*.error.json"))

    # 2) Empty text is also quarantined
    resp_file.write_text(json.dumps({"request_id": "q_retry", "text": "   "}), encoding="utf-8")
    for _ in range(100):
        if not resp_file.exists():
            break
        await asyncio.sleep(0.005)
    assert not task.done()
    assert observed == []

    # 3) Valid answer completes cleanly
    resp_file.write_text(json.dumps({"request_id": "q_retry", "text": "4 rooms, 08:00-18:00"}), encoding="utf-8")
    ans = await asyncio.wait_for(task, 3)
    assert ans.text == "4 rooms, 08:00-18:00"
    assert observed == ["4 rooms, 08:00-18:00"]


async def test_cli_human_review_revise_runs_bounded_revision_and_approves(tmp_path, monkeypatch):
    import os
    from test_eval_cases import write_cases
    from moumou.eval import cli
    from moumou.eval.cases import load_cases

    source = write_cases(tmp_path / "cases", source_kind="supplementary")
    readme = source / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8").replace(
        " | [Task 2](scenario_1 with spaces/03_task_2.md)", "",
    ), encoding="utf-8")
    (source / "scenario_1 with spaces/03_task_2.md").unlink()
    case = load_cases(source)[0]
    destination = tmp_path / "revise-session"
    seen_briefs: list[str] = []

    def script(messages, tools):
        if {t.get("function", {}).get("name") for t in (tools or [])} == {"submit_lesson"}:
            return LLMResponse(tool_calls=[ToolCall(id="l", name="submit_lesson", args={"lessons": []})])
        brief = messages[1]["content"]
        if messages[-1]["role"] != "tool":
            seen_briefs.append(brief)
            body = "revised with exclusions" if "Mandatory Human Review Revision" in brief else "initial draft"
            return LLMResponse(
                tool_calls=[ToolCall(id="w", name="write_file", args={"path": "out.txt", "content": body})],
                usage_present=True, tokens_in=15, tokens_out=5,
            )
        return LLMResponse(
            tool_calls=[ToolCall(id="s", name="submit_result", args={"summary": "delivered", "files": ["out.txt"]})],
            usage_present=True, tokens_in=15, tokens_out=5,
        )

    settings = LLMSettings(
        api_key="offline-key", model="offline-model",
        base_url="https://offline.invalid", timeout_s=5,
    )
    monkeypatch.setattr(LLMSettings, "from_env", classmethod(lambda cls, profile=None: settings))
    monkeypatch.setattr("moumou.adapters.DeepSeekClient", lambda **kwargs: FakeLLM(script))
    monkeypatch.setattr("moumou.eval.artifacts._code_version", lambda: {
        "git_commit": "a" * 40, "source_sha256": "b" * 64, "git_dirty": False,
    })
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)

    args = cli.parse_args([
        "--tasks", str(source), "--scenario", case.id, "--out", str(destination),
        "--human", "files", "--review-revisions", "1",
    ])
    suite = asyncio.create_task(cli.run_suite(args, [case]))
    review_options_seen: list[list[str]] = []

    async def controller():
        answered = set()
        pending = destination / case.id / "human/pending"
        while not suite.done():
            for path in sorted(pending.glob("*.json")):
                if path.stem in answered:
                    continue
                req = json.loads(path.read_text(encoding="utf-8"))["request"]
                review_options_seen.append(list(req["options"]))
                if len(review_options_seen) == 1:
                    reply_obj = {
                        "request_id": req["id"], "decision": "revise",
                        "text": "Missing exclusion constraints: exclude tobacco and weapons.",
                    }
                else:
                    reply_obj = {
                        "request_id": req["id"], "decision": "approve",
                        "text": "Revision includes exclusions; approved.",
                    }
                target = destination / case.id / "human/responses" / f"{req['id']}.json"
                tmp = target.with_suffix(".tmp")
                tmp.write_text(json.dumps(reply_obj), encoding="utf-8")
                os.replace(tmp, target)
                answered.add(path.stem)
            await asyncio.sleep(0.005)

    ctrl = asyncio.create_task(controller())
    try:
        code, _ = await asyncio.wait_for(asyncio.gather(suite, ctrl), timeout=15)
    finally:
        for t in (suite, ctrl):
            if not t.done():
                t.cancel()
        await asyncio.gather(suite, ctrl, return_exceptions=True)

    assert code == 0
    assert review_options_seen == [["approve", "revise", "reject"], ["approve", "reject"]]
    assert any("exclude tobacco and weapons" in b for b in seen_briefs)
    manifest = json.loads((destination / "test.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "human_accepted"
    task_rec = manifest["scenarios"][0]["tasks"][0]
    assert task_rec["quality_status"] == "human_accepted"
    assert len(task_rec["review_revisions"]) == 1
    assert "exclude tobacco" in task_rec["review_revisions"][0]["feedback"]


async def test_web_worker_review_revise_runs_revision_loop(tmp_path, monkeypatch):
    import os
    from moumou.web import worker as web_worker

    run_root = tmp_path / "web_run"
    run_root.mkdir()
    env_file = tmp_path / ".env"
    monkeypatch.delenv("MOUMOU_LLM_PROFILE", raising=False)
    env_file.write_text("DEEPSEEK_API_KEY_OFFICIAL=sk-test\n", encoding="utf-8")
    (run_root / "test.json").write_text(json.dumps({
        "status": "queued",
        "scenarios": [{
            "scenario_id": "scenario_1",
            "goal": "Write a brief note",
            "reasoning_effort": "low",
        }],
    }), encoding="utf-8")

    seen_goals: list[str] = []

    def script(messages, tools):
        if {t.get("function", {}).get("name") for t in (tools or [])} == {"submit_lesson"}:
            return LLMResponse(tool_calls=[ToolCall(id="l", name="submit_lesson", args={"lessons": []})])
        brief = messages[1]["content"]
        if messages[-1]["role"] != "tool":
            seen_goals.append(brief)
            content = "v2 with summary table" if "人工审阅打回修改" in brief else "v1 draft"
            return LLMResponse(tool_calls=[
                ToolCall(id="w", name="write_file", args={"path": "note.md", "content": content})
            ])
        return LLMResponse(tool_calls=[
            ToolCall(id="s", name="submit_result", args={"summary": "ready", "files": ["note.md"]})
        ])

    monkeypatch.setattr(web_worker, "DeepSeekClient", lambda **kwargs: FakeLLM(script))
    worker_task = asyncio.create_task(web_worker.run_until_stopped(run_root, env_file, "auto"))
    reviews = 0

    async def controller():
        nonlocal reviews
        answered = set()
        pending = run_root / "scenario_1" / "human" / "pending"
        while not worker_task.done():
            if pending.is_dir():
                for path in sorted(pending.glob("*.json")):
                    if path.stem in answered:
                        continue
                    req = json.loads(path.read_text(encoding="utf-8"))["request"]
                    reviews += 1
                    assert "revise" in req["options"]
                    reply_obj = (
                        {"request_id": req["id"], "decision": "revise", "text": "Please add a summary table."}
                        if reviews == 1
                        else {"request_id": req["id"], "decision": "approve", "text": "Looks good."}
                    )
                    target = run_root / "scenario_1" / "human" / "responses" / f"{req['id']}.json"
                    tmp = target.with_suffix(".tmp")
                    tmp.write_text(json.dumps(reply_obj), encoding="utf-8")
                    os.replace(tmp, target)
                    answered.add(path.stem)
            await asyncio.sleep(0.005)

    ctrl = asyncio.create_task(controller())
    try:
        await asyncio.wait_for(asyncio.gather(worker_task, ctrl), timeout=15)
    finally:
        for t in (worker_task, ctrl):
            if not t.done():
                t.cancel()
        await asyncio.gather(worker_task, ctrl, return_exceptions=True)

    assert reviews == 2
    assert any("Please add a summary table" in g for g in seen_goals)
    manifest = json.loads((run_root / "test.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "human_accepted"
    task_res = json.loads((run_root / "scenario_1" / "task_1-result.json").read_text(encoding="utf-8"))
    assert task_res["quality_status"] == "human_accepted"
    assert len(task_res["review_revisions"]) == 1


# -- Round-3 audit fixes: human_history/HumanPort, ABC expansion, incremental revise, SSE/gate hardening --


async def test_human_history_and_human_port_accept_options_with_extra_constraints():
    from moumou.agents.human import CliHuman
    from moumou.contracts import HumanRequest, HumanResponse, TaskNode
    from moumou.human_history import validate_exchange

    node = TaskNode(
        id="t1", project_id="scenario_2", conversation_id="instructor-group",
        goal="Write story", role="chief_editor",
    )
    req = HumanRequest(
        id="q_s2", task_id="t1", agent_id="chief_editor@t1", kind="question",
        summary="Pick story angle",
        options=["Yes — mandatory AI Common Core, with web + email + social", "Web only"],
        project_id="scenario_2", conversation_id="instructor-group", role="chief_editor",
    )
    ans = HumanResponse(
        request_id="q_s2",
        text="Yes — mandatory AI Common Core, with web + email + social\nConstraint: state clearly nobody was interviewed.",
    )
    record = {
        "schema_version": 1,
        "project_id": "scenario_2",
        "conversation_id": "instructor-group",
        "task_id": "t1",
        "role": "chief_editor",
        "agent_id": "chief_editor@t1",
        "request": req.model_dump(mode="json"),
        "asked_at": "2026-11-29T10:00:00+00:00",
        "response": ans.model_dump(mode="json"),
        "answered_at": "2026-11-29T10:00:10+00:00",
    }
    validated = validate_exchange(record, node)
    assert "nobody was interviewed" in validated["response"]["text"]

    port = CliHuman(project_id="scenario_2", conversation_id="instructor-group")
    ask_task = asyncio.create_task(port.ask(req))
    await asyncio.sleep(0)
    assert port.answer("q_s2", ans) is True
    got = await ask_task
    assert got.text == ans.text

    rev_req = HumanRequest(
        id="rev_1", task_id="t1", agent_id="instructor", kind="review",
        summary="Review", options=["approve", "revise", "reject"],
        project_id="scenario_2", conversation_id="instructor-group", role="chief_editor",
    )
    rev_task = asyncio.create_task(port.ask(rev_req))
    await asyncio.sleep(0)
    with pytest.raises(ValueError, match="feedback"):
        port.answer("rev_1", HumanResponse(request_id="rev_1", decision="revise", text="   "))
    assert port.answer("rev_1", HumanResponse(request_id="rev_1", decision="revise", text="Fix line 15.")) is True
    assert (await rev_task).decision == "revise"


async def test_expand_option_choice_and_console_file_tui_support(tmp_path, monkeypatch):
    from moumou.contracts import HumanRequest
    from moumou.eval.human import ConsoleHuman, FileHuman, expand_option_choice
    from moumou.ui.cli import _response, _response_command

    opts = ["Aggressive growth (10+ yrs)", "Balanced growth (5-10 yrs)"]
    assert expand_option_choice("A", opts) == "Aggressive growth (10+ yrs)"
    assert expand_option_choice("b", opts) == "Balanced growth (5-10 yrs)"
    assert expand_option_choice("A\nNo tobacco or weapons.", opts) == (
        "Aggressive growth (10+ yrs)\nNo tobacco or weapons."
    )
    assert expand_option_choice("B: single holding <= 25%", opts) == (
        "Balanced growth (5-10 yrs)\nsingle holding <= 25%"
    )
    # Normal English sentences starting with A/B must NOT be mis-expanded
    assert expand_option_choice("A custom plan with 4 rooms", opts) == "A custom plan with 4 rooms"
    assert expand_option_choice("All four rooms", opts) == "All four rooms"

    # ConsoleHuman expands letter and appends optional second-line note
    answers = iter(["A", "Exclude tobacco, alcohol, weapons, gambling."])
    monkeypatch.setattr("builtins.input", lambda _prompt: next(answers))
    console_human = ConsoleHuman(tmp_path / "console_h")
    req = HumanRequest(id="q_con", task_id="t1", agent_id="fm@t1", kind="question",
                       summary="Risk profile?", options=opts)
    con_ans = await asyncio.wait_for(console_human.ask(req), 3)
    assert con_ans.text == "Aggressive growth (10+ yrs)\nExclude tobacco, alcohol, weapons, gambling."

    # FileHuman expands letter prefix automatically
    file_human = FileHuman(tmp_path / "file_h", poll_interval_s=0.005, retry_invalid=True)
    req2 = HumanRequest(id="q_file", task_id="t1", agent_id="fm@t1", kind="question",
                        summary="Risk profile?", options=opts)
    t = asyncio.create_task(file_human.ask(req2))
    for _ in range(100):
        if (tmp_path / "file_h" / "pending" / "q_file.json").exists():
            break
        await asyncio.sleep(0.005)
    (tmp_path / "file_h" / "responses" / "q_file.json").write_text(
        json.dumps({"request_id": "q_file", "text": "B; max 25% single holding"}), encoding="utf-8"
    )
    file_ans = await asyncio.wait_for(t, 3)
    assert file_ans.text == "Balanced growth (5-10 yrs)\nmax 25% single holding"

    # TUI cli supports /revise and ABC expansion in /answer
    cmd, rid, body = _response_command("/revise rev_9 Fix line 15")
    assert (cmd, rid, body) == ("/revise", "rev_9", "Fix line 15")
    rev_req = HumanRequest(id="rev_9", task_id="t1", agent_id="lead", kind="review",
                           summary="Check", options=["approve", "revise", "reject"])
    assert _response(rev_req, cmd, body).decision == "revise"
    assert _response(req, "/answer", "A; no leverage").text == "Aggressive growth (10+ yrs)\nno leverage"


async def test_cli_revise_allows_incremental_direct_patch_under_strict_team_policy(tmp_path, monkeypatch):
    import os
    from test_eval_cases import write_cases
    from moumou.eval import cli
    from moumou.eval.cases import load_cases

    source = write_cases(tmp_path / "cases", source_kind="supplementary")
    readme = source / "README.md"
    readme.write_text(readme.read_text(encoding="utf-8").replace(
        " | [Task 2](scenario_1 with spaces/03_task_2.md)", "",
    ), encoding="utf-8")
    (source / "scenario_1 with spaces/03_task_2.md").unlink()
    case = load_cases(source)[0]
    destination = tmp_path / "inc-revise"

    planned = False

    def script(messages, tools):
        nonlocal planned
        names = {t.get("function", {}).get("name") for t in (tools or [])}
        if names == {"submit_lesson"}:
            return LLMResponse(tool_calls=[ToolCall(id="l", name="submit_lesson", args={"lessons": []})])
        sys_text = messages[0]["content"]
        brief = messages[1]["content"]
        # Revision round: Lead patches directly WITHOUT spawning 2 new specialist subtasks
        if "Mandatory Human Review Revision" in brief:
            if messages[-1]["role"] != "tool":
                return LLMResponse(
                    tool_calls=[ToolCall(id="p", name="write_file", args={"path": "notes.md", "content": "patched v2"})],
                    usage_present=True, tokens_in=15, tokens_out=5,
                )
            return LLMResponse(
                tool_calls=[ToolCall(id="s", name="submit_result", args={
                    "summary": "patched directly", "files": ["app.py", "notes.md"],
                })],
                usage_present=True, tokens_in=15, tokens_out=5,
            )
        # Round 1: Specialists finish cleanly
        if "original dev" in sys_text:
            if messages[-1]["role"] != "tool":
                return LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", args={"path": "app.py", "content": "print(1)\n"})])
            return LLMResponse(tool_calls=[ToolCall(id="s", name="submit_result", args={"summary": "dev ok", "files": ["app.py"]})])
        if "original qa" in sys_text:
            if messages[-1]["role"] != "tool":
                return LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", args={"path": "qa.md", "content": "qa ok\n"})])
            return LLMResponse(tool_calls=[ToolCall(id="s", name="submit_result", args={"summary": "qa ok", "files": ["qa.md"]})])
        if "original release" in sys_text:
            if messages[-1]["role"] != "tool":
                return LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", args={"path": "notes.md", "content": "v1\n"})])
            return LLMResponse(tool_calls=[ToolCall(id="s", name="submit_result", args={"summary": "rel ok", "files": ["notes.md"]})])
        # Round 1 Lead delegates dev, qa, release once
        if not planned:
            planned = True
            return LLMResponse(tool_calls=[ToolCall(id="plan", name="submit_plan", args={
                "reasoning": "split",
                "phase_time_target_s": 120,
                "later_tasks_time_target_s": 0,
                "subtasks": [
                    {"key": "d", "role": "dev", "goal": "write app.py", "deps": [], "inputs": [],
                     "acceptance": [{"kind": "file_exists", "target": "app.py"}]},
                    {"key": "q", "role": "qa", "goal": "check app.py", "deps": ["d"],
                     "inputs": [{"producer": "d", "path": "app.py"}],
                     "acceptance": [{"kind": "command", "target": "python3 -c \"print(1)\"", "expect": "0"}]},
                    {"key": "r", "role": "release", "goal": "write notes.md", "deps": ["d", "q"],
                     "inputs": [{"producer": "d", "path": "app.py"}, {"producer": "q", "path": "qa.md"}],
                     "acceptance": [{"kind": "file_exists", "target": "notes.md"}]},
                ],
            })])
        return LLMResponse(tool_calls=[ToolCall(id="done", name="submit_result", args={
            "summary": "v1 delivered", "files": ["app.py", "notes.md"],
        })])

    settings = LLMSettings(
        api_key="offline-key", model="offline-model",
        base_url="https://offline.invalid", timeout_s=5,
    )
    monkeypatch.setattr(LLMSettings, "from_env", classmethod(lambda cls, profile=None: settings))
    monkeypatch.setattr("moumou.adapters.DeepSeekClient", lambda **kwargs: FakeLLM(script))
    monkeypatch.setattr("moumou.eval.artifacts._code_version", lambda: {
        "git_commit": "a" * 40, "source_sha256": "b" * 64, "git_dirty": False,
    })
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)

    args = cli.parse_args([
        "--tasks", str(source), "--scenario", case.id, "--out", str(destination),
        "--human", "files", "--require-declared-inputs", "--review-revisions", "1",
    ])
    suite = asyncio.create_task(cli.run_suite(args, [case]))
    reviews = 0

    async def controller():
        nonlocal reviews
        answered = set()
        pending = destination / case.id / "human/pending"
        while not suite.done():
            for path in sorted(pending.glob("*.json")):
                if path.stem in answered:
                    continue
                req = json.loads(path.read_text(encoding="utf-8"))["request"]
                reviews += 1
                if reviews == 1:
                    await asyncio.sleep(0.08)  # simulated human review wait
                    reply_obj = {"request_id": req["id"], "decision": "revise", "text": "Fix line 1 of notes.md"}
                else:
                    reply_obj = {"request_id": req["id"], "decision": "approve", "text": "Looks good"}
                target = destination / case.id / "human/responses" / f"{req['id']}.json"
                tmp = target.with_suffix(".tmp")
                tmp.write_text(json.dumps(reply_obj), encoding="utf-8")
                os.replace(tmp, target)
                answered.add(path.stem)
            await asyncio.sleep(0.005)

    ctrl = asyncio.create_task(controller())
    try:
        code, _ = await asyncio.wait_for(asyncio.gather(suite, ctrl), timeout=15)
    finally:
        for t in (suite, ctrl):
            if not t.done():
                t.cancel()
        await asyncio.gather(suite, ctrl, return_exceptions=True)

    assert code == 0 and reviews == 2
    manifest = json.loads((destination / "test.json").read_text(encoding="utf-8"))
    task_rec = manifest["scenarios"][0]["tasks"][0]
    assert task_rec["quality_status"] == "human_accepted"
    assert task_rec["observed_subtasks"] == 0, "incremental revision should succeed without forced subtasks"
    assert task_rec["human_wait_s"] >= 0.05, "phase_clock must retain round-1 human review wait"


async def test_sse_stream_retries_on_in_stream_error_and_premature_empty_eof(monkeypatch):
    async def fast_sleep(_delay: float) -> None:
        return None

    monkeypatch.setattr(asyncio, "sleep", fast_sleep)
    attempts = 0

    def handler(_request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=b'data: {"error":{"message":"server overloaded"}}\n\n',
            )
        if attempts == 2:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=b": keepalive only, premature EOF\n\n",
            )
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=(
                b'data: {"model":"deepseek-flash","choices":[{"delta":{"content":"ok-after-sse-retry"}}]}\n\n'
                b"data: [DONE]\n\n"
            ),
        )

    client = DeepSeekClient(
        api_key="sk-test",
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        timeout_s=10.0,
        max_retries=3,
        stream=True,
        transport=httpx.MockTransport(handler),
    )
    diag: list[dict] = []
    try:
        resp = await client.chat([{"role": "user", "content": "hi"}], diag=diag)
    finally:
        await client.aclose()

    assert attempts == 3
    assert resp.content == "ok-after-sse-retry"
    assert [d["status"] for d in diag] == ["transport_error", "transport_error", 200]


async def test_concurrent_tools_serialize_when_approval_required(tmp_path):
    slow = _SlowReadTool(delay_s=0.05)
    tools = ToolRegistry()
    tools.register_all(slow, *(t for t in default_tools() if t.name != "read_file"))

    def responder(messages, _tools):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return LLMResponse(tool_calls=[
                ToolCall(id="r1", name="read_file", args={"path": "1.txt"}),
                ToolCall(id="r2", name="read_file", args={"path": "2.txt"}),
            ])
        return LLMResponse(tool_calls=[
            ToolCall(id="done", name="submit_result", args={"summary": "ok", "files": []})
        ])

    with Engine(
        FakeLLM(responder),
        tools=tools,
        settings=Settings(
            root=tmp_path,
            memory_enabled=False,
            role_review_enabled=False,
            approval={"fs_read": True},
        ),
    ) as engine:
        engine.submit("Read 2 files with approval required")
        await engine.run()

    # Must run strictly serially (start/end 1 before start/end 2) when approval is required
    assert slow.events == ["start:1.txt", "end:1.txt", "start:2.txt", "end:2.txt"]


# -- R4 Scenario 1 root-cause fixes: json_key target validation & cross-task QA coverage --


def test_validate_check_rejects_colon_in_json_key_target_and_traversal():
    from moumou.contracts import Acceptance
    from moumou.orchestrator.acceptance import validate_check

    with pytest.raises(ValueError, match="json_key target must be a relative file path without ':'"):
        validate_check(Acceptance(kind="json_key", target="qa_results.json:verdict", expect="PASS"))

    with pytest.raises(ValueError, match="without ':'"):
        validate_check(Acceptance(kind="file_exists", target="bad:name.txt"))

    with pytest.raises(ValueError, match="relative path"):
        validate_check(Acceptance(kind="file_exists", target="../escape.txt"))

    # Valid json_key still passes
    validate_check(Acceptance(kind="json_key", target="qa_results.json", expect="verdict=PASS"))


async def test_cross_task_qa_coverage_inherits_unchanged_prior_product_files(tmp_path, monkeypatch):
    import os
    from test_eval_cases import write_cases
    from moumou.eval import cli
    from moumou.eval.cases import load_cases

    source = write_cases(tmp_path / "cases", source_kind="supplementary")
    case = load_cases(source)[0]
    destination = tmp_path / "cross-qa"
    planned_roots: set[str] = set()

    def script(messages, tools):
        names = {t.get("function", {}).get("name") for t in (tools or [])}
        if names == {"submit_lesson"}:
            return LLMResponse(tool_calls=[ToolCall(id="l", name="submit_lesson", args={"lessons": []})])
        sys_text = messages[0]["content"]
        brief = messages[1]["content"]
        is_t2 = case.task2 is not None and brief.startswith("## Task\n" + case.task2)
        if "original dev" in sys_text:
            if "dashboard" in brief.lower():
                if messages[-1]["role"] != "tool":
                    return LLMResponse(tool_calls=[
                        ToolCall(id="w", name="write_file", args={"path": "app.py", "content": "print('v2')\n"})
                    ])
                return LLMResponse(tool_calls=[ToolCall(id="s", name="submit_result", args={
                    "summary": "dev v2 updated app.py only", "files": ["app.py"],
                })])
            if messages[-1]["role"] != "tool":
                return LLMResponse(tool_calls=[
                    ToolCall(id="w1", name="write_file", args={"path": "app.py", "content": "print('v1')\n"}),
                    ToolCall(id="w2", name="write_file", args={"path": "static/app.js", "content": "console.log(1);\n"}),
                ])
            return LLMResponse(tool_calls=[ToolCall(id="s", name="submit_result", args={
                "summary": "dev v1", "files": ["app.py", "static/app.js"],
            })])
        if "original qa" in sys_text:
            if messages[-1]["role"] != "tool":
                return LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", args={"path": "qa.md", "content": "ok\n"})])
            return LLMResponse(tool_calls=[ToolCall(id="s", name="submit_result", args={"summary": "qa ok", "files": ["qa.md"]})])
        if "original release" in sys_text:
            fname = "DASHBOARD.md" if "dashboard" in brief.lower() else "README.md"
            if messages[-1]["role"] != "tool":
                return LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", args={"path": fname, "content": "doc\n"})])
            return LLMResponse(tool_calls=[ToolCall(id="s", name="submit_result", args={"summary": "rel ok", "files": [fname]})])
        # Lead
        root_key = "t2" if is_t2 else "t1"
        if root_key not in planned_roots:
            planned_roots.add(root_key)
            if not is_t2:
                return LLMResponse(tool_calls=[ToolCall(id="p1", name="submit_plan", args={
                    "reasoning": "t1 split", "phase_time_target_s": 120, "later_tasks_time_target_s": 120,
                    "subtasks": [
                        {"key": "d", "role": "dev", "goal": "build booking app", "deps": [], "inputs": [],
                         "acceptance": [{"kind": "file_exists", "target": "app.py"}, {"kind": "file_exists", "target": "static/app.js"}]},
                        {"key": "q", "role": "qa", "goal": "verify v1", "deps": ["d"],
                         "inputs": [{"producer": "d", "path": "app.py"}, {"producer": "d", "path": "static/app.js"}],
                         "acceptance": [{"kind": "command", "target": "python3 -c \"print(1)\"", "expect": "0"}]},
                        {"key": "r", "role": "release", "goal": "write README", "deps": ["d", "q"],
                         "inputs": [{"producer": "d", "path": "app.py"}, {"producer": "q", "path": "qa.md"}],
                         "acceptance": [{"kind": "file_exists", "target": "README.md"}]},
                    ],
                })])
            # Task 2: dev updates ONLY app.py; qa tests ONLY app.py; static/app.js is unchanged from t1!
            return LLMResponse(tool_calls=[ToolCall(id="p2", name="submit_plan", args={
                "reasoning": "t2 split", "phase_time_target_s": 120, "later_tasks_time_target_s": 0,
                "subtasks": [
                    {"key": "d2", "role": "dev", "goal": "extend dashboard in app.py", "deps": ["t1"],
                     "inputs": [{"producer": "t1", "path": "app.py"}],
                     "acceptance": [{"kind": "file_exists", "target": "app.py"}]},
                    {"key": "q2", "role": "qa", "goal": "verify dashboard in app.py", "deps": ["d2"],
                     "inputs": [{"producer": "d2", "path": "app.py"}],
                     "acceptance": [{"kind": "command", "target": "python3 -c \"print(2)\"", "expect": "0"}]},
                    {"key": "r2", "role": "release", "goal": "write dashboard docs", "deps": ["d2", "q2"],
                     "inputs": [{"producer": "d2", "path": "app.py"}, {"producer": "q2", "path": "qa.md"}],
                     "acceptance": [{"kind": "file_exists", "target": "DASHBOARD.md"}]},
                ],
            })])
        # Final delivery includes unchanged static/app.js inherited from t1!
        files = ["app.py", "static/app.js", "DASHBOARD.md" if is_t2 else "README.md"]
        return LLMResponse(tool_calls=[ToolCall(id="done", name="submit_result", args={
            "summary": f"{root_key} delivered", "files": files,
        })])

    settings = LLMSettings(
        api_key="offline-key", model="offline-model",
        base_url="https://offline.invalid", timeout_s=5,
    )
    monkeypatch.setattr(LLMSettings, "from_env", classmethod(lambda cls, profile=None: settings))
    monkeypatch.setattr("moumou.adapters.DeepSeekClient", lambda **kwargs: FakeLLM(script))
    monkeypatch.setattr("moumou.eval.artifacts._code_version", lambda: {
        "git_commit": "a" * 40, "source_sha256": "b" * 64, "git_dirty": False,
    })
    monkeypatch.delenv("SERPAPI_API_KEY", raising=False)

    args = cli.parse_args([
        "--tasks", str(source), "--scenario", case.id, "--out", str(destination),
        "--human", "files", "--require-declared-inputs",
    ])
    suite = asyncio.create_task(cli.run_suite(args, [case]))

    async def controller():
        answered = set()
        pending = destination / case.id / "human/pending"
        while not suite.done():
            for path in sorted(pending.glob("*.json")):
                if path.stem in answered:
                    continue
                req = json.loads(path.read_text(encoding="utf-8"))["request"]
                target = destination / case.id / "human/responses" / f"{req['id']}.json"
                tmp = target.with_suffix(".tmp")
                tmp.write_text(json.dumps({
                    "request_id": req["id"], "decision": "approve", "text": "Approved",
                }), encoding="utf-8")
                os.replace(tmp, target)
                answered.add(path.stem)
            await asyncio.sleep(0.005)

    ctrl = asyncio.create_task(controller())
    try:
        code, _ = await asyncio.wait_for(asyncio.gather(suite, ctrl), timeout=20)
    finally:
        for t in (suite, ctrl):
            if not t.done():
                t.cancel()
        await asyncio.gather(suite, ctrl, return_exceptions=True)

    assert code == 0
    manifest = json.loads((destination / "test.json").read_text(encoding="utf-8"))
    assert manifest["status"] == "human_accepted"
    assert len(manifest["scenarios"][0]["tasks"]) == 2
    assert all(t["root_status"] == "DONE" and t["root_machine_accepted"] is True
               for t in manifest["scenarios"][0]["tasks"])


def test_delivery_quality_resolves_subdir_webroot_assets(tmp_path):
    from moumou.contracts import TaskNode, TaskResult
    from moumou.eval.delivery_quality import DeliveryQualityError, validate_delivery

    (tmp_path / "web").mkdir()
    (tmp_path / "web" / "index.html").write_text(
        '<link rel="stylesheet" href="/styles.css"><script src="/app.js"></script>\n',
        encoding="utf-8",
    )
    (tmp_path / "web" / "styles.css").write_text("body{}\n", encoding="utf-8")
    (tmp_path / "web" / "app.js").write_text("console.log(1);\n", encoding="utf-8")

    root = TaskNode(id="t1", project_id="p", conversation_id="c", goal="web", role="lead")

    # Passes when web/styles.css and web/app.js are explicitly declared
    validate_delivery(root, tmp_path, TaskResult(
        summary="ok", files=["web/index.html", "web/styles.css", "web/app.js"],
    ))

    # Also resolves mounted static prefixes from nested package dirs (e.g. app/static/index.html -> /static/app.js)
    (tmp_path / "app" / "static").mkdir(parents=True)
    (tmp_path / "app" / "static" / "index.html").write_text(
        '<link rel="stylesheet" href="/static/styles.css"><script src="/static/app.js"></script>\n',
        encoding="utf-8",
    )
    (tmp_path / "app" / "static" / "styles.css").write_text("body{}\n", encoding="utf-8")
    (tmp_path / "app" / "static" / "app.js").write_text("console.log(2);\n", encoding="utf-8")
    validate_delivery(root, tmp_path, TaskResult(
        summary="ok nested static",
        files=["app/static/index.html", "app/static/styles.css", "app/static/app.js"],
    ))

    # Still rejects if web/app.js exists but is omitted from result.files
    with pytest.raises(DeliveryQualityError, match="undeclared_reference"):
        validate_delivery(root, tmp_path, TaskResult(
            summary="missing js", files=["web/index.html", "web/styles.css"],
        ))

    # Still rejects genuinely missing references
    (tmp_path / "web" / "index.html").write_text('<script src="/missing.js"></script>\n', encoding="utf-8")
    with pytest.raises(DeliveryQualityError, match="missing_reference"):
        validate_delivery(root, tmp_path, TaskResult(summary="broken", files=["web/index.html"]))


def test_parallel_qa_release_and_fast_test_prompt_guidance():
    from types import SimpleNamespace
    from moumou.contracts import TaskNode
    from moumou.eval.team import TeamContextBuilder
    from moumou.prompts import FRAMEWORK_RULES, PLANNER_PROMPT

    roles = [
        SimpleNamespace(name="lead", title="Technical Lead", description="Lead role."),
        SimpleNamespace(name="dev", title="Software Developer", description="Dev role."),
        SimpleNamespace(name="qa", title="Test Engineer", description="QA role."),
        SimpleNamespace(name="release", title="Release Manager", description="Release role."),
    ]
    scenario = SimpleNamespace(leader="lead", roles=roles)
    ctx = TeamContextBuilder.__new__(TeamContextBuilder)
    ctx.scenario = scenario
    ctx.shared_requirement_roles = ("dev", "qa", "release")
    ctx.minimum_specialists = 2
    ctx.required_delivery_roles = ("dev", "qa")
    ctx.prior_context = {}
    ctx.source_tools_available = False
    ctx.source_quote_available = False
    ctx.artifact_quote_available = False
    ctx.source_audit_available = False

    def render_sys(role_name: str) -> str:
        role = next(r for r in roles if r.name == role_name)
        node = TaskNode(id="t1", project_id="p", conversation_id="c", goal="g", role=role_name)
        sys_prompt, _ = ctx._render(node, role, [], [], [], 1000, 1000, 1000, history_text="")
        return sys_prompt

    lead_sys = render_sys("lead")
    qa_sys = render_sys("qa")
    release_sys = render_sys("release")
    dev_sys = render_sys("dev")

    assert "launch qa and release in parallel with deps=[dev]" in lead_sys
    assert "do not re-declare dev code files in files" in release_sys
    assert "complete draft" in release_sys
    assert ".moumou-tmp/" in qa_sys and "acceptance_files" in qa_sys
    assert "no multi-second sleeps" in qa_sys and "no multi-second sleeps" in dev_sys
    assert "re-running a full pytest suite" in PLANNER_PROMPT
    assert ".moumou-tmp/" in FRAMEWORK_RULES and "no multi-second sleeps" in FRAMEWORK_RULES


@pytest.mark.skipif(not workspace_sandbox_available(), reason="macOS sandbox-exec unavailable")
async def test_sandbox_exec_pytest_does_not_escape_to_parent_pyproject(tmp_path):
    """Regression: pytest inside a nested acceptance root under a repo with pyproject.toml."""
    import sys

    (tmp_path / "pyproject.toml").write_text("[tool.pytest.ini_options]\n", encoding="utf-8")
    private_root = tmp_path / "run"
    acc = private_root / "scenario_1" / "workspaces" / ".framework" / "dev" / "acceptance" / "abc123"
    acc.mkdir(parents=True)
    (acc / "test_sample.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")

    res = await run_workspace_command(
        f'"{sys.executable}" -m pytest test_sample.py -q -p no:cacheprovider',
        acc,
        15.0,
        private_root,
    )
    assert res.ok, f"pytest inside sandbox failed: {res.stdout}\n{res.stderr}\n{res.error}"
    assert "1 passed" in res.stdout


async def test_search_budget_reuses_pooled_transport_across_calls(tmp_path, monkeypatch):
    """SearchBudgetTool keeps a pooled AsyncHTTPTransport open across calls until aclose()."""
    from moumou.eval.search_budget import SearchBudgetTool
    from moumou.tools.search import WebSearchTool

    created: list[object] = []
    closed: list[object] = []

    class TrackingTransport(httpx.AsyncBaseTransport):
        def __init__(self, **kwargs):
            self.calls = 0
            self.kwargs = kwargs
            created.append(self)

        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            self.calls += 1
            body = json.dumps({
                "search_metadata": {"status": "Success"},
                "organic_results": [{"title": f"R{self.calls}", "link": f"https://ex.com/{self.calls}", "snippet": "ok"}],
            })
            return httpx.Response(200, content=body.encode("utf-8"))

        async def aclose(self) -> None:
            closed.append(self)

    monkeypatch.setenv("HTTPS_PROXY", "http://127.0.0.1:8888")
    monkeypatch.setattr("moumou.eval.search_budget.httpx.AsyncHTTPTransport", TrackingTransport)

    delegate = WebSearchTool(api_key="serpapi-test")
    tool = SearchBudgetTool(tmp_path / "search", max_requests=4, delegate=delegate)
    ctx = ToolContext(task_id="t1", agent_id="dev@t1", workspace=tmp_path)

    r1 = await tool.run({"query": "first query"}, ctx)
    r2 = await tool.run({"query": "second query"}, ctx)

    assert r1.ok and r2.ok
    assert len(created) == 1
    assert created[0].kwargs.get("proxy") == "http://127.0.0.1:8888"
    assert created[0].calls == 2
    assert closed == []

    await tool.aclose()
    assert len(closed) == 1


async def test_deepseek_adaptive_reasoning_override_from_stream_context():
    """DeepSeekClient upgrades reasoning_effort='none' to override only for that call."""
    from moumou.adapters.llm import STREAM_CONTEXT

    seen_efforts: list[object] = []

    class CaptureTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            body = json.loads(request.content.decode("utf-8"))
            seen_efforts.append(body.get("reasoning_effort"))
            return httpx.Response(
                200,
                content=json.dumps({
                    "model": "deepseek-flash",
                    "choices": [{"message": {"content": "ok"}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }).encode("utf-8"),
            )

    client_none = DeepSeekClient(
        api_key="sk-test",
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        reasoning_effort="none",
        stream=False,
        transport=CaptureTransport(),
    )
    client_high = DeepSeekClient(
        api_key="sk-test",
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        reasoning_effort="high",
        stream=False,
        transport=CaptureTransport(),
    )
    try:
        await client_none.chat([{"role": "user", "content": "plain"}])
        tok = STREAM_CONTEXT.set({"reasoning_effort_override": "low"})
        try:
            await client_none.chat([{"role": "user", "content": "escalated"}])
            await client_high.chat([{"role": "user", "content": "stay-high"}])
        finally:
            STREAM_CONTEXT.reset(tok)
        await client_none.chat([{"role": "user", "content": "back-to-none"}])
    finally:
        await client_none.aclose()
        await client_high.aclose()

    assert seen_efforts == ["none", "low", "high", "none"]


async def test_worker_escalates_reasoning_on_tool_error_and_resets_after_clean_turn(tmp_path):
    """Tool errors trigger 1-turn reasoning_effort_override='low' then reset to default."""
    from moumou.adapters.llm import STREAM_CONTEXT

    observed_overrides: list[object] = []

    def responder(messages, _tools):
        ctx = STREAM_CONTEXT.get() or {}
        observed_overrides.append(ctx.get("reasoning_effort_override"))
        step = sum(1 for m in messages if m.get("role") == "assistant") + 1
        if step == 1:
            # Missing path -> read_file returns ok=False
            return LLMResponse(tool_calls=[
                ToolCall(id="c1", name="read_file", args={"path": "does_not_exist.txt"}),
            ])
        if step == 2:
            # Clean tool call -> clears override for step 3
            return LLMResponse(tool_calls=[
                ToolCall(id="c2", name="list_files", args={}),
            ])
        return LLMResponse(content="Done after recovery.")

    with Engine(
        FakeLLM(responder),
        settings=Settings(root=tmp_path, memory_enabled=False, role_review_enabled=False),
    ) as engine:
        task = engine.submit("Read missing file then recover")
        report = await engine.run()
        events = engine.trace.query(task.id)

    assert report.done == 1
    assert observed_overrides == [None, "low", None]
    llm_events = [e for e in events if e.kind == "llm"]
    assert llm_events[0].payload.get("reasoning_effort_override") is None
    assert llm_events[1].payload.get("reasoning_effort_override") == "low"
    assert llm_events[2].payload.get("reasoning_effort_override") is None


async def test_deepseek_backfills_reasoning_content_on_none_to_low_escalation():
    """Escalating from none to low backfills missing reasoning_content only after last user turn."""
    from moumou.adapters.llm import STREAM_CONTEXT

    captured_payloads: list[dict] = []

    class CaptureTransport(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
            captured_payloads.append(json.loads(request.content.decode("utf-8")))
            return httpx.Response(
                200,
                content=json.dumps({
                    "model": "deepseek-flash",
                    "choices": [{"message": {"content": "recovered"}}],
                    "usage": {"prompt_tokens": 1, "completion_tokens": 1, "total_tokens": 2},
                }).encode("utf-8"),
            )

    client = DeepSeekClient(
        api_key="sk-test",
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        reasoning_effort="none",
        stream=False,
        transport=CaptureTransport(),
    )
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "first"},
        {"role": "assistant", "content": "old reply"},
        {"role": "user", "content": "second"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [{"id": "c1", "type": "function", "function": {"name": "x", "arguments": "{}"}}],
        },
        {"role": "tool", "tool_call_id": "c1", "content": "failed"},
    ]
    try:
        await client.chat(messages)
        tok = STREAM_CONTEXT.set({"reasoning_effort_override": "low"})
        try:
            await client.chat(messages)
        finally:
            STREAM_CONTEXT.reset(tok)
    finally:
        await client.aclose()

    # Caller's list/dicts remain unmutated
    assert "reasoning_content" not in messages[2]
    assert "reasoning_content" not in messages[4]

    plain_msgs = captured_payloads[0]["messages"]
    assert captured_payloads[0]["reasoning_effort"] == "none"
    assert "reasoning_content" not in plain_msgs[4]

    esc_msgs = captured_payloads[1]["messages"]
    assert captured_payloads[1]["reasoning_effort"] == "low"
    assert "reasoning_content" not in esc_msgs[2]
    assert esc_msgs[4]["reasoning_content"] == ""


async def test_apply_patch_rejects_noop_patch(tmp_path):
    """ApplyPatchTool returns ok=False when old == new produces no file change."""
    from moumou.tools import default_tools

    tools = {t.name: t for t in default_tools()}
    ctx = ToolContext(agent_id="a", task_id="t", workspace=tmp_path)
    (tmp_path / "sample.py").write_text("x = 1\n", encoding="utf-8")

    res = await tools["apply_patch"].run({"path": "sample.py", "old": "x = 1", "new": "x = 1"}, ctx)
    assert not res.ok
    assert "no change" in (res.error or "").lower()


def test_delivery_quality_resolves_workspace_relative_prose_references_in_subdirs(tmp_path):
    """Subdirectory docs mentioning workspace-relative files (e.g. docs/API.md) resolve cleanly."""
    from moumou.contracts import TaskNode, TaskResult
    from moumou.eval.delivery_quality import DeliveryQualityError, validate_delivery

    root = TaskNode(id="t1", project_id="p", conversation_id="c", role="lead", goal="Deliver docs")
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs" / "LAUNCH.md").write_text("See `docs/API.md` for endpoints.\n", encoding="utf-8")
    (tmp_path / "docs" / "API.md").write_text("# API\n", encoding="utf-8")

    # Passes when both files are declared
    validate_delivery(root, tmp_path, TaskResult(files=["docs/LAUNCH.md", "docs/API.md"]))

    # Fails with undeclared_reference if docs/API.md exists on disk but is omitted
    with pytest.raises(DeliveryQualityError, match="undeclared_reference"):
        validate_delivery(root, tmp_path, TaskResult(files=["docs/LAUNCH.md"]))

    # Fails with missing_reference if target does not exist anywhere
    (tmp_path / "docs" / "LAUNCH.md").write_text("See `docs/MISSING.md`.\n", encoding="utf-8")
    with pytest.raises(DeliveryQualityError, match="missing_reference"):
        validate_delivery(root, tmp_path, TaskResult(files=["docs/LAUNCH.md"]))

    # Rejects private secret references even through workspace-relative fallback
    (tmp_path / "secrets").mkdir()
    (tmp_path / "secrets" / ".env.txt").write_text("SECRET=1\n", encoding="utf-8")
    (tmp_path / "docs" / "LAUNCH.md").write_text("See `secrets/.env.txt`.\n", encoding="utf-8")
    with pytest.raises(DeliveryQualityError, match="private_reference"):
        validate_delivery(root, tmp_path, TaskResult(files=["docs/LAUNCH.md"]))


def test_delegation_rejects_contradictory_file_acceptance_checks(tmp_path):
    """Delegation.validate rejects subtasks that require and forbid the same normalized path."""
    from moumou.orchestrator.delegation import DelegationError

    with Engine(
        FakeLLM(lambda _m, _t: LLMResponse(content="ok")),
        settings=Settings(root=tmp_path, memory_enabled=False, role_review_enabled=False),
    ) as engine:
        parent = engine.submit("Parent task")
        with pytest.raises(DelegationError, match="contradictory acceptance"):
            engine.delegation.apply(parent, {
                "roles": [{"name": "qa", "title": "QA", "description": "Tests software.", "reason": "Verify deliverables."}],
                "subtasks": [{
                    "key": "qa_task",
                    "role": "qa",
                    "goal": "Run QA checks.",
                    "acceptance": [
                        {"kind": "file_contains", "target": "./qa/report.md", "expect": "PASS"},
                        {"kind": "file_not_exists", "target": "qa/report.md"},
                    ],
                }],
            })

        # Distinct paths pass cleanly
        created = engine.delegation.apply(parent, {
            "roles": [{"name": "qa", "title": "QA", "description": "Tests software.", "reason": "Verify deliverables."}],
            "subtasks": [{
                "key": "qa_ok",
                "role": "qa",
                "goal": "Run QA checks.",
                "acceptance": [
                    {"kind": "file_contains", "target": "qa/report.md", "expect": "PASS"},
                    {"kind": "file_not_exists", "target": "qa/fail.flag"},
                ],
            }],
        })
        assert len(created) == 1


async def test_unparsed_tool_arguments_return_explicit_retry_guidance(tmp_path):
    """Truncated/unparsed tool JSON must return invalid_tool_arguments, not protected_path."""
    seen_errors: list[str] = []

    def first_and_record(messages, tools):
        tool_msgs = [m for m in messages if m.get("role") == "tool"]
        if not tool_msgs:
            return LLMResponse(
                content="",
                tool_calls=[ToolCall(
                    id="c1",
                    name="write_file",
                    args={"__unparsed__": '{"path": "deck.html", "content": "<html>...'},
                )],
            )
        seen_errors.append(str(tool_msgs[-1].get("content", "")))
        return LLMResponse(
            content="",
            tool_calls=[ToolCall(id="c2", name="submit_result", args={"summary": "ok", "files": []})],
        )

    with Engine(
        FakeLLM(first_and_record),
        settings=Settings(root=tmp_path, memory_enabled=False, role_review_enabled=False),
    ) as engine:
        root = engine.submit("Write concise deck")
        await engine.run()
        done = engine.repo.get(root.id)
        assert done is not None and done.status == "DONE"
        assert seen_errors
        assert "invalid_tool_arguments" in seen_errors[0]
        assert "protected_path" not in seen_errors[0]
        assert "append" in seen_errors[0]


async def test_period2_tool_cycle_escalates_steers_and_blocks(tmp_path):
    """A repeating 2-step tool cycle triggers low-effort escalation, steering, and hard block."""
    from moumou.adapters.llm import STREAM_CONTEXT

    observed_overrides: list[object] = []
    seen_tools: list[str] = []
    step = 0

    def script(messages, _tools):
        nonlocal step
        step += 1
        observed_overrides.append((STREAM_CONTEXT.get() or {}).get("reasoning_effort_override"))
        if step in {1, 3, 5}:
            return LLMResponse(tool_calls=[ToolCall(
                id=f"w{step}", name="write_file", args={"path": "note.txt", "content": "same"},
            )])
        if step in {2, 4, 6}:
            return LLMResponse(tool_calls=[ToolCall(
                id=f"r{step}", name="run_python", args={"code": "print('same')"},
            )])
        seen_tools.extend(str(m.get("content", "")) for m in messages if m.get("role") == "tool")
        steering = [m for m in messages if "repeating the same" in str(m.get("content", "")).lower()]
        assert steering, "expected steering guidance after cycle detection"
        return LLMResponse(tool_calls=[ToolCall(
            id="done", name="submit_result", args={"summary": "broke out of loop", "files": ["note.txt"]},
        )])

    with Engine(
        FakeLLM(script),
        settings=Settings(
            root=tmp_path, memory_enabled=False, role_review_enabled=False,
            execution_progress_enabled=False,
        ),
    ) as engine:
        root = engine.submit("Write note cleanly", budget=Budget(max_steps=12))
        report = await engine.run()
        events = engine.trace.query(root.id)

    assert report.done == 1
    assert step == 7
    # Cycle finishes 2nd repeat at step 4 ([w, r, w, r]) -> step 5 escalated;
    # step 6 ([w, r, w, r, w, r]) hits 3rd repeat hard block -> step 7 escalated.
    assert observed_overrides[4] == "low"
    assert observed_overrides[6] == "low"
    assert any("repeating_tool_cycle" in msg for msg in seen_tools)
    run_py_events = [e for e in events if e.kind == "tool" and e.name == "run_python"]
    assert len(run_py_events) == 2
    blocked = [e for e in events if e.kind == "task" and e.name == "tool_cycle_blocked"]
    assert len(blocked) == 1 and blocked[0].payload["period"] == 2 and blocked[0].payload["repeats"] == 3


async def test_noop_write_preserves_execution_progress_cache(tmp_path):
    """Overwriting a file with identical bytes must not wipe ExecutionProgress cache."""
    observations: list[str] = []
    step = 0

    def script(messages, _tools):
        nonlocal step
        step += 1
        if step == 1:
            return LLMResponse(tool_calls=[ToolCall(id="w1", name="write_file", args={"path": "doc.md", "content": "hello\n"})])
        if step == 2:
            return LLMResponse(tool_calls=[ToolCall(id="p1", name="run_python", args={"code": "print('checked')"})])
        if step == 3:
            # Identical bytes overwrite (changes mtime only, not content)
            return LLMResponse(tool_calls=[ToolCall(id="w2", name="write_file", args={"path": "doc.md", "content": "hello\n"})])
        if step == 4:
            # Should hit duplicate_execution_no_progress instead of running again
            return LLMResponse(tool_calls=[ToolCall(id="p2", name="run_python", args={"code": "print('checked')"})])
        if step == 5:
            # Real content change clears cache
            return LLMResponse(tool_calls=[ToolCall(id="w3", name="write_file", args={"path": "doc.md", "content": "hello world\n"})])
        if step == 6:
            return LLMResponse(tool_calls=[ToolCall(id="p3", name="run_python", args={"code": "print('checked')"})])
        observations.extend(str(m.get("content", "")) for m in messages if m.get("role") == "tool")
        return LLMResponse(tool_calls=[ToolCall(id="fin", name="submit_result", args={"summary": "ok", "files": ["doc.md"]})])

    with Engine(
        FakeLLM(script),
        settings=Settings(
            root=tmp_path, memory_enabled=False, role_review_enabled=False,
            execution_progress_enabled=True,
        ),
    ) as engine:
        root = engine.submit("Check doc twice cleanly")
        report = await engine.run()
        events = engine.trace.query(root.id)

    assert report.done == 1
    run_py_execs = [e for e in events if e.kind == "tool" and e.name == "run_python"]
    assert len(run_py_execs) == 2
    skips = [e for e in events if e.kind == "task" and e.name == "execution_repeat_skipped"]
    assert len(skips) == 1
    assert any("duplicate_execution_no_progress" in obs for obs in observations)


async def test_non_teacher_root_wakeup_and_retry_escalate_reasoning_to_low(tmp_path):
    """Any node on retry (retries>0) and any non-teacher root error/blocker wakeup (wakeups>0) escalate to low."""
    from moumou.adapters.llm import STREAM_CONTEXT

    # 1. Child retry (retries > 0) escalates worker attempt 2 to "low"; clean deps_satisfied keeps root at None
    retry_overrides: list[tuple[str, object]] = []
    worker_calls = 0

    def retry_script(messages, _tools):
        nonlocal worker_calls
        system = str(messages[0].get("content", ""))
        brief = str(messages[1].get("content", ""))
        override = (STREAM_CONTEXT.get() or {}).get("reasoning_effort_override")
        if "You are the lead agent" not in system:
            worker_calls += 1
            retry_overrides.append(("worker", override))
            if worker_calls == 1:
                return LLMResponse(tool_calls=[ToolCall(id="bad", name="submit_result", args={"summary": "missing", "files": []})])
            if worker_calls == 2:
                return LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", args={"path": "out.txt", "content": "ok"})])
            return LLMResponse(tool_calls=[ToolCall(id="ok", name="submit_result", args={"summary": "ready", "files": ["out.txt"]})])

        if "(this task has no upstream dependencies)" in brief:
            retry_overrides.append(("root_init", override))
            return LLMResponse(tool_calls=[ToolCall(
                id="plan", name="submit_plan",
                args={
                    "reasoning": "Delegate work",
                    "roles": [{"name": "worker", "title": "Worker", "description": "Writes file", "reason": "Specialist"}],
                    "subtasks": [{
                        "key": "w1", "role": "worker", "goal": "Produce out.txt", "deps": [],
                        "acceptance": [{"kind": "file_exists", "target": "out.txt"}],
                    }],
                },
            )])
        retry_overrides.append(("root_clean_wakeup", override))
        return LLMResponse(tool_calls=[ToolCall(id="root_done", name="submit_result", args={"summary": "done", "files": ["out.txt"]})])

    with Engine(
        FakeLLM(retry_script),
        settings=Settings(root=tmp_path / "retry_run", memory_enabled=False, role_review_enabled=False),
    ) as engine:
        engine.submit("Coordinate worker task", budget=Budget(max_steps=12, max_retries=1))
        report = await engine.run()

    assert report.done == 2
    worker_entries = [ov for tag, ov in retry_overrides if tag == "worker"]
    assert worker_entries[0] is None and worker_entries[1] == "low"
    assert ("root_clean_wakeup", None) in retry_overrides

    # 2. Root error wakeup (wakeups > 0, e.g. upstream_failed_review) escalates even when not teacher_root
    wakeup_overrides: list[tuple[str, object]] = []

    def wakeup_script(messages, _tools):
        system = str(messages[0].get("content", ""))
        brief = str(messages[1].get("content", ""))
        override = (STREAM_CONTEXT.get() or {}).get("reasoning_effort_override")
        if "You are the lead agent" not in system:
            wakeup_overrides.append(("child", override))
            if "First attempt" in brief:
                return LLMResponse(tool_calls=[ToolCall(id="fail", name="submit_result", args={"summary": "missing", "files": []})])
            if messages[-1]["role"] != "tool":
                return LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", args={"path": "out.txt", "content": "recovered"})])
            return LLMResponse(tool_calls=[ToolCall(id="ok", name="submit_result", args={"summary": "ready", "files": ["out.txt"]})])

        if "(this task has no upstream dependencies)" in brief:
            wakeup_overrides.append(("root_init", override))
            return LLMResponse(tool_calls=[ToolCall(
                id="plan1", name="submit_plan",
                args={
                    "reasoning": "Delegate work",
                    "roles": [{"name": "worker", "title": "Worker", "description": "Writes file", "reason": "Specialist"}],
                    "subtasks": [{
                        "key": "w1", "role": "worker", "goal": "First attempt out.txt", "deps": [],
                        "acceptance": [{"kind": "file_exists", "target": "out.txt"}],
                    }],
                },
            )])
        if "FAILED" in brief:
            wakeup_overrides.append(("root_error_wakeup", override))
            return LLMResponse(tool_calls=[ToolCall(
                id="plan2", name="submit_plan",
                args={
                    "reasoning": "Replace failed child",
                    "roles": [],
                    "subtasks": [{
                        "key": "w2", "role": "worker", "goal": "Replacement out.txt", "deps": [],
                        "replaces": "t1.w1",
                        "acceptance": [{"kind": "file_exists", "target": "out.txt"}],
                    }],
                },
            )])
        wakeup_overrides.append(("root_final", override))
        return LLMResponse(tool_calls=[ToolCall(id="root_done", name="submit_result", args={"summary": "recovered", "files": ["out.txt"]})])

    with Engine(
        FakeLLM(wakeup_script),
        settings=Settings(root=tmp_path / "wakeup_run", memory_enabled=False, role_review_enabled=False),
    ) as engine2:
        engine2.repo.targeted_recovery = True
        root2 = engine2.submit("Recover failed child", budget=Budget(max_steps=12, max_retries=0))
        report2 = await engine2.run()
        saved_root2 = engine2.repo.get(root2.id)

    assert report2.done >= 1 and saved_root2 is not None and saved_root2.status == "DONE"
    assert saved_root2.wakeups >= 1
    assert wakeup_overrides[0] == ("root_init", None)
    assert ("root_error_wakeup", "low") in wakeup_overrides


def test_delegation_adds_run_python_when_restricted_role_has_command_acceptance(tmp_path):
    """Roles with restricted tool lists automatically gain run_python when assigned command/pytest acceptance."""
    with Engine(
        FakeLLM(lambda _m, _t: LLMResponse(content="ok")),
        settings=Settings(root=tmp_path, memory_enabled=False, role_review_enabled=False),
    ) as engine:
        parent = engine.submit("Parent task")
        engine.delegation.apply(parent, {
            "roles": [
                {
                    "name": "checker",
                    "title": "Checker",
                    "description": "Runs verification.",
                    "reason": "Need audit script check.",
                    "tools": ["read_file", "write_file"],
                },
                {
                    "name": "writer",
                    "title": "Writer",
                    "description": "Writes prose.",
                    "reason": "Doc only.",
                    "tools": ["read_file", "write_file"],
                },
            ],
            "subtasks": [
                {
                    "key": "audit",
                    "role": "checker",
                    "goal": "Audit claims and verify output.",
                    "acceptance": [{"kind": "command", "target": "python3 -c \"print(1)\"", "expect": "0"}],
                },
                {
                    "key": "draft",
                    "role": "writer",
                    "goal": "Draft markdown doc.",
                    "acceptance": [{"kind": "file_exists", "target": "draft.md"}],
                },
            ],
        })
        checker_role = engine.roles.get(parent.project_id, "checker")
        writer_role = engine.roles.get(parent.project_id, "writer")
        assert checker_role is not None and "run_python" in checker_role.tools
        assert writer_role is not None and "run_python" not in writer_role.tools


async def test_web_worker_auto_effort_falls_back_to_profile_and_enables_targeted_recovery(tmp_path, monkeypatch):
    """Web worker resolves 'auto' reasoning_effort to profile default ('none') and enables targeted_recovery."""
    import os
    from moumou.web import worker as web_worker

    run_root = tmp_path / "web_run"
    run_root.mkdir()
    env_file = tmp_path / ".env"
    monkeypatch.delenv("MOUMOU_LLM_PROFILE", raising=False)
    env_file.write_text("DEEPSEEK_API_KEY_OFFICIAL=sk-test\n", encoding="utf-8")
    (run_root / "test.json").write_text(json.dumps({
        "status": "queued",
        "reasoning_effort": "auto",
        "scenarios": [{
            "scenario_id": "scenario_1",
            "goal": "Write short note",
            "reasoning_effort": "auto",
        }],
    }), encoding="utf-8")

    captured_efforts: list[object] = []
    captured_targeted: list[bool] = []
    orig_engine = web_worker.Engine

    class SpyEngine(orig_engine):
        def __exit__(self, *args):
            captured_targeted.append(bool(self.repo.targeted_recovery))
            return super().__exit__(*args)

    def fake_client(**kwargs):
        captured_efforts.append(kwargs.get("reasoning_effort"))

        def script(messages, tools):
            if {t.get("function", {}).get("name") for t in (tools or [])} == {"submit_lesson"}:
                return LLMResponse(tool_calls=[ToolCall(id="l", name="submit_lesson", args={"lessons": []})])
            if messages[-1]["role"] != "tool":
                return LLMResponse(tool_calls=[ToolCall(id="w", name="write_file", args={"path": "note.md", "content": "hi"})])
            return LLMResponse(tool_calls=[ToolCall(id="s", name="submit_result", args={"summary": "ready", "files": ["note.md"]})])

        return FakeLLM(script)

    monkeypatch.setattr(web_worker, "DeepSeekClient", fake_client)
    monkeypatch.setattr(web_worker, "Engine", SpyEngine)
    worker_task = asyncio.create_task(web_worker.run_until_stopped(run_root, env_file, "auto"))

    async def approver():
        pending = run_root / "scenario_1" / "human" / "pending"
        answered = set()
        while not worker_task.done():
            if pending.is_dir():
                for p in sorted(pending.glob("*.json")):
                    if p.stem in answered:
                        continue
                    req = json.loads(p.read_text(encoding="utf-8"))["request"]
                    target = run_root / "scenario_1" / "human" / "responses" / f"{req['id']}.json"
                    tmp = target.with_suffix(".tmp")
                    tmp.write_text(json.dumps({"request_id": req["id"], "decision": "approve", "text": "ok"}), encoding="utf-8")
                    os.replace(tmp, target)
                    answered.add(p.stem)
            await asyncio.sleep(0.005)

    ctrl = asyncio.create_task(approver())
    try:
        await asyncio.wait_for(asyncio.gather(worker_task, ctrl), timeout=15)
    finally:
        for t in (worker_task, ctrl):
            if not t.done():
                t.cancel()
        await asyncio.gather(worker_task, ctrl, return_exceptions=True)

    assert captured_efforts == ["none"]
    assert captured_targeted == [True]
    manifest = json.loads((run_root / "test.json").read_text(encoding="utf-8"))
    assert manifest["reasoning_effort"] == "none"
    assert manifest["status"] == "human_accepted"


async def test_subtask_omitting_acceptance_target_from_files_is_rejected_and_accepted_once_declared(tmp_path):
    """Under targeted_recovery, subtasks must declare disk acceptance deliverables in submit_result(files=...)."""
    saw_rejection = False

    def script(messages, _tools):
        nonlocal saw_rejection
        system = str(messages[0].get("content", ""))
        brief = str(messages[1].get("content", ""))
        if "You are the lead agent" not in system:
            tool_msgs = [m for m in messages if m.get("role") == "tool"]
            if not tool_msgs:
                return LLMResponse(tool_calls=[ToolCall(
                    id="w", name="write_file", args={"path": "research/dossier.md", "content": "facts\n"},
                )])
            if len(tool_msgs) == 1:
                # Omit research/dossier.md from files
                return LLMResponse(tool_calls=[ToolCall(
                    id="s1", name="submit_result", args={"summary": "wrote file", "files": []},
                )])
            last_tool = str(tool_msgs[-1].get("content", ""))
            if "invalid_result_files" in last_tool and "research/dossier.md" in last_tool:
                saw_rejection = True
            return LLMResponse(tool_calls=[ToolCall(
                id="s2", name="submit_result", args={"summary": "wrote file", "files": ["research/dossier.md"]},
            )])

        if "(this task has no upstream dependencies)" in brief:
            return LLMResponse(tool_calls=[ToolCall(
                id="plan", name="submit_plan",
                args={
                    "reasoning": "Run specialist",
                    "roles": [{"name": "reporter", "title": "Reporter", "description": "Gathers facts", "reason": "Research"}],
                    "subtasks": [{
                        "key": "sub1", "role": "reporter", "goal": "Create research/dossier.md", "deps": [],
                        "acceptance": [{"kind": "file_exists", "target": "research/dossier.md"}],
                    }],
                },
            )])
        return LLMResponse(tool_calls=[ToolCall(id="rdone", name="submit_result", args={"summary": "done", "files": ["research/dossier.md"]})])

    with Engine(
        FakeLLM(script),
        settings=Settings(root=tmp_path, memory_enabled=False, role_review_enabled=False),
    ) as engine:
        engine.repo.targeted_recovery = True
        root = engine.submit("Collect research")
        report = await engine.run()
        sub = next(t for t in engine.repo.active_descendants(root.id))

    assert report.done == 2
    assert saw_rejection
    assert sub.status == "DONE"
    assert sub.artifacts == ["research/dossier.md"]


def test_coerce_result_normalizes_json_encoded_files_and_rejects_scalar_strings():
    from moumou.orchestrator.worker import InvalidResultFiles, _coerce_result

    r1 = _coerce_result({"summary": "ok", "files": '["work/a.md", "work/b.md"]'})
    assert r1.files == ["work/a.md", "work/b.md"]

    r2 = _coerce_result({"summary": "ok", "files": None, "blockers": '["waiting"]'})
    assert r2.files == [] and r2.blockers == ["waiting"]

    with pytest.raises(InvalidResultFiles, match="files.*JSON array"):
        _coerce_result({"summary": "ok", "files": "safe.txt"})

    with pytest.raises(InvalidResultFiles, match="acceptance_files"):
        _coerce_result({"files": ["release.md"], "acceptance_files": "check.py"})


async def test_consecutive_submit_result_rejection_circuit_breaker_stops_runaway_subtask(tmp_path):
    """Consecutive invalid submit_result calls fail cleanly in 6 steps instead of hitting max_steps."""
    worker_steps = 0

    def script(messages, _tools):
        nonlocal worker_steps
        system = str(messages[0].get("content", ""))
        brief = str(messages[1].get("content", ""))
        if "You are the lead agent" not in system:
            worker_steps += 1
            # Pass malformed files=dict (not coercible) so every submit_result fails validation
            return LLMResponse(tool_calls=[ToolCall(
                id=f"s{worker_steps}",
                name="submit_result",
                args={"summary": "looping", "files": {"bad": "shape"}},
            )])

        if "(this task has no upstream dependencies)" in brief:
            return LLMResponse(tool_calls=[ToolCall(
                id="plan",
                name="submit_plan",
                args={
                    "reasoning": "Run child",
                    "roles": [{"name": "reporter", "title": "Reporter", "description": "Writes", "reason": "Draft"}],
                    "subtasks": [{
                        "key": "sub1",
                        "role": "reporter",
                        "goal": "Create report.md",
                        "deps": [],
                        "acceptance": [{"kind": "file_exists", "target": "report.md"}],
                    }],
                },
            )])
        return LLMResponse(tool_calls=[ToolCall(
            id="blocked", name="report_blocked",
            args={"reason": "child repeated invalid submit_result", "required_input": "n/a"},
        )])

    with Engine(
        FakeLLM(script),
        settings=Settings(root=tmp_path, memory_enabled=False, role_review_enabled=False),
    ) as engine:
        engine.repo.targeted_recovery = True
        root = engine.submit("Run subtask", budget=Budget(max_steps=30, max_retries=0))
        await engine.run()
        sub = next(t for t in engine.repo.children(root.id))
        events = engine.trace.query(sub.id)

    assert worker_steps == 6
    assert sub.status == "DEAD"
    assert (sub.error or "").startswith("repeated_submit_result_rejection:")
    stopped = [e for e in events if e.kind == "task" and e.name == "submit_result_loop_stopped"]
    assert len(stopped) == 1 and stopped[0].payload["count"] == 6


