# Moumou Multi-Agent Collaboration System

[简体中文](README.md) · [English](README.en.md)

**Moumou** is a local-first multi-agent collaboration assistant. Describe your goal in plain language, and Moumou assembles a team of specialized AI agents that break down tasks, work inside isolated workspaces, research and verify facts, pause to ask for your input at key decisions, and deliver finished results.

You can watch the team think and work in real time through the built-in **Browser Desktop Workbench (GUI)**, or run tasks from the command line.

---

## 1. What Can Moumou Do for You?

- **Software & Script Building**: Automatically divides coding, testing, and documentation across specialist roles.
- **Research & Report Writing**: Gathers sources, checks facts and quotes, and produces clean Markdown reports or interactive HTML slide decks.
- **Continuous Multi-Turn Collaboration**: Remembers workspace files and team context inside the same session so you can keep iterating naturally.
- **Transparent, Isolated & Under Your Control**: Every agent operates in its own isolated workspace; ambiguous requirements or risky actions pause for your confirmation, and you can request targeted revisions before accepting deliveries.

---

## 2. How It Works (High-Level Architecture)

Moumou follows a layered "Human Requester + Planner/Scheduler + Specialist Team" workflow:

```mermaid
flowchart LR
    U["You (Human User)"] <-->|"Goals / Clarification / Review / Follow-Up"| UI["Browser Desktop Workbench (GUI)<br/>or Terminal CLI"]
    UI --> PLAN["Planning & Orchestration<br/>Parallel & Serial Task Breakdown"]
    PLAN --> TEAM["Specialist Subagent Team<br/>Isolated Private Workspaces & Tools"]
    TEAM --> CHECK["Automated Checks & Human Review<br/>Approvals & Targeted Revisions"]
    CHECK --> OUT["Deliverables & Retained Memory<br/>Markdown / Code / HTML Slides"]
```

- **Browser Desktop Workbench**: A zero-build local web app streaming live team activity, thinking traces, and deliverables with wide modal preview and downloads.
- **Isolated Execution**: Each role works inside its own sandboxed directory without touching your unrelated local files.
- **Experience Retention**: Lessons learned from past runs are retained and reused in future work.

> Looking for deep implementation details, interfaces, and module internals? See [System Architecture](docs/ARCHITECTURE.en.md) and [Browser Desktop Workbench Technical Guide](docs/modules/06-ui-and-browser.en.md).

---

## 3. Quick Start: Launch the Out-of-the-Box Desktop GUI (Recommended)

### Step 1: Clone & Install Dependencies

Requires **Python 3.11 or newer**.

**macOS / Linux:**

```zsh
git clone https://github.com/Greensheep04/moumou-Agent.git
cd moumou-Agent

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[web,p2,dev]"
```

**Windows (Conda `nlp` example):**

```powershell
git clone https://github.com/Greensheep04/moumou-Agent.git
cd moumou-Agent

conda activate nlp
python -m pip install -e ".[web,p2,dev]"
```

### Step 2: Launch the Browser Desktop Workbench Directly (Recommended · Out-of-the-Box)

No manual config-file editing is needed upfront — run directly from the repository root:

```zsh
python -m moumou.web --host 127.0.0.1 --port 8765
```

Then open **`http://127.0.0.1:8765`** in your browser to start right away:

- **In-App Key Setup Guide**:
  1. If no API key is detected yet in `.env` or environment variables, a top banner (**Configure API Key Now**) guides you straight into setup; you can also open **Settings → Model & Keys** anytime from the bottom-left corner.
  2. Pick your provider (**DeepSeek Official** is selected by default in the desktop GUI, with **HKGAI Course Gateway** as an alternative), paste your API key (plus `SERPAPI_API_KEY` if you want live web search), click **Test Connection**, and hit **Save**.
  3. **Auto-Detection & Local Security**: Existing keys in `.env` or environment variables are automatically bound on startup and shown only as masked previews (`sk-••••XXXX`, never plaintext). Keys saved from the UI are written atomically to local `.env` with `0600` permissions (gitignored).

