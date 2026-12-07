"""LLM clients.

DeepSeek speaks the OpenAI-compatible wire format, but we talk to it with plain
``httpx`` rather than a vendor SDK: the dependency tree stays clean (no
``openai`` package anywhere), and token accounting plus budget feedback are
things the orchestrator needs to own anyway.
"""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Callable
from contextvars import ContextVar
from typing import Protocol, runtime_checkable

import httpx
from pydantic import BaseModel, Field

STREAM_CONTEXT: ContextVar[dict | None] = ContextVar("moumou_stream_context", default=None)


class ToolCall(BaseModel):
    id: str
    name: str
    args: dict = Field(default_factory=dict)


class LLMResponse(BaseModel):
    content: str = ""
    reasoning_content: str = ""
    tool_calls: list[ToolCall] = Field(default_factory=list)
    tokens_in: int = 0
    tokens_out: int = 0
    cache_hit_tokens: int = 0      # reported for the cost analysis, not for budgets
    model: str = ""
    # None means an old/scripted caller did not report whether usage was measured.
    # Keep the legacy integer fields for budget compatibility, but never infer a
    # measured zero from their defaults.
    usage_present: bool | None = None
    usage_raw: dict[str, int] = Field(default_factory=dict)

    @property
    def tokens(self) -> int:
        return self.tokens_in + self.tokens_out


@runtime_checkable
class LLMClient(Protocol):
    async def chat(
        self, messages: list[dict], tools: list[dict] | None = None
    ) -> LLMResponse: ...


Responder = Callable[[list[dict], list[dict] | None], LLMResponse]


class FakeLLM:
    """Deterministic client for tests and the walking skeleton.

    Accepts either a queue of canned responses or a function of the messages.
    Use the function form for anything concurrent — a queue is order-sensitive.
    """

    def __init__(self, script: list[LLMResponse] | Responder):
        self._script = script
        self.calls: list[list[dict]] = []

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        diag: list[dict] | None = None,
    ) -> LLMResponse:
        """One completion call.

        ``diag`` (optional) collects one record per HTTP attempt so a timeout can
        be attributed: which attempt, what status, how long it took. The caller
        owns the list; nothing is shared between calls.
        """
        self.calls.append(messages)
        if callable(self._script):
            return self._script(messages, tools)
        if not self._script:
            return LLMResponse(content="(fake llm: script exhausted)")
        return self._script.pop(0)


_UNSET = object()


