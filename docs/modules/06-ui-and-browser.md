# 06 · 终端交互与本地浏览器界面层（主力基线 `codex/browser-ui`）

> **覆盖模块**：`src/moumou/web/`（8 个文件，1,596 行，位于 `codex/browser-ui@a998108`）、`src/moumou/ui/`（5 个文件，1,485 行）。

---

## 一、Browser UI 架构总览（`src/moumou/web/`）

Browser UI 是基于 `8d02d44` 新增的本地单人交互界面，采用 **FastAPI + Uvicorn + SSE + 原生 HTML/CSS/JS SPA**，以独立子进程托管运行，关闭或刷新页面后可无损重连：

```mermaid
flowchart LR
    SPA["浏览器三栏 SPA<br/>(index.html / app.js / app.css)"]
    API["FastAPI 服务 (server.py)<br/>127.0.0.1:8765<br/>Cookie会话 + Origin校验 + CSP"]
    VIEW["只读视图投影 (view.py)<br/>test.json / moumou.db(ro) / trace.jsonl"]
    SESS["FileSession (ui/session.py)<br/>SHA-256防竞态 + os.link原子提交"]
    WRK["独立运行子进程 (web/worker.py)<br/>Engine + FileHuman + RecordingLLM"]

    SPA -->|"HTTP POST (新建/答复/停止)"| API
    SPA <-->|"SSE /api/runs/{id}/events"| API
    API --> VIEW
    API --> SESS
    API -->|"Popen detached"| WRK
    WRK -->|"写入状态/待答复/产物"| VIEW
    SESS -->|"写入 human/responses"| WRK
```

### 文件职责清单

| 文件 | 行数 | 核心职责 |
|---|---:|---|
| `web/__init__.py` | 14 | 汇聚全部模型/搜索密钥环境变量名 `KEY_NAMES` 与 `runtime_config(env_file)` 读取 |
| `web/__main__.py` | 27 | CLI 入口（`python -m moumou.web`，默认 `127.0.0.1:8765`，支持 `--approval-mode auto\|workspace\|manual`） |
| `web/server.py` | 364 | `RunStore`（管理 `runs/web/<hex32>` 与 `catalog.json` 导入历史运行）、安全中间件（Host 白名单防 DNS 重绑定 + `HttpOnly SameSite=Strict` Cookie + 非 GET `Origin` 校验 + 2 MiB 请求上限 + 严格 CSP）、9 个 REST/SSE 接口 |
| `web/view.py` | 288 | 只读读取 `test.json`、`moumou.db?mode=ro`、`task_{1,2}-result.json`、工作区目录树/预览（≤512 KiB）、不可变发布物 SHA-256 校验下载（≤25 MiB）及 `trace.jsonl` / `human-events.jsonl` 增量游标切分 |
| `web/worker.py` | 174 | 脱离终端的后台运行器：清环境变量密钥、每 0.2s 轮询 `.stop` 取消、启动 `Engine`、捕获交付快照并向网页发起人工质量审阅 |
| `web/static/index.html` | 74 | 三栏响应式布局：左侧会话列表与导入、中间对话流/待回复表单/常驻输入框、右侧详情（子代理 / 工作区 / 交付物） |
| `web/static/app.js` | 521 | `EventSource` 断线补齐、活跃操作计时、草稿保留、选项单选/自由多行回复与 1 MiB UTF-8 预检 |
| `web/static/app.css` | 134 | 浅色主题令牌与三档响应式网格（1060 / 790 / 480px） |

---

## 二、终端交互与回放层（`src/moumou/ui/`）

