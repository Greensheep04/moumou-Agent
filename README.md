# Moumou 多智能体协作系统

[简体中文](README.md) · [English](README.en.md)

Moumou 是一个面向上下文受控、工具沙盒隔离与人机协同（Human-in-the-Loop）的多智能体协作系统。系统能够将人类目标自动拆解为并行/串行任务图（DAG），按角色委派给专职子代理在私有工作区中执行工具，在歧义、高风险操作与阶段审阅处与人协作，并持久化经验与完整证据链。

**技术栈**：Python 3.11+ · asyncio · SQLite · Pydantic v2 · FastAPI + Uvicorn + SSE（零构建原生 HTML/CSS/JS 桌面浏览器工作台） · DeepSeek / 课程 HKGAI API · Tavily / SerpApi 联网检索。

> **2026-11-30 主干最终基线（`main`）**：
> - **全新桌面浏览器工作台（`src/moumou/web/`）**：暖米色与赤陶橙主题（支持深/浅色切换）、单行无边框实时工作轨迹（合并思考过程、工具调用与里程碑，点击展开完整轨迹）、活子代理监控与一键聚焦、同会话连续追发（`POST /api/runs/{id}/followup`）、内置 Markdown 渲染与沙盒 HTML 幻灯片宽屏预览、向上弹出式思考强度选择器。
> - **全链路提速与稳定加固（P0/P1 + R1–R6）**：离线回归 **1,851 passed / 59 skipped / 0 failed**；官方 `deepseek-flash`（`reasoning_effort="low"`）Mid Test 三场景同版本复测达成 **6/6 根任务 `DONE`、6/6 机器验收 `true`、6/6 独立质量复核通过**（总纯执行 `43.86m` vs 旧基准 `70.8m`，LLM 总调用 `383` vs `1,149` 降幅 **`-66.7%`**，全程 `0` 超时 / `0` 重试 / `0` 人工工具审批，平均前缀缓存命中 `93.6%`）；Final Test Task Package 3（Campus Accessibility News Report）已通过桌面浏览器工作台实测并验收通过。
> - 完整演进记录见 [更新日志](CHANGELOG.md)、[浏览器工作台技术文档](docs/modules/06-ui-and-browser.md) 与 [宏观架构演进与踩坑复盘](docs/modules/08-performance-and-tech-debt.md)。

---

## 一、快速部署与启动（5 分钟上手）

### 1. 克隆仓库并安装依赖

要求 **Python 3.11+**。推荐安装 `web`（浏览器桌面端）与 `dev`（测试套件）可选依赖；如需 Rich 终端界面可额外加 `p2`：

```zsh
# 1. 克隆项目并进入仓库目录
git clone https://github.com/Greensheep04/moumou-Agent.git
cd moumou-Agent

# 2. 创建并激活虚拟环境（macOS / Linux）
python3 -m venv .venv
source .venv/bin/activate

# 3. 安装核心包 + 浏览器工作台（FastAPI / Uvicorn）+ 测试依赖
python -m pip install -e ".[web,p2,dev]"
```

Windows（Conda `nlp` 环境）等价命令：

```powershell
conda activate nlp
python -m pip install -e ".[web,p2,dev]"
```

### 2. 配置 API 密钥（`.env`）

复制配置模板并填入你自己的密钥（`.env` 已在 `.gitignore` 中排除，**切勿提交真实密钥**）：

```zsh
# macOS / Linux
cp .env.example .env

# Windows PowerShell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

在 `.env` 中按需填写以下字段：

| 配置项 | 说明 | 示例 / 默认值 |
| --- | --- | --- |
| `MOUMOU_LLM_PROFILE` | 默认模型配置档位：`deepseek`（官方 DeepSeek）或 `hkgai`（课程网关） | `deepseek` |
| `DEEPSEEK_API_KEY_OFFICIAL` | 官方 DeepSeek API Key（`profile=deepseek` 时必填，申请见 platform.deepseek.com） | `sk-xxxx` |
| `MOUMOU_DEEPSEEK_REASONING_EFFORT` | 思考强度：`none`（极速）/ `low`（推荐默认）/ `high`（深度）/ `max`（最强） | `low` |
| `DEEPSEEK_API_KEY` | 课程 HKGAI 网关 Key（`profile=hkgai` 时必填） | `your-course-key` |
| `DEEPSEEK_MODEL` / `DEEPSEEK_BASE_URL` | 课程兼容接口模型名与网关地址 | `t2_hkgai-v3_fp8_1m_e7` / `https://api1.hkgai.net/v1` |
| `MOUMOU_SEARCH_PROVIDER` | 联网检索提供方（可选）：`tavily` 或 `serpapi` | `tavily` |
| `TAVILY_API_KEY` / `SERPAPI_API_KEY` | 对应的搜索 API Key（纯离线任务可留空） | `tvly-xxxx` |

