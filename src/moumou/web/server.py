import asyncio
from contextlib import asynccontextmanager
import json
import os
import re
import secrets
import signal
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from threading import Lock
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse
from pydantic import BaseModel, Field

from moumou.config import normalize_reasoning_effort
from moumou.contracts import HumanResponse
from moumou.eval.artifacts import atomic_json, utc_now
from moumou.eval.session_evidence import sanitize_evidence
from moumou.ui.session import FileSession, SessionNotReady, StaleRequest
from moumou.web import KEY_NAMES, runtime_config
from moumou.web.view import (
    ACTIVE,
    LIVE_TAIL,
    MAX_DOWNLOAD,
    MAX_PREVIEW,
    TRACE_TAIL,
    RunView,
    checked_path,
    directory_items,
    display_title,
    events_after,
    file_bytes,
    preview_kind,
    public_human,
    public_live_stream,
    public_trace,
    read_json,
)

ID = re.compile(r"[0-9a-f]{32}")
CURSOR = re.compile(r"(scenario_[0-9]+):(-1|[0-9]{1,14}):(-1|[0-9]{1,14})(?::(-1|[0-9]{1,14}))?")
ONE_MIB = 1024 * 1024
STATIC = Path(__file__).with_name("static")


class NewTask(BaseModel):
    goal: str = Field(min_length=1)
    reasoning_effort: str | None = None


class OpenRun(BaseModel):
    path: str = Field(min_length=1, max_length=4096)


class Answer(BaseModel):
    archive_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    response: HumanResponse


