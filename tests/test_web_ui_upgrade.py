import json
import sqlite3
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from moumou.adapters.llm import STREAM_CONTEXT, DeepSeekClient
from moumou.web.server import RunStore, create_app
from moumou.web.view import RunView, display_title, preview_kind, public_live_stream, public_trace
from moumou.web.worker import LiveStreamWriter


@pytest.mark.asyncio
async def test_deepseek_stream_emits_live_reasoning_content_and_tool_events():
    seen: list[dict] = []

    def handler(_req: httpx.Request) -> httpx.Response:
        chunks = [
            b'data: {"model":"deepseek-flash","choices":[{"delta":{"reasoning_content":"First check "}}]}\n\n',
            b'data: {"model":"deepseek-flash","choices":[{"delta":{"reasoning_content":"the DB."}}]}\n\n',
            b'data: {"model":"deepseek-flash","choices":[{"delta":{"content":"Looking into it."}}]}\n\n',
            b'data: {"model":"deepseek-flash","choices":[{"delta":{"tool_calls":[{"index":0,"id":"c1","function":{"name":"read_file","arguments":"{\\"path\\":\\"a.py\\"}"}}]}}]}\n\n',
            b"data: [DONE]\n\n",
        ]
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=b"".join(chunks))

    client = DeepSeekClient(
        api_key="sk-test",
        base_url="https://api.deepseek.com",
        model="deepseek-flash",
        timeout_s=15.0,
        stream=True,
        transport=httpx.MockTransport(handler),
        on_stream_event=seen.append,
    )
    tok = STREAM_CONTEXT.set({"task_id": "t1.dev", "role": "dev", "agent_id": "dev@t1", "request_id": "req-1", "step": 2})
    try:
        resp = await client.chat([{"role": "user", "content": "hi"}])
    finally:
        STREAM_CONTEXT.reset(tok)
        await client.aclose()

    assert resp.reasoning_content == "First check the DB."
    assert resp.content == "Looking into it."
    assert resp.tool_calls[0].name == "read_file"
    channels = [ev["channel"] for ev in seen]
    assert channels == ["reasoning", "reasoning", "content", "tool_call", "done"]
    assert all(ev["task_id"] == "t1.dev" and ev["request_id"] == "req-1" for ev in seen)


def test_live_stream_writer_throttles_and_scrubs_secrets(tmp_path):
    secret = "sk-super-secret-value-999"
    stream_file = tmp_path / "live-stream.jsonl"
    writer = LiveStreamWriter(stream_file, secrets=(secret,), flush_interval_s=60.0)
    writer.emit({"channel": "reasoning", "task_id": "t1", "role": "lead", "request_id": "r1", "delta": f"key={secret} "})
    writer.emit({"channel": "reasoning", "task_id": "t1", "role": "lead", "request_id": "r1", "delta": "still thinking"})
    writer.emit({"channel": "content", "task_id": "t1", "role": "lead", "request_id": "r1", "delta": "Answer ready"})
    writer.emit({"channel": "done", "task_id": "t1", "role": "lead", "request_id": "r1", "content_len": 12})
    writer.close()

    rows = [json.loads(line) for line in stream_file.read_text(encoding="utf-8").splitlines() if line.strip()]
    assert len(rows) == 3
    assert secret not in stream_file.read_text(encoding="utf-8")
    pub0 = public_live_stream(rows[0])
    assert pub0 and pub0["type"] == "stream" and pub0["channel"] == "reasoning"
    assert "still thinking" in pub0["delta"]


