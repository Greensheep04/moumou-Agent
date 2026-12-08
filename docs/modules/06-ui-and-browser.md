# 06 · 终端交互与桌面浏览器工作台（Browser Desktop Workbench）

[简体中文](06-ui-and-browser.md) · [English](06-ui-and-browser.en.md)

> **覆盖模块**：`src/moumou/web/`（8 个文件，6,476 行，已完整合入 `main`）、`src/moumou/ui/`（5 个文件，1,496 行）。

---

## 一、Browser Desktop 工作台架构总览（`src/moumou/web/`）

Moumou 桌面浏览器工作台采用 **FastAPI + Uvicorn + SSE + 零构建原生 HTML/CSS/JS SPA**（无 Node/npm 构建依赖），运行在本地回环地址 `127.0.0.1`，并以独立后台子进程托管 `Engine` 执行，刷新页面或重开标签后可无损重连、不会中断正在执行的任务：

```mermaid
flowchart LR
    SPA["原生三栏桌面工作台<br/>(index.html / app.css / app.js)"]
    API["FastAPI 服务 (server.py)<br/>127.0.0.1:8765 · lifespan 进程管理<br/>Host白名单 + Cookie + Origin + CSP"]
    VIEW["只读视图投影 (view.py)<br/>test.json / moumou.db(ro)<br/>trace.jsonl / live-stream.jsonl"]
    SESS["FileSession (ui/session.py)<br/>SHA-256 防竞态 + os.link 原子提交"]
    WRK["后台运行子进程 (web/worker.py)<br/>Engine + FileHuman + LiveStreamWriter"]

    SPA -->|"POST 新建 / 追发 / 答复 / 停止"| API
    SPA <-->|"SSE 0.25s 增量流 /events"| API
    SPA -->|"GET 宽屏预览 / 沙盒 HTML"| API
    API --> VIEW
    API --> SESS
    API -->|"Popen detached + lifespan 清理"| WRK
    WRK -->|"写入状态 / 流式思考 / 产物"| VIEW
    SESS -->|"原子写入 human/responses"| WRK
```

### 核心文件与职责清单

| 文件 | 行数 | 核心职责 |
|---|---:|---|
| `web/__init__.py` | 222 | 设定 Web 默认配置 `WEB_DEFAULT_PROFILE = "deepseek"`、汇总可管理公私配置键，提供 `runtime_config`、`mask_secret` 脱敏、`resolve_effective_public_settings` 与 `0600` 权限原子写入 `.env` 的 `write_env_updates` |
| `web/__main__.py` | 27 | CLI 入口（`python -m moumou.web`，默认 `127.0.0.1:8765`，支持 `--approval-mode auto\|workspace\|manual`） |
| `web/server.py` | 755 | `RunStore`（管理 `runs/web/<hex32>`、`catalog.json` 导入历史与动态秘密词集合 `_seen_secrets`）、FastAPI `lifespan` 清理 Worker、安全中间件（Host 白名单 + `HttpOnly SameSite=Strict` Cookie + 非 GET `Origin` 校验 + 2 MiB 上限 + 严格 CSP），以及 REST / SSE / 设置与密钥接口（`GET/PUT /api/settings`、`DELETE /api/settings/keys/{key_name}`、`POST /api/settings/test`）与 `POST /api/runs` 缺密钥预检 |
| `web/view.py` | 537 | 只读聚合 `test.json`、`moumou.db?mode=ro`、多轮 `task_{1,2,...}-result.json`、`trace.jsonl` 与 `live-stream.jsonl`；计算每子代理 `llm_calls / tool_calls / elapsed_s / active_tool / files_count`；安全目录预览与 SHA-256 不可变发布物下载（≤25 MiB） |
| `web/worker.py` | 356 | 后台任务执行器：清理环境变量密钥、`auto` / 未指定强度时回落到 `WEB_DEFAULT_PROFILE` 默认强度，开启 `targeted_recovery=True`、`background_reflection` 与 `execution_progress`；支持 `--phase task_N` 同会话追发、节流脱敏 `LiveStreamWriter`、遵循 `manual` 模式 `fs_delete` 审批、每 `0.2s` 监听 `.stop` 并触发人工交付审阅与有界 `revise` 返工 |
| `web/static/index.html` | 504 | 磨砂浮岛三栏桌面布局：可追踪鼠标与点击眨眼的小机器人（`#brand-robot`）、左侧任务 rail（含设置入口）、中央对话与阅读进度条、`auto` 默认思考强度选择器、首次使用配置引导、右侧三页签详情面板、居中宽屏预览弹窗与「设置与桌面配置」三页签弹窗 |
| `web/static/app.js` | 2,659 | `EventSource` 断线补齐与终态自动断连、单行无边框 `.work-trail` 与实时计时、10 色顺序子代理卡片、纯桌面交互（悬停置顶/归档 + 5 秒 Undo Toast、磁吸主按钮、Cursor 背光、机器人盯鼠标/眨眼）、设置页密钥脱敏绑定与连通性测试、`auto` 默认值管理与遗留运行态清理 |
| `web/static/app.css` | 1,416 | 「瑞士瓷白 + 磨砂浮岛」浅色主题（`#F4F5F7`）与「纯黑曜石」深色主题（`#050608`）、10 色 `[data-role-idx="0".."9"]` 角色色盘与思考强度色盘（含 `[data-effort="auto"]`）、全局 `[hidden] { display: none !important; }`、悬停操作栏与响应式断点 |

