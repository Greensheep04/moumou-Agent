# Moumou Multi-Agent Collaboration System

[简体中文](README.md) · [English](README.en.md)

Moumou is a multi-agent collaboration framework built around controlled context budgets, sandboxed tool execution, and Human-in-the-Loop (HITL) collaboration. It decomposes human goals into parallel/serial task DAGs, delegates specialist roles into isolated private workspaces, pauses for clarification, risky-action approval, and delivery review, and persists role-scoped experience and full audit traces.

**Stack**: Python 3.11+ · asyncio · SQLite · Pydantic v2 · FastAPI + Uvicorn + SSE (zero-build native HTML/CSS/JS desktop workbench) · DeepSeek / course HKGAI API · Tavily / SerpApi web search.

> **2026-11-30 Mainline Final Baseline (`main`)**:
> - **Browser Desktop Workbench (`src/moumou/web/`)**: Warm parchment-cream & terracotta-orange aesthetic (light + warm espresso dark mode), unified borderless live work trail (merging consecutive thinking, tool steps, and milestones into a single quiet status line with spring expansion), interactive subagent live monitor with one-click focus filtering, same-session multi-phase follow-up (`POST /api/runs/{id}/followup`), zero-dependency Markdown renderer, sandboxed HTML slide preview modal, and upward pop-up reasoning-effort picker.
> - **End-to-End Speedup & Hardening (P0/P1 + R1–R6)**: Offline regression **1,851 passed / 59 skipped / 0 failed**; same-codebase Mid Test validation on official `deepseek-flash` (`reasoning_effort="low"`) achieved **6/6 root tasks `DONE`, 6/6 machine acceptance `true`, 6/6 independent quality verification passed** (`43.86m` pure execution vs `70.8m` baseline; `383` total LLM calls vs `1,149` **`-66.7%`**; `0` timeouts / `0` retries / `0` manual tool approvals; `93.6%` average prefix cache hit rate); Final Test Task Package 3 (Campus Accessibility News Report) executed and verified live via the Browser Desktop Workbench.
> - See [Changelog](CHANGELOG.en.md), [UI & Browser Workbench Technical Guide](docs/modules/06-ui-and-browser.en.md), and [Performance & Engineering Pitfalls](docs/modules/08-performance-and-tech-debt.en.md).

---

## 1. Quick Start & Deployment (5 Minutes)

### Step 1: Clone & Install Dependencies

Requires **Python 3.11+**. Install the `web` extra (Browser Desktop Workbench) and `dev` extra (test suite); optionally add `p2` for the Rich terminal UI:

```zsh
# 1. Clone the repository
git clone https://github.com/Greensheep04/moumou-Agent.git
cd moumou-Agent

# 2. Create and activate a virtual environment (macOS / Linux)
python3 -m venv .venv
source .venv/bin/activate

# 3. Install core package + Browser GUI (FastAPI / Uvicorn) + Rich TUI + test tools
python -m pip install -e ".[web,p2,dev]"
```

Windows (Conda `nlp` environment):

```powershell
conda activate nlp
python -m pip install -e ".[web,p2,dev]"
```

### Step 2: Configure API Keys (`.env`)

Copy the template and fill in your own credentials (`.env` is gitignored — **never commit real keys**):

```zsh
# macOS / Linux
cp .env.example .env

# Windows PowerShell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Key environment variables in `.env`:

| Variable | Description | Example / Default |
| --- | --- | --- |
| `MOUMOU_LLM_PROFILE` | Active LLM profile: `deepseek` (official DeepSeek) or `hkgai` (course gateway) | `deepseek` |
| `DEEPSEEK_API_KEY_OFFICIAL` | Official DeepSeek API key (required when `profile=deepseek`, from platform.deepseek.com) | `sk-xxxx` |
| `MOUMOU_DEEPSEEK_REASONING_EFFORT` | Reasoning effort tier: `none` (fastest) / `low` (recommended default) / `high` / `max` | `low` |
| `DEEPSEEK_API_KEY` | Course HKGAI gateway key (required when `profile=hkgai`) | `your-course-key` |
| `DEEPSEEK_MODEL` / `DEEPSEEK_BASE_URL` | Course OpenAI-compatible model name and endpoint | `t2_hkgai-v3_fp8_1m_e7` / `https://api1.hkgai.net/v1` |
| `MOUMOU_SEARCH_PROVIDER` | Optional web search backend: `tavily` or `serpapi` | `tavily` |
| `TAVILY_API_KEY` / `SERPAPI_API_KEY` | Corresponding web search API key (optional for offline tasks) | `tvly-xxxx` |

