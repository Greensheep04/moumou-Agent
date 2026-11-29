# 01 · 基础契约与配置层

> **覆盖模块**：`src/moumou/contracts/`（12 个文件，1,007 行）、`src/moumou/config.py`（177 行）、`src/moumou/prompts.py`（165 行）、`src/moumou/human_history.py`（98 行）。

---

## 一、模块职责与边界

本层是整个项目的**稳定底座**，零业务 I/O，只定义数据结构、协议接口、状态迁移规则、默认预算上限、模型端点配置与核心系统提示词骨架：

1. **`contracts/`（冻结契约）**：用 Pydantic v2 模型和 `Protocol` 隔离 P1（编排/工具）、P2（交互/总线）、P3（评测/可观测）三块边界。
2. **`config.py`（运行与模型配置）**：集中管理模型 Profile（`deepseek` 官方端点 vs `hkgai` 课程网关）、`.env` 只读解析与环境变量优先级。
3. **`prompts.py`（通用提示词骨架）**：定义通用 Lead（`PLANNER_PROMPT`）、通用 Specialist（`SPECIALIST_TEMPLATE`）、框架底线（`FRAMEWORK_RULES`）和角色自省（`REVISION_PROMPT`）。
4. **`human_history.py`（人工交互账本规范）**：定义人工问答记录的不可变校验与渲染格式，防止上下文重构时丢失已确认规则。

---

## 二、核心契约与关键参数清单

### 2.1 数据模型与协议速查

| 文件 | 核心类型 / 常量 | 关键约束与默认值 |
|---|---|---|
| `contracts/task.py` | `TaskNode`, `TaskStatus`, `LEGAL_TRANSITIONS`, `Acceptance`, `TaskResult`, `Budget` | `MAX_DEPTH=2`, `MAX_SUBTASKS=6`, `MAX_WAKEUPS=2`, `MAX_RESULT_CHARS=3_000`；`Budget` 默认 `max_steps=30, max_tokens=12M, max_wall_s=900, max_retries=2` |
| `contracts/plan.py` | `Plan`, `SubtaskSpec`, `RoleDraft`, `ResumeSpec`, `BlockerReport` | `key` 匹配 `^[a-z][a-z0-9_]{0,15}$`；`BlockerReport` 限长（reason≤1000, progress≤1500, evidence_refs≤8） |
| `contracts/context.py` | `ContextPolicy` | `context_window=1M`, `max_output_tokens=384k`（`prompt_ceiling=616k`）；`opening_budget_tokens=8_000`；`max_tool_result_chars=4_000`；`reflect_after_steps=8`；`allow_llm_summary=False` |
| `contracts/tool.py` | `ActionClass`, `DEFAULT_APPROVAL`, `ToolContext`, `ToolResult`, `Tool` | 9 类动作：`fs_delete/shell/git_push/install/external_write` 默认需审批，`fs_read/fs_write/git_commit/network` 默认免审 |
| `contracts/agent.py` | `RoleSpec`, `AgentInstance`, `RoleRevisionDraft` | `MAX_ROLES_PER_PROJECT=8`；`context_scope = project:conv:role`，`memory_scope = project:role` |
| `contracts/human.py` | `HumanRequest`, `HumanResponse`, `HumanIO`, `ResumableHumanIO` | 3 类请求：`approval` / `question` / `review` |
| `contracts/message.py` | `Message`, `Scope`, `Channel`, `HUMAN_ID` | 支持 `dm` / `group` 两种作用域与 6 类消息 |
| `contracts/store.py` | `TaskRepo`, `TraceStore`, `MemoryStore` | 规定 `transition` 必须原子写入状态和事件 |
| `contracts/memory.py` | `MemoryRecord` | 支持软删除（`deleted_at`）、初始分 `score=1.0` |
| `contracts/trace.py` | `TraceEvent`, `SpanKind` | 10 种 span 类型：`task, llm, tool, approval, question, steer, delegate, role, acceptance, memory` |
| `contracts/workspace.py` | `IntegrateResult`, `WorkspaceProvider` | `allocate / release / integrate` 最小接口 |

### 2.2 模型 Profile 配置（`config.py`）

| Profile | 端点 | 模型 ID | 密钥环境变量 | 默认 HTTP 超时 | 窗口 / 最大输出 |
|---|---|---|---|---:|---|
| `deepseek`（默认） | `https://api.deepseek.com` | `deepseek-flash`（注：V4.1-Flash-1017） | `DEEPSEEK_API_KEY_OFFICIAL` / `MOUMOU_DEEPSEEK_API_KEY` | **300.0 s** | 1,000,000 / 384,000 |
| `hkgai` | `https://api1.hkgai.net/v1` | `t2_hkgai-v3_fp8_1m_e7` | `DEEPSEEK_API_KEY` | 180.0 s | 1,000,000 / 384,000 |

---

## 三、架构问题、性能隐患与技术债

1. **【严重线上 Bug 根因】`deepseek` Profile 默认 HTTP 超时 300s 撞上节点预算 300s（`config.py:61`）**
   - 评测脚本中人工显式传了 `MOUMOU_DEEPSEEK_TIMEOUT_S=120`，掩盖了此问题；
   - 在 Browser UI（`web/worker.py`）或未覆盖该环境变量的运行中，单次 HTTP 超时高达 **300 秒**，与单节点 `max_wall_s=300` 完全相等。一旦 DeepSeek 某次请求网络挂死，节点会在 `attempt=1` 硬等满 300.004 秒后直接被节点超时杀死（零重试机会），这正是近期浏览器新闻任务 `editor:step1` 超时失败的直接根因。
   - **建议**：将单次请求默认超时收紧至 `60s–90s`（或配合流式传输的 20–30s 空闲读超时），确保在节点预算内有 2–3 次重试余量。

2. **工具输出上限与上下文首次接收上限互相打架（`contracts/context.py:36` vs `sandbox/output.py:5` / `tools/source.py:118`）**
   - `ContextPolicy.max_tool_result_chars` 默认 `4,000` 字符，但 `read_file` 单页 `8,192` 字节、`read_source` 默认 `8,000`（最大 `12,000`）字符、`source_access_audit` 上限 `32,768` 字节、`source_history` 上限 `64,000` 字节；
   - 结果导致在非 DeepSeek override 配置下，模型每次正常分页读取立刻被上下文层截断落盘，再被迫多花一轮 `read_file` 去回读 `.evaluation/tool_outputs/`。

3. **`Acceptance` Schema 的 `anyOf` 膨胀与不一致（`contracts/task.py:77-88`）**
   - `Acceptance.model_config.json_schema_extra` 声明了 6 种 `kind` 的 `anyOf` 分支，但漏掉了 `subtree_accepted`；同时复杂 `anyOf` 导致 `submit_plan` 的工具 Schema 极大膨胀，推高首轮 prompt token 成本。

4. **契约导出与配置层分散**
   - `contracts/__init__.py` 未导出 `ResumeSpec`、`BlockerReport`；
   - 实际上真正生效的评测预算/上下文参数并未统一收口到 `config.py`，而是分散在 `contracts/task.py`、`contracts/context.py`、`orchestrator/engine.py:Settings`、`eval/cli.py` 和 `web/worker.py` 五处，极易造成 CLI 与 Browser UI 行为分叉（例如 `opening_budget_tokens` 默认 `8,000`，评测 CLI 传 `16,000`，而 `web/worker.py` 传 `96,000`）。
