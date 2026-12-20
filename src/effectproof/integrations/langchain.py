"""LangChain / LangGraph adapter.

Wrap a list of LangChain tools so every write is verified. The wrapped tools
are ordinary ``StructuredTool`` objects, so they drop into ``ToolNode``,
``create_react_agent`` or any LangChain agent unchanged::

    from effectproof.integrations.langchain import specs_from_tools, guard_tools
    specs = specs_from_tools(tools)            # read/write guessed from names
    guarded, box = guard_tools(tools, contracts)
    graph = create_react_agent(model, guarded)  # or ToolNode(guarded)
    ...
    report = reconcile(claims, box.ledger)      # verify-before-report

Needs ``langchain-core`` (``pip install effectproof[langchain]``).
"""

from __future__ import annotations

import json
from typing import Any

from ..contracts import ContractSet
from ..middleware import GuardConfig, GuardedToolbox
from ..spec import ToolSpec, from_function_def


def _schema(tool: Any) -> dict[str, Any]:
    try:
        return tool.tool_call_schema.model_json_schema()
    except Exception:  # older/newer versions
        return {"type": "object", "properties": dict(getattr(tool, "args", {}) or {})}


def specs_from_tools(tools: list[Any], returns: dict[str, dict[str, Any]] | None = None) -> list[ToolSpec]:
    returns = returns or {}
    return [from_function_def({"name": t.name, "description": t.description or "",
                               "parameters": _schema(t), "returns": returns.get(t.name, {})}) for t in tools]


def _parse(out: Any) -> Any:
    if isinstance(out, str):
        try:
            return json.loads(out)
        except json.JSONDecodeError:
            return {"text": out}
    return out


def guard_tools(tools: list[Any], contracts: ContractSet, config: GuardConfig | None = None,
                specs: list[ToolSpec] | None = None) -> tuple[list[Any], GuardedToolbox]:
    from langchain_core.tools import StructuredTool

    specs = specs or specs_from_tools(tools)
    by_name = {t.name: t for t in tools}
    raw = {n: (lambda n=n, **kw: _parse(by_name[n].invoke(kw))) for n in by_name}
    box = GuardedToolbox(raw, {s.name: s for s in specs}, contracts, config)
    wrapped = []
    for t in tools:
        def run(_name: str = t.name, **kw: Any) -> str:
            return json.dumps(box.call(_name, kw), default=str)
        wrapped.append(StructuredTool.from_function(
            func=run, name=t.name, description=t.description or t.name,
            args_schema=t.args_schema, infer_schema=False))
    return wrapped, box
