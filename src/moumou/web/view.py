import hashlib
import json
import re
import sqlite3
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path, PurePosixPath, PureWindowsPath

from moumou.adapters.workspace import _safe

SCENARIO_ID = re.compile(r"scenario_[0-9]+")
VERSION_ID = re.compile(r"[0-9a-f]{16}")
ACTIVE = {"starting", "running"}
MAX_JSON = 32 * 1024 * 1024
MAX_DOWNLOAD = 25 * 1024 * 1024
MAX_PREVIEW = 512 * 1024
TRACE_TAIL = 192 * 1024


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
    return "task_2" if task_id == "t2" or task_id.startswith("t2.") else "task_1"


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

    def results(self) -> list[dict]:
        result = []
        for phase in ("task_1", "task_2"):
            path = checked_path(self.folder, f"{phase}-result.json")
            if not path.is_file():
                continue
            data = read_json(path)
            details = data.get("result")
            if not isinstance(details, dict):
                details = next(
                    (node.get("result") for node in data.get("nodes", [])
                     if node.get("id") == data.get("root_task_id")), None,
                )
            result.append({
                "phase": phase, "status": data.get("root_status"),
                "review": data.get("quality_status"),
                "machine_accepted": data.get("root_machine_accepted"),
                "summary": (details or {}).get("summary", ""),
            })
        return result

    def workspaces(self, tasks: list[dict]) -> dict[str, Path]:
        return {node["id"]: path for node in tasks if (path := self.workspace(node)) is not None}

    def task_rows(self, tasks: list[dict], workspaces: dict) -> list[dict]:
        return [{
            "id": node["id"], "role": node["role"], "parent": node["parent_id"],
            "status": node["status"], "goal": node["goal"][:6000],
            "deps": json.loads(node["deps"]), "workspace": node["id"] in workspaces,
            "error": node["error"], "updated_at": node["updated_at"],
            "blocker": json.loads(node["blocker"]) if node.get("blocker") else None,
            "superseded_by": node.get("superseded_by"),
        } for node in tasks]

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
        for _ in range(128):
            row = stream.readline(MAX_JSON + 1)
            if len(row) > MAX_JSON:
                raise ValueError("单条运行事件超过读取上限。")
            if not row.endswith(b"\n"):
                break
            yield stream.tell(), json.loads(row)


def public_trace(row: dict) -> dict | None:
    name, kind = row.get("name"), row.get("kind")
    payload = row.get("payload", {})
    if kind not in {"llm", "tool", "delegate", "acceptance", "role"} and name not in {
        "llm_request_started", "tool_started", "published_version", "declared_files_published",
        "blocked", "blocker_reported", "instructor_task_posted", "budget_wrapup",
    }:
        return None
    if kind == "task" and name in {"llm_request_started", "tool_started"}:
        return {"type": "activity", "event": name, "task": row["task_id"],
                "agent": row.get("agent_id"), "tool": payload.get("tool"), "at": row["t0"],
                "key": payload.get("request_id") or payload.get("tool_call_id")}
    detail = {}
    if name == "plan_applied":
        detail["count"] = len(payload.get("children", []))
    if name in {"published_version", "declared_files_published"}:
        files = payload.get("files", [])
        detail["count"] = len(files)
        detail["files"] = [
            (file if isinstance(file, str) else file["path"])[:160] for file in files[:2]
        ]
    if name == "verdict":
        detail["count"] = len(payload.get("checks", []))
    if kind == "llm" and "timeout" in str(payload.get("error", "")).lower():
        detail["timeout"] = True
    return {"type": "activity", "event": kind if kind != "task" else name,
            "task": row.get("task_id"), "agent": row.get("agent_id"), "tool": name,
            "status": "error" if payload.get("ok") is False else row.get("status"),
            "key": payload.get("tool_call_id") or row.get("span_id"),
            "start": row.get("t0"), "at": row.get("t1") or row.get("t0"),
            "version": payload.get("version"), **detail}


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