| 文件 | 行数 | 核心职责 |
|---|---:|---|
| `ui/session.py` | 471 | `FileHuman` 文件协议的只读观测器与原子应答器（`codex/browser-ui` 新增 `web=True` 适配 `"web_run"` 类型）；写答复采用“临时文件 → `fsync` → 复核 SHA-256 → `os.link` 原子硬链接防覆盖” |
| `ui/cli.py` | 395 | Rich 终端前端：支持 `--run <DIR>` 挂载文件会话（0.2s 轮询）与内存模式（0.05s 轮询），提供 `/pending /history /answer /approve /reject /quit`（明确禁止 `/steer`） |
| `ui/input.py` | 139 | 可取消异步终端行读取器（POSIX 用 `loop.add_reader`，Windows 用 `msvcrt.kbhit` 50Hz 轮询） |
| `ui/replay.py` | 457 | Rich 时间线与 Span 树渲染器，校验重复冲突 `span_id` 并保留悬空父节点与环 |

---

## 三、Browser UI 现存缺陷与待优化清单（合并主干 & 后续 UI 迭代重点）

### 3.1 严重稳定性与安全缺陷（必须先修）

1. **【线上 300s 超时崩溃根因】`web/worker.py:77-80` + `config.py:61`**
   - `web/worker.py` 直接传入 `timeout_s=profile.timeout_s`（官方 DeepSeek Profile 默认 **300.0s**），与默认节点限时 **300s** 完全重合。一旦出现一次慢响应/断流（如截图 1 中的 `editor:step1` 挂满 `300.004s`），请求还没来得及重试就被节点超时直接杀掉，报“子任务未完成”。
2. **【权限策略漏洞】`web/worker.py:90`**
   - `approval={"git_commit": not bounded, "fs_delete": False}` 把工作区内 `fs_delete` **写死为免审批**，即使显式指定 `--approval-mode manual` 也无法拦截工作区删除（与 `eval/cli.py:831` 不一致）。
3. **【运行时能力与评测主路径严重割裂】`web/worker.py:40-100`**
   - `web/worker.py` **未开启 `background_reflection = True`**（每个子任务结束同步卡 4–5 秒等反思 LLM）；
   - **未开启 `execution_progress_enabled = True`**（重复命令不拦截）；
   - 未接入 `SearchBudgetTool` / `SourceEvidenceStore` / 固定团队多轮连续任务（目前写死单轮 `scenario_1 / task_1`，输入框再次发送会新建完全独立的 run，无法在同一会话内追发 Task 2）；
   - `values[search.key_env]` 在未识别的 `MOUMOU_SEARCH_PROVIDER` 下直接抛 `KeyError`。
4. **【孤儿进程与资源泄漏】`web/server.py:65, 114-159`**
   - `self.processes` 从不清理已退出 `Popen`；无 FastAPI shutdown hook，重启服务端后运行中的 detached worker 变孤儿，前端状态退化为 `last_saved` 且无法停止；`stop()` 仅写 `.stop` 文件，缺少超时后 `SIGTERM/SIGKILL` 兜底。
5. **【非 UTF-8 文件 500 报错】`web/server.py:354`**
   - `raw.decode("utf-8")` 未捕获 `UnicodeDecodeError`，预览含非 UTF-8 字节的文本文件时直接返回 HTTP 500。

### 3.2 性能与前端交互/审美优化点（供后续 UI 迭代）

1. **SSE 永不终止轮询（`server.py:216-245`）**：即使查看的是一份早已结束的历史运行，SSE 仍每 `0.65s` 无限循环重读 `test.json`、打开只读 SQLite 连接、扫描 `human/pending` 并对整个快照执行递归脱敏！终态运行应在推完最终快照后关闭或转低频。
2. **工作区 Tab 抖动与滚动条丢失（`app.js:390, 438-440`）**：任意子任务的 `updated_at` 变化都会触发 `renderDetail()` 销毁 `#file-list` 并重拉 `loadWorkspace()`，导致用户浏览文件时不断跳回顶部。
3. **审批信息展示不全（`app.js:320-328`）**：审批卡片漏掉了 `request.action` 和 `request.action_class`（看不到到底要执行什么命令/动作类型），且隐藏了 `review`/`question` 的 `payload`。
4. **视觉与展示体验打磨空间**：
   - `result.summary` 目前以纯文本展示，**缺少 Markdown 渲染**（长报告可读性差）；
   - 角色中文名映射只覆盖了 7 个场景一/三角色（`app.js:153-156`），缺 `planner / editor / reporter / fact_checker` 等；
   - 错误横幅（`#error`）一旦出现不会随状态恢复自动清除；
   - 首次连接 SSE 直接从 `trace.jsonl` 末尾回退 `192 KiB`（`view.py:17, 232`），长运行早期事件被静默截断，且无“加载更早记录”入口；
   - 侧栏 `FileSession.history()`（`ui/session.py:439-471`）从 0 字节全量扫描最高 256 MiB 的 JSONL 只为取最后 30 条，严重阻塞事件循环。


