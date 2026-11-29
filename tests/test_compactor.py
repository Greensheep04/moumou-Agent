"""Compaction behaviour.

600k is a guardrail that real runs rarely reach, so these tests drive it with
synthetic transcripts rather than waiting for a demo to grow that large.
"""

from __future__ import annotations

import pytest

from moumou.context.compactor import (
    Compactor,
    group_turns,
    shrink_text,
)
from moumou.context.tokens import TokenBudget, estimate_messages
from moumou.contracts import ContextPolicy

PINNED = 2


def transcript(turns: int, chars: int) -> list[dict]:
    messages = [
        {"role": "system", "content": "You are a careful engineer."},
        {"role": "user", "content": "Build the thing."},
    ]
    for index in range(turns):
        messages.append(
            {
                "role": "assistant",
                "content": f"step {index}",
                "tool_calls": [
                    {
                        "id": f"c{index}",
                        "type": "function",
                        "function": {"name": "read_file", "arguments": "{}"},
                    }
                ],
            }
        )
        messages.append(
            {"role": "tool", "tool_call_id": f"c{index}", "content": "x" * chars}
        )
    return messages


def assert_no_orphan_tools(messages: list[dict]) -> None:
    pending: set[str] = set()
    for message in messages:
        if message["role"] == "assistant":
            pending = {c["id"] for c in message.get("tool_calls") or []}
        elif message["role"] == "tool":
            assert message["tool_call_id"] in pending, "tool result lost its assistant"


def test_group_turns_keeps_results_attached_to_their_calls():
    messages = [
        {"role": "system", "content": "s"},
        {"role": "user", "content": "u"},
        {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}]},
        {"role": "tool", "tool_call_id": "a", "content": "x"},
        {"role": "tool", "tool_call_id": "b", "content": "y"},
    ]
    assert group_turns(messages, PINNED) == [(2, 5)]


def test_shrink_text_keeps_error_lines():
    body = "\n".join(["padding"] * 400 + ["ERROR: something exploded"] + ["padding"] * 400)
    out = shrink_text(body)

    assert "ERROR: something exploded" in out
    assert len(out) < len(body)
    assert "lines omitted" in out


def test_small_context_is_untouched():
    compactor = Compactor(TokenBudget(), ContextPolicy())
    messages = transcript(turns=3, chars=100)
    snapshot = list(messages)

    result = compactor.compact(messages, PINNED)

    assert not result.applied
    assert messages == snapshot


def test_layer_one_shrinks_huge_tool_results():
    compactor = Compactor(TokenBudget(), ContextPolicy())
    messages = transcript(turns=70, chars=30_000)
    assert estimate_messages(messages) > 600_000, "fixture must actually exceed the trigger"

    result = compactor.compact(messages, PINNED)

    assert result.applied
    assert result.layer == 1, "deterministic shrinkage alone should be enough here"
    assert result.tokens_after <= 256_000
    assert result.dropped_turns == 0


def test_layer_two_drops_old_turns_when_shrinking_is_not_enough():
    compactor = Compactor(TokenBudget(), ContextPolicy())
    messages = transcript(turns=500, chars=3_900)     # each result is below the shrink limit
    assert estimate_messages(messages) > 600_000

    result = compactor.compact(messages, PINNED)

    assert result.applied
    assert result.layer == 2
    assert result.dropped_turns > 0
    assert result.tokens_after <= 256_000


def test_layer_two_drops_only_the_oldest_turns_needed_for_the_target():
    policy = ContextPolicy(compact_trigger_tokens=12_000, compact_target_tokens=10_000)
    compactor = Compactor(TokenBudget(), policy)
    messages = transcript(turns=14, chars=3_000)
    steering = {"role": "user", "content": "[Human steering] Keep weekend bookings disabled."}
    messages.insert(PINNED + 2, steering)

    result = compactor.compact(messages, PINNED)

    assert result.layer == 2 and result.dropped_turns == 5
    assert result.tokens_after <= policy.compact_target_tokens
    assert steering in messages
    assert [m["tool_call_id"] for m in messages if m["role"] == "tool"] == [
        f"c{index}" for index in range(5, 14)
    ]
    assert_no_orphan_tools(messages)


def test_newest_tool_batches_survive_an_unreachable_target():
    policy = ContextPolicy(compact_trigger_tokens=4_000, compact_target_tokens=1_200)
    compactor = Compactor(TokenBudget(), policy)
    messages = transcript(turns=4, chars=3_900)
    snapshot = list(messages)

    result = compactor.compact(messages, PINNED)

    assert not result.applied and result.tokens_after > policy.compact_target_tokens
    assert messages == snapshot


def test_compaction_keeps_recent_output_when_old_turns_make_enough_room():
    policy = ContextPolicy(compact_trigger_tokens=12_000, compact_target_tokens=10_000)
    compactor = Compactor(TokenBudget(), policy)
    messages = transcript(turns=10, chars=2_500)
    latest = "new source\n" * 1_600
    messages[-1]["content"] = latest

    result = compactor.compact(messages, PINNED)

    assert result.layer == 2 and result.dropped_turns > 0
    assert result.tokens_after <= policy.compact_target_tokens
    assert messages[-1]["content"] == latest


