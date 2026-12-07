"""Workspace-scoped UTF-8 file tools."""

import asyncio
import hashlib
import json
import os
import shutil
import stat
from pathlib import Path
from typing import NamedTuple

from moumou.contracts import ToolResult
from moumou.sandbox.local import LocalJail
from moumou.sandbox.output import MAX_OUTPUT, clip_bytes, json_output


def _schema(properties, required):
    return {"type": "object", "properties": properties, "required": required}


PATH = {"type": "string"}
TEXT = {"type": "string"}


class FileTool:
    timeout_s = 30.0

    async def run(self, args, ctx):
        try:
            if not isinstance(args, dict):
                raise ValueError("arguments must be an object")
            return await asyncio.to_thread(self.execute, args, LocalJail(ctx.workspace))
        except (OSError, ValueError, TypeError, RuntimeError) as exc:
            return ToolResult(ok=False, error=str(exc)[:1024])

    def path(self, args, jail, *, mutable=False):
        return jail.resolve(args.get("path", "."), mutable=mutable)


class ReadFileTool(FileTool):
    name = "read_file"
    description = (
        "Read a workspace UTF-8 file; without offset/limit preserve the limited preview; "
        "for complete content pass offset=0 and follow stderr JSON next_offset until eof=true "
        "(UTF-8 byte offsets, at most 8192 content bytes per page, no added text)."
    )
    action_class = "fs_read"
    params_schema = _schema(
        {
            "path": PATH,
            "offset": {
                "type": "integer",
                "minimum": 0,
                "description": "UTF-8 byte boundary to start at; default 0 in paged mode.",
            },
            "limit": {
                "type": "integer",
                "minimum": 1,
                "maximum": MAX_OUTPUT,
                "description": (
                    "Maximum content bytes per page, default 8192; must fit the next complete "
                    "UTF-8 character. Returned next_offset is the continuation cursor."
                ),
            },
            "include_stats": {
                "type": "boolean",
                "description": "When true, include lines/words/chars/sha256 in stderr JSON.",
            },
        },
        ["path"],
    )

    def execute(self, args, jail):
        paged = "offset" in args or "limit" in args
        include_stats = args.get("include_stats", False)
        if not isinstance(include_stats, bool):
            raise ValueError("include_stats must be a boolean")
        if paged:
            offset, limit = args.get("offset", 0), args.get("limit", MAX_OUTPUT)
            if isinstance(offset, bool) or not isinstance(offset, int) or offset < 0:
                raise ValueError("offset must be a non-negative integer byte offset")
            if (isinstance(limit, bool) or not isinstance(limit, int)
                    or not 1 <= limit <= MAX_OUTPUT):
                raise ValueError(f"limit must be an integer between 1 and {MAX_OUTPUT}")
        path = self.path(args, jail)
        if not path.is_file():
            raise ValueError(f"no such file: {args.get('path')}")
        stats = _text_stats(path) if include_stats else None
        with path.open("rb") as stream:
            if paged:
                result = self._read_page(stream, offset, limit)
                if stats is not None:
                    meta = json.loads(result.stderr)
                    meta.update(stats)
                    result.stderr = json.dumps(meta, sort_keys=True)
                return result
            text, truncated = clip_bytes(stream.read(MAX_OUTPUT + 1))
        stderr = json.dumps(stats, sort_keys=True) if stats is not None else ""
        return ToolResult(ok=True, stdout=text, stderr=stderr, truncated=truncated)

    @staticmethod
    def _read_page(stream, offset, limit):
        size = stream.seek(0, os.SEEK_END)
        if offset > size:
            raise ValueError("offset exceeds file size")
        stream.seek(offset)
        raw = stream.read(limit + 1)
        if raw and raw[0] & 0xC0 == 0x80:
            raise ValueError("offset must be at a UTF-8 character boundary")
        payload = raw[:limit]
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            if exc.reason != "unexpected end of data" or len(raw) <= limit:
                raise ValueError("file page is not valid UTF-8") from exc
            payload = payload[:exc.start]
            if not payload:
                raise ValueError("limit is too small for the next UTF-8 character") from exc
            text = payload.decode("utf-8")
        if os.fstat(stream.fileno()).st_size != size:
            raise ValueError("file size changed during read; restart pagination")
        next_offset = offset + len(payload)
        eof = next_offset == size
        metadata = {
            "offset": offset,
            "next_offset": next_offset,
            "limit": limit,
            "bytes_returned": len(payload),
            "file_size": size,
            "eof": eof,
        }
        return ToolResult(
            ok=True, stdout=text, stderr=json.dumps(metadata, sort_keys=True), truncated=not eof,
        )


