# 08 · 性能慢跑深度诊断、历史踩坑独立复盘与提速路线图

> **核心问题**：使用同一个官方模型 `deepseek-flash` 完成教师 Mid Test，外部对照组单任务约 **3–5 分钟**、单场景（2 题）约 **10 分钟**；而本项目三场景最终复测耗时 **20.5–34.6 分钟**（剔除人工等待后纯执行仍需 **18.1–26.9 分钟**），约为对手的 **2–3 倍**。
> **基准数据源**：`runs/moumou-mid-test-20261122/runs/retest/` 下三次官方通过运行（`scenario-1-lead-policy-20261124-212813`、`scenario-2-time-policy-20261124-152617`、`scenario-3-20261124-163156`）与 `runs/browser-ui-verification/app-runs/`。

---

## 一、宏观视角：同模型下 Agent 架构运行缓慢的 8 大通用诱因

跳出本项目细节，作为一个外部开发者审视任意基于同一 LLM 的多 Agent 系统，造成墙钟耗时高出 2–3 倍以上的通用根因共有 8 类，按乘法放大效应可分为 **“总调用量 × 单次耗时 ÷ 有效并行度 + 外围阻塞”**：

| 维度 | 通用诱因 | 典型放大机制 |
|---|---|---|
| **1. 思考/输出冗余** | **未控推理模式 / 隐藏 CoT 爆炸** | 混合思考模型默认在每一次简单工具调用前输出数百至数千隐藏推理 token，且若框架丢弃 `reasoning_content`，模型会在相邻工具步之间反复重想 |
| **2. 轮次爆炸** | **微步强迫症（Round-Trip Explosion）** | 过重的防御性提示词与细碎核验流程，诱导模型把一次写入拆成“写→数词→改一句→再数词→再校验”几十轮；每多一轮就多吃一次 RTT + Prefill + 思考 |
| **3. 轮内串行** | **单轮单工具 + 轮内工具顺序执行** | 模型习惯每轮只发 1 个工具调用，且即便发了多个独立工具，执行器仍用 `for` 循环串行 `await` |
| **4. 拓扑串行** | **多 Agent 瀑布化 + 协调者过度下场** | 名义上是多 Agent 并发池，实际 DAG 排成 4–5 级纯串行链，且 Lead 角色亲自重查/重做子代理已验收的工作 |
| **5. 协议税** | **框架自建官僚工具链** | 引入大量非业务必须的预检/冻结/逐条引文/审计工具，每个环节都在消耗 LLM 轮次与首轮巨大的 Tool Schema Token |
| **6. 传输与超时** | **非流式阻塞 + 超长超时/无重试** | Buffered HTTP 无法做首字/空闲卡死检测，一旦偶发挂流只能硬等到超时上限才失败，甚至直接耗光节点预算 |
| **7. 局部 I/O 阻塞** | **事件循环同步重操作与全局锁** | 同步磁盘 fsync、每次工具调用全目录哈希、全局锁包住网络 I/O、同步反思阻塞下游调度 |
| **8. 人工交互摩擦** | **过度审批与环境不可知试错** | 沙箱未覆盖常规本地动作，或模型不知环境缺 `pip` 而反复撞墙触发多次人工审批等待 |

---

## 二、本项目实证排查：三场景复测精确耗时解剖

通过离线脚本对三次正式复测的 `trace.jsonl` 与 `dialogue.jsonl` 做全量还原，**上述 8 大诱因中有 6 项在本项目中获得了铁证级实证命中**：

### 2.1 三场景核心性能指标总表

