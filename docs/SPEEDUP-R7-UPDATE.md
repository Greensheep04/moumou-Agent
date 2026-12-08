# v2.1（R7）全链路深度提速与模块改造技术文档

> **摘要**：在保持原有 Multi-Agent Harness 核心架构（独立沙箱、不可变产物快照、真实联网溯源、人工澄清/验收、长期记忆）与官方模型 `deepseek-flash` 完全不变的前提下，本项目完成了新一轮系统性提速改造（**R7**，本地提交 `cc2bb6b` → `dd2ce50`，共 14 个原子提交）。  
> **实测结果**：教师评测 **Mid Test 三大场景（每场景含 2 个连续依赖任务）纯执行时间全部压进 5 分钟以内（4.89m / 4.57m / 4.61m）**，三场景合计从 **R6 的 43.86 分钟降至 14.07 分钟（整体再提速 3.12 倍，各场景提速 2.65×–3.82×）**；对比早期 **R5 诊断基线（合计 70.8 分钟）** 累计提速 **5.03 倍**。新增 **Final Test（Task Package 3：校园无障碍新闻报道）** 实测仅耗时 **62.85 秒（1.05 分钟）** 即完成 4 角色协同交付并通过质量验收。

---

## 一、三代性能演进与 Final Test 实测总览

### 1.1 Mid Test 三场景（各 2 题连续执行）纵向对比

> 统一口径：纯执行时间不含人工问答等待（约 1s/场景，已在独立计时通道剥离）；场景二、三均走真实 `serpapi` 联网检索与网页原文读取。

| 评测阶段 | 场景一（软件工程 · 2 题） | 场景二（新闻编辑室 · 2 题） | 场景三（证券基金 · 2 题） | 三场景合计纯执行 | 相对 R5 / R6 提速 |
|---|---:|---:|---:|---:|---|
| **R5 初始诊断基线**（[08 号文档](modules/08-performance-and-tech-debt.md)） | `25.8 min` (1,547s) | `26.9 min` (1,611s) | `18.1 min` (1,086s) | **`70.8 min`** (4,244s) | 1.00× |
| **R6 第一轮提速**（P0/P1 基础优化后） | `12.98 min` (778.93s) | `13.29 min` (797.23s) | `17.59 min` (1,055.43s) | **`43.86 min`** (2,631.59s) | vs R5: 1.61× |
| **R7 本轮深度提速（目标 ≤ 5 min）** | **`4.89 min`** (293.52s) | **`4.57 min`** (274.11s) | **`4.61 min`** (276.52s) | **`14.07 min`** (844.15s) | **vs R6: 3.12× / vs R5: 5.03×** |
| **本轮相对 R6 单场景提速倍数** | **2.65×** | **2.91×** | **3.82×** | **3.12×** | 全场景 ≤ 5 min 达标 |

### 1.2 R6 vs R7 细粒度运行指标拆解

| 场景 | 版本 | Task 1 / Task 2 纯执行 | 总墙钟（含等待） | LLM 调用数 / 缓存命中率 | 联网取证（SerpApi）/ 节点状态 / 人工审批 |
|---|---|---|---:|---|---|
| **Scenario 1**<br>（会议室预约 + 数据看板） | R6 | `326.22s` + `452.64s` | `1126.40s` | 138 次 / 94.4% | 离线 / 8 `DONE` / 0 手动审批 |
| | **R7** | **`82.46s` + `211.00s`** | **`294.73s`** | **109 次** / 88.4% | 离线 / **8 `DONE`, 0 `DEAD`** / 0 手动审批（21/21 pytest `0.38s`） |
| **Scenario 2**<br>（校园 AI 报道 + 检测器核查） | R6 | `390.01s` + `407.14s` | `1030.25s` | 142 次 / 93.7% | 15 次搜索 / 66 来源 / 7 篇原文 / 8 `DONE` |
| | **R7** | **`117.01s` + `157.03s`** | **`275.11s`** | **105 次** / 82.0% | 11 次搜索 / 38 来源 / **10 篇原文** / **8 `DONE`, 0 `DEAD`** |
| **Scenario 3**<br>（模拟投资方案 + 半导体 HTML） | R6 | `314.54s` + `740.82s` | `1289.83s` | 125 次 / 92.7% | 40 次搜索 / 192 来源 / 34 篇原文 / **1 `DEAD`** + 8 `DONE` |
| | **R7** | **`155.66s` + `120.82s`** | **`277.53s`** | **82 次** / 80.6% | 12 次搜索 / 52 来源 / 11 篇原文 / **8 `DONE`, 0 `DEAD`** |

