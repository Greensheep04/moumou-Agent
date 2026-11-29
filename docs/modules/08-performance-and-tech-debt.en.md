# 08 · Performance Diagnosis, Architecture Evolution & Engineering Pitfalls

[简体中文](08-performance-and-tech-debt.md) · [English](08-performance-and-tech-debt.en.md)

> **Background**: On the same official `deepseek-flash` model, early Moumou Mid Test runs took **20.5–34.6 min** wall-clock (**18.1–26.9 min** pure execution excluding human wait) — roughly **2–3× slower** than a lean reference team. Through systematic profiling, P0/P1 speedup engineering, R1–R6 live hardening, and Browser Desktop Workbench debugging (2026-11-29 to 2026-11-30), we closed the loop and achieved **6/6 Mid Test verified pass** plus **Final Test Task Package 3** validation on one frozen `main` codebase.

---

## 1. Quantitative Evolution: Old Baseline vs. R6 Mainline (Official `deepseek-flash`)

| Scenario | Old Pure Exec (Wall) | **R6 Pure Exec (Wall)** | Speedup | Old LLM Calls | **R6 LLM Calls** | Call Reduction | R6 Prefix Cache Hit | R6 Reliability & Acceptance |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| **Scenario 1 (Software, 2 tasks)** | 25.8m (34.6m) | **12.98m** (14.22m)<br/>T1 `5.44m` · T2 `7.54m` | **50% faster** | 387 | **130** | **-66%** | 94.46% | 2/2 DONE · Black-box verified |
| **Scenario 2 (News, 2 tasks)** | 26.9m (30.5m) | **13.29m** (14.81m)<br/>T1 `6.50m` · T2 `6.79m` | **51% faster** | 411 | **135** | **-67%** | 93.76% | 2/2 DONE · Audit & Bayes verified |
| **Scenario 3 (Fund, 2 tasks)** | 18.1m (20.5m) | **17.59m** (18.40m)<br/>T1 `5.24m` · T2 `12.35m`\* | 3% faster | 351 | **118** | **-66%** | 92.74% | 2/2 DONE · Math & 14-slide HTML verified |
| **Total (3 scenarios, 6 tasks)** | **70.8m** (85.6m) | **43.86m** (47.43m) | **38% faster** | **1,149** | **383** | **-66.7%** | **93.6%** | **6/6 Passed · 0 timeouts / 0 retries / 0 manual approvals** |

> \*Note: Scenario 3 Task 2 included one live in-run local recovery (`t2.deck` failed an acceptance regex; the scheduler preserved accepted `research` and `risk` nodes and replaced only `t2.r1.semis_deck` in 1.5 min). Five of the six tasks completed pure execution in **5.2–7.5 minutes**.

---

## 2. Seven Macro Architecture & Engineering Pitfalls (Lessons Learned)

### Pitfall 1 · Orchestration Topology: Why a "Concurrent" Multi-Agent Framework Ran as a Serial Waterfall
- **Symptom**: Despite async worker slots, Scenario 1 & 2 ran with an effective parallelism of only `1.11×–1.12×` (`lead -> dev -> qa -> release -> lead`), and `lead` spent 10+ pre-plan research rounds or re-ran full `pytest` suites during closeout.
- **Root Cause**: Prompt instructions explicitly forced `release` to list both `dev` and `qa` in `deps`, serializing them; overly defensive closeout instructions also nudged `lead` to re-verify already-passed QA outputs.
- **Fix & Impact**: Decoupled `release` (restricted to `.md`/`.txt` docs & startup verification) to run in true parallel with `qa` (`deps=[dev]`) and taught `lead` to trust machine-accepted QA evidence. Scenario 1 Task 1 dropped from 15.5m (R5) to **5.44m** (R6c); `lead` closeout shrank from 30–50 turns to **9–17 turns**.

### Pitfall 2 · LLM Call Economics: Models Aren't Slow — Hidden Reasoning & Micro-Step Churn Are
- **Symptom**: `deepseek-flash` throughput was already `160–180 tok/s` and local tools averaged `0.05–0.22s`, yet runs burned 20–35 minutes via **~380 tiny round-trips × 4.3s** (half spent on unchecked hidden CoT).
- **Fix & Impact**: Defaulted official DeepSeek profile to `reasoning_effort="low"` while preserving intra-turn `reasoning_content`; added batch atomic `apply_patch(edits=[...])`, 12-item batch `verify_source_quote`, single-read `verify_artifact_quote`, concurrent `asyncio.gather` execution of approval-free read/network tools, and per-URL `read_source` deduplication; kept static system prompts stable to preserve **92.7%–95.0%** prefix cache hit rate. Total LLM calls dropped from **1,149 to 383 (-66.7%)**.

### Pitfall 3 · Network & Timeout Design: Why One Big Timeout Fails Both Hangs and Long Generations
- **Two Failure Modes**: (1) Early 300s buffered timeout matched the 300s node wall-clock budget, killing tasks before any retry could run; (2) Mid-iteration 90s outer timeout wrapped the whole retry loop, cutting off long HTML slide generation mid-stream and starving retries of time, while a narrow 5s × 4 connect window broke on a ~25s upstream jitter.
- **Final Architecture**: End-to-end SSE streaming with 4-layer timeouts (`10s` connect, `30s` idle read, `180s` per-attempt, `max_retries=5` with `1/2/4/6s` backoff = ~63s resilience window), automatic `httpx.AsyncClient` pool reset on transport/in-stream errors, and node soft-closeout (`budget_wrapup` at `<20%` wall-clock, `submission_only` at `<=min(30s, 10%)`). Result: **0 timeouts and 0 network crashes across all 383 R6 API calls**.