| 指标 | 场景一（软件） | 场景二（新闻） | 场景三（基金） | 诊断信号 |
|---|---:|---:|---:|---|
| 会话墙钟总耗时 | **34.6 min** (2,076s) | **30.5 min** (1,832s) | **20.5 min** (1,231s) | 对比目标（~10 min）慢 2–3.5 倍 |
| 计入预算纯执行时间 | **25.8 min** (1,547s) | **26.9 min** (1,611s) | **18.1 min** (1,086s) | **剔除人工后依然很慢！** |
| 人工等待时间（含审阅） | 529 s（8.8 min） | 220 s（3.7 min） | 145 s（2.4 min） | 场景一含 6 次 `pip` 审批（255s） |
| **LLM 调用总次数** | **387 次**（含反思 395） | **411 次**（含反思 419） | **351 次**（含反思 359） | **极度偏高（应压至 80–130 次）** |
| **LLM 耗时总和 / 并集墙钟** | 1,704.3s / **1,486.8s** | 1,723.0s / **1,548.7s** | 1,511.7s / **1,046.0s** | **LLM 占纯执行时间 85%–96%！** |
| **工具执行耗时总和 / 并集** | 53.9s / 53.7s | 71.1s / 67.6s | 278.9s / **245.3s** | 仅场景三搜索/读源 I/O 显著 |
| **任务有效并行度** | **1.12x**（极差） | **1.11x**（极差） | **1.63x**（中等） | 场景三靠 3 路并行快了 10 分钟 |
| 单次 LLM 延迟（P50 / Mean / P95 / Max） | 2.69s / 4.39s / 13.7s / 47.0s | 2.73s / 4.21s / 10.8s / 49.0s | 2.53s / 4.31s / 11.7s / 65.9s | 单次吞吐 160–180 tok/s，**模型不慢** |
| **总输出 token / 隐藏推理占比** | 312k / **~45.2%** | 283k / **~54.7%** | 274k / **~47.3%** | **一半输出时间烧在隐形思考！** |
| **单轮仅 1 个工具调用占比** | **91.6%**（362/395） | **76.8%**（322/419） | **80.8%**（290/359） | 几乎不做同轮并发批调用 |
| 前缀缓存命中率 | 96.70% | 96.09% | 96.08% | **已优秀，非慢跑主因** |

> [!IMPORTANT]
> **一针见血的定量结论**：`deepseek-flash` 的实际吐字速度高达 **160–180 tok/s**，前缀缓存命中率高达 **96%+**，本地代码工具平均每次只耗时 **0.05–0.22 秒**。真正拖垮速度的**不是模型算力慢，也不是工具执行慢**，而是架构与提示词把两个简单任务放大成了 **351–411 次串行 LLM 往返 × 每次 4.3 秒（其中一半是隐形思考）**！

### 2.2 五大实证根因排序（按墙钟耗时贡献度）

#### 根因 1（占比 ~35%–45%）：极端“微步强迫症” + 框架协议税 → 轮次爆炸（351–411 次/场景）
- **实测证据**：
  - `run_python` 在三个场景被调用 **170 / 168 / 148 次**，绝大多数是 0.05s 的微型脚本：
    - 场景三 `t1.risk` 仅写一份 **7 KB Markdown**，消耗 **74 次 LLM 调用（195s）**（30 次 `run_python` 反复 `print(len(t.split()))` + 27 次 `apply_patch` 逐句改）；
    - 场景三 `t1.marketing` 写一份 6.8 KB Markdown，消耗 **70 次 LLM 调用（273s）**（49 次 `run_python` 逐句 `subs` 替换）+ `t1.marketing_fix` 再花 26 次（111s）；
    - 场景二 `t2.editor` 消耗 **60 次 LLM 调用（277s）**（48 次 `run_python` 切片检查引号/字数）；
    - 场景一 `t2.release_docs` 写发布文档消耗 **55 次 LLM 调用（231s）**（44 次 `run_python`）。
  - 场景二叠加 **224 次框架溯源/核验工具调用**：`verify_source_quote`（94 次）+ `read_source`（77 次）+ `verify_artifact_quote`（18 次）+ `check_delivery`（17 次）+ `source_history`（10 次）+ `source_access_audit`（8 次）。
- **代码根因**：`eval/team.py`（280 行规则）+ `eval/delivery_quality.py`（470 词规则）+ `worker.py` 冻结/收据门禁制造了高压防错焦虑；同时工具层缺少复合工具（如一次批量 patch、读文件自动附带字数/行号/SHA-256），且全量 18–23 个工具（6,145 tokens Schema）无差别广播给所有角色。

#### 根因 2（占比 ~25%–35%）：`deepseek-flash` 全程盲开隐藏思考 + 丢弃 `reasoning_content`
- **实测证据**：三场景分别消耗 **~141k / ~155k / ~130k 隐藏推理 token（占总输出 45.2%–54.7%）**；单次 246 字符 `shell` 调用耗时 34.0s（6,952 output tokens）。
- **代码根因**：`adapters/llm.py` 未传思考开关，且 `_parse()` 直接丢弃 `reasoning_content`（破坏 Interleaved Thinking 连续性）；`eval/school_stream.py` 虽有 `reasoning_effort="none"`，但默认关闭未用。

