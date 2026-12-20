"""Tool specifications.

EffectProof only needs to know, for every tool, its name, its parameters and
(ideally) the shape of what it returns. Specs can come from three places:

* OpenAI / Anthropic style function definitions (``{"name", "parameters"}``),
  optionally with a ``returns`` (or MCP ``outputSchema``) JSON schema;
* MCP ``tools/list`` entries (``inputSchema`` / ``outputSchema`` / annotations);
* OpenAPI 3 documents (each operation becomes one tool).

Whether a tool reads or writes is taken from explicit hints when present
(``x-effect``, MCP ``readOnlyHint``, HTTP method) and otherwise guessed from the
leading verb of its name.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

READ_VERBS = {
    "get", "list", "search", "find", "lookup", "fetch", "read", "query",
    "describe", "show", "check", "count", "retrieve",
}
DELETE_VERBS = {"delete", "remove", "destroy", "purge", "drop", "archive"}
CREATE_VERBS = {"create", "new", "insert", "open", "post", "book", "register"}

# Tools that change the world but leave nothing behind that a read tool can see.
UNVERIFIABLE_HINTS = {"send", "email", "notify", "sms", "webhook", "page", "message", "publish"}


def split_name(name: str) -> list[str]:
    """``refundOrder`` / ``refund_order`` / ``refund-order`` -> ``['refund', 'order']``."""
    name = re.sub(r"([a-z0-9])([A-Z])", r"\1_\2", name)
    return [t for t in re.split(r"[^A-Za-z0-9]+", name.lower()) if t]


def verb_of(name: str) -> str:
    parts = split_name(name)
    return parts[0] if parts else ""


@dataclass
class Param:
    name: str
    type: str = "string"
    enum: list[Any] | None = None
    required: bool = False
    description: str = ""


@dataclass
class ToolSpec:
    name: str
    description: str = ""
    params: dict[str, Param] = field(default_factory=dict)
    returns: dict[str, Any] = field(default_factory=dict)  # JSON schema of the result
    kind: str = "write"  # "read" | "write"
    verifiable: bool = True  # False for fire-and-forget writes (email, webhook)

    @property
    def verb(self) -> str:
        return verb_of(self.name)

    @property
    def is_delete(self) -> bool:
        return self.verb in DELETE_VERBS

    @property
    def is_create(self) -> bool:
        return self.verb in CREATE_VERBS

    def required_params(self) -> list[str]:
        return [p.name for p in self.params.values() if p.required]

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "description": self.description,
            "kind": self.kind,
            "verifiable": self.verifiable,
            "parameters": _params_to_schema(self.params),
            "returns": self.returns,
        }


def _params_to_schema(params: dict[str, Param]) -> dict[str, Any]:
    props: dict[str, Any] = {}
    for p in params.values():
        d: dict[str, Any] = {"type": p.type}
        if p.enum is not None:
            d["enum"] = p.enum
        if p.description:
            d["description"] = p.description
        props[p.name] = d
    return {
        "type": "object",
        "properties": props,
        "required": [p.name for p in params.values() if p.required],
    }


def _parse_params(schema: dict[str, Any] | None) -> dict[str, Param]:
    schema = schema or {}
    required = set(schema.get("required", []))
    out: dict[str, Param] = {}
    for name, prop in (schema.get("properties") or {}).items():
        out[name] = Param(
            name=name,
            type=_schema_type(prop),
            enum=prop.get("enum"),
            required=name in required,
            description=prop.get("description", ""),
        )
    return out


def _schema_type(prop: dict[str, Any]) -> str:
    t = prop.get("type", "string")
    if isinstance(t, list):  # ["string", "null"]
        t = next((x for x in t if x != "null"), "string")
    return t


def _guess_kind(name: str, explicit: str | None, read_only_hint: bool | None) -> str:
    if explicit in ("read", "write"):
        return explicit
    if read_only_hint is True:
        return "read"
    if read_only_hint is False:
        return "write"
    return "read" if verb_of(name) in READ_VERBS else "write"


def _guess_verifiable(name: str, explicit: bool | None) -> bool:
    if explicit is not None:
        return bool(explicit)
    return not (set(split_name(name)) & UNVERIFIABLE_HINTS)


def from_function_def(d: dict[str, Any]) -> ToolSpec:
    """Parse an OpenAI ``{"type": "function", "function": {...}}`` entry, a bare
    function definition, or an MCP ``tools/list`` entry."""
    if d.get("type") == "function" and "function" in d:
        d = {**d["function"], **{k: v for k, v in d.items() if k not in ("type", "function")}}
    params_schema = d.get("parameters") or d.get("inputSchema") or d.get("input_schema")
    returns = d.get("returns") or d.get("outputSchema") or d.get("output_schema") or {}
    ann = d.get("annotations") or {}
    name = d["name"]
    return ToolSpec(
        name=name,
        description=d.get("description", ""),
        params=_parse_params(params_schema),
        returns=returns,
        kind=_guess_kind(name, d.get("x-effect") or d.get("kind"), ann.get("readOnlyHint")),
        verifiable=_guess_verifiable(name, d.get("x-verifiable", d.get("verifiable"))),
    )


def from_openapi(doc: dict[str, Any]) -> list[ToolSpec]:
    """Turn an OpenAPI 3 document into tool specs (one per operation).

    Path, query and JSON body parameters are merged into one flat parameter
    object, the way most agent frameworks expose REST endpoints as tools.
    ``$ref`` pointers into ``#/components/schemas`` are resolved one level deep.
    """
    schemas = (doc.get("components") or {}).get("schemas") or {}

    def deref(s: dict[str, Any] | None) -> dict[str, Any]:
        s = s or {}
        ref = s.get("$ref")
        if ref and ref.startswith("#/components/schemas/"):
            return schemas.get(ref.rsplit("/", 1)[-1], {})
        return s

    tools: list[ToolSpec] = []
    for path, item in (doc.get("paths") or {}).items():
        for method, op in item.items():
            if method.lower() not in ("get", "post", "put", "patch", "delete"):
                continue
            name = op.get("operationId") or _op_name(method, path)
            props: dict[str, Any] = {}
            required: list[str] = []
            for prm in op.get("parameters", []) + item.get("parameters", []):
                props[prm["name"]] = deref(prm.get("schema")) or {"type": "string"}
                if prm.get("required"):
                    required.append(prm["name"])
            body = (((op.get("requestBody") or {}).get("content") or {}).get("application/json") or {})
            body_schema = deref(body.get("schema"))
            for k, v in (body_schema.get("properties") or {}).items():
                props[k] = deref(v)
            required += body_schema.get("required", [])
            returns: dict[str, Any] = {}
            for code in ("200", "201", "202"):
                resp = ((op.get("responses") or {}).get(code) or {})
                content = ((resp.get("content") or {}).get("application/json") or {})
                if content:
                    returns = deref(content.get("schema"))
                    if returns.get("type") == "array" and "items" in returns:
                        returns = {**returns, "items": deref(returns["items"])}
                    break
            kind = op.get("x-effect") or ("read" if method.lower() == "get" else "write")
            tools.append(
                ToolSpec(
                    name=name,
                    description=op.get("summary") or op.get("description", ""),
                    params=_parse_params({"properties": props, "required": required}),
                    returns=returns,
                    kind=kind,
                    verifiable=_guess_verifiable(name, op.get("x-verifiable")),
                )
            )
    return tools


def _op_name(method: str, path: str) -> str:
    segs = [s for s in path.strip("/").split("/") if s and not s.startswith("{")]
    return "_".join([method.lower()] + segs)


def load_specs(source: str | Path | Iterable[dict[str, Any]] | dict[str, Any]) -> list[ToolSpec]:
    """Load tool specs from a path, a parsed JSON value, or a list of dicts."""
    if isinstance(source, (str, Path)):
        data = json.loads(Path(source).read_text())
    else:
        data = source
    if isinstance(data, dict) and "openapi" in data:
        return from_openapi(data)
    if isinstance(data, dict) and "tools" in data:
        data = data["tools"]
    return [from_function_def(d) for d in data]  # type: ignore[union-attr]


def index(specs: Iterable[ToolSpec]) -> dict[str, ToolSpec]:
    return {s.name: s for s in specs}


def infer_schema(value: Any, depth: int = 0) -> dict[str, Any]:
    """A JSON schema guessed from one example value (for tools without an output schema)."""
    if isinstance(value, bool):
        return {"type": "boolean"}
    if isinstance(value, (int, float)):
        return {"type": "number"}
    if isinstance(value, str):
        return {"type": "string"}
    if value is None:
        return {"type": ["string", "null"]}
    if isinstance(value, list):
        item = next((v for v in value if v is not None), None)
        return {"type": "array", "items": infer_schema(item, depth + 1) if item is not None else {}}
    if isinstance(value, dict) and depth < 4:
        return {"type": "object", "properties": {k: infer_schema(v, depth + 1) for k, v in value.items()}}
    return {}


def fill_returns(specs: Iterable[ToolSpec], examples: dict[str, Any]) -> list[ToolSpec]:
    """Give specs that lack an output schema one inferred from an example result."""
    out = []
    for s in specs:
        ex = examples.get(s.name)
        if not s.returns and ex is not None and not (isinstance(ex, dict) and "error" in ex):
            s = ToolSpec(s.name, s.description, s.params, infer_schema(ex), s.kind, s.verifiable)
        out.append(s)
    return out
