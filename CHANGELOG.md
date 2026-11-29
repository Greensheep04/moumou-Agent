# 更新日志

[简体中文](CHANGELOG.md) · [English](CHANGELOG.en.md)

## 2026-11-30 · 最终桌面版发布：Browser Desktop 工作台、全链路提速改造与三场景 6/6 + Final Test 验收

> **相对远端 GitHub `origin/main@c96fab2` 的完整演进汇总**（共推进 20+ 次正式提交）：从零引入并打磨了完整的桌面浏览器工作台 GUI，落地全套底层 P0/P1 提速改造与 R1–R6 工程加固，在同一冻结代码基线下达成 Mid Test **6/6 全通过**，并在浏览器工作台跑通验收 Final Test Task Package 3。

### 一、全新桌面浏览器工作台（Browser Desktop Workbench，`src/moumou/web/`）

1. **端到端实时流式思考 + 单行无边框统一工作轨迹**
   - `adapters/llm.py` 新增 `STREAM_CONTEXT` 与可选 `on_stream_event` 流式回调，`orchestrator/worker.py` 绑定 `task_id / role / request_id / step`，`orchestrator/gate.py` 在 Web 模式下输出精简 `args_preview` 与 `output_preview`；
   - `web/worker.py` 引入节流脱敏写入器 `LiveStreamWriter`（`live-stream.jsonl`），`web/server.py` 在活跃态以 `0.25s` SSE 增量推送、终态自动断开零轮询；
   - 中央对话流将同一轮连续的思考过程（thinking）、工具执行与阶段里程碑彻底合并为**单行无边框工作轨迹（`.work-trail`）**，运行中实时滚动最新动作与计时（`33s ›`），完成后收拢为安静摘要，点击平滑向下展开按时间顺序查看全部思考全文与执行轨迹。
2. **活子代理监控、滑动页签、无抖动工作区与安全宽屏预览**
   - `web/view.py` 为每个子代理聚合 `llm_calls`、`tool_calls`、`elapsed_s`、`active_tool`、`last_args`、`files_count` 与 `result_summary`；
   - 右侧详情面板顶部三页签（`子代理 / 工作区 / 交付物`）配备弹簧滑块指示条；子代理卡片采用 CSS Grid 弹簧向下抽屉，支持微动态、原始指令与**「聚焦此代理」**主视图一键过滤；
   - 修复工作区 Tab 每 `0.65s` 重刷跳顶问题（改为按工作区归属列表 diff）；内置零依赖防 XSS Markdown 渲染器与居中宽屏预览弹窗；新增独立沙盒端点 `/api/runs/{id}/artifact-html` 与 `/workspace-html`（专属 CSP + `<iframe sandbox="allow-scripts">`），流畅交互预览 HTML 幻灯片。
3. **同会话多轮追发与暖色桌面美学打磨**
   - 新增 `POST /api/runs/{id}/followup`，支持在同一 `web_run` 会话内连续追发 `task_2 / task_3`（完整继承工作区文件与团队记忆），底部输入区提供「继续追发 / 开启新会话」切换；
   - 采用 Anthropic `frontend-design` 原则打造零构建原生桌面工作台：暖米色羊皮纸浅色主题（`#FAF8F4` / `#D97757` 赤陶橙）+ 暖浓缩深色主题一键切换、会眨眼的圆角小机器人 Logo、向上弹出式思考强度胶囊选择器（`none / low / high / max`，持久化偏好）与细腻的微动效反馈；
   - FastAPI `lifespan` 停服自动清理后台 Worker 防孤儿进程；修复 `manual` 审批模式 `fs_delete` 策略漏洞、非 UTF-8 预览 500 报错、错误横幅不自清与 `llm` 开始/结束 Key 错配。

### 二、底层全链路提速与并行编排（P0/P1）

