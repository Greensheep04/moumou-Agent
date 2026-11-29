# 06 · 终端交互与桌面浏览器工作台（Browser Desktop Workbench）

[简体中文](06-ui-and-browser.md) · [English](06-ui-and-browser.en.md)

> **覆盖模块**：`src/moumou/web/`（8 个文件，4,639 行，已完整合入 `main`）、`src/moumou/ui/`（5 个文件，1,485 行）。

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
| `web/__init__.py` | 14 | 汇总模型/搜索环境变量名 `KEY_NAMES` 与 `runtime_config(env_file)` 读取 |
| `web/__main__.py` | 27 | CLI 入口（`python -m moumou.web`，默认 `127.0.0.1:8765`，支持 `--approval-mode auto\|workspace\|manual`） |
| `web/server.py` | 563 | `RunStore`（管理 `runs/web/<hex32>` 与 `catalog.json` 导入历史）、FastAPI `lifespan` 停服自动清理 Worker、安全中间件（Host 白名单 + `HttpOnly SameSite=Strict` Cookie + 非 GET `Origin` 校验 + 2 MiB 请求上限 + 严格 CSP）、12 个 REST / SSE / 沙盒预览端点（含 `POST /followup`、`/artifact-preview`、`/artifact-html`、`/workspace-html`） |
| `web/view.py` | 537 | 只读聚合 `test.json`、`moumou.db?mode=ro`、多轮 `task_{1,2,...}-result.json`、`trace.jsonl` 与 `live-stream.jsonl`；计算每子代理 `llm_calls / tool_calls / elapsed_s / active_tool / files_count`；安全目录预览与 SHA-256 不可变发布物下载（≤25 MiB） |
| `web/worker.py` | 350 | 后台任务执行器：清理环境变量密钥、支持 `--phase task_N` 同会话连续追发、节流脱敏 `LiveStreamWriter`（写入 `live-stream.jsonl`）、开启 `background_reflection` 与 `execution_progress`、遵循 `manual` 模式 `fs_delete` 审批、每 `0.2s` 监听 `.stop` 并触发人工交付审阅与有界 `revise` 返工 |
| `web/static/index.html` | 225 | 三栏可折叠桌面布局：会眨眼小机器人 Logo、左侧会话与导入栏、中央对话与底部向上弹出思考强度选择器、右侧三页签滑块详情面板、居中宽屏预览弹窗 |
| `web/static/app.js` | 1,704 | `EventSource` 断线补齐与终态自动断连、单行无边框统一工作轨迹（`.work-trail`）与实时计时、活子代理弹簧抽屉与聚焦过滤、零抖动工作区浏览器、防 XSS Markdown 渲染、沙盒 iframe 幻灯片预览与同会话追发切换 |
| `web/static/app.css` | 1,219 | 暖米色羊皮纸浅色（`#FAF8F4` / `#D97757` 赤陶橙）+ 暖浓缩深色双主题令牌、弹簧微动效（尊重 `prefers-reduced-motion`）、CSS Grid 抽屉过渡与响应式断点 |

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
5. **审美体系与触感细节**
   - 遵循 Anthropic `frontend-design` 原则，采用暖米色羊皮纸底色 + 赤陶橙主强调色（及配套暖浓缩深色模式）；
   - 包含会眨眼的圆角小机器人头像 Logo、底部向上弹出的思考强度胶囊菜单（`none / low / high / max` + 说明）、以及全站一致的悬停微抬与按压缩放反馈。

---

## 三、终端交互与回放层（`src/moumou/ui/`）

| 文件 | 行数 | 核心职责 |
|---|---:|---|
| `ui/session.py` | 471 | `FileHuman` 文件协议只读观测器与原子应答器（适配 `web_run` 与正式 CLI 会话）；写答复采用“临时文件 → `fsync` → 复核 SHA-256 → `os.link` 原子硬链接防覆盖” |
| `ui/cli.py` | 395 | Rich 终端前端：支持 `--run <DIR>` 挂接文件会话（`0.2s` 轮询）与内存模式（`0.05s` 轮询），提供 `/pending /history /answer /approve /revise /reject /quit` |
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