#### 根因 3（占比 ~20%–30%）：多 Agent 高度串行（1.11x–1.15x）+ Lead 过度下场（5.7–8 分钟）
- **实测证据**：
  - 场景一 Task 1：`lead (74s) -> dev (520s) -> qa (188s) -> release (243s) -> lead (106s)` 全程四段纯串行，1,653.6s 仅 1 个节点活跃；
  - 场景二 Task 1：`chief_editor (211s) -> reporter (226s) -> fact_checker (102s) -> editor (271s) -> chief_editor (189s)` 五段纯串行；
  - Lead 独吞巨量轮次：场景一 Lead **89 次（341s LLM）**、场景二 Chief Editor **140 次（474s LLM）**、场景三 Fund Manager **68 次（433s LLM）**。
- **代码根因**：规划阶段未强制拆出可并行分支（如 `dev` 写代码时 `qa` 同步写验收测试脚手架、`release` 同步写框架文档；新闻组 `reporter` 与 `fact_checker` 同步按提纲分头检索）；验收阶段 Lead 虽然已拿到框架级机器验收证据（`CLOSING_HANDOFF`），但 `PLANNER_PROMPT` 第 4 条 *"verify the whole thing yourself. A child saying 'done' is not proof"* 与高压规则仍诱使其重跑数十轮全量复查。

#### 根因 4（占比 ~5%–15%）：单轮多工具串行 + 网络抓取全局锁 + 环境无 `pip` 试错
- `worker.py:618` 对同轮 `response.tool_calls` 逐一串行 `await`；
- `tools/source.py:335` 全局 `self._lock` 包住 15s HTTP 请求，阻塞跨 Agent 并行读源；
- 场景三 `web_search`（43 次 203s）+ `read_source`（64 次 67s）合计 270s 几乎全串行；
- 场景一因未在运行环境说明中告知“无 `pip`，已有 `pytest`”，触发 6 次安装审批、空耗 **254.6s（4.2 分钟）**。

#### 根因 5（底层放大与稳定性隐患）：高频率本地同步 I/O 与 Browser UI 300s 挂死
- 每次 `shell`/`run_python` 触发双次全工作区 SHA-256 哈希（`tools/execution.py`）+ `ExecutionProgress` 第 3 次全工作区哈希；
- 每条 Trace/状态写入在事件循环上执行 `PRAGMA synchronous=FULL` 同步 fsync（1,700+ 次/场景）；
- `config.py:61` `deepseek` Profile 默认 `timeout_s=300.0` 等于节点预算，叠加 buffered 非流式，导致 Browser UI 偶发挂流直接耗死整个节点。

---

## 三、历史踩坑记录独立复盘（含未并入总结的三处缺项）

不顺着原有“加规则、加门禁、加硬编码”的惯性，重新审视 `Moumou-Agent调试与复验记录.md`、`docs/PERFORMANCE.md`、`docs/CACHE-PREFIX-INVESTIGATION.md` 以及截图指出的三处未并入新问题：