def _text_stats(path: Path) -> dict:
    raw = path.read_bytes()
    text = raw.decode("utf-8", errors="replace")
    return {
        "bytes": len(raw),
        "chars": len(text),
        "lines": text.count("\n") + (1 if text and not text.endswith("\n") else 0),
        "words": len(text.split()),
        "sha256": hashlib.sha256(raw).hexdigest(),
    }


class WriteFileTool(FileTool):
    name = "write_file"
    description = "Create, overwrite or append a UTF-8 file in the workspace."
    action_class = "fs_write"
    params_schema = _schema(
        {
            "path": PATH,
            "content": TEXT,
            "mode": {"type": "string", "enum": ["overwrite", "append"]},
        },
        ["path", "content"],
    )

    def execute(self, args, jail):
        path = self.path(args, jail, mutable=True)
        content = args.get("content")
        if not isinstance(content, str):
            raise ValueError("content must be a string")
        mode = args.get("mode", "overwrite")
        if mode not in ("overwrite", "append"):
            raise ValueError("mode must be overwrite or append")
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a" if mode == "append" else "w", encoding="utf-8", newline="") as stream:
            stream.write(content)
        stats = _text_stats(path)
        summary = (
            f"wrote {stats['bytes']} bytes "
            f"(lines={stats['lines']}, words={stats['words']}, chars={stats['chars']}, "
            f"sha256={stats['sha256']})"
        )
        return ToolResult(ok=True, artifacts=[jail.relative(path)], stdout=summary)


def _walk(jail, path):
    if path.is_file():
        yield path
        return
    if not path.is_dir():
        raise ValueError("no such directory")
    for root, directories, files in os.walk(path, followlinks=False):
        safe = []
        for name in sorted(directories):
            try:
                child = jail.resolve(str(os.path.join(root, name)))
                if not child.is_symlink() and not os.path.islink(os.path.join(root, name)):
                    # Junctions may resolve to another directory inside this jail;
                    # do not descend into reparse points either.
                    if (
                        not getattr(os.lstat(os.path.join(root, name)), "st_file_attributes", 0)
                        & 1024
                    ):
                        safe.append(name)
            except (OSError, ValueError):
                continue
        directories[:] = safe
        for name in sorted(files):
            try:
                yield jail.resolve(str(os.path.join(root, name)))
            except (OSError, ValueError):
                continue


class ListFilesTool(FileTool):
    name = "list_files"
    description = "List relative file paths recursively inside a workspace directory."
    action_class = "fs_read"
    params_schema = _schema({"path": PATH}, [])

    def execute(self, args, jail):
        output, truncated = json_output(
            jail.relative(p) for p in _walk(jail, self.path(args, jail))
        )
        return ToolResult(ok=True, stdout=output, truncated=truncated)


class SearchFilesTool(FileTool):
    name = "search_files"
    description = (
        "Search literal text in workspace UTF-8 files up to 1 MiB each; "
        "stderr JSON reports examined files, skipped large paths and output limits. "
        "Zero matches do not establish absence in skipped or unexamined content."
    )
    action_class = "fs_read"
    params_schema = _schema({"path": PATH, "query": TEXT}, ["query"])

    def execute(self, args, jail):
        query = args.get("query")
        if not isinstance(query, str) or not query:
            raise ValueError("query must be a non-empty string")
        coverage = {
            "scope": "paths visible through the workspace jail",
            "max_file_bytes": 1024 * 1024,
            "files_started": 0,
            "observed_skipped_large_files": 0,
            "skipped_large_paths": [],
            "skipped_large_paths_truncated": False,
            "walk_exhausted": False,
        }
        sample_bytes = 2

        def matches():
            nonlocal sample_bytes
            for path in _walk(jail, self.path(args, jail)):
                if path.stat().st_size > coverage["max_file_bytes"]:
                    coverage["observed_skipped_large_files"] += 1
                    relative = jail.relative(path)
                    name_bytes = len(json.dumps(relative, ensure_ascii=False).encode("utf-8")) + 2
                    if (len(coverage["skipped_large_paths"]) < 8
                            and sample_bytes + name_bytes <= 2048):
                        coverage["skipped_large_paths"].append(relative)
                        sample_bytes += name_bytes
                    else:
                        coverage["skipped_large_paths_truncated"] = True
                    continue
                coverage["files_started"] += 1
                with path.open(encoding="utf-8", errors="replace") as stream:
                    for line, text in enumerate(stream, 1):
                        if query in text:
                            yield {
                                "path": jail.relative(path),
                                "line": line,
                                "text": text.rstrip("\r\n"),
                            }
            coverage["walk_exhausted"] = True

        output, truncated = json_output(matches())
        coverage["output_truncated"] = truncated
        coverage["note"] = (
            "Counts cover visited policy-visible entries only; files_started counts opened scans. "
            "walk_exhausted means iterator exhaustion, not proof that filtered or unreadable "
            "entries were visited. Zero matches do not cover skipped files, an unfinished walk "
            "or omitted entries. Use paged read_file for an exact path."
        )
        return ToolResult(
            ok=True, stdout=output, stderr=json.dumps(coverage, ensure_ascii=False),
            truncated=truncated,
        )


