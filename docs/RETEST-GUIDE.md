# Moumou Agent 提速改造复测操作手册（交接执行版）

> **适用对象**：负责监督 Mid Test / Final Test 三场景复测与 Browser UI 试跑的操作者。
> **代码分支**：`main`（已完整合并 `integrate/browser-ui-baseline`：含 `codex/browser-ui@a998108`、全部 P0 + P1 提速优化，以及 R1–R6 全链路复测与全仓排查定位的全部根因修复）。
> **线下回归状态**：1,848 项离线单元测试全部通过（0 failed）。
> **R6 同版本正式复测状态**：三场景共 **6/6 根任务 `DONE`、6/6 机器验收 `true`、6/6 独立黑盒/算术/事实/HTML 质量复核通过**，全程 **0 超时 / 0 重试 / 0 人工工具审批**。

---

## 一、本轮改动摘要（与旧基准的核心差异）

| 优化项 | 改动内容 | 预期改善 |
|---|---|---|
| **P0-1 思考分级 + `reasoning_content`** | 官方 `deepseek` Profile 默认 `reasoning_effort="low"`（原为服务默认 `high`），保留同轮工具链 `reasoning_content`；支持环境变量 `MOUMOU_DEEPSEEK_REASONING_EFFORT=none\|low\|high\|max` 及浏览器 UI 下拉框随时切换 | 隐藏推理 token 占比从 45%–55% 大幅下降 |
| **P0-2 SSE 流式 + 180s/30s 单次分段超时** | 官方 DeepSeek 端点默认启用 SSE 流式接收；`asyncio.timeout(180s)` 移入单次 attempt 内部（每次重试独立预算，单次超时可重试），空闲读超时 30s、建连超时 5s | 根治 300s 挂死的同时不再误杀正常长生成或掐死正在恢复的重试 |
| **P0-3 轮内并发 + 解除读源全局锁** | 单轮多个只读/网络工具用 `asyncio.gather` 并发执行；`read_source` 改为按 URL 去重不再全局排队；`web_search` 复用连接池 | 搜索/读源/核验等待大幅缩短 |
| **P0-4 运行环境事实注入** | 自动探测并向模型声明当前环境是否具备 `pip` 及已预装 `pytest`；修正 `requests_package_install` 检测 | 杜绝场景一反复试装 Flask 触发 6 次审批（曾耗 4.2 分钟） |
| **P0-5 Browser UI 对齐与修复** | 浏览器界面新增“思考强度”选择器；`web/worker.py` 开启 `background_reflection` 与 `execution_progress`；修复 `manual` 模式下 `fs_delete` 免审漏洞；终态 SSE 自动停轮询 | 消除浏览器模式同步反思卡顿与后台空转 |
| **工具轻指纹** | `tools/execution.py` 改为 stat 轻指纹并跳过 `__pycache__`/`.pytest_cache`/`.evaluation` | 消除每次 `shell`/`run_python` 双次全工作区 SHA-256 |
| **P1-1~4 工具瘦身 + 批量操作 + 提示词收敛** | 剔除 `echo`/`submit_revision`、按角色裁剪 `submit_plan`/`report_blocked`；`write_file`/`apply_patch` 返回字数与 SHA-256；`apply_patch` 支持 `edits` 批量原子编辑；`verify_source_quote` 支持 12 条批量；`verify_artifact_quote` 批量只读文件一次；精简规则墙、强化并行 DAG 与 Lead 快捷收尾、减少预算消息刷屏 | 单场景 LLM 调用从 351–411 次压向 100–180 次；并行度由 ~1.12x 提升 |
| **首轮复测 3 项根因修复** | ① `sandbox/workspace.py` 对 `private_root -> work` 精确祖先目录放行 `file-read-metadata`（仍禁止列目录与读兄弟工作区），根治 macOS 沙盒下 SQLite `unable to open database file`；② `adapters/llm.py` + `eval/cli.py` + `web/worker.py`：建连超时降至 `5s`、官方 DeepSeek 提升为 `max_retries=4`（退避 `0.5/1/2s`）、传输错误自动销毁重建 `httpx.AsyncClient`；③ `orchestrator/worker.py`：墙钟剩 `<20%` 触发 `budget_wrapup`、剩 `<=min(30s, 10%)` 进入 `submission_only` 强制收口 | 消除场景一 dev 因 SQLite 沙盒报错空转 ~135s、消除双次 `ConnectTimeout` 杀根任务、杜绝 300s 静默截断（**继续保持 `--task-timeout 300` 不放大**） |
| **二轮三场景复测 5 项根因修复** | ① `adapters/llm.py` + `config.py`：`asyncio.timeout(180s)` 移至单次 attempt 内并纳入重试，不再与空闲 30s 混淆或掐死恢复重试；② `eval/human.py` + `ui/session.py` + `web/static/app.js` + `tools/builtin.py`：解耦 `ask_human.options`，提问始终允许自由文本与附加约束；③ `FileHuman(retry_invalid=True)`：非法响应自动隔离到 `rejected/` 并写 `.error.json`，保持 `pending/` 重等不炸节点；④ `eval/cli.py`（`--review-revisions 1`）+ `web/worker.py`（最多 2 轮）+ `app.js`：审阅新增 `revise`（打回修改）决策与有界返工闭环（归档旧快照后基于反馈返工重审），`reject` 仍表示终态拒绝；⑤ `prompts.py` + `eval/team.py`：要求 Lead 取“任务书原需求 ∪ 人类补充规则”并集，且派活前不得替专家角色抢做全网调研 | 根治场景三 90s 超时双杀、选项丢约束、非法答复炸节点；支持 CLI 与浏览器端打回返工，并减少 Lead 重复调研耗时 |
| **三轮复测与全仓排查 9 项加固** | ① 清理 `human_history.py` 与 `agents/human.py` 漏网选项死校验并放行 `revise`；② CLI 选项支持 `A/B/C` 字母自动展开 + 额外补充意见行，TUI（`ui/cli.py`）同步支持 `/revise`，Web 时间线卡片显示决策标签；③ `revise` 返工轮次放宽 `minimum_specialists` 与 `required_delivery_roles`（支持增量 `apply_patch` 局部返工，不再被迫重跑 2–3 个全新子任务），修复返工 `phase_clock` 误计人工等待 Bug；④ `eval/team.py` 跨任务上下文列出上轮已发布文件名防撞墙并收敛收尾单脚本校验；⑤ SSE 流内 `error`/空断流自动重试、需审批工具不并发、`WebSearchTool` 连接池收尾关闭 | 彻底打通“ABC 选项 + 自由补充约束”、把单次返工从 ~4.5 min 压向 ~1–1.5 min、消除场景二跨任务同名撞墙与潜在流式/并发隐患 |
| **R4–R6 深度收官修复与编排提速** | ① 跨任务 QA 证据继承（`worker.py` `_inherited_qa_covered()`）解决 Task 2 未修改旧文件触发的 QA 覆盖死锁；② `acceptance.py` 计划期拦截 `json_key` 非法冒号与路径穿越；③ `sandbox/workspace.py` 自动注入 `PYTEST_ADDOPTS="-c .tool-tmp/pytest.ini --rootdir=."` 根治 macOS 沙盒下 `pytest` 向上翻查宿主机 `pyproject.toml` 的 `PermissionError`；④ `delivery_quality.py` 根相对静态资源沿祖先目录逐级解析（通吃 `/styles.css` 与 `/static/styles.css`）；⑤ `llm.py` + `cli.py` + `web/worker.py` 建连超时放宽至 `10s`、官方 `deepseek` 重试增至 `5` 次（退避 `1/2/4/6s`，总抗抖动窗 ~63s）；⑥ `team.py` + `prompts.py` 解除 `qa -> release` 串行枷锁、隔离 `.moumou-tmp/` 临时日志、要求快测试且不重复跑全量 `pytest` | 彻底消灭沙盒 `pytest` 报错、跨任务 QA 死锁与静态资源误报；场景一/二单题纯执行压至 **5.2–7.5 分钟**，三场景总 LLM 调用量较旧基准下降 **66.7%** |

