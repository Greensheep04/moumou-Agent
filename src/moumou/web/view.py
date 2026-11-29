import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from datetime import datetime
from pathlib import Path, PurePosixPath, PureWindowsPath

from moumou.adapters.workspace import _safe

SCENARIO_ID = re.compile(r"scenario_[0-9]+")
VERSION_ID = re.compile(r"[0-9a-f]{16}")
PHASE_RE = re.compile(r"^task_([0-9]+)$")
TASK_PHASE_RE = re.compile(r"^t([0-9]+)(?:\.|$)")
ACTIVE = {"starting", "running"}
MAX_JSON = 32 * 1024 * 1024
MAX_DOWNLOAD = 25 * 1024 * 1024
MAX_PREVIEW = 512 * 1024
TRACE_TAIL = 256 * 1024
LIVE_TAIL = 256 * 1024


def display_title(root: Path, manifest: dict) -> str:
    title = str(manifest.get("title") or "").strip()
    if title:
        return title
    if root.name == "run" and root.parent.name:
        return root.parent.name
    return root.name


def checked_path(root: Path, name: str, *, private: bool = False) -> Path:
    parts = PurePosixPath(name).parts
    if (not parts or parts == (".",) or name.startswith("/") or "\\" in name or ":" in name
            or "\0" in name or any(part == ".." for part in parts)):
        raise ValueError("路径必须位于当前工作区内。")
    current = root
    for part in parts:
        if PureWindowsPath(part).is_reserved() or part.endswith((" ", ".")):
            raise ValueError("无效的文件名。")
        if not private and (part.startswith(".") or part.casefold() in {"__pycache__"}):
            raise ValueError("工作区私有文件。")
        current = current / part
        if current.is_symlink() or getattr(current, "is_junction", lambda: False)():
            raise ValueError("不接受文件或目录链接。")
    if current.resolve() != current or not current.is_relative_to(root):
        raise ValueError("路径越过工作区。")
    return current


def read_json(path: Path) -> dict:
    with path.open("rb") as stream:
        raw = stream.read(MAX_JSON + 1)
    if len(raw) > MAX_JSON:
        raise ValueError("运行记录超过读取上限。")
    data = json.loads(raw)
    if not isinstance(data, dict):
        raise ValueError("运行记录格式无效。")
    return data


def scenario_info(root: Path, manifest: dict, requested: str | None) -> tuple[str, dict]:
    scenarios = {
        item["scenario_id"]: item for item in manifest.get("scenarios", [])
        if isinstance(item, dict) and isinstance(item.get("scenario_id"), str)
        and SCENARIO_ID.fullmatch(item["scenario_id"])
    }
    if not scenarios:
        return "", {}
    active = checked_path(root, "active.json")
    default = read_json(active).get("scenario_id") if active.is_file() else None
    selected = requested or (default if default in scenarios else next(iter(scenarios)))
    if selected not in scenarios:
        raise ValueError("该场景不属于当前运行。")
    return selected, scenarios[selected]


def phase_of(task_id: str) -> str:
    match = TASK_PHASE_RE.match(task_id or "")
    if match:
        return f"task_{match.group(1)}"
    return "task_1"