| 历史问题 | 原处理方式 | 独立评估（是否真正解决 / 遗留技术债） |
|---|---|---|
| **1. 前缀缓存崩盘（5.26%）** | 把每步预算提示移出 `messages[0]`，追加到末尾 `user` 消息 | **核心解决良好**（命中率稳至 96%+），但留下三项尾债：① 每步插 `user` 消息污染对话流；② `eval/report.py` 漏掉缓存命中率输出与 `<0.5` 告警；③ `ask_human` 后 `replace_opening` 与 `quote_handoff` 时间戳未清理 |
| **2. 工具历史撑爆上下文 / 激进压缩丢源码** | 调大预算至 600k/400k/610k，保留近期 4 回合与原文引用 | **在 1M 窗口的 DeepSeek 上已缓解（实测 0 压缩）**，但属于“靠大窗口硬扛”而非真正减少无效轮次；默认 `ContextPolicy.max_tool_result_chars=4000` 与工具输出 `8192–64000` 依然冲突 |
| **3. 产物版本交接错乱 & 跨题同名冲突** | 引入不可变发布快照（`.framework/*/published/<ver>`）、每题独立角色目录、显式 `inputs` 声明 | **正确性大幅提升（值得保留的核心资产）**，但实现全部塞进 `worker.py`（暴涨至 2,245 行），需要拆模块瘦身，不可删其核心不变量 |
| **4. 116 次工具审批耗时 532s** | 引入 macOS `sandbox-exec` 工作区自动放行模式 | **macOS 端效果显著（审批降至 0 次）**，但留下严重平台割裂（Linux/Windows 不支持）以及 `web/worker.py` 中 `fs_delete: False` 绕过 manual 模式的策略漏洞 |
| **5. 可交付后长尾与引文逐条核验** | 新增 `check_delivery(freeze_candidate)`、`verify_artifact_quote` 12 条批处理、后台反思 | **治标不治本！** 冻结/解冻和引文批处理反而增加了协议仪式感；三场景仍高达 351–411 次调用，因为没有消除“微步强迫症”和隐藏思考 |
| **6. 场景一复测与主代理软分配（未入总结 #1）** | 改为 `phase_time_target_s` 软目标 + `booking_rule_topics` 强制澄清门 + `root_closeout_allowance_s=60` | **存在明显过拟合与死代码**：`booking_rule_topics` 与 `dev/qa/release` 强绑定 Mid Test 场景一，对 Final Test 零作用；`root_closeout_allowance_s=60` 三轮使用量均为 `0.0s` 未验证；`scenario_closeout_s` 硬编码 1500s 导致缩短场景上限时收尾窗口坍缩为 0 |
| **7. 依赖安装 6 次审批耗时 4 分钟（未入总结 #2）** | 仅形成人工止损手册（靠人工拒绝并告知用标准库） | **尚未在代码层根治**：仍未把“环境无 `pip`、已内置 `pytest`”写入工具/运行时环境事实，Final Test 随时可能复发 |
| **8. 浏览器试用输入框消失 & 300s 超时（未入总结 #3）** | 输入框已修（`a998108`）；300s 超时仅记录未修 | **300s 超时根因已彻底查明**：`config.py` `deepseek` 默认 300s 撞上节点 300s 预算 + `web/worker.py` 未用流式/短超时，且 `web/worker.py` 漏开 `background_reflection` 与 `execution_progress` |
| **9. 验收脚本异常误判（记录第十四节）** | 仅建议，未实施 | 尚未解决；`LocalAcceptanceRepair` 仍只覆盖 `file_contains`/`json_key`，未覆盖自有脚本 `ValueError`/`SyntaxError` |

---

## 四、严守课程红线的分阶段提速路线图

> **目标**：在不破坏 `项目要求.md` 任何硬性红线（保留多 Agent 分工、独立沙箱、记忆演化、真实人工澄清/审批/质量审阅、纯文本规范、官方 `deepseek-flash` 模型）的前提下，把单任务耗时从 12–19 分钟压至 **3–6 分钟**，单场景（2 题纯执行）从 18–27 分钟压至 **7–12 分钟**。

### 第一阶段（P0 · 零架构风险、最高 ROI，预计纯执行降速 **45%–55%**）