Useful flags:
- `--port 8765`: Choose a custom local port (bound strictly to `127.0.0.1` for local safety).
- `--approval-mode auto|workspace|manual`: Control confirmation strictness for risky actions (default: `workspace`).

> **Good to know**: Keeping the page open while idle incurs **zero LLM API cost**, and finished sessions automatically close live polling so CPU and memory usage stay minimal.

### Step 3: Conventional `.env` File Setup (Optional · For CLI / Eval Runs)

If you prefer managing credentials via file before running CLI commands or evaluation scripts, copy the environment template to `.env` (`.env` is gitignored and never committed):

```zsh
# macOS / Linux
cp .env.example .env

# Windows PowerShell
Copy-Item .env.example .env
```

Edit `.env` with your credentials:

- **Official DeepSeek API (default in Desktop GUI)**:
  ```ini
  MOUMOU_LLM_PROFILE=deepseek
  DEEPSEEK_API_KEY_OFFICIAL=your-deepseek-key
  ```
- **HKGAI course gateway (default for CLI & eval scripts)**:
  ```ini
  DEEPSEEK_API_KEY=your-course-gateway-key
  ```
- **Web search (optional)**: Set `SERPAPI_API_KEY` to enable Google Search through SerpApi. Leave it blank for offline tasks.

---

## 4. Using the Browser Desktop Workbench

The workbench opens in a frosted floating three-island desktop layout (both sidebars collapse independently, top right toggles between **Swiss Porcelain** light and **Pure-Black Obsidian** dark themes, and bottom left opens **Settings & Keys**):

1. **Write a Task & Pick Thinking Depth (Bottom Composer)**
   - Describe your goal and expected outputs, then press **`Ctrl / ⌘ + Enter`** to start.
   - Click the **Reasoning Effort** pill to pop up five tiers — **`Auto`** by default (fast-first with automatic escalation on complex and recovery turns), **None (Fastest)**, **Low**, **High**, and **Max**.
2. **See Live Progress in One Clean Place (Center Thread)**
   - Consecutive thinking steps and tool actions merge into **a single quiet, borderless live status line** showing current activity and elapsed time; click it anytime to expand the full work trail and model reasoning.
   - When the team needs clarification, approval, or delivery review, an inline card appears: pick quick options or add custom notes freely, and either **Approve** or **Request Revision** for targeted fixes.
3. **Monitor Subagents & Preview Deliverables (Right Inspector)**
   - Switch smoothly between **Subagents**, **Workspace**, and **Deliverables** via the sliding top tab bar.
   - Expand any **Subagent** card to inspect live progress or click **Focus This Agent** to filter the center thread to that role.
   - Click any Markdown file, source code file, or interactive HTML slide deck in **Workspace / Deliverables** for a centered wide preview and one-click download.
4. **Follow Up in the Same Session (Multi-Turn Iteration)**
   - Once a run finishes, the composer switches to **Follow-Up Mode** so you can send the next request with full workspace files and team memory preserved — or switch back to **New Session** with one click.
5. **Session History (Left Sidebar)**
   - Automatically tracks browser sessions and lets you import local saved run directories for visual inspection.

---

## 5. Command-Line Usage (Optional)

Moumou also provides full CLI execution and offline testing commands:

```zsh
# Inspect bundled task plan without calling any LLM
python -m moumou --plan

# Run interactive CLI session
python -m moumou

# Run offline unit test suite
python -m pytest -q
```

---

## 6. Further Reading

- **What's new?** → [Changelog](CHANGELOG.en.md)
- **System architecture & design** → [Architecture](docs/ARCHITECTURE.en.md)
- **Browser Desktop Workbench implementation details** → [UI & Browser Workbench Technical Guide](docs/modules/06-ui-and-browser.en.md)
- **Detailed setup & troubleshooting** → [Setup](docs/SETUP.en.md) · [FAQ](docs/FAQ.en.md)
- **Interfaces, memory & subagent design** → [Interfaces](docs/INTERFACES.en.md) · [Context & Memory](docs/CONTEXT-MEMORY.en.md) · [Subagents](docs/SUBAGENTS.en.md)