### 1.3 Final Test（Task Package 3：校园无障碍新闻报道）实测成绩

- **任务要求**：4 角色协同（`chief_editor`、`reporter`、`fact_checker`、`editor`），严格基于 6 条 `[MOCK 1–6]` 材料，禁止联网搜索与外部臆测，交付 **400–500 词正文报道 + 80–120 词社媒摘要**。
- **实测结果**（运行目录 `runs/final-test/task3-20261208-133941/run`）：
  - **总墙钟耗时**：`63.46s`（**1.06 分钟**，包含人工澄清与审阅等待 `0.80s`）
  - **纯执行耗时**：**`62.85s`（1.05 分钟）**（对比早期网页端单轮试验 `runs/web/5590d510a3b29c0e953c8aac1903cec1` 在 `reasoning_effort='low'` 下的 `107.1s` 执行跨度 / 8m 墙钟进一步显著提速）
  - **团队并行与调用**：总计 **22 次 LLM 调用**（缓存命中率 `72.9%`），`reporter`（`11.7s`，3 步）与 `fact_checker`（`12.8s`，3 步）在 `15.4s–28.2s` 并行完结，`editor` 在 `28.2s–49.5s`（8 步）完成终稿与引文校验，`chief_editor` 完成统筹与最终交付。
  - **合规性核查**：`web_search = 0`、`read_source = 0`、`DEAD = 0`、手动审批 `= 0`，4 节点全部 `DONE` 且 `human_accepted`；正文报道 **455 词**（去标题/声明后 416 词，稳居 `[400, 500]` 区间），社媒摘要 **87 词**（去标签后 80 词，稳居 `[80, 120]` 区间），完整覆盖全部 6 条 Mock 材料并明确区分“已证实事实 / 受影响人群 / 未知事项”。

---

## 二、各提速小模块改动速查与核心改造详解

### 2.0 各子模块提速改动速查表

| 子模块 | 核心改动文件 | 具体做了什么提速修改 | 直接提速收益 |
|---|---|---|---|
| **推理策略配置** | [`config.py`](../src/moumou/config.py) | 将 `deepseek` Profile 默认 `reasoning_effort` 设为 `"none"` | 消除常规工具调用前冗余 CoT 等待，显著缩短单步 LLM RTT |
| **LLM 适配器** | [`adapters/llm.py`](../src/moumou/adapters/llm.py) | 支持单轮按需升级思考强度（`reasoning_effort_override`）；在 `none -> low` 切换时为后续 `assistant` 消息自动回填 `reasoning_content: ""` | 兼顾零思考极速执行与报错深度排障，彻底消除 DeepSeek 切换时的 `HTTP 400` 失败 |
| **Worker 调度与保护** | [`orchestrator/worker.py`](../src/moumou/orchestrator/worker.py) | 错误/修复自动触发单轮 `"low"` 升级；同签名重复回合检测与纠偏；显式拦截截断 JSON（`__unparsed__`）返回 `invalid_tool_arguments` 引导分段写 | 消除场景三 25 KB HTML 输出误报 `protected_path` 空耗的 **~106 秒**，阻断工具重试死循环 |
| **搜索与网络传输** | [`eval/search_budget.py`](../src/moumou/eval/search_budget.py)、[`tools/search.py`](../src/moumou/tools/search.py) | 复用按事件循环绑定的 `httpx` 连接池；透传 `HTTPS_PROXY`/`HTTP_PROXY`；将 `web_search` 读取超时收紧为 `7.0s` | 减少重复 TLS 握手，并在 SerpApi 偶发限流卡顿时 7 秒快速熔断而非拖慢整轮并发 |
| **网页抓取与分页** | [`tools/source.py`](../src/moumou/tools/source.py) | 默认分页从 `8000` 调整为 `5000`；将 `next_offset`/`total_chars` 等关键导航字段置于 `text` 之前；请求超时收紧为 `8.0s` | 每次抓取完整落入 `8192` 字符工具窗口，消灭 `t2.reporter` **16 轮盲翻分页（34.4s）** |
| **文件补丁工具** | [`tools/filesystem.py`](../src/moumou/tools/filesystem.py) | 在 `ApplyPatchTool` 中直接拒绝无变化空操作补丁（`updated == text`） | 阻断零收益重复 `apply_patch` 空转（此前曾出现高达数十次无效补丁循环） |
| **委派与交付校验** | [`orchestrator/delegation.py`](../src/moumou/orchestrator/delegation.py)、[`eval/delivery_quality.py`](../src/moumou/eval/delivery_quality.py) | 前置拒绝同路径互斥验收规则；对子目录 Markdown 中的工作区相对路径引用增加安全的根路径回退校验 | 消除虚假引文/路径报错引发的 90 秒返工循环，并保留全部沙箱与敏感路径隔离 |
| **团队编排与验收** | [`eval/team.py`](../src/moumou/eval/team.py)、[`prompts.py`](../src/moumou/prompts.py) | 强制两阶段并行 DAG；Task 2 强制显式 `deps` 继承全量文件；精简子任务验收（禁用严苛正则与全局 `%` 抽样）；HTML 强制两段写入；禁止 Leader `run_python` 收尾循环；测试 `serve_forever(poll_interval=0.01)` | 场景一生成 `pytest` 从 `14.7s` 降至 `0.38s`；消灭 `52s` `DEAD` 重修与 `30–60s` 收尾脚本循环 |

