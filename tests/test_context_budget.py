"""Three mechanisms that keep one request inside its budget.

1. a tool body is bounded on its first hop into the messages, with a re-readable
   reference kept under the role's own workspace;
2. accumulated tool history is shrunk against the budget, oldest first, stopping
   as soon as the target is met;
3. the whole request -- messages *plus* the separately sent tool schemas -- is
   estimated before sending, and an over-cap request is refused locally.
"""

from __future__ import annotations

import types

import pytest

from moumou.context.builder import AgentContext
from moumou.context.compactor import Compactor
from moumou.context.tokens import TokenBudget, estimate_tools
from moumou.contracts import ContextPolicy, ToolResult
from moumou.orchestrator.worker import ContextCapacityError, TaskRunner


def _ctx() -> AgentContext:
    return AgentContext([
        {"role": "system", "content": "role"},
        {"role": "user", "content": "task"},
    ])


# --- 1. first-hop body bound -------------------------------------------------
def test_long_tool_body_is_bounded_and_referenced(tmp_path):
    ctx = _ctx()
    body = "line-a\n" * 5_000                       # ~35k chars
    ctx.add_tool_result(
        "call-1", ToolResult(ok=True, stdout=body),
        tool_name="shell", workspace=tmp_path, limit=1_000,
    )

    content = ctx.messages()[-1]["content"]
    assert "ok=true" in content                     # status survives
    assert len(content) < len(body)                 # body is bounded
    assert "chars omitted" in content
    assert ".evaluation/tool_outputs/call-1-stdout.txt" in content
    assert "read_file" in content                   # tells the agent how to re-read

    saved = tmp_path / ".evaluation" / "tool_outputs" / "call-1-stdout.txt"
    assert saved.is_file() and saved.read_text(encoding="utf-8") == body


def test_short_tool_body_passes_through_and_keeps_errors(tmp_path):
    ctx = _ctx()
    ctx.add_tool_result(
        "c", ToolResult(ok=False, exit_code=2, stderr="boom", error="failed"),
        tool_name="shell", workspace=tmp_path, limit=1_000,
    )
    content = ctx.messages()[-1]["content"]
    assert "ok=false" in content and "exit_code=2" in content
    assert "boom" in content and "error: failed" in content
    assert "omitted" not in content


def test_executor_truncation_is_marked_not_captured(tmp_path):
    ctx = _ctx()
    ctx.add_tool_result(
        "c", ToolResult(ok=True, stdout="x" * 9_000, truncated=True),
        tool_name="shell", workspace=tmp_path, limit=500,
    )
    content = ctx.messages()[-1]["content"]
    assert "truncated_by_executor: true" in content
    assert "NOT available for re-read" in content


# --- 2. budgeted compaction --------------------------------------------------
def _transcript(turns: int, chars: int) -> list[dict]:
    messages = [
        {"role": "system", "content": "role"},
        {"role": "user", "content": "task"},
    ]
    for index in range(turns):
        messages.append({
            "role": "assistant", "content": f"step {index}",
            "tool_calls": [{"id": f"c{index}", "type": "function",
                            "function": {"name": "read_file", "arguments": "{}"}}],
        })
        messages.append({"role": "tool", "tool_call_id": f"c{index}",
                         "content": "y" * chars})
    return messages


def test_compaction_stops_once_the_budget_is_met():
    policy = ContextPolicy(compact_trigger_tokens=300_000, compact_target_tokens=90_000,
                           max_request_tokens=320_000)
    compactor = Compactor(TokenBudget(), policy)
    messages = _transcript(turns=120, chars=9_000)

    result = compactor.compact(messages, 2)

    assert result.applied
    assert result.tokens_after <= policy.compact_target_tokens
    # early stop leaves the tail of the transcript untouched
    tail_tools = [m for m in messages[-6:] if m["role"] == "tool"]
    assert any(len(m["content"]) >= 9_000 for m in tail_tools), (
        "reaching the budget from older results must leave recent bodies intact"
    )