class RunStore:
    def __init__(self, runs: Path, history: Path, env_file: Path, *, approval_mode: str = "auto"):
        self.runs = runs.resolve()
        self.runs.mkdir(parents=True, exist_ok=True)
        self.history = history.resolve(strict=True)
        self.env_file = env_file.resolve()
        self.approval_mode = approval_mode
        self.catalog = self.runs / "catalog.json"
        self.imported = read_json(self.catalog) if self.catalog.is_file() else {}
        self.catalog_lock = Lock()
        self.processes: dict[str, subprocess.Popen] = {}
        values = runtime_config(self.env_file)
        self.secret_values = tuple(values[key] for key in KEY_NAMES if values[key])

    def locate(self, run_id: str) -> Path:
        if not ID.fullmatch(run_id):
            raise FileNotFoundError("运行标识无效。")
        if run_id in self.imported:
            return checked_path(self.history, self.imported[run_id])
        return checked_path(self.runs, run_id)

    def attach(self, path: str) -> str:
        supplied = Path(path).expanduser()
        if supplied.is_absolute():
            if not supplied.is_relative_to(self.history):
                raise ValueError("运行目录必须在指定的历史目录内。")
            supplied = supplied.relative_to(self.history)
        root = checked_path(self.history, supplied.as_posix())
        view = RunView(root)
        if view.manifest.get("kind") not in {"instructor_test", "web_run"}:
            raise ValueError("此目录没有受支持的运行记录。")
        if root.parent == self.runs and ID.fullmatch(root.name):
            return root.name
        with self.catalog_lock:
            for run_id, name in self.imported.items():
                if name == supplied.as_posix():
                    return run_id
            run_id = secrets.token_hex(16)
            catalog = {**self.imported, run_id: supplied.as_posix()}
            atomic_json(self.catalog, catalog)
            self.imported = catalog
        return run_id

    def _spawn_worker(self, run_id: str, root: Path, *, phase: str = "task_1") -> None:
        stop_file = root / ".stop"
        if stop_file.exists():
            stop_file.unlink(missing_ok=True)
        with (root / "worker.log").open("ab") as output:
            self.processes[run_id] = subprocess.Popen(
                [sys.executable, "-m", "moumou.web.worker", str(root), str(self.env_file),
                 "--approval-mode", self.approval_mode, "--phase", phase],
                stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT,
                start_new_session=True,
            )

    def start(self, goal: str, reasoning_effort: str | None = None) -> str:
        if not goal.strip():
            raise ValueError("请输入任务要求。")
        if len(goal.encode("utf-8")) > ONE_MIB:
            raise ValueError("任务输入超过 1 MiB。")
        effort = normalize_reasoning_effort(reasoning_effort)
        self._reap_processes()
        run_id = secrets.token_hex(16)
        root = self.locate(run_id)
        root.mkdir()
        started = utc_now()
        manifest = {
            "kind": "web_run", "schema_version": 1, "human_mode": "files",
            "status": "starting", "started_at": started, "title": goal.strip()[:90],
            "scenarios": [{"scenario_id": "scenario_1", "name": "网页任务",
                           "goal": goal, "status": "starting"}],
            "phases": [{
                "phase": "task_1", "goal": goal, "status": "starting",
                "prev_root_id": None, "started_at": started,
                **({"reasoning_effort": effort} if effort is not None else {}),
            }],
        }
        if effort is not None:
            manifest["reasoning_effort"] = effort
        atomic_json(root / "test.json", manifest)
        try:
            self._spawn_worker(run_id, root, phase="task_1")
        except OSError:
            manifest = read_json(root / "test.json")
            manifest.update(status="error", finished_at=utc_now())
            manifest["scenarios"][0]["error"] = "无法启动运行进程。"
            atomic_json(root / "test.json", manifest)
            raise
        return run_id

    def followup(self, run_id: str, goal: str, reasoning_effort: str | None = None) -> str:
        if not goal.strip():
            raise ValueError("请输入下一阶段的任务要求。")
        if len(goal.encode("utf-8")) > ONE_MIB:
            raise ValueError("任务输入超过 1 MiB。")
        effort = normalize_reasoning_effort(reasoning_effort)
        self._reap_processes()
        root = self.locate(run_id)
        view = RunView(root)
        if not view.web:
            raise ValueError("仅网页创建的会话支持同会话追发任务；历史评测运行为只读。")
        status, _ = self.state(run_id, view)
        if status in (*ACTIVE, "waiting", "stopping"):
            raise ValueError("当前会话仍在运行中，请等待本轮完成后再追发。")
        manifest = read_json(root / "test.json")
        tasks, _ = view.database()
        done_roots = [t["id"] for t in tasks if t.get("parent_id") is None and t.get("status") == "DONE"]
        prev_root_id = done_roots[-1] if done_roots else None
        phases = manifest.setdefault("phases", [{
            "phase": "task_1",
            "goal": manifest["scenarios"][0].get("goal", ""),
            "status": manifest.get("status", "human_accepted"),
            "root_task_id": prev_root_id,
            "started_at": manifest.get("started_at"),
            "finished_at": manifest.get("finished_at"),
        }])
        next_idx = len(phases) + 1
        next_phase = f"task_{next_idx}"
        started = utc_now()
        phase_rec = {
            "phase": next_phase,
            "goal": goal,
            "status": "starting",
            "prev_root_id": prev_root_id,
            "started_at": started,
        }
        if effort is not None:
            phase_rec["reasoning_effort"] = effort
            manifest["reasoning_effort"] = effort
        phases.append(phase_rec)
        manifest["status"] = "starting"
        manifest["scenarios"][0]["status"] = "starting"
        manifest["scenarios"][0].pop("error", None)
        atomic_json(root / "test.json", manifest)
        try:
            self._spawn_worker(run_id, root, phase=next_phase)
        except OSError:
            manifest = read_json(root / "test.json")
            manifest.update(status="error", finished_at=utc_now())
            manifest["scenarios"][0]["error"] = "无法启动追发任务进程。"
            atomic_json(root / "test.json", manifest)
            raise
        return next_phase

    def _reap_processes(self) -> None:
        done = [run_id for run_id, proc in self.processes.items() if proc.poll() is not None]
        for run_id in done:
            self.processes.pop(run_id, None)

    def shutdown(self) -> None:
        """Cleanly stop any active worker subprocesses when the web server exits."""
        self._reap_processes()
        for run_id, proc in list(self.processes.items()):
            try:
                root = self.locate(run_id)
                (root / ".stop").touch()
            except OSError:
                pass
            try:
                if hasattr(os, "killpg"):
                    os.killpg(proc.pid, signal.SIGTERM)
                else:
                    proc.terminate()
            except OSError:
                try:
                    proc.terminate()
                except OSError:
                    pass
        for run_id, proc in list(self.processes.items()):
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    if hasattr(os, "killpg"):
                        os.killpg(proc.pid, signal.SIGKILL)
                    else:
                        proc.kill()
                except OSError:
                    pass
            self.processes.pop(run_id, None)

    def state(self, run_id: str, view: RunView) -> tuple[str, bool]:
        saved = view.manifest.get("status", "unknown")
        worker = self.processes.get(run_id)
        if worker is None:
            return ("last_saved" if saved in ACTIVE else saved), False
        if worker.poll() is not None:
            self.processes.pop(run_id, None)
            return ("interrupted" if saved in ACTIVE else saved), False
        if (view.root / ".stop").is_file():
            return "stopping", False
        return saved, saved in ACTIVE

    def labels(self) -> list[dict]:
        ids = [path.name for path in self.runs.iterdir() if ID.fullmatch(path.name)]
        items = []
        for run_id in [*ids, *self.imported]:
            try:
                view = RunView(self.locate(run_id))
            except (OSError, ValueError):
                continue
            status, _ = self.state(run_id, view)
            items.append({
                "id": run_id,
                "title": display_title(view.root, view.manifest),
                "status": status,
                "web": view.web,
                "started_at": view.manifest.get("started_at", ""),
            })
        return sorted(items, key=lambda item: item["started_at"], reverse=True)

    def stop(self, run_id: str) -> None:
        worker = self.processes.get(run_id)
        if worker is None or worker.poll() is not None:
            raise ValueError("此服务当前没有可停止的运行进程。")
        (self.locate(run_id) / ".stop").touch()

    def session(self, view: RunView) -> FileSession:
        if view.manifest.get("human_mode") != "files" or view.manifest.get("status") not in ACTIVE:
            raise ValueError("此运行没有可答复的文件会话。")
        return FileSession(view.root, web=view.web)

    def snapshot(self, run_id: str, view: RunView) -> dict:
        status, stoppable = self.state(run_id, view)
        pending = []
        files_mode = view.manifest.get("human_mode") == "files"
        if files_mode and (status in ACTIVE or status == "last_saved"):
            try:
                session = self.session(view)
                if session.current().scenario_id == view.scenario:
                    pending = [{
                        "request": item.request.model_dump(mode="json"),
                        "archive_sha256": item.archive_sha256,
                    } for item in session.pending()]
            except SessionNotReady:
                pass
        tasks, versions = view.database()
        workspaces = view.workspaces(tasks)
        if pending and status == "running":
            status = "waiting"
        can_followup = bool(
            view.web and status not in (*ACTIVE, "waiting", "stopping", "last_saved")
        )
        return sanitize_evidence({
            "status": status, "stoppable": stoppable,
            "web": view.web, "can_followup": can_followup,
            "saved_status": view.manifest.get("status"),
            "mode": view.manifest.get("human_mode"), "model": view.manifest.get("model"),
            "reasoning_effort": view.manifest.get("reasoning_effort"),
            "approval_mode": view.manifest.get("approval_mode"),
            "scenario": view.scenario,
            "title": display_title(view.root, view.manifest),
            "scenarios": [
                {"id": item["scenario_id"], "name": item.get("name") or item["scenario_id"]}
                for item in view.manifest.get("scenarios", []) if "scenario_id" in item
            ],
            "phases": view.phases(tasks),
            "goal": view.entry.get("goal") or next(
                (task["goal"] for task in tasks if task["parent_id"] is None), ""),
            "error": view.entry.get("error") or view.entry.get("error_message"),
            "tasks": view.task_rows(tasks, workspaces, versions), "pending": pending,
            "publications": view.publications(versions, workspaces), "results": view.results(),
        }, self.secret_values)


