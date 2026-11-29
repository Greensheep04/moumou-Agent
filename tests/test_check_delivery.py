"""The pre-submit delivery check reproduces the three historical rejections.

Each case here is a real packaging failure from the baseline teacher run. The
point of the tool is that the release role can see the problem before
``submit_result`` turns it into a rejected delivery.
"""

from __future__ import annotations

import json

from moumou.sandbox.local import LocalJail
from moumou.tools.filesystem import CheckDeliveryTool


def run_check(tmp_path, files):
    tool = CheckDeliveryTool()
    result = tool.execute({"files": list(files)}, LocalJail(tmp_path))
    assert result.ok, "the check itself must not fail; it reports, it does not raise"
    return json.loads(result.stdout)


def test_same_directory_link_written_with_its_own_prefix_is_caught(tmp_path):
    """Baseline R1: a signoff inside final/ linked 'final/web_article.md'."""
    (tmp_path / "final").mkdir()
    (tmp_path / "final" / "web_article.md").write_text("# Article\n", encoding="utf-8")
    (tmp_path / "final" / "chief_editor_signoff.md").write_text(
        "See [the article](final/web_article.md) for detail.\n", encoding="utf-8"
    )

    report = run_check(
        tmp_path, ["final/web_article.md", "final/chief_editor_signoff.md"]
    )

    assert report["valid"] is False
    assert "[missing_reference]" in report["issues"]
    assert "final/final/web_article.md" in report["issues"]
    assert "chief_editor_signoff.md" in report["issues"]


def test_root_level_ledger_must_be_declared_and_linked_relative(tmp_path):
    """Baseline R2/R3: a ledger that lives at the root, linked as final/ledger."""
    (tmp_path / "final").mkdir()
    (tmp_path / "final" / "fact_check_article.md").write_text("# Fact check\n", encoding="utf-8")
    (tmp_path / "claims_ledger.md").write_text("# Ledger\n", encoding="utf-8")
    signoff = tmp_path / "final" / "chief_editor_signoff_t2.md"
    signoff.write_text("Basis: [ledger](final/claims_ledger.md).\n", encoding="utf-8")

    broken = run_check(
        tmp_path, ["final/fact_check_article.md", "final/chief_editor_signoff_t2.md"]
    )
    assert broken["valid"] is False
    assert "final/final/claims_ledger.md" in broken["issues"]

    # Correct both the link and the declaration, as the run had to.
    signoff.write_text("Basis: [ledger](../claims_ledger.md).\n", encoding="utf-8")
    fixed = run_check(
        tmp_path,
        ["final/fact_check_article.md", "final/chief_editor_signoff_t2.md", "claims_ledger.md"],
    )
    assert fixed["valid"] is True, fixed["issues"]


def test_referenced_but_undeclared_evidence_files_are_named(tmp_path):
    """Baseline R4: the deck cited two briefs that were not in result.files."""
    (tmp_path / "research_semis.md").write_text("# Research\n", encoding="utf-8")
    (tmp_path / "risk_semis.md").write_text("# Risk\n", encoding="utf-8")
    (tmp_path / "semiconductor_deck.html").write_text(
        '<html><body>See <a href="research_semis.md">research</a> and '
        '<a href="risk_semis.md">risk</a>.</body></html>\n',
        encoding="utf-8",
    )

    report = run_check(tmp_path, ["semiconductor_deck.html"])

    assert report["valid"] is False
    assert report["issues"].count("[undeclared_reference]") == 2
    assert "research_semis.md" in report["issues"]
    assert "risk_semis.md" in report["issues"]

    declared = run_check(
        tmp_path, ["semiconductor_deck.html", "research_semis.md", "risk_semis.md"]
    )
    assert declared["valid"] is True, declared["issues"]


def test_a_clean_package_passes_and_says_what_it_does_not_prove(tmp_path):
    (tmp_path / "report.md").write_text("# Report\nNo links.\n", encoding="utf-8")

    report = run_check(tmp_path, ["report.md"])

    assert report["valid"] is True
    assert "separately" in report["note"]