def _parse_iso(ts: str | None) -> float | None:
    if not ts or not isinstance(ts, str):
        return None
    try:
        return datetime.fromisoformat(ts.replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def preview_kind(path: str) -> str:
    suffix = Path(path).suffix.lower()
    if suffix in {".md", ".markdown"}:
        return "markdown"
    if suffix in {".html", ".htm"}:
        return "html"
    if suffix == ".json":
        return "json"
    if suffix in {
        ".py", ".js", ".ts", ".jsx", ".tsx", ".css", ".sh", ".zsh", ".yaml", ".yml",
        ".toml", ".sql", ".xml", ".csv",
    }:
        return "code"
    return "text"


class RunView:
    def __init__(self, root: Path, selected: str | None = None):
        self.root = root
        self.manifest = read_json(checked_path(root, "test.json"))
        self.web = self.manifest.get("kind") == "web_run"
        self.scenario, self.entry = scenario_info(root, self.manifest, selected)
        self.folder = checked_path(root, self.scenario) if self.scenario else root

    def database(self) -> tuple[list[dict], list[dict]]:
        path = checked_path(self.folder, "moumou.db")
        if not path.is_file():
            return [], []
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            db.row_factory = sqlite3.Row
            if not db.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='tasks'"
            ).fetchone():
                return [], []
            tasks = [dict(row) for row in db.execute("SELECT * FROM tasks ORDER BY created_at, id")]
            versions = [dict(row) for row in db.execute(
                "SELECT task_id, version, files FROM published_versions ORDER BY created_at"
            )]
        return tasks, versions

    def workspace(self, task: dict) -> Path | None:
        base = checked_path(self.folder, "workspaces")
        if self.web:
            agent = _safe(f"{task['role']}@{task['id']}")
            path = checked_path(base, f"{self.scenario}/web/{agent}")
        else:
            phase = phase_of(task["id"])
            records = self.entry.get("tasks", [])
            matching = next((item for item in records if item.get("phase") == phase
                             and item.get("workspaces")), {})
            workspaces = matching.get("workspaces")
            if workspaces is None:
                active_file = checked_path(self.root, "active.json")
                active = read_json(active_file) if active_file.is_file() else {}
                if active.get("scenario_id") == self.scenario and active.get("phase") == phase:
                    workspaces = self.entry.get("workspaces", {})
            value = (workspaces or {}).get(task["role"])
            if not isinstance(value, str):
                return None
            saved = Path(value)
            saved_root = self.entry.get("root")
            if saved.is_relative_to(base):
                relative = saved.relative_to(base)
            elif (isinstance(saved_root, str)
                  and saved.is_relative_to(Path(saved_root) / "workspaces")):
                relative = saved.relative_to(Path(saved_root) / "workspaces")
            else:
                return None
            path = checked_path(base, relative.as_posix())
        return path if path.is_dir() else None

    def phases(self, tasks: list[dict] | None = None) -> list[dict]:
        if isinstance(self.manifest.get("phases"), list) and self.manifest["phases"]:
            return [
                {
                    "phase": item.get("phase", f"task_{idx + 1}"),
                    "goal": item.get("goal", ""),
                    "status": item.get("status", ""),
                    "root_task_id": item.get("root_task_id"),
                    "started_at": item.get("started_at"),
                    "finished_at": item.get("finished_at"),
                }
                for idx, item in enumerate(self.manifest["phases"])
                if isinstance(item, dict)
            ]
        out = []
        if tasks:
            roots = [t for t in tasks if t.get("parent_id") is None]
            for idx, root in enumerate(roots):
                out.append({
                    "phase": phase_of(root["id"]) if TASK_PHASE_RE.match(root["id"]) else f"task_{idx + 1}",
                    "goal": root.get("goal", ""),
                    "status": root.get("status", ""),
                    "root_task_id": root["id"],
                    "started_at": root.get("created_at"),
                    "finished_at": root.get("updated_at"),
                })
        elif self.entry.get("goal"):
            out.append({
                "phase": "task_1",
                "goal": self.entry["goal"],
                "status": self.entry.get("status", ""),
                "root_task_id": None,
                "started_at": self.manifest.get("started_at"),
                "finished_at": self.manifest.get("finished_at"),
            })
        return out

    def results(self) -> list[dict]:
        found: list[tuple[int, str, Path]] = []
        if self.folder.is_dir():
            for child in self.folder.iterdir():
                if not child.is_file() or not child.name.endswith("-result.json"):
                    continue
                phase = child.name[:-len("-result.json")]
                match = PHASE_RE.fullmatch(phase)
                if match:
                    found.append((int(match.group(1)), phase, child))
        found.sort(key=lambda item: item[0])
        result = []
        for _, phase, path in found:
            try:
                data = read_json(path)
            except (OSError, ValueError):
                continue
            details = data.get("result")
            if not isinstance(details, dict):
                details = next(
                    (node.get("result") for node in data.get("nodes", [])
                     if node.get("id") == data.get("root_task_id")), None,
                )
            files = []
            if isinstance(details, dict) and isinstance(details.get("files"), list):
                files = [str(f) for f in details["files"][:24]]
            result.append({
                "phase": phase,
                "root_task_id": data.get("root_task_id"),
                "goal": data.get("goal", ""),
                "status": data.get("root_status"),
                "review": data.get("quality_status"),
                "machine_accepted": data.get("root_machine_accepted"),
                "summary": (details or {}).get("summary", ""),
                "finished_at": data.get("finished_at") or data.get("completed_at"),
                "files": files,
            })
        return result

    def trace_metrics(self) -> dict[str, dict]:
        trace = checked_path(self.folder, "trace.jsonl")
        if not trace.is_file():
            return {}
        stats: dict[str, dict] = {}
        try:
            with trace.open("rb") as stream:
                size = trace.stat().st_size
                if size > MAX_JSON:
                    stream.seek(size - MAX_JSON)
                    stream.readline()
                for raw in stream:
                    if not raw.endswith(b"\n"):
                        break
                    try:
                        row = json.loads(raw)
                    except ValueError:
                        continue
                    tid = row.get("task_id")
                    if not tid or tid == "-":
                        continue
                    entry = stats.setdefault(tid, {
                        "llm_calls": 0,
                        "tool_calls": 0,
                        "tokens_in": 0,
                        "tokens_out": 0,
                        "first_ts": None,
                        "last_ts": None,
                        "last_event": "",
                        "last_tool": "",
                        "last_args": "",
                        "active_tool": "",
                    })
                    t0 = _parse_iso(row.get("t0"))
                    t1 = _parse_iso(row.get("t1") or row.get("t0"))
                    if t0 is not None and (entry["first_ts"] is None or t0 < entry["first_ts"]):
                        entry["first_ts"] = t0
                    if t1 is not None and (entry["last_ts"] is None or t1 > entry["last_ts"]):
                        entry["last_ts"] = t1
                    kind, name = row.get("kind"), row.get("name")
                    payload = row.get("payload") or {}
                    if kind == "llm":
                        entry["llm_calls"] += 1
                        entry["tokens_in"] += int(row.get("tokens_in") or 0)
                        entry["tokens_out"] += int(row.get("tokens_out") or 0)
                        entry["last_event"] = "llm"
                        entry["active_tool"] = ""
                    elif kind == "tool":
                        entry["tool_calls"] += 1
                        entry["last_event"] = "tool"
                        entry["last_tool"] = name or ""
                        entry["last_args"] = str(payload.get("args_preview") or "")[:160]
                        entry["active_tool"] = ""
                    elif kind == "task" and name == "tool_started":
                        entry["last_event"] = "tool_started"
                        entry["last_tool"] = str(payload.get("tool") or "")
                        entry["last_args"] = str(payload.get("args_preview") or "")[:160]
                        entry["active_tool"] = entry["last_tool"]
                    elif kind == "task" and name == "llm_request_started":
                        entry["last_event"] = "llm_request_started"
                        entry["active_tool"] = ""
                    elif kind == "acceptance" and name == "verdict":
                        entry["last_event"] = "acceptance_passed" if payload.get("ok") else "acceptance_failed"
        except OSError:
            return {}
        return stats

    def workspaces(self, tasks: list[dict]) -> dict[str, Path]:
        return {node["id"]: path for node in tasks if (path := self.workspace(node)) is not None}

    def task_rows(self, tasks: list[dict], workspaces: dict,
                  versions: list[dict] | None = None) -> list[dict]:
        metrics = self.trace_metrics()
        files_by_task: dict[str, int] = {}
        for ver in (versions or []):
            try:
                flist = json.loads(ver["files"])
                if flist:
                    files_by_task[ver["task_id"]] = len(flist)
            except (ValueError, TypeError):
                pass
        rows = []
        for node in tasks:
            tid = node["id"]
            st = metrics.get(tid, {})
            elapsed_s = None
            if st.get("first_ts") is not None and st.get("last_ts") is not None:
                elapsed_s = max(0, round(st["last_ts"] - st["first_ts"]))
            result_summary = ""
            if node.get("result"):
                try:
                    parsed = json.loads(node["result"])
                    if isinstance(parsed, dict):
                        result_summary = str(parsed.get("summary") or "")[:600]
                except ValueError:
                    pass
            rows.append({
                "id": tid,
                "role": node["role"],
                "parent": node["parent_id"],
                "phase": phase_of(tid),
                "status": node["status"],
                "goal": node["goal"][:6000],
                "deps": json.loads(node["deps"]),
                "workspace": tid in workspaces,
                "error": node["error"],
                "created_at": node.get("created_at"),
                "updated_at": node["updated_at"],
                "blocker": json.loads(node["blocker"]) if node.get("blocker") else None,
                "superseded_by": node.get("superseded_by"),
                "llm_calls": st.get("llm_calls", 0),
                "tool_calls": st.get("tool_calls", 0),
                "elapsed_s": elapsed_s,
                "last_event": st.get("last_event", ""),
                "last_tool": st.get("last_tool", ""),
                "last_args": st.get("last_args", ""),
                "active_tool": st.get("active_tool", ""),
                "files_count": files_by_task.get(tid, 0),
                "result_summary": result_summary,
            })
        return rows

    def publications(self, versions: list[dict], workspaces: dict) -> list[dict]:
        items = []
        for version in versions:
            files = json.loads(version["files"])
            if (version["task_id"] in workspaces and VERSION_ID.fullmatch(version["version"])
                    and files):
                items.append({"task": version["task_id"], "version": version["version"],
                              "files": files})
        return items

    def artifact(self, task_id: str, version: str, file: str) -> tuple[Path, str]:
        tasks, versions = self.database()
        workspaces = self.workspaces(tasks)
        listing = self.publications(versions, workspaces)
        record = next((item for item in listing if item["task"] == task_id
                       and item["version"] == version), None)
        if record is None:
            raise FileNotFoundError("找不到此交付版本。")
        document = next((value for value in record["files"] if value["path"] == file), None)
        if document is None:
            raise FileNotFoundError("此文件未在交付清单中登记。")
        folder = checked_path(
            self.folder, f"workspaces/.framework/{workspaces[task_id].name}/published/{version}",
            private=True,
        )
        return checked_path(folder, file), document["sha256"]

    def workspace_file(self, task_id: str, path: str) -> Path:
        tasks, _ = self.database()
        workspace = self.workspaces(tasks).get(task_id)
        if workspace is None:
            raise FileNotFoundError("找不到此工作区。")
        return checked_path(workspace, path) if path else workspace


