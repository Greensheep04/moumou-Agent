# 02 · 模型适配与上下文管理层

> **覆盖模块**：`src/moumou/adapters/llm.py`（230 行）、`src/moumou/eval/school_stream.py`（616 行）、`src/moumou/context/`（7 个文件，1,233 行：`builder.py`, `compactor.py`, `lineage.py`, `tokens.py`, `board.py`, `observation.py`）。

---

## 一、模块职责与协作流

```mermaid
flowchart LR
    CB["ContextBuilder<br/>4层上下文组装"] --> AC["AgentContext<br/>消息序列与工具输出限长落盘"]
    AC --> CMP["Compactor<br/>3层渐进压缩"]
    CMP --> TB["TokenBudget<br/>启发式估算 + EMA校准"]
    TB --> LLM["DeepSeekClient (buffered)<br/>或 SchoolStreamClient (SSE)"]
    LLM -->|"tokens_in 反馈"| TB
    BD["ConclusionBoard"] --> CB
    LN["lineage.py<br/>祖先目标不可变引用"] --> CB
```

1. **LLM 适配层**：
   - `DeepSeekClient`（`adapters/llm.py`）：基于 `httpx.AsyncClient` 的默认非流式（buffered）客户端，负责 OpenAI 兼容 `/chat/completions` 请求、429/502/503/504 指数退避重试（默认 `max_retries=2`）、HTTP 逐次尝试诊断（`diag`）以及 usage 解析。
   - `SchoolStreamClient`（`eval/school_stream.py`）：继承自 `DeepSeekClient` 的可选 SSE 流式客户端，支持 `reasoning_effort="none"`、`completion_cap`、`max_content_chars`、`tool_choice="required-when-tools"` 以及首字节前的瞬态 HTTP 重试。
2. **上下文管理层（`context/`）**：
   - `ContextBuilder`（`builder.py`）：按优先级组装 4 层开场上下文——**不可裁剪层**（角色 + 当前任务与验收 + 已记录人工问答 + 祖先目标引用）与**可降级层**（上游依赖报告 + 角色结论板 + 长期记忆教训）。
   - `AgentContext`（`builder.py:260-346`）：维护单次执行的 `messages` 列表；工具输出超 `max_tool_result_chars` 时按 2/3 头 + 1/3 尾截断，并把全文持久化到 `.evaluation/tool_outputs/{call_id}-{stream}.txt` 供按需回读。
   - `Compactor`（`compactor.py`）：三层压缩——Layer 1 折叠旧工具结果（保留 error/exit_code/artifacts/引用路径，优先压缩最旧的非失败输出）→ Layer 2 按“assistant + 配对 tool”完整回合从最早开始删除（默认保留最近 4 个回合）→ Layer 3 LLM 摘要（默认关闭）。
   - `TokenBudget`（`tokens.py`）：按 `ASCII / 4 + 非ASCII / 1.5` 估算请求（含 tools Schema），并用实测 `tokens_in` 做 `alpha=0.3` 的 EMA 矫正系数（存入 `moumou.db` `meta.token_correction`）。
   - `ConclusionBoard`（`board.py`）：在 `moumou.db` 的 `conclusions` 表中为每角色保存最近 3 条历史任务摘要。
   - `lineage.py`：沿 `parent_id` 向上回溯祖先任务原始目标并计算 SHA-256，防止子任务委派时丢失上游关键约束。

---

## 二、重大性能发现（实证定位）

### 2.1 【头号模型侧瓶颈】`deepseek-flash` 隐藏推理 token 占比 45%–55%，且适配器静默丢弃 `reasoning_content`

对三场景最终复测 `dialogue.jsonl` 的定量核算显示：

| 场景 | 模型调用次数 | 总耗时（LLM 累计） | `tokens_out` | 可见输出字符（正文+工具参数） | 估算可见 token | **估算隐藏推理 token（占比）** | 实测输出吞吐 |
|---|---:|---:|---:|---:|---:|---:|---:|
| 场景一 | 395 | 1,734.9 s | 311,983 | 650,105 | ~171,080 | **~140,903（45.2%）** | 179.8 tok/s |
| 场景二 | 419 | 1,764.5 s | 283,461 | 488,082 | ~128,443 | **~155,018（54.7%）** | 160.6 tok/s |
| 场景三 | 359 | 1,548.7 s | 273,986 | 548,531 | ~144,350 | **~129,636（47.3%）** | 176.9 tok/s |