本轮 14 个本地代码提交（`cc2bb6b`..`dd2ce50`）从**模型推理成本、网络传输阻塞、工具返回截断、大文件输出崩溃、死循环拦截、并发编排与收尾规则**六个层面同步切入：

### 1. 默认关闭冗余隐形思考 + 错误自适应单轮升级（`cc2bb6b`, `c23183a`, `70ee1a9`）
- **根因**：`deepseek-flash` 在默认推理模式下会在每次简单工具调用（如 `read_file`、`write_file`）前输出数百至上千个隐藏思考 token，贡献了近一半的纯模型等待时间。
- **改造**：
  - 将 `src/moumou/config.py` 中 `deepseek` Profile 的默认 `reasoning_effort` 设为 `"none"`，使常规工具链与文案步维持最低延迟。
  - 在 `src/moumou/adapters/llm.py` 与 `src/moumou/orchestrator/worker.py` 新增**自适应单轮升级（`STREAM_CONTEXT["reasoning_effort_override"]`）**：仅当出现工具执行失败、非零 `exit_code`、修复阶段（`repairing`）、连续重复回合（`repeat_turn_count >= 2`）或根节点恢复唤醒时，自动临时切换至 `"low"` 进行排障思考。
  - **协议兼容修复（`70ee1a9`）**：解决 DeepSeek 官方 API 在 `"none" -> "low"` 切换时的 `HTTP 400` 报错（`reasoning_content in thinking mode must be passed back`），在 `DeepSeekClient.chat()` 发送请求前为最后一条 `user` 消息之后缺失该字段的 `assistant` 消息自动回填 `"reasoning_content": ""`。

### 2. 搜索连接池复用、代理透传与分级超时熔断（`cc2bb6b`, `878d331`, `8560359`, `7ed4498`, `08b9410`）
- **根因**：每次搜索新建客户端导致 TLS 握手叠加；`SearchBudgetTool` 原复用客户端忽略 `HTTPS_PROXY`/`HTTP_PROXY` 导致代理环境下请求失败；并发发射 5+ 搜索请求触发 SerpApi 节流后，15s 超时会拖慢整组 `asyncio.gather`。
- **改造**：
  - 在 `SearchBudgetTool` 与 `WebSearchTool` 中启用基于当前事件循环的 `httpx.AsyncClient` 连接池复用，并显式读取环境变量 `HTTPS_PROXY`/`HTTP_PROXY`（`878d331` 修复）。
  - 结合 `deepseek-flash` 正常 SerpApi 返回仅 `0.9s–1.7s` 的实测分布，将 `WebSearchTool` 读取超时收敛至 **`7.0s`**（`7ed4498`），将 `ReadSourceTool` 默认请求超时收敛至 **`8.0s`**（`08b9410`，`connect=3s / read=6s`），从源头避免单条卡死站点拖累整轮并行等待 15 秒以上。

