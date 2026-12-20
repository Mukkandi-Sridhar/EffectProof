"""MCP adapter.

``MCPGuard`` wraps any object with the MCP client-session interface
(``await list_tools()`` and ``await call_tool(name, arguments)``), for example
``mcp.ClientSession``. Tool specs come from ``tools/list`` (``inputSchema``,
``outputSchema`` and ``readOnlyHint`` annotations); results are read from
``structuredContent`` or from JSON text content.

Serving the guarded tools back out as an MCP server (a proxy) is a few lines
with your MCP SDK version: register each tool from ``guard.specs`` and forward
calls to ``await guard.call_tool(name, args)``. This module is tested against a
fake session, not a live server.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

from ..contracts import ContractSet
from ..middleware import GuardConfig, GuardedToolbox
from ..spec import ToolSpec, from_function_def


def _get(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, getattr(obj, _camel_to_snake(key), default))


def _camel_to_snake(s: str) -> str:
    return "".join(f"_{c.lower()}" if c.isupper() else c for c in s)


def result_value(res: Any) -> Any:
    """Turn an MCP CallToolResult (object or dict) into plain JSON."""
    if _get(res, "isError"):
        text = " ".join(_get(c, "text", "") for c in (_get(res, "content") or []))
        return {"error": text or "tool error"}
    sc = _get(res, "structuredContent")
    if sc is not None:
        return sc
    texts = [_get(c, "text") for c in (_get(res, "content") or []) if _get(c, "text") is not None]
    if len(texts) == 1:
        try:
            return json.loads(texts[0])
        except json.JSONDecodeError:
            return {"text": texts[0]}
    return {"content": texts}


class MCPGuard:
    def __init__(self, session: Any, contracts: ContractSet | None = None,
                 config: GuardConfig | None = None) -> None:
        self.session = session
        self.contracts = contracts or ContractSet()
        self.config = config
        self.specs: list[ToolSpec] = []
        self.box: GuardedToolbox | None = None

    async def load_specs(self) -> list[ToolSpec]:
        listed = await self.session.list_tools()
        tools = _get(listed, "tools", listed)
        self.specs = [from_function_def({
            "name": _get(t, "name"), "description": _get(t, "description", "") or "",
            "inputSchema": _get(t, "inputSchema"), "outputSchema": _get(t, "outputSchema") or {},
            "annotations": (lambda a: a if isinstance(a, dict) else (a.model_dump() if hasattr(a, "model_dump") else {}))(
                _get(t, "annotations") or {}),
        }) for t in tools]
        return self.specs

    def attach(self, contracts: ContractSet) -> None:
        self.contracts = contracts
        self.box = None

    def _sync_call(self, loop: asyncio.AbstractEventLoop, name: str, args: dict[str, Any]) -> Any:
        fut = asyncio.run_coroutine_threadsafe(self.session.call_tool(name, args), loop)
        return result_value(fut.result())

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> Any:
        """Guarded call. The verifier's reads go through the same session."""
        if not self.specs:
            await self.load_specs()
        loop = asyncio.get_running_loop()
        if self.box is None:
            raw = {s.name: (lambda n=s.name, **kw: self._sync_call(loop, n, kw)) for s in self.specs}
            self.box = GuardedToolbox(raw, {s.name: s for s in self.specs}, self.contracts, self.config)
        return await asyncio.to_thread(self.box.call, name, dict(arguments))