### 3. 启动桌面浏览器工作台（Browser Desktop GUI）

在仓库根目录执行：

```zsh
# macOS / Linux（若未激活虚拟环境可用 PYTHONPATH=src .venv/bin/python 替代 python）
python -m moumou.web --host 127.0.0.1 --port 8765

# Windows
python -m moumou.web --host 127.0.0.1 --port 8765
```

启动后在浏览器打开 **`http://127.0.0.1:8765`** 即可使用。常用启动参数：
- `--port 8765`：自定义本地端口（仅绑定 `127.0.0.1` 回环地址，内置 Host 白名单、Cookie 会话与 Origin 校验）。
- `--approval-mode auto|workspace|manual`：切换工具审批策略（默认 `workspace`）。

> **资源与费用提示**：网页空闲挂在后台不运行任务时**不会产生任何模型 API 调用与费用**；已完成会话会自动关闭 SSE 轮询，空闲 CPU 占用约 `0%`、内存约 `40–80 MB`。

---

## 二、浏览器工作台使用指南

打开 `http://127.0.0.1:8765` 后，工作台分为清晰的三栏结构（左右侧栏均支持一键折叠，右上角支持暖米色浅色 / 暖浓缩深色模式切换）：

1. **发起任务与思考强度控制（底部输入区）**
   - 直接输入任务目标、约束与期望交付物，按 **`Ctrl / ⌘ + Enter`** 或点击「发送任务」即可启动。
   - 点击底部「思考强度」胶囊按钮向上弹选档位：`关闭（极速）` / `轻度（推荐）` / `深度` / `最强`，偏好会自动保存在本地浏览器。
   - 任务完成后，输入区会自动进入**「在当前会话继续追发」**模式，可直接追发第 2 轮、第 3 轮修改或扩展任务（完整继承当前工作区文件与团队记忆），也可一键切换为「开启新会话」。
2. **实时流式思考与单行无边框工作轨迹（中央对话区）**
   - 运行期间，同一轮连续的模型思考、工具调用（写文件 / 运行 Python / 检索 / 机器验收）与阶段里程碑会聚合为**一条轻量无边框状态行**，实时滚动最新动作与计时（如 `主规划代理 · 思考中：...  33s ›`）。
   - 点击该行可丝滑向下展开，按时间线查看完整的思考思路（thinking 全文）与每一步工具输入输出摘要。
   - 遇到代理需要澄清、高风险操作授权或阶段交付审阅时，对话流底部会弹出交互卡片：支持选项快捷键（`A/B/C`）+ 自由补充约束，审阅阶段支持**「批准交付」**或**「打回修改（`revise`，最多 2 轮增量返工）」**。
3. **活子代理监控、工作区与宽屏安全预览（右侧详情栏）**
   - 顶部三页签带平滑滑块切换：**`子代理`** / **`工作区`** / **`交付物`**。
   - **子代理**：按任务轮次展示各角色实时状态、思考步数、工具次数、耗时与最新动作；点击卡片平滑展开后可查看微动态、原始指令，并支持**「聚焦此代理」**（将中央时间线一键过滤为该代理专属轨迹）或跳转其工作区。
   - **工作区 & 交付物**：无抖动浏览各代理私有目录与不可变发布物，点击任意 `.md`、代码文件或 `.html` 幻灯片均可弹出居中宽屏预览（Markdown 安全渲染、HTML 幻灯片经独立沙盒 CSP 端点流畅交互演示），并支持一键下载。
4. **导入并回看历史运行（左侧栏）**
   - 左侧列表自动保存所有网页运行，也支持在底部「导入运行目录」填入本地 `runs/test/...` 路径，直接以可视化工作台方式复盘 CLI 评测历史。

---

## 三、文档导航

