"""A teacher root is graded on its subtree's machine evidence, not self-report."""

from __future__ import annotations

import asyncio
from pathlib import Path

from moumou.contracts import Acceptance, TaskNode
from moumou.orchestrator.acceptance import AcceptanceChecker


def make_node(kind="subtree_accepted", parent=None):
    return TaskNode(
        id="t1", project_id="p", conversation_id="c", goal="G", role="lead",
        acceptance=[Acceptance(kind=kind, target="root")], parent_id=parent,
    )


def test_subtree_acceptance_uses_the_aggregate_verdict(tmp_path: Path):
    calls = []

    def verdict(root_id):
        calls.append(root_id)
        return True, {"descendants": 3, "checked_descendants": 3}

    checker = AcceptanceChecker(subtree_verdict=verdict)
    ok, details = asyncio.run(checker.check(make_node(), tmp_path))

    assert ok is True
    assert calls == ["t1"], "the checker must ask the engine, not guess"
    assert details[0]["descendants"] == 3


def test_subtree_acceptance_fails_when_a_descendant_failed(tmp_path: Path):
    checker = AcceptanceChecker(
        subtree_verdict=lambda root: (False, {"failed_verdicts": ["t1.release"]})
    )
    ok, details = asyncio.run(checker.check(make_node(), tmp_path))

    assert ok is False
    assert details[0]["failed_verdicts"] == ["t1.release"]


def test_subtree_acceptance_without_evidence_is_not_a_pass(tmp_path: Path):
    checker = AcceptanceChecker()
    ok, details = asyncio.run(checker.check(make_node(), tmp_path))

    assert ok is False
    assert "no subtree evidence" in details[0]["error"]