- **思考分级与抗抖动流式传输**：官方 `deepseek` Profile 默认 `reasoning_effort="low"` 并保留同轮工具链 `reasoning_content`；全链路 SSE 流式传输配备四层分段超时（建连 `10s`、空闲读 `30s`、单次 attempt `180s`、官方端点 `max_retries=5` + 退避 `1/2/4/6s`），传输错误与 HTTP 200 流内异常/空断流自动重建连接池重试；
- **轮内并发与批量工具**：同轮连续无审批只读/网络工具采用 `asyncio.gather` 并发执行；`read_source` 解除全局锁改为按 URL 去重；`web_search` 复用连接池；裁剪死工具与角色工具集；`apply_patch` 支持 `edits` 批量原子替换、`verify_source_quote` 支持 12 条批量核验、`verify_artifact_quote` 单次读盘批量核验、`tools/execution.py` 改为轻量 stat 指纹；
- **并行 DAG 与提示词收紧**：解除 `qa -> release` 串行枷锁（`dev` 发布后 `qa` 与 `release` 并行以 `deps=[dev]` 执行）；临时日志隔离写入 `.moumou-tmp/`，动态验收产物归入 `acceptance_files`；引导复用已通过的 QA 机器验收证据并注入运行环境事实摘要，根治无 `pip` 试错审批。

### 三、人机协同（HITL）与 R1–R6 沙盒/验收深度加固

- **低摩擦 HITL 与有界返工**：全链路解耦 `ask_human.options` 强校验（CLI / TUI / Web 均支持 `A/B/C` 快捷选项 + 自由文本附加约束）；`FileHuman(retry_invalid=True)` 自动隔离非法回复到 `rejected/` 不再炸死节点；CLI / TUI / Web 统一支持 `revise` 增量局部返工；
- **macOS `sandbox-exec` 与验收契约根治**：精确放行 `private_root -> work` 祖先目录 `file-read-metadata`（修复 Python 3.14 SQLite `SQLITE_CANTOPEN`）；自动注入 `PYTEST_ADDOPTS` 锚定工作区根防越界 `PermissionError`；跨任务未改动文件继承前序 QA 覆盖（`_inherited_qa_covered()`）；`acceptance.py` 计划期拦截非法 `json_key`；`delivery_quality.py` 沿祖先目录逐级解析根相对静态资源；墙钟 `<20%` `budget_wrapup` 与 `<=min(30s,10%)` `submission_only` 软收口。

### 四、文档体系与验证结果

- **双语文档同步**：同步更新中英文 [README](README.md) / [README.en.md](README.en.md)、[更新日志](CHANGELOG.md) / [CHANGELOG.en.md](CHANGELOG.en.md)、[终端与浏览器界面层技术文档](docs/modules/06-ui-and-browser.md) / [英文版](docs/modules/06-ui-and-browser.en.md)、[性能诊断与架构/UI 踩坑复盘](docs/modules/08-performance-and-tech-debt.md) / [英文版](docs/modules/08-performance-and-tech-debt.en.md)、[项目状态](docs/STATUS.md) / [英文版](docs/STATUS.en.md) 及 [复测指引](docs/RETEST-GUIDE.md)。
- **离线框架回归**：`pytest tests -q` **1,851 passed、59 skipped、0 failed**（含 macOS `sandbox-exec` SQLite/`pytest` 与 Web UI 流式/预览/追发全量单测）；`node --check src/moumou/web/static/app.js` 零语法错误；真机浏览器端到端实测 0 控制台错误 / 0 CSP 报错 / 0 失败请求。
- **Mid Test 同版本三场景正式复测（R6，官方 `deepseek-flash`，`reasoning_effort="low"`）**：
  - **6/6 根任务 `DONE`、6/6 机器验收 `true`、6/6 独立黑盒/算术/事实/HTML 质量复核通过**；
  - 场景一纯执行 **12.98 min**（旧 `25.8m`，**-50%**，LLM `130` vs `387` **-66%**）；场景二纯执行 **13.29 min**（旧 `26.9m`，**-51%**，LLM `135` vs `411` **-67%**）；场景三纯执行 **17.59 min**（旧 `18.1m`，LLM `118` vs `351` **-66%**）；
  - 三场景全程 **0 超时、0 HTTP 重试、0 人工工具审批**，总 LLM 调用从 `1,149` 降至 `383`（**-66.7%**），平均前缀缓存命中 **93.6%**。
