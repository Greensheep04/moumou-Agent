# 06 · Terminal UI & Browser Desktop Workbench

[简体中文](06-ui-and-browser.md) · [English](06-ui-and-browser.en.md)

> **Covered modules**: `src/moumou/web/` (8 files, 4,639 lines, landed on `main`) and `src/moumou/ui/` (5 files, 1,485 lines).

---

## 1. Browser Desktop Workbench Architecture (`src/moumou/web/`)

The Moumou Browser Desktop Workbench is a local single-user interface built with **FastAPI + Uvicorn + SSE + zero-build native HTML/CSS/JS SPA** (zero Node/npm toolchain required). It binds strictly to `127.0.0.1` and executes each agent run inside a detached background worker subprocess so refreshing or closing the browser tab never interrupts running tasks:

```mermaid
flowchart LR
    SPA["Native 3-Pane Desktop Workbench<br/>(index.html / app.css / app.js)"]
    API["FastAPI Server (server.py)<br/>127.0.0.1:8765 · lifespan cleanup<br/>Host Whitelist + Cookie + Origin + CSP"]
    VIEW["Read-Only Projection (view.py)<br/>test.json / moumou.db(ro)<br/>trace.jsonl / live-stream.jsonl"]
    SESS["FileSession (ui/session.py)<br/>SHA-256 guard + os.link atomic commit"]
    WRK["Background Worker (web/worker.py)<br/>Engine + FileHuman + LiveStreamWriter"]

    SPA -->|"POST create / followup / reply / stop"| API
    SPA <-->|"SSE 0.25s incremental /events"| API
    SPA -->|"GET wide preview / sandboxed HTML"| API
    API --> VIEW
    API --> SESS
    API -->|"Popen detached + lifespan cleanup"| WRK
    WRK -->|"writes state / live stream / artifacts"| VIEW
    SESS -->|"atomically writes human/responses"| WRK
```

### Module Inventory

| File | Lines | Core Responsibilities |
|---|---:|---|
| `web/__init__.py` | 14 | Aggregates model/search env var names (`KEY_NAMES`) and `runtime_config(env_file)` loader |
| `web/__main__.py` | 27 | CLI entry (`python -m moumou.web`, default `127.0.0.1:8765`, `--approval-mode auto\|workspace\|manual`) |
| `web/server.py` | 563 | `RunStore` (manages `runs/web/<hex32>` and `catalog.json` imports), FastAPI `lifespan` worker cleanup, security middleware (Host whitelist, `HttpOnly SameSite=Strict` cookie, non-GET `Origin` check, 2 MiB body cap, strict CSP), 12 REST / SSE / sandboxed preview endpoints (incl. `POST /followup`, `/artifact-preview`, `/artifact-html`, `/workspace-html`) |
| `web/view.py` | 537 | Read-only aggregator over `test.json`, `moumou.db?mode=ro`, multi-phase `task_{1,2,...}-result.json`, `trace.jsonl`, and `live-stream.jsonl`; computes per-subagent `llm_calls / tool_calls / elapsed_s / active_tool / files_count`; safe workspace browsing and SHA-256 verified artifact downloads (≤25 MiB) |
| `web/worker.py` | 350 | Detached run executor: scrubs secrets from env, supports `--phase task_N` same-session follow-up, throttled secret-scrubbed `LiveStreamWriter` (`live-stream.jsonl`), enables `background_reflection` and `execution_progress`, enforces `manual` `fs_delete` approval, polls `.stop` every `0.2s`, and drives human delivery review + bounded `revise` rework |
| `web/static/index.html` | 225 | Collapsible 3-pane desktop layout: blinking robot avatar logo, left session & import rail, center thread with upward pop-up reasoning-effort picker, right 3-tab sliding-pill inspector, and centered wide preview modal |
| `web/static/app.js` | 1,704 | `EventSource` reconnection and terminal auto-stop, unified borderless work trail (`.work-trail`) with live timer, spring-drawer subagent monitor with focus filter, flicker-free workspace browser, XSS-safe Markdown renderer, sandboxed iframe HTML preview, and follow-up mode switching |
| `web/static/app.css` | 1,219 | Warm parchment-cream light (`#FAF8F4` / `#D97757` terracotta) + warm espresso dark theme tokens, tactile spring micro-interactions (respecting `prefers-reduced-motion`), CSS Grid drawers, and responsive breakpoints |

---

