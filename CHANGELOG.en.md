# Changelog

> These dated entries preserve historical implementations, commands and measured results. Current formal runs use the [shared task protocol](docs/EVAL.en.md): instructor first, retained supplementary tasks explicitly selected; framework pytest uses make unit-test.

[简体中文](CHANGELOG.md) · [English](CHANGELOG.en.md)

## 2026-11-30 · Final Desktop Release: Browser Workbench GUI, End-to-End Speedup & 6/6 Mid Test + Final Test Validation

> **Complete delta since GitHub `origin/main@c96fab2`** (20+ commits on `main`): Built and refined the full Browser Desktop Workbench GUI from scratch, delivered the complete P0/P1 runtime speedup suite and R1–R6 hardening fixes, passed **6/6 Mid Test root tasks** on one frozen codebase, and validated **Final Test Task Package 3** end-to-end inside the Browser Desktop Workbench.

### 1. New Browser Desktop Workbench GUI (`src/moumou/web/`)

1. **End-to-End Live Streaming Thinking & Unified Borderless Work Trail**
   - Added `STREAM_CONTEXT` and optional `on_stream_event` hooks in `adapters/llm.py`, bound `task_id / role / request_id / step` in `orchestrator/worker.py`, and recorded concise `args_preview` / `output_preview` in `orchestrator/gate.py` for web runs;
   - Added throttled, secret-scrubbed `LiveStreamWriter` (`live-stream.jsonl`) in `web/worker.py` and `0.25s` active SSE streaming in `web/server.py` (with automatic SSE termination on terminal runs);
   - Merged consecutive thinking turns, tool executions, and milestones into a **single borderless unified work trail (`.work-trail`)** in the center thread: displays live latest activity and a live timer (`33s ›`) while running, settles into a quiet summary on completion, and springs open smoothly to show the full chronological trajectory and thinking prose.
2. **Interactive Subagent Monitor, Sliding Tabs, Flicker-Free Workspace & Safe Wide Preview**
   - Enriched `web/view.py` with per-subagent live stats (`llm_calls`, `tool_calls`, `elapsed_s`, `active_tool`, `last_args`, `files_count`, `result_summary`);
   - Added a smooth sliding pill indicator across the right inspector's three tabs (`Subagents / Workspace / Deliverables`); upgraded subagent cards with CSS Grid spring drawers, mini-event logs, raw prompts, and **Focus This Agent** filtering;
   - Eliminated the `0.65s` workspace-tab flicker via owner-list diffing; built a zero-dependency XSS-safe Markdown renderer and wide preview modal; added sandboxed `/api/runs/{id}/artifact-html` and `/workspace-html` endpoints (inline-only CSP inside `<iframe sandbox="allow-scripts">`) for interactive HTML slide decks.
3. **Same-Session Multi-Phase Follow-Up & Warm Desktop Aesthetics**
   - Added `POST /api/runs/{id}/followup` so users can send Phase 2 / Phase 3 follow-up goals within the same `web_run` session (inheriting workspace files and team memory), with a bottom composer mode bar (`Follow-Up / New Session`);
   - Crafted a zero-build native HTML/CSS/JS workbench following Anthropic's `frontend-design` principles: warm parchment-cream light mode (`#FAF8F4` / `#D97757` terracotta orange) + warm espresso dark mode toggle, blinking cute robot avatar logo, animated upward pop-up reasoning-effort selector (`none / low / high / max`, persisted), and tactile micro-interactions;
   - Added FastAPI `lifespan` worker cleanup to eliminate orphan subprocesses on server stop; fixed manual-mode `fs_delete` policy enforcement, non-UTF-8 preview HTTP 500s, stale error banners, and `llm` start/finish key mismatches.

### 2. Core Runtime Speedup Suite & Parallel Orchestration (P0/P1)

- **Tiered Reasoning & Resilient Streaming**: Official `deepseek` profile defaults to `reasoning_effort="low"` while preserving intra-turn `reasoning_content`; full SSE streaming with 4-layer timeouts (`10s` connect, `30s` idle read, `180s` per-attempt, `max_retries=5` with `1/2/4/6s` backoff) plus socket-pool reset on transport or in-stream errors;
- **Intra-Turn Concurrency & Batch Tools**: Concurrent `asyncio.gather` execution of approval-free read/network tools; per-URL `read_source` deduplication; pooled `web_search` HTTP clients; pruned dead tools and role-scoped toolsets; batch atomic `apply_patch(edits=[...])`, 12-item batch `verify_source_quote`, single-read `verify_artifact_quote`, and lightweight stat fingerprints in `tools/execution.py`;
- **Lean Parallel DAG & Prompt Convergence**: Unlocked true parallel `dev -> [qa || release] -> lead` orchestration; isolated temporary logs in `.moumou-tmp/` and dynamic test outputs in `acceptance_files`; reused passed QA machine-acceptance evidence and injected runtime environment summaries to eliminate `pip` trial-and-error approvals.