---

## 二、历史慢跑基准 vs R6 同版本实测结果（官方 `deepseek-flash`）

| 场景 | 旧纯执行（墙钟） | **R6 纯执行（墙钟）** | 提速幅度 | 旧 LLM 调用 | **R6 LLM 调用** | 调用降幅 | R6 缓存命中 | R6 状态（6/6） |
|---|---:|---:|---:|---:|---:|---:|---:|---|
| **场景一（软件 2 题）** | 25.8m (34.6m) | **12.98m** (14.22m)<br/>T1 5.44m + T2 7.54m | **快 50%** | 387 | **130** | **-66%** | 94.46% | **2/2 DONE · 黑盒通过** |
| **场景二（新闻 2 题）** | 26.9m (30.5m) | **13.29m** (14.81m)<br/>T1 6.50m + T2 6.79m | **快 51%** | 411 | **135** | **-67%** | 93.76% | **2/2 DONE · 审稿通过** |
| **场景三（基金 2 题）** | 18.1m (20.5m) | **17.59m** (18.40m)<br/>T1 5.24m + T2 12.35m\* | 快 3% | 351 | **118** | **-66%** | 92.74% | **2/2 DONE · 算术/HTML 通过** |
| **三场景总计（6 题）** | **70.8m** (85.6m) | **43.86m** (47.43m) | **整体快 38%** | **1,149** | **383** | **-66.7%** | **93.6%** | **6/6 全部通过 · 0 超时/0 重试/0 审批** |