### 3. 根治 `read_source` 的 8192 字符截断与 16 轮盲翻循环（`2541f41`）
- **根因**：运行时对工具输出的硬上限为 `max_tool_result_chars = 8192`。而原 `ReadSourceTool` 默认 `limit=8000`（且提示曾允许 `limit=12000`），同时将长达 1.5–2.5 KB 的 `network_provenance` 放在 `text` 之前、`next_offset` 放在 `text` 之后。每次调用必定超出 8192 字符并触发尾部/中部截断——不仅砍掉正文，还把 `next_offset` 截没了，导致 `t2.reporter` 在场景二中不得不逐偏移盲猜分页长达 **16 个串行回合（浪费 34.4s）**。
- **改造**：在 [`src/moumou/tools/source.py`](../src/moumou/tools/source.py) 将 `ReadSourceTool` 默认 `limit` 改为 **`5000`**，并将关键导航字段（`url`、`final_url`、`title`、`metadata_sha256`、`offset`、`next_offset`、`total_chars`、`served_at`、`cached`）移至 `text` 之前输出（完整保留 `network_provenance` 以满足审计测试），同时在团队提示词禁止传 `limit > 5500`。单次调用即可完整落入 8192 字符预览窗口，盲翻循环直接归零。

### 4. 修复大文件 `write_file` 截断 JSON 误报 `protected_path` Bug（`2f6b477`, `08b9410`）
- **根因**：在场景三 Task 2 中，`marketing` 尝试一次调用 `write_file` 输出约 25 KB 完整 HTML 幻灯片，触发模型单次 8,192 output-token 上限导致 JSON 参数在中途截断，`adapters/llm.py` 将其解析为 `args = {"__unparsed__": raw}`。由于工具层直接读取缺失的 `path=""`，`WriteFileTool` 误判并返回 **`error: protected_path`**，诱导模型误以为权限或目录受限，在原路探索目录、写临时探测文件并连续 4 次重试 20 秒大输出上空耗 **~106 秒**。
- **改造**：
  - 在 [`src/moumou/orchestrator/worker.py`](../src/moumou/orchestrator/worker.py) 工具调度入口拦截仅含 `"__unparsed__"` 的畸形参数（同时阻断并发批处理中的同类参数），明确返回 `invalid_tool_arguments` 并提示截断字数，引导直接改用 `write_file(mode='overwrite')` + `write_file(mode='append')` 两段式写入。
  - 在 `eval/team.py` 强制规定所有交互式 HTML 幻灯片一律拆为两步写入（上半段含样式与前 5 页、下半段 `append` 后半部分与脚本），彻底消灭大输出截断重传。

### 5. 死循环机械拦截与工程摩擦清除（`70ee1a9`, `22784cc`, `70e789f`, `ce5352b`）
- **零差异 `apply_patch` 拦截（`70ee1a9`）**：在 `tools/filesystem.py` 拒绝无实质改动的补丁（`updated == text`），消灭此前观察到的几十次空转。
- **连续同参数重复检测（`70ee1a9`）**：`worker.py` 记录逐轮工具签名，连续 2 次一致自动触发思考升级，连续 3 次强制注入纠偏提示。
- **互斥验收规则前置拒绝（`ce5352b`）**：在 `Delegation.validate()` 禁止对同一路径同时设置 `file_not_exists` 与 `file_contains`/`file_exists`，防止无效修复循环。
- **子目录文本引用根路径回退（`22784cc`）**：修复 `delivery_quality.py` 中 `docs/LAUNCH.md` 引用 `docs/API.md` 时被拼接为 `docs/docs/API.md` 报错从而引发 90 秒无效返工的问题（保留沙箱与敏感路径校验）。
- **测试服务极速退出（`70ee1a9`）**：引导 `dev` / `qa` 测试使用 `ThreadingHTTPServer` 内存/临时库及 `serve_forever(poll_interval=0.01)`，使场景一独立 `pytest` 耗时从 **14.7s 降至 0.38s**。