### Pitfall 4 · Tension Between Strict OS Sandboxing and Automated Acceptance
- **Real Deadlocks Encountered & Solved**:
  1. **macOS `sandbox-exec` SQLite `SQLITE_CANTOPEN`**: Blocking ancestor directory `stat()` broke Anaconda Python 3.14 SQLite → granted exact `file-read-metadata` along the `private_root -> work` ancestor chain (while keeping directory listings and sibling workspaces sealed).
  2. **`pytest` host `pyproject.toml` `PermissionError`**: Without a local `pytest.ini`, `pytest` scanned upward into the host repo root → auto-injected `PYTEST_ADDOPTS="-c .tool-tmp/pytest.ini --rootdir=."` inside sandboxed subprocesses.
  3. **Multi-level Webroot Asset Deadlock**: `app/static/index.html` referencing `/static/styles.css` failed flat root lookup → updated `delivery_quality.py` to walk ancestor directories while keeping undeclared-file and `.env` guards intact.
  4. **Cross-Task & Temp-Log Self-Rejection**: Unchanged Task 1 product files lacked Task 2 QA records, and test logs polluted declared files → added `_inherited_qa_covered()` and enforced a 3-way split: `files` (static deliverables) / `acceptance_files` (test scripts & dynamic outputs) / `.moumou-tmp/` (ephemeral logs).

### Pitfall 5 · Human-in-the-Loop (HITL) Friction: From Rigid Validation to Bounded Rework
- **Old Pain Points**: Strict exact-match validation on `ask_human.options` blocked custom constraints and `A/B/C` shortcuts; malformed file replies crashed tasks; review only allowed `approve` or full `reject`.
- **Evolution**: Decoupled `options` across CLI/TUI/Web so `A/B/C` shortcuts and arbitrary additional notes always work; `FileHuman(retry_invalid=True)` quarantines bad replies into `rejected/` without killing nodes; added bounded incremental `revise` rework (1 round CLI, up to 2 rounds Web) that patches defects in ~1–1.5 min instead of rerunning the entire specialist chain.

### Pitfall 6 · Architectural Tradeoff: In-Run Local Recovery vs. Cross-Process Checkpoint Resume
- We evaluated cross-process step-level resume after fixing framework bugs and deliberately chose **strong in-run local recovery over cross-process resume**:
  1. **Evaluation integrity**: Formal evaluation binds a run strictly to a single frozen `source_sha256`; mixing code versions mid-run contaminates metrics.
  2. **Polluted context risk**: Conversations prior to a framework bug often contain workarounds that derail resumed execution.
  3. **ROI**: In-run selective replacement (`submit_plan(replaces/resume)`), 63s network jitter resilience, and 5.2–7.5 min per-task runtime cover >95% of real fault tolerance cleanly.

### Pitfall 7 · Browser Desktop Workbench (UI & Full-Stack Debugging Pitfalls)
Upgrading the Browser UI from an early prototype into the polished desktop workbench (`fbc3009` → `e49036f`) surfaced six classic web engineering pitfalls, all fixed and regression-tested:
1. **Parent Strict CSP Blocking Inline `<script>` in HTML Slide `<iframe srcdoc>`**
   - *Symptom*: Interactive `semis_outlook_deck.html` rendered blank black in preview because `srcdoc` inherited the parent page's `script-src 'self'` CSP.
   - *Fix*: Added dedicated read-only endpoints `GET /api/runs/{id}/artifact-html` and `/workspace-html` with an isolated inline-only CSP (`default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:; frame-ancestors 'self'`) loaded inside `<iframe sandbox="allow-scripts">`.
2. **`0.65s` Workspace-Tab Flicker Resetting Scroll Position**
   - *Symptom*: Every SSE snapshot rebuilt `#file-list` whenever any task's `updated_at` changed.
   - *Fix*: Diffed workspace rendering solely against the workspace-owner list (`lastWorkspaceOwners`), and closed SSE connections immediately upon terminal run status.
3. **Flex Column Clipping & CSS Grid Accordion Residual Height**
   - *Symptom*: Expanded deliverable groups clipped inside `.detail-body` flex column; CSS Grid `0fr -> 1fr` drawers retained residual height when closed.
   - *Fix*: Added `.detail-body > * { flex-shrink: 0; }` and explicit `min-height: 0; overflow: hidden;` on `.subagent-drawer-inner` and `.work-trail-drawer-inner`.
4. **Fragmented Thinking & Tool Cards Cluttering the Thread**
   - *Symptom*: Alternating thinking and tool calls stacked 6–10 bordered boxes vertically, drowning out actual deliverables.
   - *Fix*: Replaced boxed cards with a single **unified borderless work trail (`.work-trail`)** that streams live activity + elapsed seconds on one quiet line (`33s ›`), settles into a concise summary when done, and smoothly expands chronologically on click.
5. **Orphan Worker Subprocesses & `llm` Start/Finish Key Mismatch**
   - *Symptom*: Restarting `moumou.web` left detached workers orphaned (`last_saved`, unkillable); mismatched `llm_request_started` vs `llm` keys duplicated timeline entries.
   - *Fix*: Added FastAPI `lifespan` graceful shutdown cleanup in `server.py` and unified `llm` lifecycle keys plus per-task metrics aggregation in `view.py`.
6. **Virtualenv & Optional Extra Packaging Friction**
   - *Symptom*: Launching `.venv/bin/python -m moumou.web` outside the repo root failed, and base installs lacked `fastapi`/`uvicorn`.
   - *Fix*: Documented the `[web]` optional extra (`pip install -e ".[web,p2,dev]"`) and complete `.env` / launch steps in both `README.md` and `README.en.md`.
