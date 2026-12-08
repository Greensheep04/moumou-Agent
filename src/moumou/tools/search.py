"""Web search with bounded JSON output and sanitized provider errors."""

import asyncio
import json
import os
from contextlib import nullcontext

import httpx

from moumou.contracts import ToolResult
from moumou.sandbox.output import json_output


class WebSearchTool:
    name = "web_search"
    description = "Search the web and return JSON results with title, url and snippet."
    action_class = "network"
    timeout_s = 30.0
    provider = "serpapi"
    key_env = "SERPAPI_API_KEY"
    params_schema = {
        "type": "object",
        "properties": {
            "query": {"type": "string", "minLength": 1, "maxLength": 2000},
            "max_results": {"type": "integer", "minimum": 1, "maximum": 5, "default": 5},
        },
        "required": ["query"],
    }

    def __init__(self, *, api_key=None, transport=None):
        self.api_key = api_key
        self.transport = transport
        self._client: httpx.AsyncClient | None = None
        self._client_loop: asyncio.AbstractEventLoop | None = None

    def _shared_client(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if (self._client is None or self._client.is_closed
                or self._client_loop is not loop):
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(connect=5.0, read=7.0, write=10.0, pool=5.0),
            )
            self._client_loop = loop
        return self._client

    async def aclose(self) -> None:
        if self._client is not None and not self._client.is_closed:
            await self._client.aclose()
        self._client = None
        self._client_loop = None

    async def run(self, args, ctx):
        try:
            query = args.get("query")
            count = args.get("max_results", 5)
            if not isinstance(query, str) or not query.strip() or len(query) > 2000:
                raise ValueError("query must contain 1-2000 characters")
            if isinstance(count, bool) or not isinstance(count, int) or not 1 <= count <= 5:
                raise ValueError("max_results must be an integer from 1 to 5")
            key = self.api_key or ctx.env.get(self.key_env) or os.getenv(self.key_env)
            if not key:
                return ToolResult(ok=False, error=f"{self.key_env} is not configured")
            endpoint = "https://serpapi.com/search.json"
            params = {"engine": "google", "q": query, "api_key": key}
            client_context = (
                httpx.AsyncClient(
                    transport=self.transport,
                    timeout=httpx.Timeout(connect=5.0, read=7.0, write=10.0, pool=5.0),
                )
                if self.transport is not None else nullcontext(self._shared_client())
            )
            async with client_context as client:
                async with client.stream("GET", endpoint, params=params) as response:
                    if response.status_code != 200:
                        return ToolResult(ok=False, error=f"search HTTP {response.status_code}")
                    body = bytearray()
                    async for chunk in response.aiter_bytes():
                        if len(body) + len(chunk) > 2 * 1024 * 1024:
                            return ToolResult(ok=False, error="search response exceeds 2 MiB")
                        body.extend(chunk)
            payload = json.loads(body)
            if not isinstance(payload, dict):
                raise ValueError("invalid search response")
            metadata = payload.get("search_metadata")
            if payload.get("error") or (
                not isinstance(metadata, dict) or metadata.get("status") != "Success"
            ):
                return ToolResult(ok=False, error="SerpApi did not complete the search")
            rows = payload.get("organic_results", [])
            if not isinstance(rows, list):
                raise ValueError("invalid search results")
            items = []
            truncated = len(rows) > count
            for row in rows[:count]:
                if not isinstance(row, dict):
                    raise ValueError("invalid search result")
                item = {}
                for field, source, limit in (
                    ("title", "title", 256),
                    ("url", "link", 1024),
                    ("snippet", "snippet", 1200),
                ):
                    value = row.get(source, "")
                    if not isinstance(value, str):
                        raise ValueError("invalid search result field")
                    value = value.replace(key, "[REDACTED]")
                    data = value.encode("utf-8")
                    truncated |= len(data) > limit
                    item[field] = data[:limit].decode("utf-8", "ignore")
                items.append(item)
            output, clipped = json_output(items)
            return ToolResult(ok=True, stdout=output, truncated=truncated or clipped)
        except httpx.TimeoutException:
            return ToolResult(ok=False, error="search timeout")
        except httpx.HTTPError:
            return ToolResult(ok=False, error="search network error")
        except (ValueError, TypeError, AttributeError, UnicodeError):
            return ToolResult(ok=False, error="invalid search arguments or provider response")