### 6. 两段式并行团队 DAG、精简验收与零脚本收尾（`cc2bb6b`, `d235252`, `dd2ce50`）
- **并行团队拓扑**：三场景均消除三段纯串行瀑布，改为并行一阶段 + 汇总二阶段（`dev -> qa || release`、`reporter || fact_checker -> editor`、`research || risk -> marketing`），并在 Task 2 强制要求显式声明 `deps=["t1"]` 继承工作区与已发布模块全集（消除缺失文件导致的 `DEAD` 重建）。
- **消灭严苛正则 `DEAD` 重修与全局 `%` 调试循环（`dd2ce50`）**：实测发现场景三曾因 Leader 给研究子任务附带 5 条严苛正则（如要求字面 `https?://`）一次性判死触发 52 秒 `research_repair`；又因全局 `re.findall('%')` 验收命令误抓正文费率数字引发 `marketing` 12 轮 `run_python` 排错。收紧后要求子任务验收保持 `<= 3` 条鲁棒检查，禁止全局 `%` 正则抽样。
- **禁止根节点 `run_python` 收尾循环（`dd2ce50`）**：强制 Leader 在各子任务均已通过机器验收后，不再自建 `acceptance_files/check_*.py` 或连跑多轮 `run_python`，直接一次 `check_delivery` + `submit_result` 收官（节省约 30–60 秒/场景）。

---

## 三、实证迭代收敛记录（Scenario 2 & 3 逐轮砍掉长尾）

通过每轮实测抓取 `trace.jsonl` 与 `dialogue.jsonl`，定位精确耗时并验证每一次改动收益：

1. **Scenario 2 收敛路径（`797.23s → 435.02s → 274.11s`）**：
   - **初轮（`435s`）**：`t1.editor` 退至 44.3s，但 `t2.reporter` 仍因 `8192` 截断盲翻 `read_source` 32 次（168.4s）且 `t1.reporter`/`t2.reporter` 写后用 `run_python` 单条算引文偏移（共耗 141s）；两角色同时并发 21 次搜索触发 4 次 7s 超时。
   - **修复后（`274.11s`）**：`read_source` 默认页调至 `5000` 并限制每角色 `<= 3` 搜索，Task 1 降至 `117.01s`、`t2.reporter` 由 40 步降为 11 步、`t2.fact_checker` 由 23 步降为 9 步，整体一举压入 **4.57 分钟**。
2. **Scenario 3 收敛路径（`1055.43s → 348.09s → 337.33s → 276.52s`）**：
   - **初轮（`348.09s`）**：抓出 `t2.marketing` 单次写 25 KB HTML 触发 `__unparsed__` 误报 `protected_path` 空耗 ~106s；同时 `fund_manager` 在 Task 2 结尾自建脚本并调试 `check_deck.py` 空耗 37.7s。
   - **二轮（`337.33s`）**：两段式 HTML 与 `__unparsed__` 拦截生效（未再触发 JSON 截断），但因 Leader 对 `t2.research` 设下字面 `https?://` 正则引发 52s 重修、对 `t1.marketing` 设下全局 `%` 正则引发 32s 排错。
   - **终轮（`276.52s`）**：精简子任务验收条件并禁用根节点 `run_python` 后，**Task 2 仅用 `120.82s`（较 R6 的 `740.82s` 提速 6.13 倍）**，实现 **82 次 LLM 调用、0 死亡节点、4.61 分钟高质完赛**。

---

## 四、回归测试与质量保障声明

- **离线全量单元测试**（最后一次代码修改 `dd2ce50` 后执行 `.venv/bin/python -m pytest tests -q`）：**`1860 passed, 59 skipped, 0 failed`**（用时 `73.07s`）。
- **独立交付物核验**：
  - **Scenario 1**：独立运行全套生成的 `pytest` 21/21 通过（`0.38s`），实时 HTTP 探针验证所有预约、冲突拦截、周末拒绝、软删除取消及看板聚合口径均正确。
  - **Scenario 2**：交付稿中全部引用 URL 经 SQLite 取证库 100% 核对匹配（T1 `5/5`、T2 `6/6`），学术研究数据、误报/漏报风险与 HKUST 政策边界严格对齐原文。
  - **Scenario 3**：Task 1 模拟投资组合权重（60% + 25% + 10% + 5% = 100%，HKD 1,000,000）与综合费率（`~0.06%`）算术自洽，`4/4` 链接匹配取证库；Task 2 生成 12 页完全自包含交互式 HTML 幻灯片（18.6 KB、零外部脚本依赖、支持键盘与按钮翻页），配套说明 5/5 来源经真实取证库核验。
  - **Final Test（Task Package 3）**：455 词报道与 87 词社媒摘要严格恪守 Mock 边界、`0` 次外部联网、完整涵盖全部 6 项测试材料及三层论述维度。