| 编号 | 优化项 | 修改落点 | 预期收益 |
|---|---|---|---|
| **P0-1** | **按角色/步骤分级控制思考模式 + 保留 `reasoning_content`**<br/>验证 `deepseek-flash` 的 `thinking`/`reasoning_effort` 参数：执行工具/核对/微改步骤关闭或低档思考，仅规划/架构/排障开启思考；开启时正确留存 `reasoning_content` 避免相邻轮次反复重想 | `adapters/llm.py`, `context/builder.py`, `config.py` | 消除 45%–55% 隐形输出耗时 → **直接省 6–10 分钟/场景** |
| **P0-2** | **统一流式传输 + 合理分段超时（修复 Browser UI 300s 挂死）**<br/>将 SSE 流式能力与 `connect=10s / read_idle=30s / total=90s` 整合进 `adapters/llm.py`，CLI 与 `web/worker.py` 默认共用；`deepseek` Profile 默认超时从 300s 降至 90s | `adapters/llm.py`, `config.py`, `web/worker.py` | 彻底消除 300s 死等故障，断流 30s 内自动重试恢复 |
| **P0-3** | **轮内只读/网络工具并发执行 + 解除 `read_source` 全局锁**<br/>在 `worker.py` 中将单轮内连续无副作用工具（`read_file`, `list_files`, `search_files`, `web_search`, `read_source`, `verify_*`, `source_history`）用 `asyncio.gather` 并发执行；`tools/source.py` 改为按 URL 粒度 `in-flight Future` 去重 + 复用 `httpx.AsyncClient` | `orchestrator/worker.py`, `tools/source.py`, `tools/search.py` | 搜索/读源类场景（S2/S3）工具耗时直接减半，且立刻激励模型批量调用工具 |
| **P0-4** | **注入真实运行环境能力摘要（根治无 `pip` 试错）**<br/>启动时探测一次 `pip` 是否存在及已装常用测试库（如 `pytest`），写入运行环境事实段落（1 行文本），并修复 `requests_package_install` 误报 | `eval/team.py`, `sandbox/workspace.py`, `web/worker.py` | 彻底杜绝 6 次安装审批与 4 分钟空耗 |
| **P0-5** | **Browser UI 与核心运行时对齐**<br/>在 `web/worker.py` 开启 `background_reflection=True`、`execution_progress_enabled=True`，修复 `fs_delete` 在 manual 模式下被写死免审的漏洞，并让 `server.py` SSE 在终态运行自动停止高频轮询 | `web/worker.py`, `web/server.py` | 消除子任务间 4–5s 同步反思卡顿与后台 CPU/IO 空转 |

### 第二阶段（P1 · 砍掉轮次爆炸与串行瀑布，预计再降 **30%–40%**）

| 编号 | 优化项 | 修改落点 | 预期收益 |
|---|---|---|---|
| **P1-1** | **按角色裁剪工具集 + 清理死工具与 Schema 瘦身**<br/>移除 `echo`、`submit_revision`；按角色下发最小工具集（非 Lead 不给 `submit_plan`；无搜索需求角色不给 5 个溯源/引文工具）；缓存 `ToolRegistry.subset()`；给 `read_file` 返回顺带附带 `chars/words/lines/sha256` 摘要 | `tools/builtin.py`, `tools/registry.py`, `tools/filesystem.py`, `eval/team.py` | 首轮 Tool Schema 从 6.1k 降至 ~2.5k；模型不再反复调 `run_python` 数词数/算哈希 |
| **P1-2** | **引入批量补丁与收敛型执行提示词（治愈“微步强迫症”）**<br/>① `apply_patch` 支持单次提交多处替换数组（`edits: [{old, new}]`），避免 27 次单句 patch；② 精简 `team.py` 与 `CONTENT_QUALITY_RULES` 的重复防御话术，明确要求**“单轮批量并行读取/检索、一次完整成稿、一次集中校验脚本完成全部检查、Lead 信任框架已通过的机器验收不再重复跑相同测试”**；③ 取消每步插入 `user` 预算消息，改为仅在越过关键阈值时提醒 | `tools/filesystem.py`, `prompts.py`, `eval/team.py`, `eval/delivery_quality.py`, `orchestrator/worker.py` | 将单场景 LLM 调用量从 **351–411 次压降至 100–160 次**（最核心降幅，预计再省 **6–10 分钟/场景**） |
| **P1-3** | **提升多 Agent 计划并行度（从 1.12x 提升至 1.8x–2.2x）**<br/>在 `PLANNER_PROMPT` 与规划示例里明确并行拆解范式（例如：开发与测试脚手架/文档大纲并行；记者采写与事实核查员并行搜集一手源；多个独立章节/分析维度并行委派），并约束 Lead 收尾阶段只做增量核对与汇总（目标 ≤15 步/题） | `prompts.py`, `eval/team.py` | 缩短场景关键路径 **3–6 分钟** |
| **P1-4** | **放宽 `verify_source_quote` / `verify_artifact_quote` 与 `check_delivery` 仪式税**<br/>把 `check_delivery` 的路径/引用闭包校验自动并入 `submit_result` 预检（省掉每节点 1–2 轮额外调用）；把 `verify_artifact_quote` 4 次重读优化为 1 次读取；允许 `verify_source_quote` 一次批量校验多个引文 | `tools/artifact_quote.py`, `tools/source_quote.py`, `orchestrator/worker.py` | 场景二类核验任务减少 40–80 次冗余 LLM 往返 |

