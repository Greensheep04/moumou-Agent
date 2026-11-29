# Moumou Agent 分层模块化项目文档（总览）

> **文档基线**：以 `runs/release-candidate-20261125` 仓库的 **`codex/browser-ui@a998108`** 为最新主力基线（119 个源码/前端文件，共 28,822 行），同时标注与当前主工作树 `main@c96fab2` 及 Mid Test 调试副本 `runs/moumou-mid-test-20261122` 的差异。
> **适用目标**：帮助开发者快速建立全系统心智模型、定位运行耗时瓶颈、梳理历史技术债，并为安全合并 `codex/browser-ui` 至 `main` 及备战 Final Test 提供工程依据。

---

## 一、系统分层架构

Moumou Agent 本质上是一个以 **SQLite 持久化 DAG 状态机** 为中枢、面向多角色私有工作区协作的异步多 Agent 平台。按职责从上到下划分为 6 个逻辑层（另加横向的评测与固定团队适配层）：

```mermaid
flowchart TD
    subgraph L6["Layer 6 · 交互与前端层 (web/ + ui/)"]
        WEB["Browser UI (FastAPI + SSE + SPA)<br/>src/moumou/web/"]
        CLI["Terminal UI & Replay (Rich + FileSession)<br/>src/moumou/ui/"]
    end

    subgraph L5["Layer 5 · 评测与固定团队适配层 (eval/)"]
        EVAL["CLI / 场景加载 / 固定团队猴子补丁 / 质量校验 / 报告<br/>src/moumou/eval/ (33 files, 13,180 LOC)"]
    end

    subgraph L4["Layer 4 · 核心编排层 (orchestrator/)"]
        ENG["Engine Facade & Scheduler (异步槽位调度)"]
        WRK["TaskRunner (worker.py, 2,245 LOC)<br/>执行循环 / 版本发布 / 交接 / 局部修复"]
        SUB["Delegation / Acceptance / Gate / State / Timing"]
        ENG --> WRK --> SUB
    end

    subgraph L3["Layer 3 · 模型适配与上下文层 (adapters/ + context/)"]
        LLM["DeepSeekClient (buffered) / SchoolStreamClient (SSE)"]
        CTX["ContextBuilder (4层组装) + Compactor (3层压缩) + TokenBudget"]
    end

    subgraph L2["Layer 2 · 工具与安全隔离层 (tools/ + sandbox/ + workspace/)"]
        TLS["23 Tools (文件系统 / Shell / Python / Git / 搜索 / 来源与引文核验)"]
        SBX["LocalJail + macOS sandbox-exec / WinJob + GitWorkspaces"]
        TLS --> SBX
    end

    subgraph L1["Layer 1 · 基础契约、记忆、总线与可观测层"]
        CTR["contracts/ + config.py + prompts.py"]
        MEM["memory/ (SQLite 记忆演化) + bus/ (SQLite 消息总线)"]
        TRC["trace/ + store/ (JSONL + SQLite Trace)"]
    end

    WEB --> ENG
    CLI --> ENG
    EVAL --> ENG
    WRK --> LLM
    WRK --> CTX
    SUB --> TLS
    ENG --> MEM
    ENG --> TRC
    WRK --> CTR
```

---

## 二、模块文档导航

| 层级 | 文档 | 覆盖代码目录 / 文件 | 代码规模（`codex/browser-ui`） | 核心关注点 |
|---|---|---|---|---|
| **基础层** | [01-contracts-and-config.md](01-contracts-and-config.md) | `contracts/`, `config.py`, `prompts.py`, `human_history.py` | 15 files · 1,450 LOC | 冻结数据契约、预算上限、DeepSeek 默认 300s 超时陷阱、Prompt 骨架 |
| **模型与上下文** | [02-llm-and-context.md](02-llm-and-context.md) | `adapters/llm.py`, `eval/school_stream.py`, `context/` | 9 files · 2,079 LOC | 隐藏推理 token（45%–55%）、`reasoning_content` 丢弃、前缀缓存复盘、上下文压缩 |
| **核心编排层** | [03-orchestrator.md](03-orchestrator.md) | `orchestrator/` | 11 files · 4,737 LOC | DAG 状态机、2,245 行 `worker.py`、工具串行执行、不可变发布、场景一硬编码过拟合 |
| **工具与隔离层** | [04-tools-and-sandbox.md](04-tools-and-sandbox.md) | `tools/`, `sandbox/`, `workspace/` | 19 files · 3,115 LOC | 23 工具与 6.1k Schema 膨胀、双次全区哈希、`read_source` 全局锁、跨平台沙箱割裂 |
| **记忆/总线/追踪** | [05-memory-bus-trace.md](05-memory-bus-trace.md) | `memory/`, `bus/`, `trace/`, `store/`, `adapters/`, `agents/` | 18 files · 1,705 LOC | 记忆检索与反思、`SqliteBus.history()` 全表扫描、`synchronous=FULL` fsync 风暴 |
| **交互与浏览器 UI** | [06-ui-and-browser.md](06-ui-and-browser.md) | `web/`, `ui/` | 13 files · 3,081 LOC | FastAPI+SSE 浏览器版、`web/worker.py` 300s 挂死根因、`fs_delete` 审批漏洞、交互优化 |
| **评测与团队适配** | [07-eval-and-team-harness.md](07-eval-and-team-harness.md) | `eval/`（除 `school_stream.py`） | 32 files · 12,564 LOC | 占全库 45.7%、运行时逻辑严重泄漏进 `eval/`、防御性规则叠加诱发微步强迫症 |
| **性能诊断与路线图** | [08-performance-and-tech-debt.md](08-performance-and-tech-debt.md) | 全链路 + 三场景复测追踪日志 | 实证剖析 + 路线图 | 宏观 8 大诱因、三场景定量拆解、踩坑独立复盘、提速至 8–12 分钟方案 |

