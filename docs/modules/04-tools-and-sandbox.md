# 04 · 工具生态与安全隔离层

> **覆盖模块**：`src/moumou/tools/`（11 个文件，2,274 行）、`src/moumou/sandbox/`（6 个文件，475 行）、`src/moumou/workspace/`（2 个文件，366 行）。

---

## 一、23 个工具全景清单（`codex/browser-ui@a998108` 基线）

系统共实现 **23 个工具**（18 个默认注册工具 + 5 个评测/溯源扩展工具），通过 `ToolRegistry`（`tools/registry.py`）将 Pydantic/JSON Schema 扁平化后下发给模型：

| 分类 | 工具名 | 文件 | `action_class` | 默认超时 | 职责与现状备注 |
|---|---|---|---|---:|---|
| **控制标记** | `submit_plan` | `builtin.py` | `fs_read` | 1s | 委派子任务与恢复计划（**全库最重 Schema**，嵌套 `RoleDraft/ResumeSpec/SubtaskSpec/Acceptance(anyOf)`） |
| | `submit_result` | `builtin.py` | `fs_read` | 1s | 提交交付结果与 `files` / `acceptance_files` |
| | `ask_human` | `builtin.py` | `fs_read` | 1s | 向人类澄清问题（`codex/browser-ui` 新增 `options` 2..12 项单选卡片） |
| | `report_blocked` | `builtin.py` | `fs_read` | 1s | 子任务向父节点上报缺件/阻塞 |
| | `submit_revision` | `builtin.py` | `fs_read` | 1s | **冗余工具**：`revision.py` 自带独立 Schema，却仍在 `default_tools()` 中注册并塞进每个 Agent 的工具清单 |
| | `echo` | `builtin.py` | `fs_read` | 5s | **遗留调试工具**：仍在 `default_tools()` 中暴露给生产 Agent |
| **文件系统** | `read_file` | `filesystem.py` | `fs_read` | 30s | UTF-8 读/分页读（8 KiB 预览；分页元数据通过 `stderr` 返回） |
| | `write_file` | `filesystem.py` | `fs_write` | 30s | 覆写/追加 UTF-8 文件（自动建父目录） |
| | `apply_patch` | `filesystem.py` | `fs_write` | 30s | 单次精确子串替换（文件上限 1 MiB） |
| | `list_files` | `filesystem.py` | `fs_read` | 30s | 递归列出工作区文件（8 KiB 截断） |
| | `search_files` | `filesystem.py` | `fs_read` | 30s | 纯 Python 遍历全文子串搜索（文件 ≤1 MiB），`stderr` 附带 270 字符冗长覆盖说明 |
| | `delete_file` | `filesystem.py` | `fs_delete` / `external_write` | 30s | 删工作区文件/目录；`codex/browser-ui` 新增 `external_target()` + `dir_fd` TOCTOU 校验的受审外部单文件删除 |
| | `check_delivery` | `filesystem.py` | `fs_read` | 30s | 预检交付声明与引用闭包；**Schema ~770 字符**，其中 `acceptance_files/freeze_candidate/open_required_items` 在工具自身 `execute()` 中被忽略（仅由 `worker.py` 拦截处理） |
| **代码执行** | `shell` | `execution.py` | `shell` / `install` / `external_write` | 120s | 执行 shell 命令（有 `execution_root` 时走沙箱）；前后双次全工作区 SHA-256 扫描 |
| | `run_python` | `execution.py` | `shell`（继承自 `ShellTool`） | 120s | 执行 `.py` 文件或内联 `code`（写 `.p1-*.py` 临时脚本）；同样做双次全工作区扫描 |
| **版本控制** | `git` | `git.py` | `git_commit` | 40s | 结构化本地 `status/diff/add/commit/log/branch/merge`；读操作与写操作共用 `git_commit` 权限类 |
| | `git_push` | `git.py` | `git_push` | 70s | 推送单分支并脱敏 URL 凭证 |
| **搜索与溯源** | `web_search` | `search.py` | `network` | 30s | Tavily / SerpApi 检索（1–5 条，8 KiB 截断）；评测态由 `SearchBudgetTool` 包装限额与缓存 |
| | `source_history` | `source.py` | `fs_read` | 10s | 查询共享来源历史索引（64 KiB 上限） |
| | `read_source` | `source.py` | `network` | 25s | 仅抓取已注册公网 URL（SSRF 防护、IP 绑定 TLS、DoH 兜底、禁压缩、禁 PDF、1 MiB 上限） |
| | `verify_source_quote` | `source_quote.py` | `fs_read` | 10s | 按精确 `metadata_sha256` 在已存网页正文中做字面子串核验 |
| | `verify_artifact_quote` | `artifact_quote.py` | `fs_read` | 10s | 核验工作区文件 UTF-8 码点区间 `[start, end)` 与来源正文字面匹配（支持最多 12 条批处理；Schema 因顶层与 `checks.items` 双写而极大） |
| | `source_access_audit` | `source_audit.py` | `fs_read` | 10s | 审计各角色实际阅读过的来源版本与字符区间并集 |

---

## 二、安全隔离与工作区层（`sandbox/` + `workspace/`）