class ExternalDeleteTarget(NamedTuple):
    path: Path
    parent: tuple[int, int]
    identity: tuple[int, int, int]


class DeleteFileTool(FileTool):
    name = "delete_file"
    description = "Delete a file or explicitly recursive directory in this role workspace."
    action_class = "fs_delete"
    params_schema = _schema(
        {"path": PATH, "recursive": {"type": "boolean", "default": False}}, ["path"]
    )

    def __init__(self, *, protected_paths: tuple[Path, ...] = ()):
        self.protected_paths = tuple(path.resolve() for path in protected_paths)
        if self.protected_paths:
            self.description += (
                " An exact absolute path to an external regular file requests one-time approval."
            )

    def external_target(self, args, workspace: Path) -> ExternalDeleteTarget | None:
        value = args.get("path", "")
        if not self.protected_paths or not isinstance(value, str):
            return None
        path = Path(value)
        if not path.is_absolute() or path.is_relative_to(workspace.resolve()):
            return None
        if args.get("recursive", False) is not False:
            raise ValueError("external deletion accepts one regular file, without recursion")
        if (any(path.is_relative_to(root) for root in self.protected_paths)
                or any(part.casefold() in {".git", ".evaluation", ".framework"}
                       or part.casefold().startswith(".env") for part in path.parts)):
            raise PermissionError("protected external path")
        if os.unlink not in os.supports_dir_fd or path.resolve(strict=True) != path:
            raise PermissionError("external deletion needs a canonical, non-aliased file path")
        info = path.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError("external deletion accepts one regular file")
        parent = path.parent.stat()
        return ExternalDeleteTarget(
            path, (parent.st_dev, parent.st_ino), (info.st_dev, info.st_ino, info.st_ctime_ns),
        )

    async def delete_approved(self, target: ExternalDeleteTarget) -> ToolResult:
        def remove():
            parent = os.open(target.path.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                info = os.fstat(parent)
                file = os.stat(target.path.name, dir_fd=parent, follow_symlinks=False)
                if ((info.st_dev, info.st_ino) != target.parent
                        or (file.st_dev, file.st_ino, file.st_ctime_ns) != target.identity):
                    raise PermissionError("external file changed after the approval request")
                os.unlink(target.path.name, dir_fd=parent)
            finally:
                os.close(parent)
            return ToolResult(ok=True, stdout="deleted approved external file")

        return await asyncio.to_thread(remove)

    def execute(self, args, jail):
        path = jail.resolve_artifact(args.get("path", "."))
        if not path.exists():
            raise ValueError(f"no such file: {args.get('path')}")
        if not isinstance(args.get("recursive", False), bool):
            raise ValueError("recursive must be a boolean")
        if path.is_dir():
            if not args.get("recursive", False):
                raise ValueError("directory deletion requires recursive=true")
            # Validate every entry before starting deletion; reject nested links
            # escaping the workspace and nested Git management directories.
            for root, dirs, files in os.walk(path, followlinks=False):
                for name in dirs + files:
                    jail.resolve_artifact(os.path.join(root, name))
            artifacts = [jail.relative(p) for p in _walk(jail, path)]
            shutil.rmtree(path)
        else:
            artifacts = [jail.relative(path)]
            path.unlink()
        return ToolResult(ok=True, artifacts=artifacts, stdout="deleted")


_MAX_PATCH_EDITS = 32


class ApplyPatchTool(FileTool):
    name = "apply_patch"
    description = (
        "Replace unique occurrences in a UTF-8 file. Pass either {path, old, new} "
        "for one edit or {path, edits: [{old, new}, ...]} to apply up to 32 edits atomically."
    )
    action_class = "fs_write"
    params_schema = _schema(
        {
            "path": PATH,
            "old": TEXT,
            "new": TEXT,
            "edits": {
                "type": "array",
                "minItems": 1,
                "maxItems": _MAX_PATCH_EDITS,
                "items": {
                    "type": "object",
                    "properties": {"old": TEXT, "new": TEXT},
                    "required": ["old", "new"],
                },
            },
        },
        ["path"],
    )

    def execute(self, args, jail):
        path = self.path(args, jail, mutable=True)
        if "edits" in args:
            if "old" in args or "new" in args:
                raise ValueError("pass either edits or old/new, not both")
            edits = args["edits"]
            if (not isinstance(edits, list) or not 1 <= len(edits) <= _MAX_PATCH_EDITS
                    or any(not isinstance(e, dict) for e in edits)):
                raise ValueError(f"edits must be a list of 1..{_MAX_PATCH_EDITS} {{old, new}} objects")
            pairs = [(e.get("old"), e.get("new")) for e in edits]
        else:
            pairs = [(args.get("old"), args.get("new"))]
        for index, (old, new) in enumerate(pairs, 1):
            if not isinstance(old, str) or not old or not isinstance(new, str):
                raise ValueError(f"edit {index}: old must be non-empty text and new must be text")
        if path.stat().st_size > 1024 * 1024:
            raise ValueError("patch input exceeds 1 MiB")
        with path.open(encoding="utf-8", newline="") as stream:
            text = stream.read()
        updated = text
        for index, (old, new) in enumerate(pairs, 1):
            if updated.count(old) != 1:
                raise ValueError(f"edit {index}: old text must match exactly once")
            updated = updated.replace(old, new, 1)
        if updated == text:
            raise ValueError("patch produced no change (old and new are identical)")
        with path.open("w", encoding="utf-8", newline="") as stream:
            stream.write(updated)
        stats = _text_stats(path)
        summary = (
            f"patched {len(pairs)} edit(s) "
            f"(lines={stats['lines']}, words={stats['words']}, chars={stats['chars']}, "
            f"sha256={stats['sha256']})"
        )
        return ToolResult(ok=True, artifacts=[jail.relative(path)], stdout=summary)


class CheckDeliveryTool(FileTool):
    """Dry-run the root delivery closure check without publishing anything.

    The teacher adapter already validates ``result.files`` when a root submits.
    That check is useful earlier: a release role that is about to hand a package
    up can run exactly the same validator on exactly the list it intends to
    submit, so a path mistake is caught while it is still cheap to fix.
    """

    name = "check_delivery"
    description = (
        "Preflight the proposed files and acceptance_files BEFORE submit_result. "
        "Instructor teams check the assigned machine checks and version evidence as well. "
        "Nothing is published. Paths in `files` are resolved from this "
        "role's workspace root, while a link written inside a document is resolved from "
        "that document's own directory - so 'final/web_article.md' inside a file that "
        "already lives in final/ means 'final/final/web_article.md'. Reports "
        "[missing_reference] when a link target is not an existing file, "
        "[undeclared_reference] when a referenced file exists but is absent from `files`, "
        "and unsafe or private declarations. An empty list of issues does not prove "
        "factual quality; it only proves the package closes."
    )
    action_class = "fs_read"
    timeout_s = 30.0
    params_schema = _schema(
        {"files": {"type": "array", "items": {"type": "string"}},
         "acceptance_files": {"type": "array", "items": {"type": "string"}},
         "freeze_candidate": {"type": "boolean", "description": (
             "Instructor run only. Use true after completing mandatory edits, to record "
             "the exact candidate hashes before final validation; use false to reopen it."
         )}, "open_required_items": {"type": "array", "maxItems": 32, "items": {
             "type": "string", "minLength": 1, "maxLength": 300,
         }, "description": "Mandatory items remaining. Pass [] when ready to freeze."}},
        ["files"],
    )

    def execute(self, args, jail):
        files = args.get("files")
        if not isinstance(files, list) or not all(isinstance(item, str) for item in files):
            raise ValueError("files must be a list of workspace-relative paths")

        from moumou.eval.delivery_quality import (
            DeliveryQualityError,
            validate_delivery,
        )

        class _Proposed:
            parent_id = None          # validate as the root delivery would be

        proposed = _Proposed()
        proposed.files = list(files)
        try:
            validate_delivery(proposed, jail.root, proposed)
        except DeliveryQualityError as exc:
            report = {
                "valid": False,
                "declared_files": len(files),
                "issues": str(exc),
                "resolution_rule": (
                    "result.files paths resolve from the workspace root; links inside a "
                    "document resolve from that document's directory"
                ),
            }
            return ToolResult(ok=True, stdout=json.dumps(report, ensure_ascii=False))
        report = {
            "valid": True,
            "declared_files": len(files),
            "issues": "",
            "note": "package closes; factual and task quality are still reviewed separately",
        }
        return ToolResult(ok=True, stdout=json.dumps(report, ensure_ascii=False))
