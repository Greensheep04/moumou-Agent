# 03 · 核心编排与任务状态机层

> **覆盖模块**：`src/moumou/orchestrator/`（11 个文件，共 4,737 行）：`engine.py`（459L）、`scheduler.py`（131L）、`worker.py`（2,245L）、`state.py`（724L）、`delegation.py`（364L）、`acceptance.py`（225L）、`gate.py`（179L）、`revision.py`（162L）、`execution_progress.py`（135L）、`timing.py`（78L）。

---

## 一、核心架构与任务状态机

编排层以 `Engine` 为唯一对外门面，内部由 **调度器（`Scheduler`）+ 状态仓库（`SqliteTaskRepo`）+ 执行器（`TaskRunner`）+ 工具网关（`Gate`）** 构成闭环：

```mermaid
stateDiagram-v2
    [*] --> PENDING: repo.add()
    PENDING --> READY: promote() 所有依赖 DONE
    PENDING --> DEAD: 上游失败且超过唤醒上限
    READY --> RUNNING: Scheduler._fill_slots()
    RUNNING --> WAITING_HUMAN: ask_human / Gate 审批
    WAITING_HUMAN --> RUNNING: 人工答复
    RUNNING --> PENDING: submit_plan() 委派子任务
    RUNNING --> BLOCKED: report_blocked() 或交接阻塞
    BLOCKED --> PENDING: 父节点 resume() 修复
    BLOCKED --> DEAD: 被 replaces 取代
    RUNNING --> DONE: submit_result() 且机器验收通过
    RUNNING --> FAILED: 验收失败 / 预算超限 / 异常
    FAILED --> READY: 重试 (非 targeted_recovery)
    FAILED --> DEAD: 重试耗尽或 targeted_recovery 移交父节点修复
```

### 各子模块职责分工

| 文件 | 核心类 / 职责 | 关键机制 |
|---|---|---|
| `engine.py` | `Engine`, `Settings`, `RunReport` | 装配所有子系统；负责 `submit()`、崩毁恢复 `_recover()`、终态回调 `_on_terminal()`（结论板写入、记忆打分与反思）、记忆衰减 `_maintain()` 及角色定期审阅 `_maybe_review_roles()` |
| `scheduler.py` | `Scheduler` | 事件驱动异步槽位池（默认 `max_slots=4`），`asyncio.wait(..., FIRST_COMPLETED)` 收集终态任务并立刻推进 `repo.promote()`；支持 `serial_roles=True` 同角色互斥 |
| `worker.py` | `TaskRunner`（**2,245 行巨石模块**） | 单节点执行主循环、预算与收尾提示、单次请求容量防线、依赖版本物化、不可变快照发布（`.framework/<ws>/published/<ver>`）、候选冻结（`check_delivery`）、一次局部验收修复（`LocalAcceptanceRepair`）、草稿保留与替换恢复 |
| `state.py` | `Database`, `SqliteTaskRepo`, `SqliteRoleRegistry` | SQLite 8 表持久化（`tasks, events, human_exchanges, conclusions, published_versions, meta, roles, role_revisions`）；`SAVEPOINT` 原子迁移状态；`promote()` 不动点推进 DAG 与父节点唤醒 |
| `delegation.py` | `Delegation` | 在创建子节点前做代码级 DAG 校验：深度 `<=2`、子任务 `<=6`、无环拓扑排序、角色与工具白名单、`resume` / `replaces` 事务级依赖重定向 |
| `acceptance.py` | `AcceptanceChecker` | 执行 7 类结构化验收：`command, pytest, file_exists, file_not_exists, file_contains, json_key, subtree_accepted`；区分退出码与异常分类 |
| `gate.py` | `Gate`, `ApprovalPolicy` | 工具执行唯一闸门：审批判定（`codex/browser-ui` 扩展支持外部单文件删除审批）、超时隔离、异常兜底与 `HumanApprovalFeedback` 注入 |
| `timing.py` | `ExecutionClock`, `ExecutionDeadline` | 可暂停的执行时钟（`pause()` 在人工等待期间自动重排 `asyncio.timeout`，重叠区间只扣一次），支撑节点/单题/场景三级计时与 `ROOT_CLOSEOUT_SECONDS=60` |
| `execution_progress.py` | `ExecutionProgress` | 尝试级重复命令去重：计算工作区文件树 SHA-256 指纹，若工作区未变且再次执行相同 `shell`/`run_python` 参数，返回 `duplicate_execution_no_progress` 引导模型推进下一步 |
| `revision.py` | `RoleReviser` | 每完成 `N` 个任务（默认 3，固定团队中关闭）由 LLM 审阅角色表现并向人工提出至多 1 条角色描述修改建议 |

---

## 二、核心性能瓶颈（代码证据）

