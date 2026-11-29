"""Reference tools.

These exist so the framework runs end to end before P1 lands. They implement
the same ``Tool`` contract P1 will, so swapping them out is a one-line change.

Two rules every tool here follows, because the contract tests enforce them:
  * never raise — turn failures into ``ToolResult(ok=False, error=...)``
  * never escape the workspace — everything goes through ``resolve_in``
"""

from __future__ import annotations

import shlex
import subprocess
import sys
from pathlib import Path

from moumou.contracts import RoleRevisionDraft, TaskResult, ToolContext, ToolResult
from moumou.contracts.plan import BlockerReport, Plan
from moumou.sandbox.local import LocalJail
from moumou.sandbox.process import run_process as run_process
from moumou.tools.execution import RunPythonTool, ShellTool
from moumou.tools.filesystem import (
    ApplyPatchTool,
    CheckDeliveryTool,
    DeleteFileTool,
    ListFilesTool,
    ReadFileTool,
    SearchFilesTool,
    WriteFileTool,
)
from moumou.tools.git import GitPushTool, GitTool
from moumou.tools.registry import flatten_schema
from moumou.tools.search import WebSearchTool

MAX_OUTPUT = 8 * 1024


def python_command(*args: str) -> str:
    """Use the active interpreter with quoting for the platform's shell."""
    argv = [sys.executable, *args]
    if sys.platform == "win32":
        return subprocess.list2cmdline(argv)
    return shlex.join(argv)


def resolve_in(workspace: Path, rel: str) -> Path:
    """Resolve ``rel`` inside ``workspace`` or raise PermissionError."""
    return LocalJail(workspace).resolve(rel)


class EchoTool:
    name = "echo"
    description = "Echo text back. Useful for connectivity checks."
    action_class = "fs_read"
    timeout_s = 5.0
    params_schema = {
        "type": "object",
        "properties": {"text": {"type": "string"}},
        "required": ["text"],
    }

    async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=True, stdout=str(args.get("text", "")))


class AskHumanTool:
    """Marker tool: intercepted by the runner and routed to ``HumanIO``.

    It exists so the agent can negotiate ambiguity (a course requirement) rather
    than guessing, and so the UI can render the question as a chat card.
    """

    name = "ask_human"
    description = (
        "Ask the human a clarifying question and wait for their answer. Use this "
        "when the goal is genuinely ambiguous and guessing would waste work."
    )
    action_class = "fs_read"
    timeout_s = 1.0
    params_schema = {
        "type": "object",
        "properties": {
            "question": {"type": "string", "description": "one specific question"},
            "why": {"type": "string", "description": "why you cannot proceed without it"},
            "options": {
                "type": "array", "items": {"type": "string", "minLength": 1},
                "minItems": 2, "maxItems": 12, "uniqueItems": True,
                "description": (
                    "Optional suggested choices for a narrow single-dimension question. "
                    "Omit for multi-point requirements, rules, or constraints so the human "
                    "can reply freely in one message."
                ),
            },
        },
        "required": ["question"],
    }

    async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=False, error="ask_human is handled by the orchestrator")


class SubmitResultTool:
    """Marker tool: intercepted by the runner, which then runs acceptance.

    Its schema is the structured hand-off, so the parent gets fields instead of a
    paragraph it has to truncate.
    """

    name = "submit_result"
    description = (
        "Hand the finished work back. Put published deliverables in files, and scripts or "
        "test data only needed to run acceptance in acceptance_files. Include a summary, "
        "handoff notes, and any remaining blockers."
    )
    action_class = "fs_read"
    timeout_s = 1.0
    params_schema = flatten_schema(TaskResult.model_json_schema())

    async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=False, error="submit_result is handled by the orchestrator")


class SubmitRevisionTool:
    """Marker tool used by the role reviewer; the orchestrator consumes it."""

    name = "submit_revision"
    description = (
        "Propose one change to a role description, or submit an empty role if the "
        "evidence does not justify a change."
    )
    action_class = "fs_read"
    timeout_s = 1.0
    params_schema = flatten_schema(RoleRevisionDraft.model_json_schema())

    async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=False, error="submit_revision is handled by the orchestrator")


class SubmitPlanTool:
    """Marker tool: the runner intercepts it and never dispatches it.

    It exists so the planner's output is schema-constrained by the model itself
    rather than by prompt wording we would have to parse.
    """

    name = "submit_plan"
    description = (
        "Assign specialist work with explicit dependencies. To repair a blocked branch, "
        "send resume with task_id and resolution, or use replaces on an affected subtask."
    )
    action_class = "fs_read"
    timeout_s = 1.0
    params_schema = flatten_schema(Plan.model_json_schema())

    async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=False, error="submit_plan is handled by the orchestrator")


class ReportBlockedTool:
    name = "report_blocked"
    description = (
        "Pause a delegated task and tell its parent what specific input or decision "
        "is needed. Include saved progress and workspace-relative evidence references."
    )
    action_class = "fs_read"
    timeout_s = 1.0
    params_schema = flatten_schema(BlockerReport.model_json_schema())

    async def run(self, args: dict, ctx: ToolContext) -> ToolResult:
        return ToolResult(ok=False, error="report_blocked is handled by the orchestrator")


def default_tools() -> list:
    return [
        GitTool(),
        GitPushTool(),
        WebSearchTool(),
        ReadFileTool(),
        WriteFileTool(),
        DeleteFileTool(),
        ListFilesTool(),
        CheckDeliveryTool(),
        SearchFilesTool(),
        ApplyPatchTool(),
        ShellTool(),
        RunPythonTool(),
        AskHumanTool(),
        SubmitResultTool(),
        SubmitPlanTool(),
        ReportBlockedTool(),
    ]