极端个案触目惊心：
- 场景一 Task 2 某次仅发出 **246 字符 `shell` 命令**的调用，消耗了 **6,952 output tokens、耗时 34.0 秒**；
- 场景二 Task 2 某次仅发出 **427 字符 `run_python` 代码**的调用，消耗了 **5,376 output tokens、耗时 28.6 秒**。

**代码根因（`adapters/llm.py:139, 195-230`）**：
1. `DeepSeekClient.chat()` 发送的 payload 仅包含 `{"model", "messages", "temperature": 0.2, "tools", "tool_choice": "auto"}`，**未控制思考模式/推理预算**（而 `eval/school_stream.py` 虽实现了 `reasoning_effort` 参数，但在评测和 Browser UI 中均默认关闭且使用 `buffered` 传输）；
2. `DeepSeekClient._parse()` 仅提取 `msg.get("content")` 与 `msg.get("tool_calls")`，**完全丢弃了 `msg.get("reasoning_content")`**。这导致两个恶果：
   - 开发者在 `dialogue.jsonl` 里看不到隐藏思考正文，误以为是模型慢或写文件慢；
   - 在多轮工具调用（Interleaved Thinking）中，丢弃同轮次内的 `reasoning_content` 会迫使模型每一步微操都“失忆重想”，把 400 次微步的思考开销成倍放大！

### 2.2 `DeepSeekClient` 为非流式 buffered 传输，缺乏首字/空闲超时检测

- `adapters/llm.py:156` 使用 `await self._http().post(...)` 等待整包返回。当单次输出大文件（如 65 KB HTML 幻灯片）需 50–65 秒时，无法区分“正常高速吐字中”与“服务端死连接卡死”，只能被迫把 HTTP 超时设到 120s–300s，从而在真正卡死时白白浪费数分钟。
- **对比**：`SchoolStreamClient` 已具备 SSE 逐块接收能力，但被孤立在 `eval/` 目录中，默认 CLI 和 `web/worker.py` 均未接入，且尚未补充“单 chunk 空闲超时（idle read timeout）”。

### 2.3 前缀缓存调查（`docs/CACHE-PREFIX-INVESTIGATION.md`）独立复盘

- **已解决得很好的部分（P0）**：历史版本每步修改 `messages[0]`（system prompt）里的剩余步数/时间，导致 DeepSeek 前缀缓存命中率暴跌至 **5.26%**。改为通过 `worker.py:_append_budget_notice` 追加到消息末尾后，三场景实测命中率恢复并稳定在 **96.08%–96.70%**，API 费用压低至每场景仅 ~¥2.3–¥2.9。
- **未收口的技术债**：
  1. **P1（`worker.py:721`）**：每次 `ask_human` 返回后调用 `ctx.replace_opening()` 重写开场两段消息，仍会造成一次全前缀缓存失效（多问场景下代价上升）；
  2. **P2（`eval/quote_handoff.py:226`）**：向 system prompt 写入动态时间戳 `"observed_at"`，影响跨节点/同角色开场前缀复用；
  3. **P3（`eval/report.py:930-932, 990-1110`）**：调查文档明确要求在报告层输出 `cache_hit_rate` 及 `< 0.5` 告警，但只改了 `eval/human.py` 和 `eval/cli.py`，`eval/report.py` 遗漏未改；
  4. **新副作用**：`_append_budget_notice` **每一步**都往对话末尾插一条 `role: user` 通知消息，60 步节点会累积 60 条额外的 `user` 提示，虽保住了前缀缓存，却不断打断工具链上下文并向模型注入预算焦虑。

---

## 三、优化建议汇总（供方案评审）

1. **按任务/步骤分级控制思考模式（最高 ROI）**：确认官方 `deepseek-flash` API 支持的思考开关（如 `thinking: {"type": "disabled"}` 或 `reasoning_effort`）——对常规工具执行/检查/格式化步骤关闭或降级思考，仅在 Lead 规划、复杂调试或核心架构决策时启用思考；若启用思考，在 `LLMResponse` 和 `AgentContext` 中按协议正确保留/清理 `reasoning_content` 并落盘可观测。
2. **将流式客户端下沉至 `adapters/llm.py` 并统一接入 CLI 与 Browser UI**：增加 `connect=10s / read_idle=30s / total=120s` 分段超时，彻底消灭“死连接挂满 300s”故障。
3. **精简预算通知频率**：仅在剩余预算首次跨过阈值（如 50% / 20% / 收尾线）或距离上次提示超过 N 步时注入一次通知，而非每步追加 `user` 消息。
