# Changelog

> These dated entries preserve historical implementations, commands and measured results. Current formal runs use the [shared task protocol](docs/EVAL.en.md): instructor first, retained supplementary tasks explicitly selected; framework pytest uses make unit-test.

[简体中文](CHANGELOG.md) · [English](CHANGELOG.en.md)

## 2026-12-09 · v2.3 Selectable Appearance Themes & Stability Fixes

- Added three selectable appearance themes in **Settings → Appearance**: **Minimal** (Swiss porcelain frosted glass), **Metal** (Anodized matte aluminum, default), and **Dark** (Bead-blasted dark titanium); the topbar toggle remembers the last-used light theme
- Fixed the top scroll progress bar occasionally freezing halfway during streaming, trail expansion, sidebar collapse, or session switches
- Improved `submit_result` parameter handling (normalizing JSON-encoded array strings with clearer schema hints) and added a consecutive rejection circuit breaker to prevent runaway subtask loops

---

## 2026-12-08 · v2.2 Desktop GUI Redesign & Out-of-the-Box Usability

### Visual & Interaction Upgrades
- Redesigned desktop workbench with a Swiss porcelain light theme, frosted floating 3-island layout, Pure-Black Obsidian dark theme, 10-color sequential subagent palette, and live scroll progress bar
- Simplified pure-desktop interactions: hover-reveal Pin/Archive actions with a 5-second undo toast, magnetic primary CTAs, and an interactive robot avatar with eye tracking and click-to-blink animation
- Added **`Auto`** as the default reasoning effort option (fast-first with automatic escalation on complex/recovery turns), alongside manual overrides (`None / Low / High / Max`)

### Out-of-the-Box Desktop Setup & Runtime Parity
- Added an in-app **Settings & API Keys** modal supporting provider selection (DeepSeek Official by default, HKGAI Course Gateway as alternative), masked key preview, atomic `0600` local `.env` save/delete (never returning plaintext), and one-click connection testing
- Automatically detects and binds existing keys from local `.env` or environment variables, with guided setup when unconfigured
- Brought the Web worker to full parity with the CLI speedup engine: enabled `targeted_recovery`, period-1/2/3 tool-cycle detection & circuit breaker, no-op write cache preservation, automatic `run_python` grants for command-verified roles, and required deliverable preflight checks

> For desktop architecture, key security, and runtime parity details, see [Browser Desktop Workbench Technical Guide](docs/modules/06-ui-and-browser.en.md).

---

## 2026-12-08 · v2.1 Architecture Optimization & End-to-End Speedup

### Key Improvements
- Set default reasoning effort to `none`, escalating automatically only on error or repair turns
- Optimized search and source-fetch HTTP connection pooling, proxy forwarding, and fail-fast timeouts
- Refined source pagination windows and large-file truncation handling to eliminate blind retries
- Streamlined parallel team workflows, lean subtask acceptance checks, and fast closeout while blocking no-op/repeat loops

### Runtime Comparison (v2.0 → v2.1)
- **Scenario 1 (Software Engineering)**: `12.98 min → 4.89 min` (Task 1: `5.44 min → 1.37 min`; Task 2: `7.54 min → 3.52 min`)
- **Scenario 2 (Newsroom)**: `13.29 min → 4.57 min` (Task 1: `6.50 min → 1.95 min`; Task 2: `6.79 min → 2.62 min`)
- **Scenario 3 (Securities Fund)**: `17.59 min → 4.61 min` (Task 1: `5.24 min → 2.59 min`; Task 2: `12.35 min → 2.01 min`)
- **Total across 3 Scenarios**: `43.86 min → 14.07 min` (**3.12× faster** overall)
- **Final Test (Campus Accessibility News Report)**: `1.05 min` (62.85s)

> For module-level changes and detailed benchmarks, see [v2.1 Speedup Technical Report](docs/SPEEDUP-R7-UPDATE.md).

---

## 2026-12-01 · Web UI Interaction Logic & Visual Polish

- Persistent error banner and inline card validation
- In-place right-inspector updates preserving open and focus state
- Chronological per-round layout for multi-turn sessions
- Focused pending-request layout and concurrent-run confirmation
- Unified typography, weight, radius tokens and system font stack
- WCAG AA light and dark theme contrast improvements
- Restrained accent usage with semantic subagent role colors
- Reduced list hover jitter and cleaner right-inspector hierarchy

---

## 2026-11-30 · Browser Desktop Workbench & Major Execution Speedup

This release introduces a local **Browser Desktop Workbench (GUI)** for Moumou alongside a comprehensive end-to-end speedup and smoother human-in-the-loop experience.

### Added: Browser Desktop Workbench (GUI)
- **One-Command Local Web App**: Run `python -m moumou.web --port 8765` and open `http://127.0.0.1:8765` — zero frontend build tools required.
- **Calm Desktop Design & Dual Themes**: Warm parchment-cream and terracotta-orange palette with one-click light/dark switching, collapsible sidebars, an animated robot avatar, and smooth tactile micro-interactions.
- **Unified Live Work Trail**: Streams model thinking and tool progress in real time, merging consecutive steps into **one clean, borderless status line** with a live timer. Click anytime to expand the full chronological trail and reasoning prose.
- **Interactive Subagent Monitor**: Switch smoothly across **Subagents**, **Workspace**, and **Deliverables** via a sliding tab indicator; inspect each role's live progress and focus the main thread on any single agent with one click.
- **Wide Safe Preview & Same-Session Follow-Up**: Preview Markdown reports, source files, and interactive HTML slide decks in a wide centered modal with direct download; continue iterating in the same session with workspace files and team memory preserved.
- **On-Demand Thinking Depth**: An upward pop-up Reasoning Effort picker (**None / Low / High / Max**) lets you balance speed against deep reasoning per task.

### Improved: ~50% Faster Execution End-to-End
- **Dramatically Lower Wait Times**: Streamlined default thinking depth, parallel team coordination, and tool execution to speed up typical complex multi-agent runs by **~50%** while cutting redundant model round-trips by roughly two-thirds.
- **Live Streaming & Network Resilience**: Enabled end-to-end streaming with smarter timeout and retry handling so long tasks survive transient network hiccups reliably.

### Improved: Smoother Collaboration & Reliability
- **Frictionless Human Input**: Clarifying questions accept both quick-select options and free-text constraints; delivery reviews support targeted revision feedback so the team patches issues without starting over.
- **Clean Local Operation**: Improved local sandbox compatibility and graceful background worker cleanup on exit; keeping the page open while idle incurs zero API cost and negligible system load.

> For architectural and implementation details, see [System Architecture](docs/ARCHITECTURE.en.md) and [Browser Desktop Workbench Technical Guide](docs/modules/06-ui-and-browser.en.md).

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