## 2. Key UX, Observability & Security Highlights

1. **End-to-End Live Streaming Thinking & Unified Borderless Work Trail (`.work-trail`)**
   - `adapters/llm.py` binds `task_id / role / request_id / step` via `STREAM_CONTEXT` (`ContextVar`) and emits deltas through `on_stream_event`; `web/worker.py` persists secret-scrubbed batches via `LiveStreamWriter` (`live-stream.jsonl`), streamed by `web/server.py` every `0.25s` while active and automatically closed once terminal.
   - Consecutive reasoning turns, tool calls, and progress milestones merge into **one quiet borderless inline status line** (showing live activity and elapsed seconds `33s ›` while running, settling into a calm summary on finish). Clicking smoothly expands a borderless timeline rail displaying full chronological thinking prose and tool argument/output previews.
2. **Interactive Subagent Monitor, Sliding Tabs & One-Click Focus**
   - A spring-animated sliding pill indicator tracks the right inspector's three tabs (`Subagents / Workspace / Deliverables`).
   - Each subagent card shows live status, LLM/tool counts, elapsed time, file count, and latest action; clicking opens a CSS Grid spring drawer with mini-events, collapsible raw prompt, **Focus This Agent** (filtering the main thread to that agent), and workspace jump.
3. **Same-Session Multi-Phase Follow-Up**
   - `POST /api/runs/{id}/followup` launches `task_2 / task_3` inside the same `web_run` directory while preserving workspace artifacts, published versions, and team memory; the composer toggles cleanly between Follow-Up and New Session modes.
4. **Sandboxed Wide Preview for Markdown, Code & HTML Slide Decks**
   - Text, code, and Markdown files open in a wide centered modal with a zero-dependency XSS-safe renderer.
   - `.html` slide decks are served through dedicated `/api/runs/{id}/artifact-html` and `/workspace-html` endpoints with an isolated inline-only CSP (`default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:; frame-ancestors 'self'`) rendered inside `<iframe sandbox="allow-scripts">`, preserving interactive deck controls with zero external network or parent-DOM access.
5. **Visual System & Tactile Polish**
   - Built on Anthropic's `frontend-design` principles with a warm parchment-cream + terracotta-orange palette (plus matching warm-espresso dark mode), blinking robot logo avatar, upward pop-up reasoning-effort selector (`none / low / high / max`), and restrained spring micro-interactions.

---

## 3. Terminal UI & Replay Layer (`src/moumou/ui/`)

| File | Lines | Core Responsibilities |
|---|---:|---|
| `ui/session.py` | 471 | Read-only observer and atomic responder for the `FileHuman` protocol (supports both `web_run` and formal CLI sessions); writes replies via temp file → `fsync` → SHA-256 check → `os.link` atomic hardlink |
| `ui/cli.py` | 395 | Rich terminal UI supporting `--run <DIR>` file-session attachment (`0.2s` polling) and in-memory mode (`0.05s`), with `/pending /history /answer /approve /revise /reject /quit` |
| `ui/input.py` | 139 | Cancellable async terminal line reader (`loop.add_reader` on POSIX, `msvcrt.kbhit` 50Hz polling on Windows) |
| `ui/replay.py` | 457 | Rich timeline and span-tree renderer validating duplicate/conflicting `span_id` entries while preserving dangling parents and cycles |

---

## 4. Resolved Baseline Defects (Verified on `main`)

All defects identified in the initial `codex/browser-ui@a998108` baseline have been resolved and verified via `tests/test_web_ui_upgrade.py` and live browser checks:

- ✅ 300s LLM timeout colliding with node wall-clock budget → replaced by 4-layer timeouts (`10s/30s/180s`, 5 retries) and soft closeout;
- ✅ `manual` approval mode bypassing `fs_delete` → policy now strictly follows `--approval-mode`;
- ✅ Orphan worker subprocesses on server shutdown → cleaned up via FastAPI `lifespan` hook;
- ✅ Infinite `0.65s` SSE polling on completed runs → terminal sessions auto-close immediately after final snapshot;
- ✅ `0.65s` workspace-tab flicker resetting scroll → diffed by workspace owner list;
- ✅ Non-UTF-8 preview HTTP 500, stale error banners, `llm` start/finish key mismatch, missing `action/action_class` on approval cards, colliding `"run"` display titles, untranslated `pending` badge, and cluttered multi-box thinking/step rows → all fixed.