### Step 3: Launch the Browser Desktop Workbench (GUI)

Run from the repository root:

```zsh
# macOS / Linux (if venv isn't activated, use PYTHONPATH=src .venv/bin/python)
python -m moumou.web --host 127.0.0.1 --port 8765

# Windows
python -m moumou.web --host 127.0.0.1 --port 8765
```

Open **`http://127.0.0.1:8765`** in your browser. Useful flags:
- `--port 8765`: Custom loopback port (strictly bound to `127.0.0.1`, protected by Host whitelist, `HttpOnly SameSite=Strict` cookie, Origin checks, and CSP).
- `--approval-mode auto|workspace|manual`: Select tool-approval strictness (default `workspace`).

> **Cost & Resource Note**: Keeping the local page open while idle incurs **zero LLM API cost** (model requests only run when you submit or follow up on a task). Completed runs automatically close SSE polling, leaving idle usage near `0%` CPU and `~40–80 MB` RAM.

---

## 2. Using the Browser Desktop Workbench

The workbench at `http://127.0.0.1:8765` uses a calm three-pane desktop layout (both sidebars collapse independently; light warm-parchment / dark warm-espresso themes toggle in the top right):

1. **Task Composer & Reasoning Effort Picker (Bottom Composer)**
   - Enter your goal, constraints, and expected deliverables; press **`Ctrl / ⌘ + Enter`** or click **Send**.
   - Click the compact **Reasoning Effort** pill to pop up the animated selector (`none` / `low` / `high` / `max`), persisted in `localStorage`.
   - After a run completes, the composer switches to **Same-Session Follow-Up** mode so you can send Phase 2 / Phase 3 refinements inheriting the existing workspace and team memory, or toggle back to **Start New Session** with one click.
2. **Live Thinking & Unified Borderless Work Trail (Center Thread)**
   - Consecutive model reasoning turns, tool calls (file edits, Python runs, web searches, machine checks), and milestones merge into **one quiet borderless status line** showing live activity and elapsed time (e.g., `Planner · Running Python · verify.py   33s ›`).
   - Click the line to smoothly expand the full chronological work trail — including full thinking prose and every tool call's arguments, timing, and output preview.
   - When an agent needs clarification, risky-tool approval, or delivery review, an inline HITL card appears with `A/B/C` quick-select + free-text constraints, plus **Approve** or **Request Revision (`revise`, bounded incremental rework up to 2 rounds)**.
3. **Interactive Subagent Monitor, Workspace & Safe Wide Preview (Right Inspector)**
   - Smooth sliding-pill top tabs switch between **Subagents**, **Workspace**, and **Deliverables**.
   - **Subagents**: Live role cards grouped by phase showing status dot, LLM/tool counts, elapsed time, and current action; click to spring open mini-events, raw prompt, **Focus This Agent** (filters the center thread to that agent), or jump straight to its workspace.
   - **Workspace & Deliverables**: Flicker-free directory explorer and SHA-256 verified immutable deliveries; click any `.md`, source file, or `.html` slide deck to open a wide centered modal preview (XSS-safe Markdown rendering and sandboxed `/artifact-html` + `/workspace-html` iframe isolation for interactive HTML decks), plus direct download.
4. **History & Importing Saved CLI Runs (Left Sidebar)**
   - Automatically tracks all browser runs and lets you import any local `runs/test/...` directory to inspect formal CLI evaluations visually.

---

## 3. Documentation Map