- **Final Test 实测验收（Task Package 3: Campus Accessibility News Report）**：通过新版桌面浏览器工作台完整运行并独立核查验收——主新闻稿 `491` 词（正文 `447` 词，严控 `400–500`）、社媒摘要 `109` 词（严控 `80–120`）、明确声明 Mock 材料并附完整逐条溯源台账 `source_ledger.md`。

---

## 未发布 · 人答恢复与评测交付

当前版本已编写同任务已答问题恢复、原请求 ID 续接、当次审批反馈、自动 trace 父子与 Agent 元数据、
交付及阶段证据、独立场景任务错误隔离、追加式离线审阅、老师会话分析和只读回放。
新增回归源码尚未执行；当前版本没有新的测试通过或老师六目标成功结论。

中英文入口、架构、接口、上下文与记忆、运行方式、模块职责和交付说明已同步；新增
[交付清单](docs/DELIVERY.md)、[性能报告](docs/PERFORMANCE.md)与[中文指标契约](docs/metrics.zh-CN.md)。
`tests/` 用于代码回归，老师正式题库仍为 `eval/tasks/`，补充十五题单独计算。
`.env.example` 使用课程 HKGAI 示例，不含真实密钥。

14 份已过期的阶段计划、进度和验证记录从当前目录移出，原文仍保留于 Git 历史及本地忽略备份。
唯一 GitHub Actions 工作流删除；自动化测试源码保留，可按明确命令在本地运行。
删除在相应分支提交并推送后才影响该远端分支，不删除既有托管运行历史。

### 已发布 e35e820 的历史基线

已发布版本在原生 Windows / 已激活 Conda nlp 上记录 **905 passed、8 skipped、209.43 秒**，
全 src/tests Ruff 通过。这些属于该版本框架验证，不能证明当前改动已验收，也不是老师六目标成绩。
原角色、目标和验收优先保留，辅助原文私有归档与既有文件交付修复均在该发布历史中；
当前版本进一步同步了通用 builder 与已答信息恢复。失败原记录不因后续修复而删除。

以下日期条目保留当时实现和测量，不代表当前交付状态。

## 2026-10-23 · 角色评审

角色现在可以被模型提议修改，但必须人工批准才生效。

### 新增

**评审触发**：每完成 3 个任务，在一次 run 结束之后问模型一次——有没有哪个角色的描述改一下
会改变结果。放在 run 结束而不是任务之间，避免阻塞正在跑的任务。

**结构化提案**：模型用 `submit_revision` 提交 `role` / `proposed_description` / `reason` /
`evidence`；空角色表示"无需改动"。

**人工审批**：走 `HumanIO.ask(kind="review")`，卡片同时给出当前描述与建议描述。批准则版本 +1，
驳回带意见则意见进入下一轮，最多 3 轮；驳回不带意见直接结束。

**记录**：每次提案与决定写进 `role_revisions` 表与执行日志。

**文档**：《子代理机制》新增"角色演进"一节。

### 验证

- 151 个自动化测试通过（新增 9 个：批准 / 驳回 / 带意见迭代 / 空提案 / 未知角色 / 长度截断 /
  引擎级触发）

## 2026-10-23 · 子代理交接与失败恢复

本次把子代理的"交活"从一段散文改成结构化字段，并让父任务在子任务失败时被唤醒、可以重派。

### 新增

**结构化交接**：子代理调用 `submit_result` 交回 `summary` / `files` / `notes` / `blockers`；
父任务按字段渲染，上限从 800 字符放宽到 3000。直接回一段文字仍然可用，会被包装成 `summary`。