def test_view_display_title_metrics_preview_and_followup_api(tmp_path, monkeypatch):
    runs_dir = tmp_path / "web_runs"
    history_dir = tmp_path / "history"
    history_dir.mkdir()
    env_file = tmp_path / ".env"
    env_file.write_text("", encoding="utf-8")

    # 1. display_title avoids colliding on leaf "run"
    cli_run = history_dir / "r6c-scenario_1-20261129" / "run"
    cli_run.mkdir(parents=True)
    assert display_title(cli_run, {"kind": "instructor_test"}) == "r6c-scenario_1-20261129"
    assert preview_kind("slides.html") == "html"
    assert preview_kind("README.md") == "markdown"
    assert preview_kind("server.py") == "code"

    # 2. Build a synthetic completed web_run with SQLite, trace, publication, and result
    from moumou.adapters.workspace import _safe
    run_id = "a" * 32
    run_root = runs_dir / run_id
    sc = run_root / "scenario_1"
    safe_agent = _safe("planner@t1")
    ws = sc / "workspaces" / "scenario_1" / "web" / safe_agent
    pub_dir = sc / "workspaces" / ".framework" / safe_agent / "published" / ("b" * 16)
    ws.mkdir(parents=True)
    pub_dir.mkdir(parents=True)
    md_bytes = b"# Report\n\nHello **world**.\n"
    (pub_dir / "report.md").write_bytes(md_bytes)
    import hashlib
    digest = hashlib.sha256(md_bytes).hexdigest()

    (run_root / "test.json").write_text(json.dumps({
        "kind": "web_run", "schema_version": 1, "human_mode": "files",
        "status": "human_accepted", "started_at": "2026-11-30T00:00:00Z",
        "title": "Build demo tool",
        "scenarios": [{"scenario_id": "scenario_1", "name": "网页任务", "goal": "Build demo tool", "status": "human_accepted"}],
        "phases": [{"phase": "task_1", "goal": "Build demo tool", "status": "human_accepted", "root_task_id": "t1"}],
    }), encoding="utf-8")

    db = sqlite3.connect(sc / "moumou.db")
    db.execute(
        "CREATE TABLE tasks (id TEXT, project_id TEXT, conversation_id TEXT, parent_id TEXT, "
        "depth INT, goal TEXT, role TEXT, deps TEXT, acceptance TEXT, status TEXT, budget TEXT, "
        "retries INT, result TEXT, error TEXT, blocker TEXT, superseded_by TEXT, artifacts TEXT, "
        "created_at TEXT, updated_at TEXT)"
    )
    db.execute(
        "CREATE TABLE published_versions (task_id TEXT, version TEXT, files TEXT, created_at TEXT)"
    )
    db.execute(
        "INSERT INTO tasks VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        ("t1", "scenario_1", "web", None, 0, "Build demo tool", "planner", "[]", "[]", "DONE", "{}",
         0, json.dumps({"summary": "Done!"}), None, None, None, "[]",
         "2026-11-30T00:00:01Z", "2026-11-30T00:00:15Z"),
    )
    db.execute(
        "INSERT INTO published_versions VALUES (?,?,?,?)",
        ("t1", "b" * 16, json.dumps([{"path": "report.md", "sha256": digest}]), "2026-11-30T00:00:14Z"),
    )
    db.commit()
    db.close()

    (sc / "trace.jsonl").write_text(
        json.dumps({"span_id": "sp1", "task_id": "t1", "agent_id": "planner@t1", "kind": "llm",
                    "name": "planner:step1", "t0": "2026-11-30T00:00:01Z", "t1": "2026-11-30T00:00:05Z",
                    "status": "ok", "tokens_in": 100, "tokens_out": 40, "payload": {}}) + "\n"
        + json.dumps({"span_id": "sp2", "task_id": "t1", "agent_id": "planner@t1", "kind": "tool",
                      "name": "write_file", "t0": "2026-11-30T00:00:05Z", "t1": "2026-11-30T00:00:06Z",
                      "status": "ok", "payload": {"ok": True, "args_preview": "report.md", "output_preview": "wrote 25 bytes"}}) + "\n",
        encoding="utf-8",
    )
    (sc / "task_1-result.json").write_text(json.dumps({
        "phase": "task_1", "goal": "Build demo tool", "root_task_id": "t1",
        "root_status": "DONE", "quality_status": "human_accepted",
        "result": {"summary": "# Done\n\nAll good.", "files": ["report.md"]},
    }), encoding="utf-8")

    # Verify RunView enrichment & public_trace previews
    view = RunView(run_root)
    tasks, versions = view.database()
    rows = view.task_rows(tasks, view.workspaces(tasks), versions)
    assert rows[0]["llm_calls"] == 1 and rows[0]["tool_calls"] == 1
    assert rows[0]["elapsed_s"] == 5 and rows[0]["files_count"] == 1
    tr = public_trace(json.loads((sc / "trace.jsonl").read_text().splitlines()[1]))
    assert tr["args_preview"] == "report.md" and tr["output_preview"] == "wrote 25 bytes"

    # Verify FastAPI artifact-preview + followup endpoint (mock worker spawn)
    spawned: list[tuple[str, str]] = []
    monkeypatch.setattr(
        RunStore, "_spawn_worker",
        lambda self, rid, root, *, phase="task_1": spawned.append((rid, phase)),
    )
    app = create_app(runs_dir, history_dir, env_file)
    with TestClient(app, base_url="http://127.0.0.1:8765") as client:
        assert client.get("/").status_code == 200
        snap = client.get(f"/api/runs/{run_id}").json()
        assert snap["can_followup"] is True
        assert snap["tasks"][0]["llm_calls"] == 1

        prev = client.get(
            f"/api/runs/{run_id}/artifact-preview",
            params={"task": "t1", "version": "b" * 16, "path": "report.md"},
        )
        assert prev.status_code == 200
        assert prev.json()["kind"] == "markdown" and "Hello **world**" in prev.json()["text"]

        bad_html = client.get(
            f"/api/runs/{run_id}/artifact-html",
            params={"task": "t1", "version": "b" * 16, "path": "report.md"},
        )
        assert bad_html.status_code == 400

        fu = client.post(
            f"/api/runs/{run_id}/followup",
            json={"goal": "Add a summary table", "reasoning_effort": "low"},
            headers={"origin": "http://127.0.0.1:8765"},
        )
        assert fu.status_code == 201
        assert fu.json() == {"id": run_id, "phase": "task_2"}
        assert spawned == [(run_id, "task_2")]
        updated = json.loads((run_root / "test.json").read_text(encoding="utf-8"))
        assert len(updated["phases"]) == 2
        assert updated["phases"][1]["prev_root_id"] == "t1"
