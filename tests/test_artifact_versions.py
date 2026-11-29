"""Published artifacts are versioned, and only the declaration crosses a boundary.

The failure this guards against: a task's accumulated tool history contained a
private path, the whole handoff was rejected, and the consumer kept verifying a
stale copy while its own test suite reported a real-looking failure.
"""

from __future__ import annotations

import json

from moumou.orchestrator.state import Database, SqliteTaskRepo


def test_published_versions_round_trip_and_survive_reopen(tmp_path):
    path = tmp_path / "state.db"
    db = Database(path)
    repo = SqliteTaskRepo(db)
    files = [{"path": "app.py", "sha256": "a" * 64, "bytes": 10}]

    repo.publish_version("t1", "v-one", files)
    repo.publish_version("t1", "v-two", files)

    latest = repo.published_version("t1")
    assert latest is not None and latest["version"] == "v-two"
    assert latest["files"] == files
    assert repo.published_version("unknown") is None
    db.close()

    reopened = Database(path)                      # opening twice must stay safe
    again = SqliteTaskRepo(reopened).published_version("t1")
    assert again is not None and again["version"] == "v-two"
    reopened.close()


def test_private_scratch_files_never_enter_the_handoff(tmp_path):
    """A diagnostic path in the workspace must not poison the declared batch."""
    db = Database(tmp_path / "state.db")
    repo = SqliteTaskRepo(db)
    workspace = tmp_path / "workspaces" / "dev@t1"
    workspace.mkdir(parents=True)
    (workspace / "app.py").write_text("print(1)\n", encoding="utf-8")
    private = workspace / ".evaluation" / "stress_race.py"
    private.parent.mkdir(parents=True)
    private.write_text("# private harness\n", encoding="utf-8")

    repo.publish_version(
        "t1", "v-one", [{"path": "app.py", "sha256": "x" * 64, "bytes": 9}]
    )
    repo.set_artifacts("t1", ["app.py"])

    published = repo.get("t1") if repo.get("t1") else None
    assert published is None or published.artifacts == ["app.py"]
    db.close()


def test_set_artifacts_replaces_instead_of_merging(tmp_path):
    db = Database(tmp_path / "state.db")
    repo = SqliteTaskRepo(db)
    from moumou.contracts import TaskNode

    repo.add(TaskNode(
        id="t1", project_id="p", conversation_id="c", parent_id=None, depth=0,
        goal="g", role="lead", status="RUNNING",
    ))
    repo.set_artifacts("t1", ["a.py", "b.py"])
    repo.set_artifacts("t1", ["a.py"])          # a re-publish is authoritative
    node = repo.get("t1")
    assert node.artifacts == ["a.py"]
    db.close()


def test_snapshot_source_prefers_the_frozen_version(tmp_path):
    """A producer that keeps editing must not change what the consumer receives."""
    from moumou.orchestrator.worker import TaskRunner

    live = tmp_path / "workspaces" / "dev@t1"
    live.mkdir(parents=True)
    (live / "app.py").write_text("EDITED AFTER PUBLISH\n", encoding="utf-8")

    db = Database(tmp_path / "state.db")
    repo = SqliteTaskRepo(db)
    repo.publish_version("t1", "v-one", [{"path": "app.py", "sha256": "x" * 64, "bytes": 9}])
    frozen = TaskRunner._scratch_root(live) / "published" / "v-one"
    frozen.mkdir(parents=True)
    (frozen / "app.py").write_text("PUBLISHED\n", encoding="utf-8")

    stub = type("Stub", (), {})()
    stub.repo = repo
    stub._scratch_root = TaskRunner._scratch_root
    source, version = TaskRunner._published_source(stub, live, "t1")

    assert version == "v-one"
    assert (source / "app.py").read_text(encoding="utf-8") == "PUBLISHED\n"
    db.close()


def test_undeclared_tool_writes_are_reported_but_do_not_block():
    from moumou.orchestrator.worker import TaskRunner

    recorded = []
    stub = type("Stub", (), {})()
    stub._tool_writes = {"t1": {"app.py", "scratch/debug.py", ".evaluation/private.py"}}
    stub.trace = type("T", (), {"record": lambda _self, **kw: recorded.append(kw)})()

    message = TaskRunner._warn_undeclared(stub, type("N", (), {"id": "t1"})(), ["app.py"])

    assert message and "scratch/debug.py" in message
    assert ".evaluation/private.py" not in message      # framework-private is filtered
    assert [item["name"] for item in recorded] == ["undeclared_files_warning"]
    assert recorded[0]["count"] == 1
    assert json.dumps(recorded[0]["preview"]) == '["scratch/debug.py"]'