### 第三阶段（P2 · 底层去阻塞与长期架构瘦身，防 Final Test 翻车）

1. **消除事件循环同步重 I/O**：
   - `tools/execution.py` 改为 `(mtime_ns, size, ino)` 轻指纹变更检测，忽略 `__pycache__`/`.pytest_cache`/`.evaluation`，消灭每次 `run_python` 双次全目录 SHA-256；
   - `store/trace.py`、`orchestrator/state.py`、`memory/store.py` 统一开启 `WAL + PRAGMA synchronous=NORMAL`；
   - `eval/human.py` 的 `FileHuman` 改用原子写入（消灭竞态），`ui/session.py:history()` 改从文件尾部 `seek` 反向读（告别 256 MiB 全扫描）；
   - `sandbox/process.py` 消除 10ms busy-poll 与每命令临时目录包装脚本。
2. **去除 Mid Test 场景一硬编码过拟合 & 拆分 `worker.py`**：
   - 将 `worker.py` 中的 `booking_rule_topics` / `dev` / `qa` / `release` 硬编码抽象为通用可配置策略（不绑定特定场景名或角色名），拆出 `orchestrator/publication.py`（版本快照与物化）和 `orchestrator/closeout.py`（收尾与预算策略），把 `worker.py` 压回 600 行以内；
   - 将 `scenario_closeout_s` 改为按比例配置（如 `0.85 * scenario_timeout`）避免短超时下收尾窗口归零；
   - 扩展 `LocalAcceptanceRepair` 支持验收脚本执行异常的 1 次本地修正。
3. **Browser UI 交互与审美升级（合并后专项）**：
   - 修复工作区 Tab 抖动、`request.action` 审批信息缺失、错误横幅不清除、worker 孤儿进程清理；
   - 支持同会话内连续追发任务（Task 1 → Task 2）、交付物 Markdown 渲染、完整角色中文映射与更现代的视觉层级。

---

## 五、预期提速量化估算

| 场景 | 当前纯执行耗时（墙钟） | 落实 P0 后预计纯执行 | 落实 P0 + P1 后预计纯执行 | 对比外部基准（~10 min/场景） |
|---|---:|---:|---:|---|
| 场景一（软件 2 题） | 25.8 min（34.6 min） | ~13–15 min | **~7–10 min** | 持平或反超 |
| 场景二（新闻 2 题） | 26.9 min（30.5 min） | ~13–15 min | **~6–9 min** | 持平或反超 |
| 场景三（基金 2 题） | 18.1 min（20.5 min） | ~9–11 min | **~5–8 min** | 优于基准 |

---

## 六、安全合并 `codex/browser-ui` 到主干的建议步骤

鉴于 `runs/release-candidate-20261125` 上的 `8d02d44` 删除了全部 `tests/`、`eval/tasks` 和 `Makefile`，建议按以下安全顺序合并，**既把 Browser UI 升级为最新主干，又 100% 保留完整测试套件与连续 Git 提交史**：

1. **在主工作树新建集成分支**（例如 `git checkout -b integrate/browser-ui-baseline`），绝不直接 `git merge codex/browser-ui`；
2. **同步最新源码与配置**：从 `runs/release-candidate-20261125` 的 `codex/browser-ui@a998108` 精确迁入 `src/moumou/`、`pyproject.toml`、`.env.example`（保留主工作树现有的 `tests/`、`eval/tasks/`、`Makefile`、`docs/`）；
3. **抢救 Mid Test 新增测试资产**：从 `runs/moumou-mid-test-20261122/tests/` 同步 11 月 22–24 日修改及新增的 10 个回归测试文件（`test_artifact_versions.py`, `test_context_budget.py`, `test_scene_closeout.py`, `test_teacher_cache_prefix.py`, `test_teacher_coordination.py`, `test_workspace_approval.py` 等），以及 `b608a10` 的 `test_execution_progress.py`；
4. **本地跑一次轻量单元测试（无真实 LLM 调用）**确认全量 mock 回归通过；
5. **补齐 Browser UI 单元测试**并推送更新，后续全部 P0/P1 提速改造与 UI 审美迭代均在此统一主干上小步持续提交（严格满足课程对持续 Git 提交历史的要求）。
