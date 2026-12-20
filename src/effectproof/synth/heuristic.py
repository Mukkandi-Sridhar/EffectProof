"""Schema-driven drafting of effect checks.

Given only tool specs (names, parameters, result schemas), draft candidate
post-conditions for every write tool. No hand-written rules per tool, no
example runs: everything here comes from naming conventions and types.

Candidates come in two tiers:

* ``strong``: what a careful engineer (or an LLM) would write from the spec:
  the record exists, fields named like the arguments equal them, list fields
  named like the tool grow by one, the collection grows by one on a create,
  and nothing else changes.
* ``weak``: type-compatible over-generation (every numeric argument as a
  possible delta of every numeric field, every enum value as a possible new
  status, ...). These are only safe after mining prunes them against clean
  runs; on their own they would block good work.

Drafting deliberately errs on the side of too many checks. The mining step in
:mod:`effectproof.mining` removes every check that does not hold on all clean
observations.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any, Iterable

from ..checks import Check
from ..spec import ToolSpec, split_name

NUMERIC = {"number", "integer"}
PAGING_FIELDS = {"count", "total", "next", "next_cursor", "cursor", "page", "has_more", "limit", "offset"}


@dataclass(frozen=True)
class Field:
    path: str
    type: str
    enum: tuple[Any, ...] | None
    items: dict[str, Any] | None  # item schema for arrays


def schema_fields(schema: dict[str, Any], prefix: str = "", depth: int = 0) -> list[Field]:
    out: list[Field] = []
    for name, prop in (schema.get("properties") or {}).items():
        path = f"{prefix}{name}"
        t = prop.get("type", "string")
        if isinstance(t, list):
            t = next((x for x in t if x != "null"), "string")
        enum = tuple(prop["enum"]) if "enum" in prop else None
        if t == "object" and depth < 1 and prop.get("properties"):
            out.extend(schema_fields(prop, path + ".", depth + 1))
            continue
        out.append(Field(path, t, enum, prop.get("items") if t == "array" else None))
    return out


def collection_path(schema: dict[str, Any]) -> tuple[str, dict[str, Any]] | None:
    """Where the records live in a collection read, and their item schema."""
    if schema.get("type") == "array":
        return "", schema.get("items") or {}
    props = schema.get("properties") or {}
    arrays = [(k, v) for k, v in props.items() if v.get("type") == "array"]
    others = set(props) - {k for k, _ in arrays}
    if (len(arrays) == 1 and (arrays[0][1].get("items") or {}).get("type") == "object"
            and others <= PAGING_FIELDS):
        return arrays[0][0], arrays[0][1]["items"]
    return None


def _strip(tokens: list[str]) -> list[str]:
    return [t for t in tokens if t not in ("new", "updated", "id")]


def name_sim(a: str, b: str) -> bool:
    """Loose name match: ``new_status~status``, ``assignee_id~assignee``,
    ``address~shipping_address``, ``refund~refunds``."""
    ta, tb = _strip(split_name(a)), _strip(split_name(b))
    if not ta or not tb:
        return split_name(a) == split_name(b)
    if ta == tb:
        return True
    sa, sb = "_".join(ta), "_".join(tb)
    if sa.rstrip("s") == sb.rstrip("s"):
        return True
    return tb[-len(ta):] == ta or ta[-len(tb):] == tb


def _types_compatible(param_type: str, field_type: str) -> bool:
    if param_type in NUMERIC and field_type in NUMERIC:
        return True
    return param_type == field_type and param_type in ("string", "boolean")


def _stem_match(verb: str, value: Any) -> bool:
    if not isinstance(value, str) or len(verb) < 4:
        return False
    v = value.lower()
    return v.startswith(verb[:5]) or verb.startswith(v[:5])


def _bind(read: ToolSpec, write: ToolSpec) -> tuple[tuple[str, str], ...] | None:
    """How to call ``read`` from ``write``'s args or result, or None."""
    result_props = set((write.returns.get("properties") or {}).keys())
    noun = [t for t in split_name(read.name)[1:]]
    out: list[tuple[str, str]] = []
    for p in read.params.values():
        if p.name in write.params:
            out.append((p.name, f"arg:{p.name}"))
        elif p.name in result_props:
            out.append((p.name, f"result:{p.name}"))
        elif p.name == "id":
            cands = [w for w in write.params if w.endswith("_id") and split_name(w)[0] in noun]
            if cands:
                out.append((p.name, f"arg:{cands[0]}"))
            elif p.required:
                return None
        elif p.required:
            return None
    return tuple(out)