| 需要做什么 | 中文文档 | English |
| --- | --- | --- |
| 浏览全部演进与更新日志 | [更新日志](CHANGELOG.md) | [Changelog](CHANGELOG.en.md) |
| 桌面浏览器工作台架构与实现细节 | [终端与浏览器界面层](docs/modules/06-ui-and-browser.md) | [UI & Browser Workbench](docs/modules/06-ui-and-browser.en.md) |
| 性能调优、R1–R6 实测与工程踩坑复盘 | [性能诊断与架构踩坑记录](docs/modules/08-performance-and-tech-debt.md) | [Performance & Engineering Pitfalls](docs/modules/08-performance-and-tech-debt.en.md) |
| 安装细节、Windows 环境与排障 | [环境配置](docs/SETUP.md) · [常见问题](docs/FAQ.md) | [Setup](docs/SETUP.en.md) · [FAQ](docs/FAQ.en.md) |
| 理解路由、上下文、记忆与沙盒隔离 | [系统架构](docs/ARCHITECTURE.md) · [模块化源码指南](docs/modules/README.md) | [Architecture](docs/ARCHITECTURE.en.md) |
| 运行老师正式评测协议与复测手册 | [评测流程](docs/EVAL.md) · [复测指引](docs/RETEST-GUIDE.md) | [Evaluation](docs/EVAL.en.md) |
| 查看项目状态、接口契约与交付清单 | [项目状态](docs/STATUS.md) · [接口说明](docs/INTERFACES.md) · [交付清单](docs/DELIVERY.md) | [Status](docs/STATUS.en.md) · [Interfaces](docs/INTERFACES.en.md) · [Delivery](docs/DELIVERY.en.md) |

---

## 四、CLI 正式评测与框架验证

```zsh
# 1. 仅检查题源身份（不调用模型）
python -m moumou --plan

# 2. 运行正式老师多轮团队会话（eval/tasks/ 为唯一随附题库，结果写入 runs/test/<id>/）
python -m moumou

# 3. 从已有证据离线重建报告（不调用模型）
python -m moumou.eval.report --run runs/test/EXISTING_SESSION

# 4. 运行离线框架回归测试（1,851 passed）
python -m pytest -q
```

可选 Rich 终端文件会话挂接（P2）：

```zsh
# 终端一：以文件交互模式运行正式会话
python -m moumou --human files --out runs/test/P2_SESSION
# 终端二：挂接同一目录查看并回复待处理请求
python -m moumou.ui.cli --run runs/test/P2_SESSION
```

---

## 五、仓库结构

```text
src/moumou/
  contracts/      共享数据模型、任务状态机与 6 大端口协议
  orchestrator/   事件驱动调度、自主委派 DAG、审批 Gate、机器验收与恢复
  context/        四层上下文组装、三层预算压缩与结论板
  memory/         SQLite 角色隔离长期记忆、反思、评分衰减与淘汰
  trace/          JSONL 审计日志与 SQLite 投影恢复
  tools/          文件、批量补丁、Python、Shell、Git、联网搜索与引文核验工具
  sandbox/        私有工作区隔离与原生执行沙盒（含 macOS sandbox-exec 加固）
  adapters/       DeepSeek / HKGAI SSE 流式客户端、HumanIO 与通道适配器
  web/            FastAPI + SSE 桌面浏览器工作台（服务端、只读投影、后台 Worker 与原生 SPA）
  ui/             Rich 终端文件会话客户端与时间线回放
  eval/           正式老师多轮团队协议、交付质量闭包校验、指标与离线报告
  demo/           确定性框架演示

eval/tasks/       随附 Mid Test 原始题库（3 场景 × 2 连续任务）
tests/            全量离线契约、沙盒、编排与 Web UI 回归测试
docs/             中英文架构、接口、评测、模块源码指南与踩坑复盘
runs/             本地运行与评测产物（已排除在 Git 之外）
```

<details>
<summary>历史开发阶段验证留证（2026-11-18 至 2026-11-19，按各自冻结源码版本独立记录）</summary>

- `79a0dbaa…`（2026-11-19）：1,779 passed / 8 skipped / Ruff 0；三场景首题遇课程网关正文前 HTTP 502 结束为 `DEAD`。
- `73e1c969…` / `16981d95…`（2026-11-19）：分别记录 1,728 / 1,668 passed；各自保留原证据，不与后续主干 R6 成绩混算。
- `be0d3f57…` / `556d78fc…` / `8bc0c2ca…` / `8f7f8d23…`（2026-11-18）：分别记录 1,613 / 1,601 / 1,538 / 1,354 passed 及早期课程网关 HTTP 504 调查证据。完整分版本明细见 [性能与验证报告](docs/PERFORMANCE.md)。

</details>