| 模块 | 实现机制 | 真实安全边界与平台局限 |
|---|---|---|
| `sandbox/local.py` (`LocalJail`) | 路径规范化 + 禁 `.git` / Windows 保留名 / `.evaluation`（产物解析时） | 仅应用层路径守卫，**不是**操作系统级沙箱 |
| `sandbox/workspace.py` | 调用 macOS `/usr/bin/sandbox-exec -p <SBPL>`：仅允许写入当前角色工作区与 `/dev/null`，禁读 `.env*` 与其他角色目录，默认仅允许 `localhost:*` 网络 | **仅 macOS 可用**（Linux / Windows 上 `workspace_sandbox_available()` 恒返回 `False`，强制退回每条命令人工审批或无 OS 隔离）；苹果已标记 `sandbox-exec` 为弃用；主机上 `private_root` 之外的非 `.env*` 文件仍可读 |
| `sandbox/process.py` + `winjob.py` | POSIX `start_new_session=True` + `os.killpg`；Windows `CREATE_SUSPENDED` + Job Object `KILL_ON_JOB_CLOSE` | 仅做进程树清理与输出限长，Windows 端无文件系统/网络隔离 |
| `workspace/git.py` (`GitWorkspaces`) | 每 `(project, conv)` 建种子裸仓 + 每 Agent 独立 linked worktree；交付集成用临时 git index 做三方 `git apply --cached --3way` 冲突检测 | 仅在 `--workspace git` 模式启用（当前 Mid Test 固定团队默认用 `StableRoleWorkspace` 包装 `LocalDirs`） |

---

## 三、性能热点与技术债清单

1. **【工具 Schema 严重膨胀 + 全量广播】`tools/registry.py` + `eval/team.py:842`**
   - `configure_team` 把全部工具不分角色地广播给每个成员（`tools = sorted(engine.tools.names())`），导致实测首轮仅 `tools` 字段就消耗 **6,145 tokens**！
   - `echo`、`submit_revision` 等无用/重复工具常驻列表；`ToolRegistry.subset()` 每次调用都对全量注册工具重跑 `flatten_schema()` 且无缓存。
   - **优化**：踢出 `echo`/`submit_revision`、按角色分发最小工具集（例如软件场景不需要 4 个引文核验工具，非 Lead 角色不需要 `submit_plan`，写手不需要 `source_access_audit`）、精简工具描述并缓存 Schema，预计首轮 `tools_tokens` 可砍掉 **50%–65%**。

2. **【双次全工作区 SHA-256 哈希风暴】`tools/execution.py:18-29, 65, 83`**
   - 每次 `shell` 或 `run_python` 前后各跑一次 `snapshot(jail)`，逐字节 SHA-256 哈希工作区内所有文件（仅跳过 `.p1-*` 和 `.tool-tmp`，连 `__pycache__`/`.venv`/`node_modules` 都不跳）。
   - 三场景中 `shell` + `run_python` 合计被调 **164–279 次/场景**，意味着每个场景平白执行 **328–558 次全工作区遍历与哈希**，且 `_walk()` 对每个节点同时执行 `Path.resolve()` 和 `os.lstat()`。
   - **优化**：用 `(mtime_ns, size, ino)` 轻指纹做变更初筛，仅对发生变化的文件做哈希，并默认忽略 `__pycache__`、`.pytest_cache`、`.evaluation` 等目录。

3. **【`read_source` 全局锁串行化跨 Agent 网络抓取】`tools/source.py:138, 335-349`**
   - `async with self._lock:` 包裹了长达 15 秒的 `await self._fetch(url)`，导致多个并发子代理（如场景三的 `research` 和 `risk`）拉取完全无关的网页时被迫排队串行！
   - 同时每次请求重建 `httpx.AsyncClient`（无连接池复用），并强制 `Accept-Encoding: identity` 拒绝 gzip/br 压缩响应（既拖慢传输又触发部分 CDN 拒绝）。
   - **优化**：改为按规范化 URL 粒度的 `in-flight Future` 去重（参考 `SearchBudgetTool` 已有模式），共享连接池，允许安全解压（带解压后字节上限防护）。

4. **【事件循环上的同步阻塞与算法放大】**
   - `sandbox/process.py:169-170`：子进程等待循环存在 `while proc.returncode is None: await asyncio.sleep(0.01)` 轮询，且每次 shell 字符串命令都新建/删除临时目录来写 `python3` 包装脚本；
   - `tools/artifact_quote.py:94-124, 260, 279`：单次引文核验把最多 1 MiB 的产物文件**完整读 4 遍**（一次 12 条批处理最多读 48 MiB）；
   - `tools/source_audit.py:310-319`：输出超 32 KiB 时逐条删减并全量重算所有版本的 SQLite+blob 校验，呈 **O(N²)** 复杂度；
   - `workspace/git.py:73, _integrate`：单把全局 `RLock` 串行化全部同步 `subprocess.run`，集成 N 个文件触发 `~5N+15` 次顺序 `git` 子进程启动；
   - `tools/source*.py` 与 `tools/filesystem.py` 存在多处直接反向导入 `moumou.eval.*` 的跨层耦合。

5. **【环境能力对模型不可见】`tools/execution.py` + `sandbox/workspace.py`**
   - 代理事先不知道当前 `.venv` **没有 `pip`、已内置 `pytest`**，导致场景一 Task 1 模型自主选了 Flask 后连续触发 **6 次安装审批、白白浪费约 4 分钟**（且 `requests_package_install` 正则既会漏检也会对普通 `echo` 误报）。应在运行环境摘要中直接声明已安装包/无 `pip` 事实。
