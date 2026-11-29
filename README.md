# Moumou 多智能体协作系统

[简体中文](README.md) · [English](README.en.md)

**Moumou** 是一个可本地运行的多智能体协作助手。你只需用自然语言描述目标，Moumou 会自动组建一支多角色 AI 团队分工协作——拆解任务、在独立工作区中编写代码或文档、上网查证、自我验收，并在遇到歧义或需要拍板的关键节点向你确认，最终交付完整成果。

你可以直接通过开箱即用的**浏览器桌面工作台（GUI）**实时观看团队思考与干活，也可以通过命令行运行自动化任务。

---

## 一、Moumou 能帮你做什么？

- **软件与脚本开发**：自动分工完成代码编写、测试验证与使用文档整理。
- **调研分析与报告撰写**：自动检索信息、核对事实与引文、生成结构化 Markdown 报告或可交互 HTML 演示文稿。
- **多轮持续协作**：在同一会话内记住上一轮的工作区文件与团队上下文，随时追发新要求继续迭代。
- **可控、透明、可介入**：所有操作都在隔离的工作区进行，高风险动作或需求歧义会自动暂停向你确认，你也可以对阶段交付提出修改意见让团队局部返工。

---

## 二、它大致是怎么工作的？（架构一览）

Moumou 采用「人类委托人 + 主规划协调 + 专职子代理并行协作」的分层架构：

```mermaid
flowchart LR
    U["你（人类用户）"] <-->|"提需求 / 澄清 / 审阅 / 追发"| UI["浏览器桌面工作台 (GUI)<br/>或命令行终端"]
    UI --> PLAN["主规划与调度中心<br/>自动拆解并行/串行任务"]
    PLAN --> TEAM["多角色子代理团队<br/>各自在私有隔离工作区执行工具"]
    TEAM --> CHECK["自动验收与人工把关<br/>支持局部返工与安全审批"]
    CHECK --> OUT["最终交付物与经验记忆<br/>Markdown / 代码 / HTML 幻灯片"]
```

- **浏览器桌面工作台**：零前端构建依赖的本地网页界面，实时推送团队工作状态与完整产物，支持宽屏预览与下载。
- **智能编排与隔离执行**：每个角色只操作自己的私有工作区，互不干扰，避免误改你的本地项目文件。
- **长期经验沉淀**：团队会自动总结执行经验，在后续同类任务中持续复用。

> 想深入了解底层实现、接口协议与模块设计？请查阅 [系统架构文档](docs/ARCHITECTURE.md) 与 [浏览器工作台技术文档](docs/modules/06-ui-and-browser.md)。

---

## 三、快速开始：安装、配置与启动 GUI

### 第 1 步：下载代码并安装环境

需要 **Python 3.11 或更高版本**。

**macOS / Linux：**

```zsh
git clone https://github.com/Greensheep04/moumou-Agent.git
cd moumou-Agent

python3 -m venv .venv
source .venv/bin/activate
python -m pip install -e ".[web,p2,dev]"
```

**Windows（以 Conda `nlp` 环境为例）：**

```powershell
git clone https://github.com/Greensheep04/moumou-Agent.git
cd moumou-Agent

conda activate nlp
python -m pip install -e ".[web,p2,dev]"
```

### 第 2 步：配置模型 API 密钥

先复制一份环境变量模板为 `.env`（`.env` 已被自动忽略，不会上传到 Git）：

```zsh
# macOS / Linux
cp .env.example .env

# Windows PowerShell
Copy-Item .env.example .env
```

打开 `.env` 填入你的 API Key：

- **使用官方 DeepSeek API（推荐默认）**：
  ```ini
  MOUMOU_LLM_PROFILE=deepseek
  DEEPSEEK_API_KEY_OFFICIAL=你的DeepSeek密钥
  MOUMOU_DEEPSEEK_REASONING_EFFORT=low
  ```
