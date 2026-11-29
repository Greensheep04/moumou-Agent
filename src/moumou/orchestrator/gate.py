"""The approval gate and the tool wrapper.

Every tool call in the system passes through ``Gate.execute``. That single choke
point is where three framework guarantees live:

  1. approval policy  — risky actions park the task in WAITING_HUMAN
  2. tracing          — one span per call, success or failure
  3. fault isolation  — a tool may not raise into the agent loop
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from moumou.contracts import (
    DEFAULT_APPROVAL,
    AgentInstance,
    HumanApprovalFeedback,
    HumanRequest,
    HumanResponse,
    TaskNode,
    ToolContext,
    ToolResult,
)
from moumou.sandbox.workspace import requests_package_install
from moumou.tools.execution import ShellTool
from moumou.tools.filesystem import DeleteFileTool


class ApprovalPolicy:
    """A table, not a pile of ``if`` statements. Overridable at construction."""

    def __init__(self, overrides: dict[str, bool] | None = None):
        self.table = dict(DEFAULT_APPROVAL)
        self.table.update(overrides or {})

    def needs_approval(self, action_class: str) -> bool:
        return self.table.get(action_class, True)     # unknown action => ask


class Gate:
    def __init__(self, repo, tools, human, trace, policy: ApprovalPolicy | None = None,
                 *, execution_root: Path | None = None):
        self.repo = repo
        self.tools = tools
        self.human = human
        self.trace = trace
        self.policy = policy or ApprovalPolicy()
        self.execution_root = execution_root
        self.record_tool_starts = False

    async def execute(
        self, call, node: TaskNode, agent: AgentInstance, workspace: Path, *, handler=None
    ) -> ToolResult:
        tool = self.tools.get(call.name)
        if tool is None:
            return ToolResult(ok=False, error=f"unknown tool: {call.name}")

        action_class = tool.action_class
        scoped_command = self.execution_root is not None and isinstance(tool, ShellTool)
        external_delete = None
        if isinstance(tool, DeleteFileTool):
            try:
                external_delete = tool.external_target(call.args, workspace)
            except (OSError, ValueError) as exc:
                return ToolResult(ok=False, error=str(exc))
            if external_delete is not None:
                action_class = "external_write"
        if isinstance(tool, ShellTool):
            scope = call.args.get("approval_scope")
            if scope is not None and scope not in ("install", "external_write"):
                return ToolResult(
                    ok=False, error="approval_scope must be install or external_write",
                )
            text = call.args.get("command") or call.args.get("code")
            if isinstance(text, str) and requests_package_install(text):
                scope = "install"
            if scope is not None:
                action_class = scope

        local_action = (scoped_command and action_class == "shell") or (
            self.execution_root is not None and isinstance(tool, DeleteFileTool)
            and external_delete is None
        )
        needs_approval = external_delete is not None or (
            not local_action and self.policy.needs_approval(action_class)
        )
        feedback = None
        if needs_approval:
            try:
                answer = await self._ask_human(call, tool, node, agent, action_class)
            except (ValueError, TypeError) as exc:
                return ToolResult(ok=False, error="invalid_human_approval", stderr=str(exc))
            if answer.decision != "approve":
                return ToolResult(ok=False, error="rejected_by_human", stderr=answer.text or "")
            if answer.text and answer.text.strip():
                feedback = HumanApprovalFeedback(
                    request_id=answer.request_id, tool_call_id=call.id,
                    project_id=node.project_id, conversation_id=node.conversation_id,
                    task_id=node.id, agent_id=agent.id, role=node.role,
                    action=tool.name, action_class=action_class, note=answer.text,
                )

        ctx = ToolContext(
            agent_id=agent.id, task_id=node.id, workspace=workspace,
            execution_root=self.execution_root if scoped_command else None,
            external_access=needs_approval and action_class in {"install", "external_write"},
        )
        args_preview = _tool_args_preview(call.name, call.args) if self.record_tool_starts else ""
        if self.record_tool_starts:
            self.trace.record(
                task_id=node.id, agent_id=agent.id, kind="task", name="tool_started",
                tool=call.name, tool_call_id=call.id, args_preview=args_preview,
            )
        with self.trace.span(
            task_id=node.id, kind="tool", name=tool.name, agent_id=agent.id
        ) as span:
            if self.record_tool_starts:
                span.payload["tool_call_id"] = call.id
                if args_preview:
                    span.payload["args_preview"] = args_preview
            try:
                operation = (tool.delete_approved(external_delete) if external_delete is not None
                             else (handler or tool.run)(call.args, ctx))
                result = await asyncio.wait_for(operation, timeout=tool.timeout_s)
            except TimeoutError:
                result = ToolResult(ok=False, error=f"tool timed out after {tool.timeout_s}s")
            except asyncio.CancelledError:
                raise
            except Exception as exc:          # a tool must never break the loop
                result = ToolResult(ok=False, error=f"{type(exc).__name__}: {exc}")
            span.payload["ok"] = result.ok
            span.payload["artifacts"] = result.artifacts
            if self.record_tool_starts:
                preview = _tool_output_preview(result)
                if preview:
                    span.payload["output_preview"] = preview
            if self.execution_root is not None:
                span.payload["approval"] = "human" if needs_approval else "automatic"
                span.payload["action_class"] = action_class

        # Only the gate may attest human provenance. Preserve the tool's content
        # fields, including JSON/pagination stdout and error diagnostics, verbatim.
        if feedback is not None or result.human_approval is not None:
            result = result.model_copy(update={"human_approval": feedback})
        # Tool-written paths are diagnostic evidence, not a publication claim.
        # They stay on the span above; the task's formal file list is written
        # only by a successful publish in Worker._finish().
        return result

    async def _ask_human(
        self, call, tool, node: TaskNode, agent: AgentInstance, action_class: str,
    ) -> HumanResponse:
        self.repo.transition(node.id, "WAITING_HUMAN", f"approve:{tool.name}")
        request = HumanRequest(
            task_id=node.id,
            agent_id=agent.id,
            kind="approval",
            summary=f"`{tool.name}` — {json.dumps(call.args, ensure_ascii=False)[:180]}",
            action=tool.name,
            action_class=action_class,
            payload=call.args,
            options=["approve", "reject"],
            project_id=node.project_id, conversation_id=node.conversation_id, role=node.role,
        )
        with self.trace.span(
            task_id=node.id, kind="approval", name=tool.name, agent_id=agent.id
        ) as span:
            try:
                answer = HumanResponse.model_validate(await self.human.ask(request))
                if answer.request_id != request.id:
                    raise ValueError("approval response request_id mismatch")
                if answer.decision not in {"approve", "reject"}:
                    raise ValueError("approval response requires an explicit decision")
            except (ValueError, TypeError):
                self.repo.transition(node.id, "RUNNING", "human:invalid")
                raise
            span.payload["decision"] = answer.decision
            span.payload["note"] = answer.text
            span.payload["request_id"] = request.id

        decision = answer.decision or "reject"
        self.repo.transition(node.id, "RUNNING", f"human:{decision}")
        return answer


def _tool_args_preview(tool_name: str, args: dict | None) -> str:
    if not isinstance(args, dict) or not args:
        return ""
    for key in ("path", "command", "query", "url", "pattern", "message"):
        val = args.get(key)
        if isinstance(val, str) and val.strip():
            text = " ".join(val.strip().split())
            return text[:180] + ("…" if len(text) > 180 else "")
    if isinstance(args.get("code"), str) and args["code"].strip():
        first = next((ln.strip() for ln in args["code"].splitlines() if ln.strip()), "")
        return first[:180] + ("…" if len(first) > 180 else "")
    if isinstance(args.get("edits"), list):
        target = args.get("path", "")
        return f"{target} ({len(args['edits'])}处修改)".strip()
    if isinstance(args.get("checks"), list):
        return f"{len(args['checks'])} 条批量校验"
    try:
        raw = json.dumps(args, ensure_ascii=False)
    except (TypeError, ValueError):
        return ""
    return raw[:180] + ("…" if len(raw) > 180 else "")


def _tool_output_preview(result: ToolResult) -> str:
    body = (result.stdout or "").strip() if result.ok else (result.error or result.stderr or result.stdout or "").strip()
    if not body:
        return ""
    lines = [ln.rstrip() for ln in body.splitlines() if ln.strip()]
    joined = "\n".join(lines[:6])
    return joined[:320] + ("…" if len(joined) > 320 else "")
