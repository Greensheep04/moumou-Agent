# 07 · 评测框架与固定团队适配器层

> **覆盖模块**：`src/moumou/eval/`（除 `school_stream.py` 外共 32 个文件，12,564 行；含 `school_stream.py` 共 33 个文件、**13,180 行，占全库源码 45.7%**）。

---

## 一、五类子模块全景地图

`src/moumou/eval/` 原本是评测跑批与报告模块，但随着 Mid Test 多轮调试，大量核心运行时策略被直接写进了这里，形成五个庞大的子群：

| 子群 | 代表文件（行数） | 核心职责 |
|---|---|---|
| **A. CLI 与执行入口** | `cli.py` (1256), `cases.py` (122), `workspace.py` (71), `runner.py` (574), `loader.py` (122), `options.py` (95), `worker.py` (234), `isolation.py` (453), `process.py` (298) | 教师连续团队正式 CLI（`python -m moumou --tasks ...`）+ 旧版 YAML fixture 批跑/Windows 进程隔离框架 |
| **B. 固定团队与提示词注入** | `team.py` (1018), `behavior.py` (207) | 4 角色固定身份约束、跨题目录隔离（`StableRoleWorkspace`）、海量系统规则拼装（`TeamContextBuilder`）、猴子补丁接管 `Engine` |
| **C. 交接契约与质量/引文门禁** | `input_handoff.py` (498), `delivery_quality.py` (380), `quote_delivery.py` (330), `quote_handoff.py` (268) | 显式声明输入契约（`--require-declared-inputs`）、根交付链接闭包校验、`CONTENT_QUALITY_RULES`（470 词规则墙）、引文收据绑定 |
| **D. 搜索限额与来源溯源** | `search_budget.py` (365), `source_evidence.py` (413), `source_audit_store.py` (161), `source_seed.py` (119), `research_progress.py` (259) | 共享搜索额度/SQLite 缓存与同源并发去重、内容寻址网页原文库、只读审计视图、重复阅读拦截 |
| **E. 人工账本、报告与消融实验** | `human.py` (411), `review.py` (349), `report.py` (1148), `analysis.py` (692), `replay.py` (363), `session_evidence.py` (363), `telemetry.py` (306), `metrics.py` (294), `artifacts.py` (290), `ablation.py` (555), `freeze.py` (536) | `RecordingLLM` / `FileHuman` / `ConsoleHuman`、防分叉离线人工审阅链、离线重算报告与消融实验框架 |

---

## 二、最核心的架构异味与性能诱因

### 2.1 运行时逻辑大规模泄漏进 `eval/`，导致与 `Engine` 双向纠缠

1. **`eval/team.py:853-899` 猴子补丁了 11 处 `Engine` 内部实现**：直接覆写 `engine.scheduler.serial_roles`、`engine.background_reflection`、`engine.repo.targeted_recovery`、`engine.workspace`、`engine.context`、`engine.runner.context`、`engine.delegation`、`engine.runner.delegation`、`engine.runner.workspace`、`engine.runner.stable_role_imports`、`engine.runner._instance`、`engine.runner.run`；
2. 反向地，核心层 `orchestrator/worker.py` 又反过来探查 `getattr(self.context, "required_delivery_roles", ())`、`booking_rule_topics`、`minimum_specialists` 等只属于 `eval/team.py` 的私有属性；
3. 生产级基础组件（`FileHuman`、`RecordingLLM`、`SchoolStreamClient`、`SearchBudgetTool`、`SourceEvidenceStore`）全放在 `eval/` 下，导致 `web/worker.py`、`ui/replay.py`、`tools/*.py` 全面反向依赖 `eval/`。

### 2.2 “补丁式规则墙”诱发模型的**微步强迫症**（慢跑的隐蔽元凶！）