def directory_items(directory: Path) -> list[dict]:
    items = []
    for path in directory.iterdir():
        if path.name.startswith(".") or path.name == "__pycache__" or path.is_symlink():
            continue
        if getattr(path, "is_junction", lambda: False)():
            continue
        if path.is_dir() or path.is_file():
            items.append({
                "name": path.name, "directory": path.is_dir(), "size": path.stat().st_size,
            })
        if len(items) >= 1000:
            break
    return sorted(items, key=lambda item: (not item["directory"], item["name"].casefold()))


def file_bytes(
    path: Path, limit: int, secrets: tuple[str, ...], digest: str | None = None,
) -> bytes:
    if not path.is_file():
        raise FileNotFoundError("文件不存在。")
    with path.open("rb") as stream:
        data = stream.read(limit + 1)
    if len(data) > limit:
        raise ValueError("文件超过读取上限。")
    if any(secret.encode() in data for secret in secrets if secret):
        raise ValueError("此文件包含本机密钥。")
    if digest and hashlib.sha256(data).hexdigest() != digest:
        raise ValueError("文件内容与发布版本记录不一致。")
    return data


def events_after(path: Path, offset: int | None, *, tail: int) -> Iterator[tuple[int, dict]]:
    if not path.is_file():
        return
    with path.open("rb") as stream:
        size = path.stat().st_size
        if offset is None or offset > size:
            stream.seek(max(0, size - tail))
            if stream.tell():
                stream.readline(MAX_JSON + 1)
        else:
            stream.seek(offset)
        for _ in range(192):
            row = stream.readline(MAX_JSON + 1)
            if len(row) > MAX_JSON:
                raise ValueError("单条运行事件超过读取上限。")
            if not row.endswith(b"\n"):
                break
            try:
                yield stream.tell(), json.loads(row)
            except ValueError:
                continue