def test_pinned_prefix_survives_every_layer():
    compactor = Compactor(TokenBudget(), ContextPolicy())
    messages = transcript(turns=500, chars=3_900)
    head = [dict(m) for m in messages[:PINNED]]

    compactor.compact(messages, PINNED)

    assert messages[:PINNED] == head, "role and task brief must never be compacted away"


def test_compaction_never_orphans_a_tool_result():
    compactor = Compactor(TokenBudget(), ContextPolicy())
    messages = transcript(turns=500, chars=3_900)

    compactor.compact(messages, PINNED)

    assert_no_orphan_tools(messages)


def test_compaction_leaves_a_note_about_the_dropped_work():
    compactor = Compactor(TokenBudget(), ContextPolicy())
    messages = transcript(turns=500, chars=3_900)

    compactor.compact(messages, PINNED)

    note = messages[PINNED]
    assert note["role"] == "user"
    assert "elided" in note["content"]


def test_policy_rejects_incoherent_thresholds():
    with pytest.raises(ValueError, match="prompt ceiling"):
        ContextPolicy(compact_trigger_tokens=900_000)
    with pytest.raises(ValueError, match="below"):
        ContextPolicy(compact_trigger_tokens=300_000, compact_target_tokens=400_000)


# --- selective shrinkage: older first, failures last, references kept ---------
def test_shrinking_keeps_a_reference_to_the_full_text():
    compactor = Compactor(TokenBudget(), ContextPolicy())
    messages = transcript(turns=70, chars=30_000)

    compactor.compact(messages, PINNED)

    tool_bodies = [m["content"] for m in messages if m["role"] == "tool"]
    assert any("re-read" in body or "artifacts kept at" in body for body in tool_bodies), (
        "a shortened result must tell the agent how to get the full text back"
    )


def test_old_results_are_shrunk_before_recent_ones_and_early_stop_keeps_the_rest():
    """Shrink oldest-first, stop as soon as the target is met.

    Newer results and unresolved failures are only touched when the older bodies
    are not enough to reach the budget.
    """
    compactor = Compactor(TokenBudget(), ContextPolicy())
    messages = transcript(turns=75, chars=30_000)

    # Turn 1 fails loudly; the most recent turn is also huge.
    messages[3]["content"] = "Traceback (most recent call last):\n" + "y" * 30_000
    latest = len(messages) - 1
    oldest_tool = messages[3]

    result = compactor.compact(messages, PINNED)

    assert result.applied and result.layer == 1
    # An ordinary old body did the work first ...
    assert len(messages[PINNED + 2]["content"]) < 30_000, "old results are shrunk first"
    # ... and the early stop left both the failure evidence and the newest body whole.
    assert len(oldest_tool["content"]) >= 30_000, (
        "a failure is evidence and must survive while the budget can be met elsewhere"
    )
    assert len(messages[latest]["content"]) >= 30_000, (
        "the newest result must survive while the budget can be met from older ones"
    )


def test_forced_compaction_honours_an_explicit_budget():
    """compact_to() must work even when the normal trigger was never reached."""
    from moumou.context.compactor import Compactor as C
    from moumou.contracts import ContextPolicy as P

    policy = P(compact_trigger_tokens=600_000, compact_target_tokens=256_000,
               max_request_tokens=300_000)
    compactor = C(TokenBudget(), policy)
    messages = transcript(turns=40, chars=30_000)   # ~400k: below the trigger
    before = TokenBudget().estimate(messages)
    assert before < policy.compact_trigger_tokens

    result = compactor.compact_to(messages, PINNED, target=int(before * 0.3))

    assert result.applied and result.layer == 1
    assert result.tokens_after < before


def test_a_failure_only_result_is_not_shrunk_needlessly():
    """When the target is reachable from the big successes alone, leave evidence whole."""
    compactor = Compactor(TokenBudget(), ContextPolicy(
        compact_trigger_tokens=10_000, compact_target_tokens=5_000,
    ))
    messages = [
        {"role": "system", "content": "sys"},
        {"role": "user", "content": "go"},
        {"role": "assistant", "content": "a",
         "tool_calls": [{"id": "c0", "type": "function",
                         "function": {"name": "x", "arguments": "{}"}}]},
        {"role": "tool", "tool_call_id": "c0",
         "content": "Traceback (most recent call last):\nError: boom\n" + "z" * 40_000},
    ]
    for index in range(1, 6):
        messages.append({"role": "assistant", "content": f"s{index}",
                         "tool_calls": [{"id": f"c{index}", "type": "function",
                                         "function": {"name": "x", "arguments": "{}"}}]})
        messages.append({"role": "tool", "tool_call_id": f"c{index}", "content": "w" * 40_000})

    compactor.compact(messages, PINNED)

    assert "Traceback (most recent call last)" in messages[3]["content"]
    assert "boom" in messages[3]["content"], "the error evidence must remain readable"