@dataclass
class Draft:
    strong: list[Check]
    weak: list[Check]

    @property
    def all(self) -> list[Check]:
        return self.strong + self.weak


def draft_checks(specs: Iterable[ToolSpec], origin: str = "heuristic") -> dict[str, Draft]:
    specs = list(specs)
    reads = [s for s in specs if s.kind == "read"]
    drafts: dict[str, Draft] = {}
    for w in specs:
        if w.kind != "write" or not w.verifiable:
            continue
        d = Draft([], [])
        record_keys: set[str] = set()  # write params that address a single record
        for r in reads:
            bind = _bind(r, w)
            if bind is not None and collection_path(r.returns) is None:
                record_keys |= {src[4:] for _, src in bind if src.startswith("arg:")}
        for r in reads:
            bind = _bind(r, w)
            if bind is None:
                continue
            coll = collection_path(r.returns)
            if coll is not None:
                _draft_collection(w, r, bind, coll, d, origin, record_keys)
            elif r.returns.get("type", "object") == "object" and r.returns.get("properties"):
                if not any(src for _, src in bind):
                    continue  # a record read with no key is not about our target
                _draft_record(w, r, bind, d, origin)
        drafts[w.name] = Draft(_dedupe(d.strong), _dedupe(d.weak, exclude=d.strong))
    return drafts


def _dedupe(checks: list[Check], exclude: Iterable[Check] = ()) -> list[Check]:
    seen = {c.id for c in exclude}
    out = []
    for c in checks:
        if c.id not in seen:
            seen.add(c.id)
            out.append(c)
    return out


def _key_params(w: ToolSpec, bind: tuple[tuple[str, str], ...]) -> set[str]:
    return {src[4:] for _, src in bind if src.startswith("arg:")}