def public_trace(row: dict) -> dict | None:
    name, kind = row.get("name"), row.get("kind")
    payload = row.get("payload", {})
    if kind not in {"llm", "tool", "delegate", "acceptance", "role"} and name not in {
        "llm_request_started", "tool_started", "published_version", "declared_files_published",
        "blocked", "blocker_reported", "instructor_task_posted", "budget_wrapup",
    }:
        return None
    if kind == "task" and name in {"llm_request_started", "tool_started"}:
        out = {
            "type": "activity", "event": name, "task": row["task_id"],
            "agent": row.get("agent_id"), "tool": payload.get("tool"), "at": row["t0"],
            "key": payload.get("request_id") or payload.get("tool_call_id"),
            "step": payload.get("step"),
        }
        if payload.get("args_preview"):
            out["args_preview"] = str(payload["args_preview"])[:200]
        return out
    detail: dict = {}
    if name == "plan_applied":
        detail["count"] = len(payload.get("children", []))
        detail["children"] = payload.get("children", [])[:8]
    if name in {"published_version", "declared_files_published"}:
        files = payload.get("files", [])
        detail["count"] = len(files)
        detail["files"] = [
            (file if isinstance(file, str) else file["path"])[:160] for file in files[:4]
        ]
    if name == "verdict":
        detail["count"] = len(payload.get("checks", []))
    if kind == "llm":
        if "timeout" in str(payload.get("error", "")).lower():
            detail["timeout"] = True
        if row.get("tokens_out"):
            detail["tokens_out"] = row.get("tokens_out")
        if payload.get("tokens_cached"):
            detail["tokens_cached"] = payload.get("tokens_cached")
    if kind == "tool":
        if payload.get("args_preview"):
            detail["args_preview"] = str(payload["args_preview"])[:200]
        if payload.get("output_preview"):
            detail["output_preview"] = str(payload["output_preview"])[:360]
        if payload.get("artifacts"):
            detail["artifacts"] = [str(a)[:160] for a in payload["artifacts"][:6]]
    return {
        "type": "activity", "event": kind if kind != "task" else name,
        "task": row.get("task_id"), "agent": row.get("agent_id"), "tool": name,
        "status": "error" if payload.get("ok") is False else row.get("status"),
        "key": (payload.get("tool_call_id") if kind == "tool" else row.get("span_id")) or row.get("span_id"),
        "start": row.get("t0"), "at": row.get("t1") or row.get("t0"),
        "version": payload.get("version"), **detail,
    }


def public_human(row: dict) -> dict | None:
    kind = row.get("event")
    if kind == "human_request":
        return {"type": "request", "request": row["request"], "at": row["ts"]}
    if kind == "human_response":
        return {"type": "answer", "response": row["response"], "at": row["ts"]}
    if kind == "human_notification":
        message = row.get("message", {})
        return {"type": "message", "text": message.get("content", ""), "at": row["ts"]}
    return None


def public_live_stream(row: dict) -> dict | None:
    channel = row.get("channel")
    if channel not in {"reasoning", "content", "tool_call", "done"}:
        return None
    out = {
        "type": "stream",
        "channel": channel,
        "task": row.get("task") or "",
        "role": row.get("role") or "",
        "agent": row.get("agent") or "",
        "request_id": row.get("request_id") or "",
        "step": row.get("step"),
        "at": row.get("at") or "",
    }
    for key in ("delta", "name", "index", "id", "tools", "content_len", "reasoning_len"):
        if key in row:
            out[key] = row[key]
    return out
