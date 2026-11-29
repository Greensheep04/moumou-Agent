# 双端点模型配置（HKGAI / DeepSeek 官方）

正式评测默认使用 DeepSeek 官方平台的 `deepseek-flash`。需要对照课程网关时，使用 `--llm-profile hkgai`。运行清单记录实际端点、模型和配置。

## 怎么切

| 方式 | 用法 |
| --- | --- |
| 命令行（单次运行） | `--llm-profile hkgai` |
| 环境变量（整场会话） | `MOUMOU_LLM_PROFILE=hkgai` |
| 不指定 | 默认 `deepseek` |

## 两个 profile

| profile | 端点 | 模型 | 密钥变量 | 超时 | 用途 |
| --- | --- | --- | --- | ---: | --- |
| `deepseek`（默认） | `https://api.deepseek.com` | `deepseek-flash` | `DEEPSEEK_API_KEY_OFFICIAL` 或 `MOUMOU_DEEPSEEK_API_KEY` | 300 s | 正式评测 |
| `hkgai` | `https://api1.hkgai.net/v1` | `t2_hkgai-v3_fp8_1m_e7` | `DEEPSEEK_API_KEY` | 180 s | 课程网关对照 |

正式评测为输出预留额度，再用独立的单次请求上限控制发送规模。

| Profile | 窗口 token | 输出预留 token | 输入理论上限 token | 压缩触发 / 目标 token | 单次请求上限 token | 工具单流预览字符 |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `deepseek` | 1,000,000 | 384,000 | 616,000 | 600,000 / 400,000 | 610,000 | 8,192 |
| `hkgai` | 1,000,000 | 384,000 | 616,000 | 600,000 / 256,000 | 300,000 | 4,000 |

`--plan` 和运行清单中的 `context_policy` 会显示生效的配置。触发值、目标和发送上限都包含消息和工具定义。DeepSeek 在保留近期完整回合后，可以发送低于发送上限的请求，即使没有达到回落目标。参数可按指定场景覆盖。 [DeepSeek 官方规格](https://api-docs.deepseek.com/zh-cn/quick_start/pricing/)

### 官方端点的模型清单（2026-11 实测）

`GET https://api.deepseek.com/models` 返回 **`deepseek-flash`** 与 **`deepseek-v4-pro`**。
默认型号取 **`deepseek-flash`**。它会产生 reasoning token，
因此单次调用比非推理型号慢一些。需要最省额度时可用
`MOUMOU_DEEPSEEK_MODEL=deepseek-chat` 覆盖（该别名未列入 /models 但实测可用）。

## API key 填在哪里

编辑仓库根目录的 `.env`（已 gitignore，不会被提交）：

```bash
# 课程网关
DEEPSEEK_API_KEY=<课程给的 key>

# DeepSeek 官方平台（默认）
DEEPSEEK_API_KEY_OFFICIAL=sk-xxxxxxxxxxxxxxxx
```

官方 key 在 https://platform.deepseek.com/api_keys 生成。

**两个 key 互不串用**：`deepseek` profile 不会读取 `DEEPSEEK_API_KEY`，`hkgai` profile 也不会读取 `DEEPSEEK_API_KEY_OFFICIAL`。这样可以避免把网关的 key 发到官方端点，产生一个看似"鉴权失败"、实则"用错 key"的错误。

## 运行清单记录了什么

每次运行的 `test.json` 会记录实际使用的端点，事后可以查证：

```json
{
  "profile": "deepseek",
  "profile_label": "DeepSeek official platform",
  "model": "deepseek-flash",
  "base_url": "https://api.deepseek.com",
  "endpoint_host": "api.deepseek.com",
  "api_key_env": "DEEPSEEK_API_KEY_OFFICIAL",
  "timeout_s": 300.0
}
```

`api_key_env` 只记录**变量名**，不记录值。

## 可选的逐 profile 覆盖

需要临时改端点或模型时，不用动 `.env`：

```bash
MOUMOU_HKGAI_BASE_URL=...    MOUMOU_HKGAI_MODEL=...    MOUMOU_HKGAI_TIMEOUT_S=...
MOUMOU_DEEPSEEK_BASE_URL=... MOUMOU_DEEPSEEK_MODEL=... MOUMOU_DEEPSEEK_TIMEOUT_S=...
```

`hkgai` profile 仍兼容旧的 `DEEPSEEK_BASE_URL` / `DEEPSEEK_MODEL` / `DEEPSEEK_TIMEOUT_S`，等价于 `MOUMOU_HKGAI_*`。

## 调试运行示例

```bash
PATH="$PWD/.venv/bin:$PATH" PYTHONPATH=src .venv/bin/python -u -m moumou \
  --tasks eval/tasks --scenario scenario_1 --human files \
  --llm-profile deepseek \
  --llm-transport buffered --quality-review human --search-requests 6 \
  --max-steps 80 --max-tokens 2000000 --task-timeout 3600 \
  --out runs/retest/deepseek-debug-01
```

## 请求时限

正式 CLI 的 buffered 传输最多发起两次 HTTP 尝试。连接故障和 HTTP `429/502/503/504` 可以使用第二次尝试。请求及重试共用所选 profile 的时限。需要设置场景一复测的 120 秒请求时限时，设置 `MOUMOU_DEEPSEEK_TIMEOUT_S=120`。