> \*注：场景三 Task 2 包含一次 `t2.deck` 自定义正则未过触发的运行中局部恢复（完全保留已验收的 `research` 与 `risk`，仅用 1.5 分钟局部重跑 `t2.r1.semis_deck` 即一次通过）。

**复测验收底线（R6 已全部达标）**：
1. 正确率不降：**6/6 根任务 `DONE`、机器验收 `true`、人工/独立质量复核通过**；
2. 速度显著提升：6 题中 5 题纯执行压入 **5.2–7.5 分钟**，场景一/二纯执行缩短 **50%–51%**，总 LLM 调用量降 **66.7%**；
3. 稳定性与成本健康：**0 次 300s 挂死、0 次无 `pip` 安装审批重试、前缀缓存命中率保持 ≥92%**。

---

## 三、三场景复测执行步骤（同版本冻结源码）

> **前置检查**：确保工作目录在主仓库根目录 `/Users/greensheep/Project/project-all/project-5202`，分支为 `integrate/browser-ui-baseline`。
> **`.env` 密钥核对（重要）**：`.env` 已被 `.gitignore` 忽略，换工作树/新环境时根目录 `.env` 可能只含 HKGAI 网关密钥（`profile=deepseek` 故意不回退到 `DEEPSEEK_API_KEY`）。开跑前务必确认 `/Users/greensheep/Project/project-all/project-5202/.env` 中包含 `DEEPSEEK_API_KEY_OFFICIAL` 与 `SERPAPI_API_KEY`（如缺失，可从旧目录 `runs/moumou-mid-test-20261122/.env` 复制补齐；**切勿提交 `.env`**）：
> ```zsh
> grep -E '^(DEEPSEEK_API_KEY_OFFICIAL|SERPAPI_API_KEY)=' .env | sed 's/=.*/=<SET>/'
> ```

### 3.1 确认分支、源码指纹与实际生效模型参数

```zsh
cd /Users/greensheep/Project/project-all/project-5202
git branch --show-current
git rev-parse --short HEAD
PYTHONPATH=src .venv/bin/python -c \
  'from moumou.eval.artifacts import _code_version; print(_code_version()["source_sha256"])'
```

- 预检 `--plan` 输出的 `preview.json` 与正式运行生成的 `test.json` 中，请以 **`model` 对象**为准核对实际生效参数：
  - `model.profile == "deepseek"`、`model.model == "deepseek-flash"`
  - `model.reasoning_effort == "low"`（顶层 `llm_reasoning_effort: null` 仅表示未传 CLI 覆盖参数）
  - `model.stream == true`（顶层 `llm_transport: "buffered"` 仅回显 CLI 默认参数，官方 DeepSeek 端点会自动开启 SSE 流式）
  - `model.timeout_s == 180.0`（单次 attempt 上限 180s 且可重试，空闲读超时 30s，建连超时 10s，官方 `deepseek` 最多 5 次尝试）