1. **【单轮多工具 100% 串行执行】`worker.py:618-725`**
   - 当模型单轮返回多个独立工具调用（如同时发起 4 个 `web_search`、6 个 `read_source` 或多个 `read_file`/`verify_source_quote`）时，主循环写成 `for call in response.tool_calls: await dispatcher.execute(...)`，**完全串行阻塞等待**。
   - 场景三仅 `web_search`（43 次，203s）和 `read_source`（64 次，66.7s）就消耗了 270 秒工具等待；对只读/网络无冲突工具做轮内 `asyncio.gather` 并发可立刻缩短网络 I/O 墙钟。

2. **【有效并行度严重偏低（1.11x–1.15x）】`scheduler.py` + `eval/team.py:853` + DAG 串行化**
   - 尽管 `Scheduler` 支持 `max_slots=4`，但实测三场景并发度：
     - 场景一（软件）：**1.12x**（Task 1 全程 `lead -> dev -> qa -> release -> lead` 四段纯串行，1,653.6s 只有 1 个节点在跑）；
     - 场景二（新闻）：**1.11x**（Task 1 全程 `chief_editor -> reporter -> fact_checker -> editor -> chief_editor` 五段串行，1,576.5s 单节点运行）；
     - 场景三（基金）：**1.63x**（Task 1 让 `research || risk || marketing` 三路并行，是场景三只需 20.5 分钟、比前两场景快 10–14 分钟的核心原因之一）。
   - 同时，当前在 `Task 1` 与 `Task 2` 中，Lead 角色本身消耗了 **68–140 次模型调用（5.7–8 分钟）**，且全在关键路径上串行阻塞。

3. **【`ExecutionProgress` 重复全盘哈希开销】`execution_progress.py:38-70, 115, 130`**
   - 每次重复检测和每次成功执行 `shell`/`run_python` 后都会遍历并 SHA-256 整个工作区（最多 512 文件 / 16 MiB），与 `tools/execution.py` 自身的双次全工作区哈希叠加，导致一次微小的 `run_python` 触发 **最多 3–4 次全目录遍历与哈希**。

4. **【SQLite 同步 `FULL` 刷盘 + `promote()` N+1 查询】`state.py:143-145, 543-605`**
   - `Database` 开启了 WAL 模式但未设 `PRAGMA synchronous=NORMAL`，每次状态迁移、`set_deps`、`set_meta`、`bump_wakeups` 均在 asyncio 事件循环上同步触发全盘 fsync；
   - `promote()` 在不动点 `while True` 中对所有 `PENDING` 节点及其依赖逐条执行 `self.get(dep_id)` + Pydantic 反序列化，存在明显 N+1 开销。

---

## 三、架构腐化与技术债审计

1. **【严重】`worker.py` 失控膨胀（350 行 → 2,245 行）且硬编码 Mid Test 场景一领域逻辑**
   - 文件顶部注释写着 *"The loop itself is deliberately dumb... All the interesting policy lives in Gate and ContextBuilder"*，但实际已塞入大量特定场景逻辑：
     - `_booking_topics` / `_missing_booking_rules`（`worker.py:192-205`）与 `booking_independent_preparation`（`worker.py:233, 478`）直接硬编码会议室预约规则；
     - `_qa_progress_context`（`worker.py:811-861`）与 `_validate_role_evidence` / `_software_qa_evidence`（`worker.py:1305-1398`）直接硬编码角色名 `"dev"` / `"qa"` / `"release"` 和文件后缀过滤。
   - **风险**：Final Test 是未知闭卷新场景，这些硬编码逻辑在 Final Test 上**完全不触发（零收益）**，却极大提高了核心循环的维护成本与回归风险。

2. **【中危 Bug】`Gate._ask_human` 取消时状态机卡死在 `WAITING_HUMAN`（`gate.py:149-178`）**
   - 进入审批前将任务迁至 `WAITING_HUMAN`，仅在正常返回或 `(ValueError, TypeError)` 时迁回 `RUNNING`；若期间触发 `asyncio.CancelledError`（如 Browser UI 点击停止或场景超时），缺少 `finally` 兜底。

3. **【中危 Bug】`RoleReviser` 与绑定作用域的 `CliHuman` 不兼容（`revision.py:142-157`）**
   - `_request()` 构造的 `HumanRequest` 漏填 `project_id` 和 `conversation_id`（默认空串），接入带作用域校验的 `CliHuman` 会直接抛 `ValueError`，且未校验返回 `request_id` 与显式 `approve|reject`。

4. **【事务嵌套隐患】`state.py:324, 352`**
   - `record_human_request` / `record_human_response` 直接执行原生 `BEGIN IMMEDIATE` / `COMMIT`，未复用 `db.transaction()` 的 savepoint 机制，若被外层事务调用将直接报错。

5. **【验收异常误判未修】`acceptance.py:54-71` + `worker.py:1273-1281`**
   - 模型自己写错验收脚本抛出 `ValueError` 等 Python 异常（退出码 1）时仍归类为 `check_failed`，且当前的“一次本地修正（`LocalAcceptanceRepair`）”只允许 `file_contains` 和 `json_key`，导致脚本笔误直接判整节点失败（场景三 240s 试验已踩过此坑）。
