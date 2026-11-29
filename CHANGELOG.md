# 更新日志

[简体中文](CHANGELOG.md) · [English](CHANGELOG.en.md)

## 2026-11-30 · Browser UI 基线整合、全链路提速改造与三场景 6/6 正式复测验收

本版本将浏览器交互界面（`codex/browser-ui@a998108`）安全合入主干，完整保留全部离线回归测试与 `eval/tasks/` 题库，并落地全套 **P0/P1 提速改造 + R1–R6 深度稳定性加固**，在同一冻结代码基线下完成 Mid Test 三场景 **6/6 全通过**。

### 核心新增与变更

1. **Browser UI 安全整合与运行时对齐**
   - 接入 FastAPI + SSE 浏览器控制台（`src/moumou/web/`），新增底部「思考强度」选择器（默认 `low`，支持 `none`/`low`/`high`/`max` 并持久化偏好），时间线卡片展示人工决策标签，支持 `revise` 有界返工（最多 2 轮）；
   - `web/worker.py` 对齐开启 `background_reflection=True` 与 `execution_progress_enabled=True`，修复 `manual` 审批模式下 `fs_delete` 被静默放行的策略漏洞，并让终态会话自动停止 SSE 高频轮询。
2. **P0/P1 全链路提速与编排效率优化**
   - **思考分级与流式传输**：官方 `deepseek` Profile 默认 `reasoning_effort="low"` 并保留同轮工具链 `reasoning_content`；默认启用 SSE 流式传输，单次 attempt `180s` 超时纳入重试，空闲读超时 `30s`、建连超时 `10s`、官方端点 `max_retries=5`（退避 `1/2/4/6s`），传输错误与 HTTP 200 流内异常/空断流自动销毁重建连接池重试；
   - **轮内并发与批量工具**：同轮连续无审批只读/网络工具采用 `asyncio.gather` 并发执行；`read_source` 解除全局锁改为按 URL 去重；`web_search` 复用连接池并在收尾关闭；剔除死工具并按角色裁剪工具集；`apply_patch` 支持 `edits` 批量原子替换、`verify_source_quote` 支持 12 条批量校验、`verify_artifact_quote` 批量只读文件一次、`tools/execution.py` 改为轻量 stat 指纹；
   - **精简并行编排与防自拒提示词**：解除 `qa -> release` 串行枷锁（`dev` 发布后 `qa` 与 `release` 并行以 `deps=[dev]` 执行，`release` 仅发布 `.md`/`.txt` 文档与启动核验）；约束临时服务/测试日志写入 `.moumou-tmp/` 或 `tempfile.gettempdir()`，动态验收输出放入 `acceptance_files`；引导快测试、单版本单次全量 `pytest` 且 `lead`/`release` 复用已通过的 QA 机器验收证据；注入运行环境事实摘要根治无 `pip` 试错审批。
3. **人机交互（HITL）体验与有界增量返工**
   - 全链路解耦 `ask_human.options` 强校验（`eval/human.py`、`ui/session.py`、`human_history.py`、`agents/human.py`、`web/static/app.js`、`tools/builtin.py`），CLI/文件/TUI 均支持 `A/B/C` 字母自动展开 + 自由文本附加约束；
   - `FileHuman(retry_invalid=True)` 自动隔离非法回复到 `rejected/` 并写错误提示，保持 `pending/` 活跃不再炸死节点；
   - CLI（`--review-revisions 1`）、TUI（`/revise`）与 Web 端统一支持 `revise` 增量局部返工（返工轮次临时放宽 `minimum_specialists` 与 `required_delivery_roles`，归档旧快照且不再误计 `phase_clock` 人工等待）。
4. **R1–R6 实测暴露的深层沙盒与验收根因修复**
   - **macOS `sandbox-exec` 两大根治**：① 对 `private_root -> work` 精确祖先目录放行 `file-read-metadata`，解决 Anaconda Python 3.14 SQLite `SQLITE_CANTOPEN`；② 自动注入 `PYTEST_ADDOPTS="-c .tool-tmp/pytest.ini --rootdir=."`（或 `--rootdir=.`），解决 `pytest` 向上查找宿主机 `pyproject.toml` 触发 `PermissionError`；
   - **跨任务与验收契约加固**：跨任务未改动产品文件自动继承前序根任务 QA 验收覆盖（`worker.py` `_inherited_qa_covered()`）；`acceptance.py` 计划期拦截非法 `json_key` 冒号与路径穿越；`delivery_quality.py` 沿祖先目录逐级解析根相对静态资源（同时兼容 `/styles.css` 与 `/static/styles.css`）；`worker.py` 新增墙钟 `<20%` `budget_wrapup` 与 `<=min(30s,10%)` `submission_only` 软收口机制。
5. **文档体系更新**
   - 新增模块化源码与架构剖析文档 `docs/modules/01–08` 及复测手册 [docs/RETEST-GUIDE.md](docs/RETEST-GUIDE.md)；在 [docs/modules/08-performance-and-tech-debt.md](docs/modules/08-performance-and-tech-debt.md) 补充 R1–R6 宏观架构演进与踩坑复盘。

### 验证结果

- **离线框架回归**：`pytest tests -q` **1,848 passed、59 skipped、0 failed**（含真实 macOS `sandbox-exec` SQLite 与 `pytest` 隔离回归测试）。
- **Mid Test 同版本三场景正式复测（R6，官方 `deepseek-flash`，`reasoning_effort="low"`）**：
  - **6/6 根任务 `DONE`、6/6 机器验收 `true`、6/6 独立黑盒/算术/事实/HTML 质量复核通过**；
  - 场景一纯执行 **12.98 min**（T1 `5.44m` + T2 `7.54m`，旧基准 `25.8m`，**快 50%**），LLM 调用 **130 次**（旧 `387`，**-66%**）；
  - 场景二纯执行 **13.29 min**（T1 `6.50m` + T2 `6.79m`，旧基准 `26.9m`，**快 51%**），LLM 调用 **135 次**（旧 `411`，**-67%**）；
  - 场景三纯执行 **17.59 min**（T1 `5.24m` + T2 `12.35m` 含 1 次局部恢复，旧基准 `18.1m`），LLM 调用 **118 次**（旧 `351`，**-66%**）；
  - 三场景全程 **0 超时、0 HTTP 重试、0 人工工具审批**，平均前缀缓存命中率 **93.6%**。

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