class DeepSeekClient:
    """OpenAI-compatible DeepSeek client supporting buffered and SSE streaming."""

    def __init__(
        self,
        api_key: str | None = None,
        base_url: str | None = None,
        model: str | None = None,
        timeout_s: float | None = None,
        max_retries: int = 2,
        reasoning_effort: str | None | object = _UNSET,
        stream: bool = False,
        idle_timeout_s: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
        on_stream_event: Callable[[dict], None] | None = None,
    ):
        from moumou.config import LLMSettings, normalize_reasoning_effort

        settings = None
        if (api_key is None or base_url is None or model is None
                or timeout_s is None or reasoning_effort is _UNSET):
            settings = (LLMSettings.from_env() if api_key is None
                        else LLMSettings.public_from_env())
            api_key = settings.api_key if api_key is None else api_key
            base_url = base_url or settings.base_url
            model = model or settings.model
            timeout_s = settings.timeout_s if timeout_s is None else timeout_s
        if reasoning_effort is _UNSET:
            reasoning_effort = settings.reasoning_effort if settings is not None else None
        else:
            reasoning_effort = normalize_reasoning_effort(reasoning_effort)
        self.api_key = api_key
        self.base_url = base_url.rstrip("/")
        self.model = model
        self.timeout_s = timeout_s
        self.max_retries = max_retries
        self.reasoning_effort = reasoning_effort
        self.stream = bool(stream)
        self.idle_timeout_s = float(idle_timeout_s)
        self._transport = transport
        self.on_stream_event = on_stream_event
        self._client: httpx.AsyncClient | None = None

    def _http(self) -> httpx.AsyncClient:
        if self._client is None or self._client.is_closed:
            read_timeout = min(self.idle_timeout_s, self.timeout_s) if self.stream else self.timeout_s
            self._client = httpx.AsyncClient(
                transport=self._transport,
                timeout=httpx.Timeout(
                    connect=min(10.0, self.timeout_s),
                    read=read_timeout,
                    write=min(30.0, self.timeout_s),
                    pool=min(10.0, self.timeout_s),
                ),
            )
        return self._client

    async def _reset_http(self) -> None:
        """Drop potentially stale sockets/DNS state before retrying a transport error."""
        await self.aclose()
        self._client = None

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()

    def _emit_stream(self, channel: str, **fields) -> None:
        cb = self.on_stream_event
        if cb is None:
            return
        ctx = STREAM_CONTEXT.get() or {}
        try:
            cb({"channel": channel, **ctx, **fields})
        except Exception:
            pass

    async def chat(
        self,
        messages: list[dict],
        tools: list[dict] | None = None,
        diag: list[dict] | None = None,
    ) -> LLMResponse:
        """One completion call.

        ``diag`` (optional) collects one record per HTTP attempt so a timeout can
        be attributed: which attempt, what status, how long it took. The caller
        owns the list; nothing is shared between calls.
        """
        if not self.api_key:
            raise RuntimeError(
                "No model API key configured. See .env.example for the selected profile."
            )

        effort = self.reasoning_effort
        if effort == "none":
            override = (STREAM_CONTEXT.get() or {}).get("reasoning_effort_override")
            if isinstance(override, str) and override:
                effort = override
        outbound_messages = messages
        if effort is not None and effort != "none":
            last_user = max(
                (i for i, m in enumerate(messages) if m.get("role") == "user"),
                default=-1,
            )
            if any(
                i > last_user and m.get("role") == "assistant" and "reasoning_content" not in m
                for i, m in enumerate(messages)
            ):
                outbound_messages = [
                    {**m, "reasoning_content": ""}
                    if (
                        i > last_user
                        and m.get("role") == "assistant"
                        and "reasoning_content" not in m
                    )
                    else m
                    for i, m in enumerate(messages)
                ]

        payload: dict = {"model": self.model, "messages": outbound_messages, "temperature": 0.2}
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        if effort is not None:
            payload["reasoning_effort"] = effort

        headers = {
            "Authorization": f"Bearer {self.api_key}",
            "Content-Type": "application/json",
        }

        if self.stream:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}
            return await self._request_stream(payload, headers, diag)
        return await self._request(payload, headers, diag)

    async def _request(self, payload, headers, diag) -> LLMResponse:
        for attempt in range(self.max_retries):
            started = time.monotonic()
            try:
                async with asyncio.timeout(self.timeout_s):
                    resp = await self._http().post(
                        f"{self.base_url}/chat/completions", json=payload, headers=headers
                    )
            except (httpx.TransportError, TimeoutError, asyncio.CancelledError) as exc:
                retrying = (
                    not isinstance(exc, asyncio.CancelledError)
                    and attempt + 1 < self.max_retries
                )
                if diag is not None:
                    diag.append({
                        "attempt": attempt + 1,
                        "status": "timeout" if isinstance(exc, TimeoutError) else "transport_error",
                        "error": type(exc).__name__,
                        "elapsed_s": round(time.monotonic() - started, 3),
                        "retrying": retrying,
                    })
                if not retrying:
                    raise
                await self._reset_http()
                await asyncio.sleep(min(6.0, 1.0 * (2**attempt)))
                continue

            elapsed = round(time.monotonic() - started, 3)
            if resp.status_code in (429, 502, 503, 504) and attempt < self.max_retries - 1:
                if diag is not None:
                    diag.append({
                        "attempt": attempt + 1, "status": resp.status_code,
                        "elapsed_s": elapsed, "retrying": True,
                    })
                await asyncio.sleep(min(2.0, 0.5 * (2**attempt)))
                continue

            if diag is not None:
                diag.append({
                    "attempt": attempt + 1, "status": resp.status_code,
                    "elapsed_s": elapsed, "retrying": False,
                })
            if resp.status_code != 200:
                raise RuntimeError(f"DeepSeek HTTP {resp.status_code}: {resp.text[:500]}")

            return self._parse(resp.json())

        raise ValueError("max_retries must allow at least one HTTP attempt")

    async def _request_stream(self, payload, headers, diag) -> LLMResponse:
        for attempt in range(self.max_retries):
            started = time.monotonic()
            try:
                async with asyncio.timeout(self.timeout_s):
                    async with self._http().stream(
                        "POST", f"{self.base_url}/chat/completions", json=payload, headers=headers
                    ) as resp:
                        if resp.status_code in (429, 502, 503, 504) and attempt < self.max_retries - 1:
                            elapsed = round(time.monotonic() - started, 3)
                            if diag is not None:
                                diag.append({
                                    "attempt": attempt + 1, "status": resp.status_code,
                                    "elapsed_s": elapsed, "retrying": True,
                                })
                            await asyncio.sleep(min(2.0, 0.5 * (2**attempt)))
                            continue
                        if resp.status_code != 200:
                            body = (await resp.aread()).decode("utf-8", errors="replace")
                            elapsed = round(time.monotonic() - started, 3)
                            if diag is not None:
                                diag.append({
                                    "attempt": attempt + 1, "status": resp.status_code,
                                    "elapsed_s": elapsed, "retrying": False,
                                })
                            raise RuntimeError(f"DeepSeek HTTP {resp.status_code}: {body[:500]}")

                        content_parts: list[str] = []
                        reasoning_parts: list[str] = []
                        tool_acc: dict[int, dict[str, str]] = {}
                        usage: dict = {}
                        model_name = self.model
                        saw_done = False
                        async for line in resp.aiter_lines():
                            if not line or not line.startswith("data:"):
                                continue
                            raw = line[5:].strip()
                            if raw == "[DONE]":
                                saw_done = True
                                break
                            chunk = json.loads(raw)
                            if chunk.get("error"):
                                raise httpx.RemoteProtocolError(
                                    f"SSE error event: {str(chunk['error'])[:300]}"
                                )
                            if chunk.get("model"):
                                model_name = chunk["model"]
                            if isinstance(chunk.get("usage"), dict):
                                usage = chunk["usage"]
                            choices = chunk.get("choices") or []
                            if not choices:
                                continue
                            delta = choices[0].get("delta") or {}
                            if delta.get("content"):
                                content_parts.append(delta["content"])
                                self._emit_stream("content", delta=delta["content"])
                            if delta.get("reasoning_content"):
                                reasoning_parts.append(delta["reasoning_content"])
                                self._emit_stream("reasoning", delta=delta["reasoning_content"])
                            for tc in delta.get("tool_calls") or []:
                                idx = int(tc.get("index", 0))
                                slot = tool_acc.setdefault(idx, {"id": "", "name": "", "arguments": ""})
                                if tc.get("id"):
                                    slot["id"] = tc["id"]
                                fn = tc.get("function") or {}
                                if fn.get("name"):
                                    slot["name"] += fn["name"]
                                    self._emit_stream("tool_call", index=idx, id=slot["id"], name=slot["name"])
                                if fn.get("arguments"):
                                    slot["arguments"] += fn["arguments"]

                        if not saw_done and not content_parts and not reasoning_parts and not tool_acc:
                            raise httpx.RemoteProtocolError(
                                "SSE stream closed before [DONE] with empty response"
                            )
                        self._emit_stream(
                            "done",
                            content_len=sum(len(p) for p in content_parts),
                            reasoning_len=sum(len(p) for p in reasoning_parts),
                            tools=[s["name"] for _, s in sorted(tool_acc.items()) if s.get("name")],
                        )

                        if diag is not None:
                            diag.append({
                                "attempt": attempt + 1, "status": 200,
                                "elapsed_s": round(time.monotonic() - started, 3),
                                "retrying": False, "stream": True,
                            })
                        assembled_tools = [
                            {
                                "id": slot["id"],
                                "function": {"name": slot["name"], "arguments": slot["arguments"]},
                            }
                            for _, slot in sorted(tool_acc.items())
                        ]
                        return self._parse({
                            "model": model_name,
                            "choices": [{
                                "message": {
                                    "content": "".join(content_parts),
                                    "reasoning_content": "".join(reasoning_parts),
                                    "tool_calls": assembled_tools,
                                }
                            }],
                            "usage": usage,
                        })
            except (httpx.TransportError, TimeoutError, asyncio.CancelledError) as exc:
                retrying = (
                    not isinstance(exc, asyncio.CancelledError)
                    and attempt + 1 < self.max_retries
                )
                if diag is not None:
                    diag.append({
                        "attempt": attempt + 1,
                        "status": "timeout" if isinstance(exc, TimeoutError) else "transport_error",
                        "error": type(exc).__name__,
                        "elapsed_s": round(time.monotonic() - started, 3),
                        "retrying": retrying, "stream": True,
                    })
                if not retrying:
                    raise
                await self._reset_http()
                await asyncio.sleep(min(6.0, 1.0 * (2**attempt)))
                continue

        raise ValueError("max_retries must allow at least one HTTP attempt")

    def _parse(self, data: dict) -> LLMResponse:
        choice = (data.get("choices") or [{}])[0]
        msg = choice.get("message") or {}

        calls: list[ToolCall] = []
        for tc in msg.get("tool_calls") or []:
            fn = tc.get("function") or {}
            raw = fn.get("arguments") or "{}"
            try:
                args = json.loads(raw) if isinstance(raw, str) else dict(raw)
            except json.JSONDecodeError:
                args = {"__unparsed__": raw}
            calls.append(ToolCall(id=tc.get("id", ""), name=fn.get("name", ""), args=args))

        usage = data.get("usage")
        usage = usage if isinstance(usage, dict) else {}
        usage_fields = (
            "prompt_tokens", "completion_tokens", "total_tokens",
            "prompt_cache_hit_tokens", "prompt_cache_miss_tokens",
        )
        observed_usage = {
            key: usage[key] for key in usage_fields
            if type(usage.get(key)) is int and usage[key] >= 0
        }
        return LLMResponse(
            content=msg.get("content") or "",
            reasoning_content=msg.get("reasoning_content") or "",
            tool_calls=calls,
            tokens_in=int(usage.get("prompt_tokens") or 0),
            tokens_out=int(usage.get("completion_tokens") or 0),
            cache_hit_tokens=int(usage.get("prompt_cache_hit_tokens") or 0),
            model=data.get("model", self.model),
            usage_present=all(key in observed_usage for key in (
                "prompt_tokens", "completion_tokens"
            )),
            usage_raw=observed_usage,
        )