---

## 二、核心交互与安全设计亮点

1. **端到端实时流式思考 + 单行无边框统一工作轨迹（`.work-trail`）**
   - `adapters/llm.py` 通过 `ContextVar`（`STREAM_CONTEXT`）注入当前 `task_id / role / request_id / step` 并回调 `on_stream_event`；`web/worker.py` 经 `LiveStreamWriter` 节流脱敏落盘至 `live-stream.jsonl`，`web/server.py` 活跃态以 `0.25s` 推送至前端，终态会话自动关闭连接零后台轮询；
   - 前端将同一轮连续的模型思考（thinking）、工具调用与阶段里程碑完全合并为**一条极简无边框状态行**（运行中实时滚动最新动作与动态秒表 `33s ›`，完成后静默收拢为摘要）；点击后平滑向下展开，仅以极细左侧竖线串起完整时间线、思考全文与工具输入/输出预览，避免多卡片边框造成视觉噪音。
2. **活子代理监控、滑动页签与一键聚焦**
   - 右侧面板顶部 `子代理 / 工作区 / 交付物` 配备弹性滑块指示条；
   - 子代理卡片实时展示中文角色名、状态呼吸灯、思考/工具/耗时/文件统计与一句话动态；点击卡片触发 CSS Grid 弹簧抽屉，提供微动态、原始指令折叠区、**「聚焦此代理」**（将中央时间线一键过滤为该代理专属轨迹）与工作区直达。
3. **同会话多轮连续追发（Multi-Phase Follow-Up）**
   - `POST /api/runs/{id}/followup` 自动递增 `task_2 / task_3` 并在当前 `web_run` 目录内续跑，完整继承工作区文件、已发布版本与角色记忆；底部输入区自动切换「在当前会话继续追发 / 开启全新会话」模式条。
4. **安全隔离的宽屏文件与 HTML 幻灯片预览**
   - 所有文本/代码/Markdown 文件均通过零依赖防 XSS 渲染器在居中宽屏弹窗内预览；
   - `.html` 幻灯片通过独立只读端点 `/api/runs/{id}/artifact-html` 与 `/workspace-html` 返回（携带专属 CSP `default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; img-src data:; font-src data:; frame-ancestors 'self'`），并挂载于 `<iframe sandbox="allow-scripts">`，在严格隔绝外部网络与父页面访问的前提下保留完整交互切页能力。