**失败恢复**：子代理 `DEAD` 不再直接带走父任务，父任务被唤醒（最多 2 次）后可以重新派活；
重派的子任务 id 带轮次前缀 `t1.r1.a`，避免与第一轮冲突。

**主代理提示词**：独立的 lead prompt，明确"自己干还是派出去"的判据、子任务目标必须自包含、
验收项只能写六种形式、失败时不要原样甩给人类。规则段追加在角色描述之后，冲突时以后者为准。

**文档**：新增《子代理机制》中英两版。

### 验证

- 142 个自动化测试通过（新增：交接渲染、`submit_result` 端到端、唤醒与轮次前缀）
- 真实 API 跑 `s2_bugfix`：模型确实调用了 `submit_result`，字段完整落库


## 2026-10-22 · 上下文与记忆系统

本次完成上下文与长期记忆：四层上下文组装、按预算触发的三层压缩、结论板，以及会自我淘汰的
经验记忆。

### 新增

**上下文**：策略集中到 `ContextPolicy`（1M 窗口 / 600K 触发 / 256K 目标）；token 估算按官方
比例并自动校准；三层压缩（确定性提取 → 整轮丢弃 → 模型摘要，摘要默认关闭）；开场消息预算
与准入规则。

**记忆**：SQLite 存储 + 字符二元组检索；反思只在失败、有重试或步数超过 8 的任务上触发，产出
结构化的经验条目；打分、衰减、软删除与 30 天后的物理删除；引用回写让评分真正生效。

**结论板**：同角色实例之间的交接信息，作用域精确到「项目:对话:角色」。

### 验证

- 127 个自动化测试通过
- 真实 API 跑通 3 道评测题，完成率 1.0，总成本 0.057 元
- 记忆闭环演示：任务 A 失败写下经验，任务 B 检索到该经验并完成

### 变更

- 中文检索从 FTS5 trigram 改为字符二元组：实测 trigram 对语序敏感、两字查询无法命中
- `Budget.max_tokens` 默认值 200K → 12M；它是防跑飞的护栏，不是账单金额

## 2026-10-21 · 整体初步框架骨架

本次上传完成了项目的整体初步框架骨架。从任务提交、自动拆解、分配给子代理、执行、
验收到交付的完整链路已经打通，可以在此基础上接各自负责的模块。

### 新增

**数据契约**：8 个核心模型、6 个端口协议、任务状态机（8 个状态与合法迁移表）。

**编排核心**：事件驱动调度器（按依赖并行或串行）、自主拆解（模型提交结构化计划，框架做
环检测、角色校验、数量与深度上限）、角色现场生成（先查后建，新建须给出理由）、
审批闸门（高风险动作暂停等待人类）、机器验收（6 种检查，失败自动重试）、崩溃恢复。

**执行与工具**：8 个内置工具；每个 Agent 独立工作区，所有路径做越界检查。

**评测**：题库 YAML 格式、加载器、批量运行器、3 道样例题，可输出完成率与耗时报告。

**文档**：中英文 README、接口说明、架构说明、项目状态、评测说明、常见问题、三份任务书。

### 验证

- 65 个自动化测试通过，其中 3 份是接口契约测试
- 真实 DeepSeek API 连通（模型 `deepseek-flash`）：普通对话、function calling、工具注册
  三项均正常
- 端到端演示跑通，3 个任务全部完成，完成率 1.0

### 待接入

以下模块已预留端口，等待对应负责人实现：

- 执行沙箱（当前为应用层路径检查，Docker 后端待补）
- Git / GitHub 集成
- 联网搜索
- 持久化消息总线
- 命令行界面与审批交互
- 持久化存储与指标报告
- 评测题库补至 15 道
- 消融实验（记忆开关、并行开关）

各模块的负责人、验收方式与进度见 [docs/STATUS.md](docs/STATUS.md)。