- 人工交互与审阅说明：
  - 收到 `question`（即使带 `options`）时，可直接写自由文本、`选项 + 附加约束`，或在 CLI/文件模式直接用前缀字母 `A` / `A\n附加约束`（自动展开为对应选项文本并保留全部附加约束），全链路不再因选项外文字报错；
  - 收到 `review` 时，可选 `approve`（通过）、`revise`（须附带 `text` 修改意见，触发增量局部返工重审，CLI 默认 `--review-revisions 1`、浏览器端最多 2 轮）或 `reject`（终态拒绝并停止本组后续任务）。

### 3.2 逐场景运行命令（先加 `--plan` 干跑 2 秒确认配置，无误后去掉 `--plan` 正式跑）

> 下面以 `SCENARIO=scenario_1` 为例；跑完后把 `SCENARIO` 改为 `scenario_2`、`scenario_3` 依次执行。
> 如需对照极限速度档位，可在环境变量里额外加 `MOUMOU_DEEPSEEK_REASONING_EFFORT=none`（默认不传即为 `low`）。
> 说明：`--execution-progress` 是**重复无进展命令拦截器**，不会往 stdout 打印进度条；实时进度通过 `active.json`、`trace.jsonl` 与 `human/pending/` 观察。

```zsh
set -o pipefail
SCENARIO="scenario_1"   # 依次替换: scenario_1 / scenario_2 / scenario_3
TAG="$(TZ=Asia/Hong_Kong date +%Y%m%d-%H%M%S)"
OUT_DIR="runs/retest-speedup/${SCENARIO}-${TAG}"
mkdir -p "${OUT_DIR}/tmp"

# 第 1 步：无 API 调用干跑预检（检查模型、reasoning_effort=low、timeout=90s、审批模式）
PATH="$PWD/.venv/bin:$PATH" PYTHONPATH=src TMPDIR="$PWD/${OUT_DIR}/tmp" \
  MOUMOU_SEARCH_PROVIDER=serpapi \
  .venv/bin/python -u -m moumou --tasks eval/tasks --scenario "${SCENARIO}" \
  --llm-profile deepseek --human files --quality-review human \
  --require-declared-inputs --execution-progress --approval-mode auto \
  --search-requests 160 --task-timeout 300 --scenario-timeout 1800 \
  --max-steps 240 --max-tokens 24000000 --opening-context-tokens 16000 \
  --compact-trigger-tokens 600000 --compact-target-tokens 400000 \
  --max-request-tokens 610000 --max-tool-result-chars 8192 \
  --out "${OUT_DIR}/run" --plan | tee "${OUT_DIR}/preview.json"

# 第 2 步：确认 preview.json 无误后，去掉 --plan 正式运行
PATH="$PWD/.venv/bin:$PATH" PYTHONPATH=src TMPDIR="$PWD/${OUT_DIR}/tmp" \
  MOUMOU_SEARCH_PROVIDER=serpapi \
  .venv/bin/python -u -m moumou --tasks eval/tasks --scenario "${SCENARIO}" \
  --llm-profile deepseek --human files --quality-review human \
  --require-declared-inputs --execution-progress --approval-mode auto \
  --search-requests 160 --task-timeout 300 --scenario-timeout 1800 \
  --max-steps 240 --max-tokens 24000000 --opening-context-tokens 16000 \
  --compact-trigger-tokens 600000 --compact-target-tokens 400000 \
  --max-request-tokens 610000 --max-tool-result-chars 8192 \
  --out "${OUT_DIR}/run"
```

### 3.3 盯盘观察规范

- 每 **90–120 秒**检查一次 `${OUT_DIR}/run/active.json`、`${OUT_DIR}/run/${SCENARIO}/human/pending/` 和 `trace.jsonl` 尾部：
  - 发现待澄清问题或最终人工审阅请求时，及时按正常需求/真实质量判断应答；
  - 重点留意场景一是否**零次**触发 `pip install` 审批；
  - 若同一节点连续 2 次观察（>180s）无新事件，检查最后一条 `llm_request_started` 与网络状态，确认 30s 空闲超时重试是否正常触发。

---

## 四、Browser UI 专项快速验收清单（5 分钟小任务即可）