---

## 四、2026-11-30 Browser UI 桌面工作台升级验收（已落地并合入 `main`）

基于 Anthropic 官方 `frontend-design` 设计规范，上述第 3 节中的核心稳定性、流式可观测性与交互体验问题已全部落地升级并通过真机浏览器端到端验收：

1. **端到端真流式思考、正文与工具卡片**：
   - `adapters/llm.py` 新增 `STREAM_CONTEXT` + 可选 `on_stream_event` 回调；`orchestrator/worker.py` 绑定当前 `task_id/role/request_id/step`；`orchestrator/gate.py` 在 Web 模式下记录精简 `args_preview` 与 `output_preview`；
   - `web/worker.py` 新增节流脱敏写入器 `LiveStreamWriter`（`live-stream.jsonl`），`web/server.py` 在运行态以 `0.25s` SSE 增量推送；前端实时渲染可展开的**「思考过程」折叠条**（折叠态实时滚动最新思考摘要、点击展开全文）、**流式正文卡片**（结束后自动转为 Markdown 排版）与**工具执行卡片**。
2. **活子代理监控与聚焦面板**：
   - `web/view.py` 为每个子代理节点聚合 `llm_calls`、`tool_calls`、`elapsed_s`、`active_tool`、`last_args`、`files_count` 与 `result_summary`；
   - 右侧「子代理」栏按 `Task 1 / Task 2` 分组展示全中文角色名、短 ID、呼吸灯状态、步数/耗时/文件统计与一句话实时动作；展开后支持**「聚焦此代理」**（主视图一键过滤为该代理的专属思考与步骤）、**「查看工作区」**、最近 6 条微动态与二级折叠的原始任务指令。
3. **视觉设计系统、双主题与细腻按钮微动效**：
   - 采用零构建纯原生 HTML/CSS/JS（无 Node/npm），浅色极简工作台（`#ffffff` / `#f6f7f8` / `#0d6e5c` 墨青）+ 右上角一键切换深色模式（`#111317` / `#2dd4a8`）；
   - 所有交互按钮、Tab、侧栏会话、示例卡片均配备克制的弹簧悬停微抬与按压缩放反馈（遵循 `prefers-reduced-motion`），左右侧栏可独立折叠，新增优雅空状态与 `Ctrl / ⌘ + Enter` 发送快捷键。
4. **同会话连续追发 + 富文本与宽屏安全预览 + 稳定性根治**：
   - 新增 `POST /api/runs/{id}/followup`，支持在同一 `web_run` 会话内连续追发 `task_2` / `task_3`（继承工作区与记忆），底部输入区提供「在当前会话继续追发 / 开启全新会话」切换条；
   - 内置零依赖防 XSS Markdown 渲染器；工作区与交付物支持居中宽屏弹窗预览，`.html` 幻灯片通过独立沙盒端点 `/artifact-html` + `/workspace-html`（专属 CSP + `<iframe sandbox="allow-scripts">`）流畅交互演示；
   - 修复工作区 Tab 每 0.65s 抖动重刷、`llm` 开始/结束 Key 错配、错误横幅不自动清除、审批卡片漏 `request.action`、运行标题重名 `"run"` 以及停服孤儿 Worker 进程（FastAPI `lifespan` 清理）。