### 3. HITL Ergonomics & R1–R6 Sandbox/Acceptance Hardening

- **Low-Friction HITL & Bounded Rework**: Decoupled `ask_human.options` across CLI / TUI / Web (`A/B/C` shortcuts + free-text constraints always accepted); `FileHuman(retry_invalid=True)` quarantining into `rejected/` without killing tasks; bounded incremental `revise` rework loop across CLI, TUI, and Web;
- **macOS `sandbox-exec` & Delivery Closure Fixes**: Granted `file-read-metadata` along `private_root -> work` ancestors (fixing Python 3.14 SQLite `SQLITE_CANTOPEN`); injected `PYTEST_ADDOPTS` rootdir pinning to prevent host `pyproject.toml` `PermissionError`; added cross-task QA inheritance (`_inherited_qa_covered()`); plan-time `json_key` colon validation; ancestor-chain static asset resolution in `delivery_quality.py`; wall-clock `<20%` `budget_wrapup` and `<=min(30s,10%)` `submission_only` soft closeout.

### 4. Documentation & Verification

- **Bilingual Documentation Sync**: Updated Chinese and English [README](README.md) / [README.en.md](README.en.md), [Changelog](CHANGELOG.md) / [CHANGELOG.en.md](CHANGELOG.en.md), [UI & Browser Workbench Technical Guide](docs/modules/06-ui-and-browser.md) / [English](docs/modules/06-ui-and-browser.en.md), [Performance & Engineering Pitfalls](docs/modules/08-performance-and-tech-debt.md) / [English](docs/modules/08-performance-and-tech-debt.en.md), [Status](docs/STATUS.md) / [English](docs/STATUS.en.md), and [Retest Guide](docs/RETEST-GUIDE.md).
- **Offline Regression & Live UI Checks**: `pytest tests -q` — **1,851 passed, 59 skipped, 0 failed** (including real macOS `sandbox-exec` SQLite/`pytest` and Web UI streaming/preview/follow-up suites); `node --check src/moumou/web/static/app.js` clean; live browser verification passed with 0 console/CSP/network errors.
- **Mid Test R6 (official `deepseek-flash`, `reasoning_effort="low"`)**: **6/6 DONE, 6/6 machine accepted, 6/6 independently verified (`human_accepted`)**; pure execution **43.86m** vs **70.8m** baseline (**S1 12.98m -50%, S2 13.29m -51%, S3 17.59m**), total LLM calls **383** vs **1,149** (**-66.7%**), **0 timeouts / 0 retries / 0 manual tool approvals**, **93.6%** average prefix cache hit rate.
- **Final Test Validation (Task Package 3: Campus Accessibility News Report)**: Executed and verified live inside the Browser Desktop Workbench — 491-word article (447-word body, within 400–500), 109-word social summary (within 80–120), explicit mock disclosure, and complete claim-by-claim `source_ledger.md`.

---

## Unreleased · Human context and evaluation delivery

Current development adds scoped same-task question recovery, fresh approval feedback,
automatic trace parent/agent metadata, immutable phase evidence, group task-stage
failure isolation, append-only explicit review and instructor analysis/read-only replay.
Regressions are written but have not been executed for this candidate. The 905/8 result
below belongs to the previously published e35e820 baseline. Current readiness is recorded
in [the performance report](docs/PERFORMANCE.en.md).

Delivery documentation now provides current setup, architecture, interface and evidence
indexes. Fourteen dated planning/progress/validation notes are retired from the current
tree; their original content remains in Git history. The bundled GitHub Actions workflow
is removed. Framework tests remain available through explicit local commands.

### Published e35e820 context/archive behavior

The formal team adapter preserves complete original role prompts, current goals and
all acceptance criteria before allocating opening-context space to optional history,
dependencies, board content or lessons. Exact auxiliary content remains recoverable in
private `.evaluation/context/<digest-prefix>.json`. New filenames use the first 32 digest
hex characters; references/validation retain full SHA-256, differing-content collisions
are rejected, and existing archives are not renamed. Mandatory content that cannot fit raises
`ContextAdmissionError` before an LLM call. The generic P0 context builder is unchanged.
Framework/context failures retain their original goal denominator and evidence.

Published e35e820 full regression on native Windows / activated Conda nlp: 905 passed,
8 skipped in 209.43 seconds; Ruff passes across src/tests. These are implementation
checks, not verified completion of the six instructor goals.

- Worker now publishes validated existing/unchanged files declared in
  `submit_result.files` after acceptance, preserving tracked artifacts and rejecting
  invalid declarations atomically with correctable feedback. Publication/team checks:
  21 passed; archive-path/orchestration/session checks: 31 passed, followed by the
  successful full regression above. The earlier failed full run remains preserved.

## 2026-10-23 · Role review

A model may now propose a change to a role, but nothing takes effect without a human
approving it.

### Added

**Trigger**: every three finished tasks, once a run has ended, the model is asked whether
any role description would have changed an outcome. Running at the end rather than
between tasks keeps it from blocking work in flight.