def sse(payload: dict, cursor: str) -> str:
    encoded = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return f"id: {cursor}\nevent: update\ndata: {encoded}\n\n"


async def updates(store: RunStore, run_id: str, scenario: str,
                  last_event_id: str) -> AsyncIterator[str]:
    trace_offset: int | None = None
    human_offset: int | None = 0
    live_offset: int | None = None
    previous = None
    match = CURSOR.fullmatch(last_event_id)
    if match and match[1] == scenario:
        raw_t, raw_h, raw_l = match.groups()[1], match.groups()[2], match.groups()[3]
        trace_offset = int(raw_t) if raw_t != "-1" else None
        human_offset = int(raw_h) if raw_h != "-1" else None
        live_offset = int(raw_l) if (raw_l is not None and raw_l != "-1") else None
    heartbeat = 0
    while True:
        view = RunView(store.locate(run_id), scenario)
        batches = []
        trace = checked_path(view.folder, "trace.jsonl")
        for position, row in events_after(trace, trace_offset, tail=TRACE_TAIL):
            trace_offset = position
            if (event := public_trace(row)) is not None:
                batches.append({**event, "id": f"trace:{trace_offset}"})
        human = checked_path(view.folder, "human/human-events.jsonl")
        for position, row in events_after(human, human_offset, tail=TRACE_TAIL):
            human_offset = position
            if (event := public_human(row)) is not None:
                batches.append({**event, "id": f"human:{human_offset}"})
        live = checked_path(view.folder, "live-stream.jsonl")
        for position, row in events_after(live, live_offset, tail=LIVE_TAIL):
            live_offset = position
            if (event := public_live_stream(row)) is not None:
                batches.append({**event, "id": f"live:{live_offset}"})
        snapshot = store.snapshot(run_id, view)
        if batches or snapshot != previous:
            positions = (offset if offset is not None else -1
                         for offset in (trace_offset, human_offset, live_offset))
            cursor = ":".join((scenario or "scenario_0", *map(str, positions)))
            yield sse({"snapshot": snapshot, "events": sanitize_evidence(
                sorted(batches, key=lambda item: item.get("at") or ""), store.secret_values,
            )}, cursor)
            previous = snapshot
            heartbeat = 0
        elif heartbeat >= 40:
            yield ": heartbeat\n\n"
            heartbeat = 0
        else:
            heartbeat += 1
        if snapshot["status"] not in (*ACTIVE, "waiting", "stopping", "last_saved"):
            break
        await asyncio.sleep(0.25 if snapshot["status"] in (*ACTIVE, "waiting") else 0.65)