回顾 `eval/team.py:514-802` 与 `eval/delivery_quality.py:19-55` 可以清晰看到：Mid Test 每次出现内容疏漏（如年份写错、条件概率写反、引文未核对、文件漏声明），当时的处理方式都是**往 system prompt 追加一段严厉警告 + 新增一个核验工具 + 增加一个拦截门禁**：
- `TeamContextBuilder._render()` 叠加了 **280+ 行**框架约束、引文规则、交接契约、收尾规则；
- `CONTENT_QUALITY_RULES` 又叠加了 **470 词**密集防错条款；
- 最终每个角色首轮开场还没干活，就被灌入 **~5,263 tokens 提示词 + ~6,145 tokens 全量工具 Schema = 11,408 tokens**。

这组“高压合规规则墙”遇上默认开启深度思考的 `deepseek-flash`，直接触发了灾难性的行为模式：
- **宁可多跑 50 轮微步检查，也不敢一次干完**：写一份 7 KB 的 `risk_review.md` 竟然跑了 **74 次模型调用**（30 次 `run_python` 反复数词数 + 27 次 `apply_patch` 逐句微调）；写新闻事实核查触发了 **94 次 `verify_source_quote` + 77 次 `read_source` + 18 次 `verify_artifact_quote` + 17 次 `check_delivery`**！
- **Lead 角色不敢信任子代理**：`chief_editor` 在场景二独自消耗 **140 次模型调用（~8 分钟）**，亲手重跑了 25 次 `verify_source_quote`、20 次 `shell` 和 19 次 `run_python`。

### 2.3 `eval/cli.py` 的默认参数陷阱（新特性全默认关闭）

查看 `eval/cli.py:135-261` 可发现：历史开发的几乎所有提速与韧性特性都挂在**默认关闭**的 CLI 开关下——
- `--llm-transport` 默认 `buffered`（不启用 `SchoolStreamClient`）
- `--llm-reasoning-effort` 默认 `None`（不限制隐藏思考 token）
- `--execution-progress` 默认 `False`（不跳过重复命令）
- `--research-progress` 默认 `False`（不压缩来源索引）
- `--llm-transient-http-retries` 默认 `None`（流式 502/503/504 重试关闭）
- `--opening-context-tokens` 默认 `None`（退回 8,000，而非正式复测的 16,000 或 Web 的 96,000）
- 场景收尾阈值 `scenario_closeout_s` 硬编码为 `min(1500, scenario_timeout)`：如果为了提速把 `--scenario-timeout` 调成 900s–1200s，收尾窗口会直接坍缩为 0！

### 2.4 其他具体性能与维护债

1. **`RecordingLLM` 同步双次 JSON 序列化（`eval/human.py:35-67`）**：每条 LLM 请求/响应都执行 `json.dumps -> 正则脱敏 -> json.loads -> json.dumps` 后同步打开/写/关闭 66 MB 的 `dialogue.jsonl`，并在每次 `chat()` 上重复调用 `inspect.signature()`；
2. **`FileHuman` 非原子写入 + 0.2s 轮询（`eval/human.py:164, 213, 245, 272`）**：`pending/` 和 `consumed/` 使用非原子 `write_text()`，正是它制造了历史上的半写读竞态，迫使 `ui/session.py` 写了几百行重试防御代码；
3. **`SearchBudgetTool` O(N²) 全量重写日志（`eval/search_budget.py:125-129`）**：每次搜索事件都把整份 `search-events.jsonl` 原子重写一遍；
4. **双轨评测遗产与代码重复**：旧版 11 个 YAML/消融模块（含已退役 CLI 的 `ablation.py`）与新版教师连续团队并存，迫使 `report.py`（1,148 行）与 `analysis.py`（692 行）维护两套逻辑；严格 JSON 解析、路径守卫、脱敏函数在 `eval/`、`ui/`、`web/` 中重复实现了 6–10 份；
5. **硬编码过拟合场景一（`eval/team.py:589-611, 858-860`）**：直接针对 `scenario.id == "scenario_1"` 注入会议室预约主题与 `dev/qa` 角色规则，对未知 Final Test 毫无帮助且增加脆弱性。