> 注：若主工作树 `.venv` 尚未安装 `fastapi`/`uvicorn`，先确保在带 `[web]` 依赖的 Python 环境中启动：
> `PYTHONPATH=src <python-with-web> -m moumou.web --port 8765 --approval-mode auto`

1. 打开 `http://127.0.0.1:8765`，确认底部输入框旁出现 **「思考强度」下拉框**（默认 `轻度（推荐）`，可选 `关闭（极速）` / `深度` / `最强`），刷新页面后所选项仍保留；
2. 用 `轻度（推荐）` 提交一个简短小任务（例如要求用标准库写一个小工具并附带 README），核对：
   - 生成的 `runs/web/<id>/test.json` 中记录 `"reasoning_effort": "low"`；
   - 实时进度正常刷新、待审阅卡片可批准；
   - 运行进入终态后，浏览器开发者工具 Network 中 `/events` SSE 连接自动关闭，**不再持续报错重连或每 0.65s 后台刷盘**；
3. 用 `--approval-mode manual` 启动一次验证：让 Agent 删除工作区临时文件时，**必须弹出人工审批**（不再被静默自动放行）。

---

## 五、复测完成后的指标统计命令与汇报模板

每跑完一个场景，直接运行下面这段只读统计命令，即可输出与旧基准完全同口径的对比数据：

```zsh
PYTHONPATH=src .venv/bin/python -c '
import json, sys
from pathlib import Path
from datetime import datetime

run_dir = Path(sys.argv[1])   # 例: runs/retest-speedup/scenario_1-xxx/run/scenario_1
spans = [json.loads(l) for l in (run_dir / "trace.jsonl").open() if l.strip()]
def ts(s): return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
def union(iv):
    iv = sorted((a, b) for a, b in iv if b > a)
    m = []
    for a, b in iv:
        if m and a <= m[-1][1]: m[-1] = (m[-1][0], max(m[-1][1], b))
        else: m.append((a, b))
    return sum(b - a for a, b in m)

llm = [(ts(s["t0"]), ts(s["t1"])) for s in spans if s["kind"] == "llm"]
exc = [(ts(s["t0"]), ts(s["t1"])) for s in spans if s["kind"] == "task" and s["name"] == "execution"]
t0, t1 = min(ts(s["t0"]) for s in spans), max(ts(s["t1"]) for s in spans)

calls = out_tok = in_tok = hit_tok = vis_c = reason_c = single_tc = 0
for line in (run_dir / "dialogue.jsonl").open():
    d = json.loads(line)
    if d.get("event") == "llm_response":
        r = d["response"]
        calls += 1
        out_tok += r.get("tokens_out") or 0
        in_tok += r.get("tokens_in") or 0
        hit_tok += r.get("cache_hit_tokens") or 0
        reason_c += len(r.get("reasoning_content") or "")
        tcs = r.get("tool_calls") or []
        if len(tcs) == 1: single_tc += 1
        vis_c += len(r.get("content") or "") + len(json.dumps(tcs, ensure_ascii=False))

print(f"Wall clock:         {(t1-t0)/60:.2f} min ({t1-t0:.1f}s)")
print(f"LLM calls:          {calls} (1-tool-only: {single_tc}/{calls} = {single_tc/max(calls,1)*100:.1f}%)")
print(f"LLM sum / union:    {sum(b-a for a,b in llm):.1f}s / {union(llm):.1f}s ({sum(b-a for a,b in llm)/max(union(llm),1):.2f}x)")
print(f"Exec sum / union:   {sum(b-a for a,b in exc):.1f}s / {union(exc):.1f}s ({sum(b-a for a,b in exc)/max(union(exc),1):.2f}x)")
print(f"Tokens in / hit:    {in_tok:,} / {hit_tok:,} (hit_rate={hit_tok/max(in_tok,1)*100:.2f}%)")
print(f"Tokens out:         {out_tok:,} (vis_chars={vis_c:,}, reason_chars={reason_c:,})")
' "${OUT_DIR}/run/${SCENARIO}"
```

复测完成后，把三场景的上述输出连同 `test.json` 中的 `execution_elapsed_s`、`human_wait_s`、以及质量复核结论反馈给用户即可决定是否将 `integrate/browser-ui-baseline` 合并进 `main`。