def test_forced_compaction_respects_an_explicit_target():
    compactor = Compactor(TokenBudget(), ContextPolicy())
    messages = _transcript(turns=40, chars=9_000)
    before = TokenBudget().estimate(messages)

    result = compactor.compact_to(messages, 2, target=int(before * 0.4))

    assert result.applied and result.tokens_after < before
    assert result.tokens_after <= int(before * 0.4) + 5_000


# --- 3. whole-request capacity check ----------------------------------------
def test_tool_schemas_are_counted_in_the_request_estimate():
    messages = [{"role": "user", "content": "hi"}]
    tools = [{"type": "function",
              "function": {"name": "read_file", "description": "d" * 2_000,
                           "parameters": {"type": "object"}}}]
    budget = TokenBudget()

    messages_only = budget.estimate(messages)
    whole = budget.estimate_request(messages, tools)

    assert estimate_tools(tools) > 0
    assert whole > messages_only, "tool definitions must be part of the estimate"
    parts = budget.split_request(messages, tools)
    assert parts["total_tokens"] == whole
    assert parts["tools_tokens"] > 0


def test_tool_preview_preserves_an_entire_read_page_and_respects_smaller_explicit_limit(tmp_path):
    content = "a" * 4_096 + "b" * 4_096
    whole = _ctx()
    whole.add_tool_result("source", ToolResult(ok=True, stdout=content),
                          workspace=tmp_path, limit=8_192)
    assert content in whole.messages()[-1]["content"]

    compact = _ctx()
    compact.add_tool_result("source", ToolResult(ok=True, stdout=content),
                            workspace=tmp_path, limit=500)
    preview = compact.messages()[-1]["content"]
    assert f"...[{8_192 - 500} of 8192 chars omitted]..." in preview
    assert (tmp_path / ".evaluation/tool_outputs/source-stdout.txt").read_text() == content


def test_over_cap_request_raises_a_local_capacity_error():
    policy = ContextPolicy(context_window=40_000, max_output_tokens=10_000,
                           compact_trigger_tokens=20_000, compact_target_tokens=8_000,
                           max_request_tokens=12_000)
    compactor = Compactor(TokenBudget(), policy)
    ctx = _ctx()
    for index in range(6):
        ctx.add_tool_result(f"c{index}", ToolResult(ok=True, stdout="z" * 20_000),
                            limit=20_000)

    stub = types.SimpleNamespace(
        compactor=compactor, budget=TokenBudget(),
        trace=types.SimpleNamespace(record=lambda **_: None),
    )
    node = types.SimpleNamespace(id="t1")
    role = types.SimpleNamespace(name="dev")
    # A tool schema this large cannot be fixed by shrinking messages, so the
    # request must be refused rather than sent.
    tools = [{"type": "function",
              "function": {"name": "x", "description": "d" * 200_000}}]

    with pytest.raises(ContextCapacityError) as excinfo:
        TaskRunner._ensure_request_fits(stub, node, role, types.SimpleNamespace(id="a"), ctx, tools)

    detail = excinfo.value.detail
    assert detail["cap"] == 12_000
    assert detail["total"] > detail["cap"]
    assert detail["tools"] > 0, "the error must name the tool-definition share"


def test_request_that_fits_is_returned_untouched():
    policy = ContextPolicy(context_window=40_000, max_output_tokens=10_000,
                           compact_trigger_tokens=20_000, compact_target_tokens=8_000,
                           max_request_tokens=12_000)
    compactor = Compactor(TokenBudget(), policy)
    ctx = _ctx()

    stub = types.SimpleNamespace(
        compactor=compactor, budget=TokenBudget(),
        trace=types.SimpleNamespace(record=lambda **_: None),
    )
    total = TaskRunner._ensure_request_fits(
        stub, types.SimpleNamespace(id="t1"), types.SimpleNamespace(name="dev"),
        types.SimpleNamespace(id="a"), ctx, [],
    )
    assert total <= 12_000