| Topic | English | 中文文档 |
| --- | --- | --- |
| Complete release history & changes | [Changelog](CHANGELOG.en.md) | [更新日志](CHANGELOG.md) |
| Browser Desktop Workbench architecture | [UI & Browser Workbench](docs/modules/06-ui-and-browser.en.md) | [终端与浏览器界面层](docs/modules/06-ui-and-browser.md) |
| Speedup benchmarks & engineering pitfalls | [Performance & Engineering Pitfalls](docs/modules/08-performance-and-tech-debt.en.md) | [性能诊断与架构踩坑记录](docs/modules/08-performance-and-tech-debt.md) |
| Detailed setup & troubleshooting | [Setup](docs/SETUP.en.md) · [FAQ](docs/FAQ.en.md) | [环境配置](docs/SETUP.md) · [常见问题](docs/FAQ.md) |
| System architecture & module guides | [Architecture](docs/ARCHITECTURE.en.md) | [系统架构](docs/ARCHITECTURE.md) · [模块化源码指南](docs/modules/README.md) |
| Formal evaluation protocol & retest guide | [Evaluation](docs/EVAL.en.md) | [评测流程](docs/EVAL.md) · [复测指引](docs/RETEST-GUIDE.md) |
| Project status, contracts & delivery list | [Status](docs/STATUS.en.md) · [Interfaces](docs/INTERFACES.en.md) · [Delivery](docs/DELIVERY.en.md) | [项目状态](docs/STATUS.md) · [接口说明](docs/INTERFACES.md) · [交付清单](docs/DELIVERY.md) |

---

## 4. Formal CLI Evaluation & Regression Suite

```zsh
# 1. Inspect bundled task identities without LLM calls
python -m moumou --plan

# 2. Run the formal continuing-team protocol (eval/tasks/ is the bundled bank; writes to runs/test/<id>/)
python -m moumou

# 3. Rebuild an offline report from saved evidence
python -m moumou.eval.report --run runs/test/EXISTING_SESSION

# 4. Run the full offline framework regression suite (1,851 passed)
python -m pytest -q
```

Optional Rich terminal file-port session (P2):

```zsh
# Terminal 1: launch formal session in file-based human mode
python -m moumou --human files --out runs/test/P2_SESSION
# Terminal 2: attach Rich terminal UI to answer live pending requests
python -m moumou.ui.cli --run runs/test/P2_SESSION
```

---

## 5. Repository Layout

```text
src/moumou/
  contracts/      Shared data models, task state machine, and 6 port protocols
  orchestrator/   Event-driven scheduler, delegation DAG, approval gate, acceptance & recovery
  context/        Four-layer context assembly, three-layer budget compaction & conclusion board
  memory/         SQLite role-scoped long-term memory, reflection, scoring decay & eviction
  trace/          JSONL audit journal and SQLite projection / recovery
  tools/          File, batch patch, Python, shell, Git, web search & quote verification tools
  sandbox/        Private workspace isolation and native OS sandboxes (incl. macOS sandbox-exec)
  adapters/       DeepSeek / HKGAI SSE streaming clients, HumanIO & channel adapters
  web/            FastAPI + SSE Browser Desktop Workbench (server, read-only view, worker & native SPA)
  ui/             Rich terminal file-session frontend and timeline replay
  eval/           Formal multi-phase team sessions, delivery closure validation, metrics & reports
  demo/           Deterministic framework demonstrations

eval/tasks/       Bundled Mid Test original Markdown bank (3 scenarios × 2 continuing tasks)
tests/            Offline contract, sandbox, orchestration, and Web UI regression suite
docs/             Bilingual architecture, interface, evaluation, module & pitfalls documentation
runs/             Local execution and evaluation artifacts (excluded from Git)
```

<details>
<summary>Historical development checkpoints (2026-11-18 to 2026-11-19, version-bound records)</summary>

- `79a0dbaa…` (2026-11-19): 1,779 passed / 8 skipped / 0 Ruff; all three Task 1 roots hit pre-body HTTP 502 on the course gateway and closed `DEAD`.
- `73e1c969…` / `16981d95…` (2026-11-19): 1,728 / 1,668 passed respectively; kept strictly separate from later mainline R6 results.
- `be0d3f57…` / `556d78fc…` / `8bc0c2ca…` / `8f7f8d23…` (2026-11-18): 1,613 / 1,601 / 1,538 / 1,354 passed respectively, preserving earlier course-gateway HTTP 504 forensic records. See [Performance Report](docs/PERFORMANCE.en.md) for full versioned details.

</details>
