# 05 · 记忆演化、消息总线与可观测层

> **覆盖模块**：`src/moumou/memory/`（5 文件，497L）、`src/moumou/bus/`（2 文件，353L）、`src/moumou/trace/`（2 文件，206L）、`src/moumou/store/`（2 文件，188L）、`src/moumou/adapters/{bus,human,workspace}.py`（227L）、`src/moumou/agents/`（2 文件，239L）。

---

## 一、三大子系统职责与数据流

```mermaid
flowchart LR
    subgraph MEM["记忆演化闭环 (memory/)"]
        MS["SqliteMemoryStore<br/>(memory.db)"]
        RT["Retriever<br/>角色作用域召回+重排"]
        RF["Reflection<br/>LLM反思提炼教训"]
        EV["Evolution<br/>奖惩+衰减+淘汰"]
        RT --> MS
        RF -->|"submit_lesson"| MS
        EV --> MS
    end

    subgraph BUS["通信与人工交互 (bus/ + agents/)"]
        SB["SqliteBus / InMemoryBus<br/>DM/Group路由 + 订阅派发"]
        HA["CliHuman / HumanAgent<br/>异步队列 + Future 应答"]
    end

    subgraph OBS["可观测追踪 (trace/ + store/)"]
        RC["Recorder<br/>ContextVar嵌套Span + JSONL主账本"]
        ST["SqliteTraceStore<br/>(trace.db 只读投影与查询)"]
        RC --> ST
    end
```

### 1.1 记忆与演化（`memory/`）
- **`SqliteMemoryStore`（`memory/store.py`）**：按 `scope = "{project_id}:{role}"` 隔离每角色的经验记录（`MemoryRecord`），检索采用字符 2-gram 重叠率打分（无需外置向量库或 Embedding API）。
- **`Retriever`（`memory/retrieval.py`）**：用 `f"{node.goal} {role.name}"[:200]` 召回 Top-8 候选，按 `(1/(1+pos)) * score * (1/(1+age_days/30))` 重排，过滤 `score >= 0.4` 取 Top-5 注入开场上下文。
- **`Reflection`（`memory/reflection.py`）**：节点终态满足 `status == "DEAD"` 或 `retries > 0` 或 `steps > reflect_after_steps (8)` 时，发起一次带 `submit_lesson` Schema 的 LLM 调用，提炼至多 2 条可复用教训并经 3-gram Jaccard (`>=0.85`) 去重后入库。
- **`Evolution`（`memory/evolution.py`）**：被引用记忆随任务成败调分（成功 `+0.2` / 失败 `-0.3`）；每轮运行结束后对未使用旧记忆按 `0.9` 衰减，低于 `0.3` 软删除，30 天后物理清理。

### 1.2 消息总线与人工代理（`bus/` + `agents/` + `adapters/`）
- **`SqliteBus`（`bus/sqlite.py`）**：WAL 模式 SQLite 持久化消息，支持 `dm` / `group` 作用域路由、订阅者超时自动摘除（5s）和同步回调线程卸载。
- **`InMemoryBus`（`adapters/bus.py`）**：轻量内存总线（`deque(maxlen=5000)`），为 `Engine` 默认配置。
- **`CliHuman` / `HumanAgent`（`agents/human.py`）**：基于 `asyncio.Queue` + `Future` 的交互桥接器，严格校验 `request_id`、会话作用域与选项集合，支持 `cancel_all()` 优雅退出。
- **`LocalDirs`（`adapters/workspace.py`）**：默认本地目录工作区提供者，使用 `shutil.copy2` 集成产物。

### 1.3 追踪与存储（`trace/` + `store/`）
- **`Recorder`（`trace/recorder.py`）**：以追加写 JSONL（`trace.jsonl`）为唯一真相源，用 `ContextVar` 自动维护 `parent_span` 和 `agent_id` 嵌套关系，并同步投影写入 `SqliteTraceStore`（`trace.db`）；若 SQLite 异常则自动暂停投影、回退扫描 JSONL。
- **`SqliteTraceStore`（`store/trace.py`）**：提供按 `task_id` / `kind` 查询与 `import_jsonl()` 冲突检测导入，支撑 Web UI、CLI Replay 与离线报告。

---

## 二、性能隐患与技术债

1. **【高频同步磁盘 fsync 风暴】`store/trace.py:88, 98` + `memory/store.py`**
   - `SqliteTraceStore` 显式设置了 `PRAGMA synchronous=FULL` 且每次 `append()` 立即提交事务；`Recorder.append()` 又同时对 `trace.jsonl` 执行 `flush()`。
   - 三场景单次运行产生 **1,638–1,954 条 Trace Span**，全部在 asyncio 事件循环主线程上做同步全盘刷盘！
   - `SqliteMemoryStore` 甚至未开启 WAL 模式（默认 `DELETE` 日志 + `synchronous=FULL`），`update_score()` 拆成 2 条独立 autocommit `UPDATE`，`decay_scope()` 与 `mark_deleted()` 逐条循环提交，放大 I/O 延迟。
   - **优化**：SQLite 统一使用 `WAL + synchronous=NORMAL`；`Recorder` 写入批缓冲或异步落盘；记忆批量更新包进单事务。

2. **【反思调用在 Browser UI 与默认 `Engine` 中同步阻塞主路径】`orchestrator/engine.py:183, 349-354`**
   - 评测固定团队（`eval/team.py:854`）显式开启了 `engine.background_reflection = True`（把每次 4–5 秒、全场景合计 31–42 秒的反思移入后台并发，收尾最多等 8 秒）；
   - 但 `Engine.__init__` 默认 `background_reflection = False`，且 `web/worker.py` 未开启它——导致 Browser UI 每完成一个子任务就会**同步卡住 4–5 秒**等反思 LLM 返回后才调度下一个依赖节点！

3. **【`SqliteBus.history()` 无 SQL `LIMIT` 全表扫描】`bus/sqlite.py:199-210`**
   - 每次调用 `history(scope, limit=N)` 都会 `SELECT * FROM messages WHERE project_id=? AND conversation_id=? ORDER BY seq`，把整场对话全部消息反序列化为 Pydantic `Message` 对象、在 Python 过滤重排后再切最后 `N` 条，复杂度 **O(总消息数)**。

4. **【长跑内存无界增长】**
   - `Recorder._by_task`（`trace/recorder.py:64-74`）永久缓存所有已写事件在内存中不淘汰；
   - `CliHuman._known_ids`（`agents/human.py`）随会话无界增长；
   - `InMemoryBus.history()`（`adapters/bus.py:38-46`）忽略 `scope.project_id` 与 `dm` 隔离校验。

5. **【记忆检索无序截断与归因缺失】**
   - `SqliteMemoryStore.search()`（`memory/store.py:143`）使用 `LIMIT 500` 但**没有 `ORDER BY`**（例如应按 `score DESC, last_used_at DESC`），库大后可能漏掉高分近期教训；
   - `Evolution.record_use` 与 `evict` 记录 Trace 时硬编码 `task_id="-"`（`memory/evolution.py:40, 75`），丢失任务归因。