- **使用其他兼容接口 / 课程网关**：
  ```ini
  MOUMOU_LLM_PROFILE=hkgai
  DEEPSEEK_API_KEY=你的网关密钥
  DEEPSEEK_MODEL=模型名称
  DEEPSEEK_BASE_URL=接口地址
  ```
- **如需联网检索（可选）**：填入 `TAVILY_API_KEY`（或切换 `MOUMOU_SEARCH_PROVIDER=serpapi` 填入 `SERPAPI_API_KEY`）；纯本地任务可留空。

### 第 3 步：启动浏览器桌面工作台（GUI）

在仓库根目录运行：

```zsh
python -m moumou.web --host 127.0.0.1 --port 8765
```

然后在浏览器打开 **`http://127.0.0.1:8765`** 即可开始使用！

常用选项：
- `--port 8765`：按需更换本地端口（默认仅监听本机 `127.0.0.1`，保障本地安全）。
- `--approval-mode auto|workspace|manual`：调整高风险操作的确认严格度（默认 `workspace`）。

> **贴心提示**：网页空闲挂着不跑任务时**不会产生任何 API 费用**，且已完成会话会自动停止实时推送，几乎不占用电脑 CPU 与内存。

---

## 四、浏览器桌面工作台怎么用？

打开网页后，界面采用清爽的三栏桌面布局（左右侧栏均可随时折叠，右上角支持暖米色浅色 / 深色模式一键切换）：

1. **输入需求并选择思考深度（底部输入区）**
   - 用自然语言写清你的目标与期望成品，按 **`Ctrl / ⌘ + Enter`** 即可发送。
   - 点击底部「思考强度」按钮，会向上弹出 4 个档位供选择：**关闭（极速）**、**轻度（推荐）**、**深度**、**最强**，按任务复杂度随手切换。
2. **一处看懂团队正在干什么（中央对话区）**
   - 团队连续的思考过程与工具操作会整合成**一条简洁的无边框实时状态行**，动态显示当前动作与耗时；点击该行即可展开完整工作轨迹与模型思考思路。
   - 当代理需要你澄清细节、授权操作或审阅成品时，会在下方弹出交互卡片：既可以直接点选推荐选项，也可以自由补充约束；审阅成品时支持**批准交付**或**打回局部修改**。
3. **追踪子代理与宽屏预览交付物（右侧详情栏）**
   - 顶部滑动页签切换 **「子代理」**、**「工作区」**、**「交付物」**。
   - 在 **子代理** 中可以看到每个角色的实时状态与进度，点击展开后支持「聚焦此代理」，只看某一个角色的工作流。
   - 在 **工作区 / 交付物** 中点击任意 Markdown 文档、源码或 HTML 幻灯片，即可弹出居中宽屏安全预览并支持一键下载。
4. **同一会话继续追发（多轮迭代）**
   - 任务完成后，输入框会自动进入「在当前会话继续追发」模式，可直接接着提新需求（自动继承之前的文件与记忆），也可一键切换为开启全新会话。
5. **左侧会话管理**
   - 自动记录所有历史运行，并支持导入本地已保存的运行目录进行可视化回看。

---

## 五、命令行使用（可选）

除了浏览器桌面端，Moumou 也保留了完整的命令行运行与离线测试入口：

```zsh
# 查看内置评测任务计划（不调用模型）
python -m moumou --plan

# 启动命令行交互运行
python -m moumou

# 运行本地单元测试套件
python -m pytest -q
```

---

## 六、更多文档

- **近期更新了什么？** → [更新日志](CHANGELOG.md)
- **想了解系统架构与设计思路？** → [系统架构](docs/ARCHITECTURE.md)
- **想了解桌面浏览器工作台的实现细节？** → [终端与浏览器界面技术文档](docs/modules/06-ui-and-browser.md)
- **遇到安装或运行问题？** → [环境配置说明](docs/SETUP.md) · [常见问题 FAQ](docs/FAQ.md)
- **查看完整模块源码说明与接口约定** → [接口说明](docs/INTERFACES.md) · [上下文与记忆](docs/CONTEXT-MEMORY.md) · [子代理机制](docs/SUBAGENTS.md)