**Structured proposal**: the model submits `role` / `proposed_description` / `reason` /
`evidence` through `submit_revision`; an empty role means "nothing worth changing".

**Human approval**: through `HumanIO.ask(kind="review")`, with the current and proposed
descriptions side by side. Approve bumps the version; reject with a note feeds the next
round, up to three; reject with no note ends the cycle.

**Record**: every proposal and decision lands in the `role_revisions` table and the trace.

**Documentation**: a new "Role evolution" section in the sub-agent document.

### Verified

- 151 automated tests pass (9 new: approve, reject, iteration with a note, empty
  proposal, unknown role, length cap, engine-level trigger)

## 2026-10-23 · Sub-agent hand-off and failure recovery

The hand-off from a sub-agent changed from prose to structured fields, and a parent is now woken
when a child fails so it can re-dispatch.

### Added

**Structured hand-off**: a sub-agent calls `submit_result` with `summary` / `files` / `notes` /
`blockers`; the parent renders those fields, and the cap rose from 800 to 3000 characters. A plain
text reply still works and is wrapped as `summary`.

**Failure recovery**: a `DEAD` child no longer takes its parent down. The parent is woken (twice at
most) and may re-dispatch; the replacement children carry a round prefix `t1.r1.a` so ids cannot
collide with the first attempt.

**Lead prompt**: a dedicated lead prompt spelling out the criteria for "do it yourself or delegate",
that sub-task goals must be self-contained, that acceptance criteria must be one of six forms, and
that a failure should not be forwarded to the human unchanged. The framework rules are appended
after the role text, so they win on conflict.

**Documentation**: a new "Sub-agents" document in Chinese and English.

### Verified

- 142 automated tests pass (new: hand-off rendering, `submit_result` end to end, wake-up and round
  prefix)
- `s2_bugfix` against the live API: the model did call `submit_result`, and the fields landed in the
  database


## 2026-10-22 · Context and memory system

This milestone delivers the context and long-term memory systems: four-layer context assembly,
three-layer compaction triggered by budget, the conclusion board, and an experience memory that
retires itself.

### Added

**Context**: thresholds centralised in `ContextPolicy` (1M window / 600K trigger / 256K target);
token estimation on the vendor's ratios with automatic calibration; three-layer compaction
(deterministic extraction → whole-turn dropping → model summary, the summary is off by default);
an opening-message budget and admission rules.

**Memory**: SQLite storage with character-bigram retrieval; reflection runs only for tasks that
failed, needed retries, or took more than eight steps, and produces structured lessons; scoring,
decay, soft delete and a permanent purge after thirty days; citation write-back so the scoring
actually takes effect.

**Conclusion board**: hand-off notes between instances of one role, scoped precisely to
project:conversation:role.

### Verified

- 127 automated tests pass
- three evaluation tasks run against the live API with a 1.0 completion rate, ¥0.057 in total
- memory loop demo: task A fails and writes a lesson, task B retrieves it and finishes

### Changed

- Chinese retrieval moved from FTS5 trigram to character bigrams: measurement showed trigram is
  sensitive to word order and cannot match two-character queries
- `Budget.max_tokens` default raised from 200K to 12M; it is a runaway guard, not a bill

## 2026-10-21 · Initial framework skeleton

This upload completed the initial framework skeleton. The whole path — task submission, automatic
decomposition, assignment to sub-agents, execution, acceptance and delivery — is connected, and the
remaining modules can be built on top of it.

### Added

**Data contracts**: 8 core models, 6 port protocols, and the task state machine (8 states with a
table of legal transitions).

**Orchestration core**: an event-driven scheduler (parallel or serial by dependency), autonomous
decomposition (the model submits a structured plan; the framework checks for cycles, validates
roles and enforces count and depth limits), roles created at runtime (look before you create, a new
role must justify itself), an approval gate (risky actions pause for a human), machine acceptance
(6 kinds of check with automatic retry), and crash recovery.

**Execution and tools**: 8 built-in tools; one isolated workspace per agent with path-escape checks
everywhere.

**Evaluation**: task YAML format, loader, batch runner, 3 sample tasks, and a completion-rate and
timing report.

**Documentation**: bilingual README, interface spec, architecture note, project status, evaluation
guide, FAQ and three role briefs.

### Verified

- 65 automated tests pass, three of which are interface contract suites
- the live DeepSeek API works (model `deepseek-flash`): plain chat, function calling and tool
  registration all behave
- the end-to-end demo runs, all 3 tasks complete, completion rate 1.0

### Pending integration

These modules already have ports reserved and are waiting for their owners:

- execution sandbox (currently application-level path checks; a Docker backend is pending)
- Git / GitHub integration
- web search
- persistent message bus
- command line interface and approval interaction
- persistent storage and metrics reporting
- the evaluation task set grown to 15
- ablations (memory on/off, parallel on/off)

Owners, acceptance methods and progress per module are tracked in [docs/STATUS.md](docs/STATUS.md).