def _draft_record(w: ToolSpec, r: ToolSpec, bind, d: Draft, origin: str) -> None:
    mk = lambda kind, **kw: Check(tool=w.name, kind=kind, read_tool=r.name, bind=bind, origin=origin, **kw)  # noqa: E731
    fields = schema_fields(r.returns)
    keys = _key_params(w, bind)
    data_params = [p for p in w.params.values() if p.name not in keys]
    tool_tokens = split_name(w.name)
    mentioned: set[str] = set()

    if w.is_delete:
        d.strong.append(mk("absent"))
        d.weak.append(mk("exists"))
    else:
        d.strong.append(mk("exists"))
        d.weak.append(mk("absent"))

    for f in fields:
        if f.type == "array":
            related = any(name_sim(t, f.path.split(".")[-1]) for t in tool_tokens)
            for n in (1, 0, -1):
                strong = related and ((n == 1 and not w.is_delete) or (n == -1 and w.is_delete))
                (d.strong if strong else d.weak).append(mk("delta", path=f"{f.path}.#len", source=f"const:{n}"))
            if related:
                mentioned.add(f.path)
                items = f.items or {}
                if items.get("type") == "object":
                    for sub, sprop in (items.get("properties") or {}).items():
                        for p in data_params:
                            if name_sim(p.name, sub) and _types_compatible(p.type, sprop.get("type", "string")):
                                d.strong.append(mk("equals", path=f"{f.path}.-1.{sub}", source=f"arg:{p.name}"))
                else:
                    same = [p for p in data_params if _types_compatible(p.type, items.get("type", "string"))]
                    for p in same:
                        (d.strong if len(same) == 1 else d.weak).append(
                            mk("equals", path=f"{f.path}.-1", source=f"arg:{p.name}"))
            continue
        for p in data_params:
            if not _types_compatible(p.type, f.type):
                continue
            leaf = f.path.split(".")[-1]
            strong = name_sim(p.name, leaf) or name_sim(p.name, f.path.replace(".", "_"))
            if strong:
                mentioned.add(f.path)
            (d.strong if strong else d.weak).append(mk("equals", path=f.path, source=f"arg:{p.name}"))
            if p.type in NUMERIC:
                d.weak.append(mk("delta", path=f.path, source=f"arg:{p.name}"))
                d.weak.append(mk("delta", path=f.path, source=f"neg:arg:{p.name}"))
        if f.enum:
            for v in f.enum:
                strong = _stem_match(w.verb, v)
                if strong:
                    mentioned.add(f.path)
                (d.strong if strong else d.weak).append(mk("in_set", path=f.path, values=(v,)))

    # frame: everything the draft did not mention stays as it was
    for f in ([] if w.is_delete else fields):
        if f.path in mentioned:
            continue
        path = f"{f.path}.#len" if f.type == "array" else f.path
        d.strong.append(mk("unchanged", path=path))


def _draft_collection(w: ToolSpec, r: ToolSpec, bind, coll: tuple[str, dict[str, Any]],
                      d: Draft, origin: str, record_keys: set[str] = frozenset()) -> None:
    cpath, item = coll
    mk = lambda kind, **kw: Check(tool=w.name, kind=kind, read_tool=r.name, bind=bind,  # noqa: E731
                                  collection=cpath, origin=origin, **kw)
    item_fields = schema_fields(item)
    names = [f.path for f in item_fields]
    keys = _key_params(w, bind)

    want = -1 if w.is_delete else (1 if w.is_create else 0)
    for n in (1, 0, -1):
        (d.strong if n == want else d.weak).append(mk("count_delta", source=f"const:{n}"))

    # which field identifies a record, and where its value comes from
    result_props = (w.returns.get("properties") or {})
    id_field, target = None, None
    for f in names:
        if f in w.params and f.endswith("_id") and f not in keys:
            id_field, target = f, f"arg:{f}"
            break
        if f in result_props and f.endswith("_id"):
            id_field, target = f, f"result:{f}"
            break
    if id_field is None:
        for f in names:  # a key the write uses to address one record, e.g. "sku"
            if f in record_keys and f not in keys:
                id_field, target = f, f"arg:{f}"
                break
    if id_field is None:
        noun = split_name(r.name)[-1].rstrip("s")
        for f in names:
            if f in (f"{noun}_id", "id"):
                id_field = f
                break
    if id_field is None:
        return
    if target is not None or w.is_create:
        d.strong.append(mk("others_unchanged", id_field=id_field,
                           target=None if (w.is_create and target and target.startswith("result:")) else target))
    if w.is_create:
        for f in item_fields:
            for p in w.params.values():
                if not _types_compatible(p.type, f.type):
                    continue
                strong = name_sim(p.name, f.path)
                (d.strong if strong else d.weak).append(
                    mk("new_record_equals", id_field=id_field, path=f.path, source=f"arg:{p.name}"))


def draft_summary(drafts: dict[str, Draft]) -> dict[str, Any]:
    return {t: {"strong": len(d.strong), "weak": len(d.weak)} for t, d in drafts.items()}


def dump(drafts: dict[str, Draft]) -> str:
    return json.dumps({t: {"strong": [c.to_dict() for c in d.strong],
                           "weak": [c.to_dict() for c in d.weak]} for t, d in drafts.items()}, indent=2)