def create_app(
    runs: Path, history: Path, env_file: Path, *, approval_mode: str = "auto",
) -> FastAPI:
    store = RunStore(runs, history, env_file, approval_mode=approval_mode)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        try:
            yield
        finally:
            store.shutdown()

    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    session = secrets.token_urlsafe(32)

    @app.middleware("http")
    async def local_session(request: Request, call_next):
        host = request.headers.get("host", "")
        if not re.fullmatch(r"(127\.0\.0\.1|localhost)(:[0-9]{1,5})?", host):
            return JSONResponse({"detail": "请通过本机地址打开界面。"}, status_code=403)
        if request.url.path.startswith("/api/"):
            cookie = request.cookies.get("moumou_web", "")
            if not secrets.compare_digest(cookie.encode(), session.encode()):
                return JSONResponse({"detail": "请重新打开浏览器页面。"}, status_code=403)
            if request.method != "GET" and request.headers.get("origin") != f"http://{host}":
                return JSONResponse({"detail": "操作需要来自本机页面。"}, status_code=403)
            length = request.headers.get("content-length", "")
            if length.isdecimal() and int(length) > ONE_MIB * 2:
                return JSONResponse({"detail": "请求超过大小上限。"}, status_code=413)
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        if "Content-Security-Policy" not in response.headers:
            response.headers["Content-Security-Policy"] = (
                "default-src 'self'; style-src 'self' 'unsafe-inline'; "
                "frame-src 'self'; frame-ancestors 'none'; object-src 'none'; base-uri 'none'"
            )
        return response

    @app.exception_handler(ValueError)
    async def bad_request(request: Request, exc: ValueError):
        return JSONResponse({"detail": sanitize_evidence(str(exc), store.secret_values)},
                            status_code=400)

    @app.exception_handler(FileNotFoundError)
    async def missing(request: Request, exc: FileNotFoundError):
        return JSONResponse({"detail": "运行记录或文件不存在。"}, status_code=404)

    @app.get("/")
    def index():
        response = FileResponse(STATIC / "index.html")
        response.set_cookie("moumou_web", session, httponly=True, samesite="strict")
        return response

    @app.get("/app.js")
    def script():
        return FileResponse(STATIC / "app.js", media_type="text/javascript")

    @app.get("/app.css")
    def style():
        return FileResponse(STATIC / "app.css", media_type="text/css")

    @app.get("/api/runs")
    def list_runs():
        return {"runs": store.labels(), "history_root": str(store.history)}

    @app.post("/api/runs", status_code=201)
    def start(task: NewTask):
        return {"id": store.start(task.goal, reasoning_effort=task.reasoning_effort)}

    @app.post("/api/runs/{run_id}/followup", status_code=201)
    def followup(run_id: str, task: NewTask):
        phase = store.followup(run_id, task.goal, reasoning_effort=task.reasoning_effort)
        return {"id": run_id, "phase": phase}

    @app.post("/api/open")
    def attach(selection: OpenRun):
        return {"id": store.attach(selection.path)}

    @app.get("/api/runs/{run_id}")
    def snapshot(run_id: str, scenario: str | None = None):
        return store.snapshot(run_id, RunView(store.locate(run_id), scenario))

    @app.get("/api/runs/{run_id}/events")
    def watch(request: Request, run_id: str, scenario: str | None = None):
        view = RunView(store.locate(run_id), scenario)
        return StreamingResponse(
            updates(store, run_id, view.scenario, request.headers.get("last-event-id", "")),
            media_type="text/event-stream", headers={"X-Accel-Buffering": "no"},
        )

    @app.post("/api/runs/{run_id}/answer")
    def answer(run_id: str, reply: Answer):
        view = RunView(store.locate(run_id))
        if store.state(run_id, view)[0] in {"interrupted", "stopping"}:
            raise HTTPException(409, "运行已停止。")
        session = store.session(view)
        try:
            item = next((item for item in session.pending()
                         if item.request_id == reply.response.request_id), None)
            if item is None or item.archive_sha256 != reply.archive_sha256:
                raise HTTPException(409, "请求已变化或已答复，请查看当前状态。")
            state = session.stage_response(item, reply.response).state
        except (SessionNotReady, StaleRequest) as exc:
            raise HTTPException(409, "请求已变化，请查看当前状态。") from exc
        return {"state": state}

    @app.post("/api/runs/{run_id}/stop")
    def stop(run_id: str):
        store.stop(run_id)
        return {"status": "stopping"}

    @app.get("/api/runs/{run_id}/workspace")
    def workspace(run_id: str, task: str, path: str = "", scenario: str | None = None):
        source = RunView(store.locate(run_id), scenario).workspace_file(task, path)
        if source.is_dir():
            return {"items": directory_items(source)}
        raw = file_bytes(source, MAX_PREVIEW, store.secret_values)
        if b"\0" in raw:
            raise ValueError("此文件没有文本预览。")
        try:
            text = raw.decode("utf-8")
            return {"text": text, "kind": preview_kind(path), "name": source.name, "size": len(raw)}
        except UnicodeDecodeError as exc:
            raise ValueError("此文件不是有效的 UTF-8 文本，无法预览。") from exc

    @app.get("/api/runs/{run_id}/artifact")
    def artifact(run_id: str, task: str, version: str, path: str, scenario: str | None = None):
        source, digest = RunView(store.locate(run_id), scenario).artifact(task, version, path)
        data = file_bytes(source, MAX_DOWNLOAD, store.secret_values, digest)
        return Response(data, media_type="application/octet-stream", headers={
            "Content-Disposition": "attachment; filename*=UTF-8''" + quote(source.name),
        })

    @app.get("/api/runs/{run_id}/artifact-preview")
    def artifact_preview(run_id: str, task: str, version: str, path: str, scenario: str | None = None):
        source, digest = RunView(store.locate(run_id), scenario).artifact(task, version, path)
        raw = file_bytes(source, MAX_PREVIEW, store.secret_values, digest)
        if b"\0" in raw:
            raise ValueError("此二进制文件不支持在线预览，请直接下载。")
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("此文件不是有效的 UTF-8 文本，无法在线预览。") from exc
        return {
            "text": text,
            "kind": preview_kind(path),
            "name": source.name,
            "path": path,
            "size": len(raw),
        }

    _HTML_SANDBOX_CSP = (
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; "
        "img-src data:; font-src data:; frame-ancestors 'self'"
    )

    @app.get("/api/runs/{run_id}/artifact-html")
    def artifact_html(run_id: str, task: str, version: str, path: str, scenario: str | None = None):
        if preview_kind(path) != "html":
            raise ValueError("仅支持 HTML 文件的交互预览。")
        source, digest = RunView(store.locate(run_id), scenario).artifact(task, version, path)
        data = file_bytes(source, MAX_PREVIEW, store.secret_values, digest)
        return Response(data, media_type="text/html; charset=utf-8", headers={
            "Content-Security-Policy": _HTML_SANDBOX_CSP,
        })

    @app.get("/api/runs/{run_id}/workspace-html")
    def workspace_html(run_id: str, task: str, path: str, scenario: str | None = None):
        if preview_kind(path) != "html":
            raise ValueError("仅支持 HTML 文件的交互预览。")
        source = RunView(store.locate(run_id), scenario).workspace_file(task, path)
        data = file_bytes(source, MAX_PREVIEW, store.secret_values)
        return Response(data, media_type="text/html; charset=utf-8", headers={
            "Content-Security-Policy": _HTML_SANDBOX_CSP,
        })

    return app