5. **v2.2 桌面视觉体系、纯桌面交互与开箱即用配置**
   - **双主题与 10 色子代理配色**：浅色采用「瑞士瓷白 + 磨砂三浮岛」（`#F4F5F7`），深色采用「纯黑曜石」（`#050608`）；移除固定四色图例，扩展为 10 色顺序子代理色盘（`data-role-idx="0".."9"` 超过 10 个按 `% 10` 循环）。
   - **纯桌面微交互与思考强度默认 `自动`**：移除触屏式滑动/拖拽手势，任务置顶与归档改为悬停按钮 + 5 秒 `⌘Z` 撤销提示条；配备 Cursor 随动背光、磁吸主按钮、2.5px 实时阅读进度条，以及支持鼠标追踪与点击概率眨眼的 `#brand-robot`；思考强度选择器默认设为 `自动`（前端传 `null`，由后端按配置走 DeepSeek `none` 极速并在恢复/错误轮次升档 `low`），同时支持 `关闭 / 轻度 / 深度 / 最强`。
   - **内置设置弹窗与本地密钥安全管理**：提供 `GET /api/settings`、`PUT /api/settings`、`DELETE /api/settings/keys/{key_name}` 与 `POST /api/settings/test`；默认使用 DeepSeek 官方平台（`WEB_DEFAULT_PROFILE = "deepseek"`），备选 HKGAI 课程网关；自动检测本地 `.env` 与系统环境变量已有密钥并以 `mask_secret`（如 `sk-••••XXXX`）脱敏回显，写入 `.env` 时原子替换并强制 `0600` 权限，同时动态加入 `RunStore._seen_secrets` 全链路脱敏并在 `POST /api/runs` 缺密钥时拦截返回 `missing_api_key`。
6. **v2.2 桌面端执行提速与稳定性对齐**
   - `web/worker.py` 对齐 CLI 评测引擎策略：启用 `engine.repo.targeted_recovery = True`（支持单项小错 1 轮原地 `LocalAcceptanceRepair`、预算收尾提醒，避免连坐中止兄弟子任务）；
   - `orchestrator/worker.py` 新增 `_detect_turn_cycle` 检测 1～3 步周期工具死循环（第 2 轮重复即触发 `low` 升档与纠偏引导，第 3 轮硬熔断返回 `repeating_tool_cycle`），并将 `low` 升档条件扩展到所有 `retries > 0` 与所有根节点错误/阻塞唤醒（`wakeups > 0`）；
   - `ExecutionProgress` 在 `write_file` 覆写前后 SHA-256 完全一致时保留执行去重缓存，防止无变化重写入抹掉缓存导致反复空跑；
   - `Delegation._materialise_roles` 为包含 `command / pytest` 验收且工具列表受限的新角色自动补齐 `run_python`，同时 `_preflight_submission` 在 `targeted_recovery` 下拦截遗漏声明验收目标文件的子任务提交。

---

## 三、终端交互与回放层（`src/moumou/ui/`）

| 文件 | 行数 | 核心职责 |
|---|---:|---|
| `ui/session.py` | 472 | `FileHuman` 文件协议只读观测器与原子应答器（适配 `web_run` 与正式 CLI 会话）；写答复采用“临时文件 → `fsync` → 复核 SHA-256 → `os.link` 原子硬链接防覆盖” |
| `ui/cli.py` | 405 | Rich 终端前端：支持 `--run <DIR>` 挂接文件会话（`0.2s` 轮询）与内存模式（`0.05s` 轮询），提供 `/pending /history /answer /approve /revise /reject /quit` |
| `ui/input.py` | 139 | 可取消异步终端行读取器（POSIX 使用 `loop.add_reader`，Windows 使用 `msvcrt.kbhit` 50Hz 轮询） |
| `ui/replay.py` | 457 | Rich 时间线与 Span 树渲染器，校验重复冲突 `span_id` 并保留悬空父节点与环 |

---

## 四、早期基线缺陷的闭环修复清单

相对早期原型 `codex/browser-ui@a998108`，以下全部历史缺陷已在 `main` 完成根治并通过 `tests/test_web_ui_upgrade.py` 与真机浏览器端到端验收：

- ✅ 300s 超时与节点预算重合 → 已接入四层分段超时（10s/30s/180s/5 次重试）与墙钟软收口；
- ✅ `manual` 审批模式 `fs_delete` 被写死放行 → 已严格按 `--approval-mode` 生效；
- ✅ 停服遗留孤儿 Worker 进程 → 已接入 FastAPI `lifespan` 优雅停服清理；
- ✅ 终态会话 SSE 每 `0.65s` 无限轮询 → 终态推完快照即自动断开连接；
- ✅ 工作区 Tab 每 `0.65s` 闪烁跳顶 → 改为按工作区归属列表 diff 渲染，零抖动；
- ✅ 非 UTF-8 文件预览 HTTP 500、错误横幅不自清、`llm` 开始/结束 Key 错配、审批卡片缺失 `action/action_class`、运行标题重名 `"run"`、`pending` 徽章未汉化、碎片化思考/步骤卡片 → 均已彻底修复。