---

## 三、仓库三副本现状与合并风险警告

当前本地存在 **三个代码状态不一致的副本**，开发前必须先理顺基线：

| 副本位置 | Git 分支 / Commit | 源码状态（`src/moumou/`） | 测试集与文档（`tests/`, `eval/tasks`, `docs/`） |
|---|---|---|---|
| **主工作树**（仓库根目录） | `main@c96fab2`（11 月 22 日） | **滞后**：缺少 11 月 22–24 日全部 Mid Test 修复，也缺少 `web/` | **完整保留**（~100 个测试文件、`Makefile`、`eval/tasks`、完整 `docs/`） |
| **Mid Test 调试副本** `runs/moumou-mid-test-20261122` | `main@c96fab2` + 大量未提交修改 | 含 11 月 22–24 日全部运行时演进（差 `b608a10` 与 `web/`） | **最完整测试集**：含新增的 10 个核心回归测试（版本交接、缓存前缀、分级收尾、工作区审批等） |
| **发布与 UI 副本** `runs/release-candidate-20261125` | `codex/final-system-release@8d02d44`（已推为 `origin/main`）<br/>**`codex/browser-ui@a998108`** | **最新完整源码**：含 `b608a10` + `8d02d44` + 4 个 Browser UI 提交 | **已被发布提交 `8d02d44` 整体删除**（删掉了全部 `tests/`、`Makefile`、`eval/tasks` 及 20+ 篇文档） |

> [!CAUTION]
> **切勿直接将 `codex/browser-ui` merge 覆盖到主工作树 `main`！** 因为其父提交 `8d02d44` 删除了全部 `tests/`（30,836 行测试与评测配置）。安全合入路径详见 [08-performance-and-tech-debt.md](08-performance-and-tech-debt.md#六安全合并-codexbrowser-ui-到主干的建议步骤)。

---

## 四、课程硬性红线对照（`项目要求.md`）

后续任何提速与重构都必须严格守住以下不可妥协的红线（其余未列项均可大改精简）：

| 硬性要求（来源：`项目要求.md`） | 当前实现落点 | 提速改造边界 |
|---|---|---|
| **1-on-1 与 Group 协作 + 自主拆解委派** | `orchestrator/delegation.py` + `eval/team.py` + `bus/sqlite.py` | **必须保留**多 Agent 角色分工与自主规划；**可优化**串行瀑布拓扑、减少无意义微步与 Lead 过度重做 |
| **Human-in-the-Loop（澄清、关键审批、质量审阅）** | `orchestrator/gate.py` + `worker.py:_ask_human` + `eval/human.py` + `web/` | **必须保留**真实人工澄清、高风险审批与交付审阅；**可消除**无意义的重复安装审批与假阳性误拦截 |
| **独立记忆演化 + 私有执行沙箱** | `memory/` + `sandbox/` + `eval/team.py:StableRoleWorkspace` | **必须保留**每角色独立目录与记忆学习闭环；**可优化**异步反思、减少同步 SQLite fsync 与双次全目录哈希 |
| **工具能力（搜索 / 文件 / 代码执行 / Git）** | `tools/` | **必须保留**四大核心能力；**可裁剪**冗余工具与过重 Schema，按角色分配最小工具集 |
| **纯文本产物（`.md`/`.txt`）与统一 DeepSeek/HKGAI 模型** | `adapters/llm.py` + `config.py` | **必须坚持**同模型公平对比；**可优化** `reasoning_effort` / 流式传输 / 并发调用与批处理 |
| **量化指标与完整 Git 协作提交史** | `trace/` + `eval/report.py` + GitHub 仓库 | **必须保留**完整任务完成率、墙钟耗时、追踪日志及持续提交历史（切忌大包一次覆盖） |
