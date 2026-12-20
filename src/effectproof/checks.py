"""The effect-check language.

A *check* is a small, data-only post-condition on a write tool. It names a read
tool, says how to call it (from the write's arguments or its result), and states
something about what the read returns afterwards, optionally compared with what
it returned just before the write.

Checks are plain data so they can be drafted by a heuristic or an LLM, mined
against clean runs, saved as JSON, reviewed by a person and diffed in a PR.

Every check evaluates to ``True`` (holds), ``False`` (violated) or ``None``
(cannot be evaluated, e.g. the result lacks the id the read needs).
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import asdict, dataclass, field
from typing import Any

# kind -> category it belongs to
KINDS = {
    "exists": "target",            # read(target) succeeds after the write
    "absent": "target",            # read(target) reports not-found after the write
    "equals": "target",            # read(target).path == source
    "in_set": "target",            # read(target).path in values
    "delta": "target",             # read(target).path after - before == source
    "unchanged": "frame",          # read(target).path after == before
    "count_delta": "count",        # len(collection after) - len(before) == source
    "others_unchanged": "frame",   # every other record in the collection is untouched
    "new_record_equals": "target",  # a record that is new in the collection has path == source
}

NEEDS_BEFORE = {"delta", "unchanged", "count_delta", "others_unchanged", "new_record_equals"}


def canon(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


ReadKey = tuple  # (tool_name, canonical-args-json)


def read_key(tool: str, args: dict[str, Any]) -> ReadKey:
    return (tool, canon(args))


def is_error(resp: Any) -> bool:
    return resp is None or (isinstance(resp, dict) and "error" in resp)


@dataclass(frozen=True)
class Check:
    tool: str
    kind: str
    read_tool: str
    bind: tuple[tuple[str, str], ...] = ()  # (read_param, source)
    path: str | None = None
    source: str | None = None  # "arg:x" | "neg:arg:x" | "result:x" | "const:<json>"
    values: tuple[Any, ...] = ()
    collection: str | None = None  # where the records live in a collection read ("" = root)
    id_field: str | None = None  # record id field inside a collection
    target: str | None = None  # source of the target record id inside a collection
    origin: str = "heuristic"
    note: str = ""
    category: str = field(default="", compare=False)

    def __post_init__(self) -> None:
        if self.kind not in KINDS:
            raise ValueError(f"unknown check kind {self.kind!r}")
        object.__setattr__(self, "bind", tuple(tuple(b) for b in self.bind))
        object.__setattr__(self, "values", tuple(self.values))
        if not self.category:
            object.__setattr__(self, "category", KINDS[self.kind])

    # ------------------------------------------------------------------ ids
    @property
    def id(self) -> str:
        body = canon([self.tool, self.kind, self.read_tool, self.bind, self.path, self.source,
                      list(self.values), self.collection, self.id_field, self.target])
        return hashlib.sha1(body.encode()).hexdigest()[:12]

    def describe(self) -> str:
        call = f"{self.read_tool}({', '.join(f'{p}={s}' for p, s in self.bind)})"
        k = self.kind
        if k == "exists":
            return f"{call} exists"
        if k == "absent":
            return f"{call} is gone"
        if k == "equals":
            return f"{call}.{self.path} == {self.source}"
        if k == "in_set":
            return f"{call}.{self.path} in {list(self.values)}"
        if k == "delta":
            return f"Δ {call}.{self.path} == {self.source}"
        if k == "unchanged":
            return f"{call}.{self.path} unchanged"
        if k == "count_delta":
            return f"Δ len({call}) == {self.source}"
        if k == "others_unchanged":
            return f"{call}: records other than {self.target or 'new ones'} unchanged"
        return f"{call}: new record .{self.path} == {self.source}"

    # -------------------------------------------------------------- binding
    def read_args(self, args: dict[str, Any], result: Any) -> dict[str, Any] | None:
        out: dict[str, Any] = {}
        for param, src in self.bind:
            ok, val = resolve(src, args, result)
            if not ok:
                return None
            out[param] = val
        return out

    def before_args(self, args: dict[str, Any]) -> dict[str, Any] | None:
        """Read arguments known before the write runs (no result-bound params)."""
        if any(src.startswith("result:") for _, src in self.bind):
            return None
        return self.read_args(args, None)

    @property
    def needs_before(self) -> bool:
        return self.kind in NEEDS_BEFORE

    # ----------------------------------------------------------- evaluation
    def evaluate(self, args: dict[str, Any], result: Any,
                 before: dict[ReadKey, Any], after: dict[ReadKey, Any]) -> bool | None:
        ra = self.read_args(args, result)
        if ra is None:
            return None
        key = read_key(self.read_tool, ra)
        if key not in after:
            return None
        post = after[key]
        pre = None
        if self.needs_before:
            ba = self.before_args(args)
            if ba is None or read_key(self.read_tool, ba) not in before:
                return None
            pre = before[read_key(self.read_tool, ba)]
            if is_error(pre) and self.kind in ("delta", "unchanged"):
                return None
        try:
            return self._eval(args, result, pre, post)
        except (TypeError, ValueError, KeyError):
            return None

    def _eval(self, args: dict[str, Any], result: Any, pre: Any, post: Any) -> bool | None:
        k = self.kind
        if k == "exists":
            return not is_error(post)
        if k == "absent":
            return is_error(post) or post == {} or post == []
        if is_error(post):
            return False
        if k in ("equals", "in_set", "delta", "unchanged"):
            found, cur = get_path(post, self.path or "")
            if k == "equals":
                ok, want = resolve(self.source or "", args, result)
                if not ok:
                    return None
                return found and _eq(cur, want)
            if k == "in_set":
                return found and any(_eq(cur, v) for v in self.values)
            pfound, prev = get_path(pre, self.path or "")
            if k == "unchanged":
                return found == pfound and (not found or _eq(cur, prev))
            ok, want = resolve(self.source or "", args, result)
            if not ok or not found or not pfound:
                return None
            if not _num(cur) or not _num(prev) or not _num(want):
                return None
            return math.isclose(float(cur) - float(prev), float(want), abs_tol=1e-6)
        # collection kinds
        if is_error(pre):
            return None
        recs_post = records(post, self.collection)
        recs_pre = records(pre, self.collection)
        if recs_post is None or recs_pre is None:
            return None
        if k == "count_delta":
            ok, want = resolve(self.source or "", args, result)
            if not ok or not _num(want):
                return None
            return len(recs_post) - len(recs_pre) == int(want)
        idf = self.id_field or "id"
        post_by_id = {canon(r.get(idf)): r for r in recs_post if isinstance(r, dict)}
        pre_ids = {canon(r.get(idf)) for r in recs_pre if isinstance(r, dict)}
        if k == "others_unchanged":
            tgt = None
            if self.target:
                ok, tgt = resolve(self.target, args, result)
                if not ok:
                    return None
            for r in recs_pre:
                if not isinstance(r, dict):
                    continue
                rid = r.get(idf)
                if tgt is not None and _eq(rid, tgt):
                    continue
                if canon(rid) not in post_by_id or canon(post_by_id[canon(rid)]) != canon(r):
                    return False
            return True
        if k == "new_record_equals":
            ok, want = resolve(self.source or "", args, result)
            if not ok:
                return None
            new = [r for rid, r in post_by_id.items() if rid not in pre_ids]
            return any(_eq(get_path(r, self.path or "")[1], want) for r in new)
        return None

    # ------------------------------------------------------------ (de)serialise
    def to_dict(self) -> dict[str, Any]:
        d = asdict(self)
        d["bind"] = [list(b) for b in self.bind]
        d["values"] = list(self.values)
        d["id"] = self.id
        d["text"] = self.describe()
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Check":
        d = {k: v for k, v in d.items() if k not in ("id", "text")}
        d["bind"] = tuple(tuple(b) for b in d.get("bind", ()))
        d["values"] = tuple(d.get("values", ()))
        return cls(**d)


# ---------------------------------------------------------------- helpers

def resolve(src: str, args: dict[str, Any], result: Any) -> tuple[bool, Any]:
    """Resolve a source string against the write's arguments and result."""
    if src.startswith("neg:"):
        ok, v = resolve(src[4:], args, result)
        return (ok and _num(v), -float(v) if ok and _num(v) else None)
    if src.startswith("arg:"):
        name = src[4:]
        return (name in args, args.get(name))
    if src.startswith("result:"):
        found, v = get_path(result, src[7:])
        return (found and v is not None, v)
    if src.startswith("const:"):
        return True, json.loads(src[6:])
    return False, None


def get_path(obj: Any, path: str) -> tuple[bool, Any]:
    """Dotted path lookup; ``#len`` takes the length of a list."""
    if path == "":
        return True, obj
    cur = obj
    for part in path.split("."):
        if part == "#len":
            if not isinstance(cur, (list, tuple, dict, str)):
                return False, None
            cur = len(cur)
            continue
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        elif isinstance(cur, list) and part.lstrip("-").isdigit():
            try:
                cur = cur[int(part)]
            except IndexError:
                return False, None
        else:
            return False, None
    return True, cur


def records(resp: Any, collection: str | None) -> list[Any] | None:
    found, v = get_path(resp, collection or "")
    return v if found and isinstance(v, list) else None


def _num(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def _eq(a: Any, b: Any) -> bool:
    if _num(a) and _num(b):
        return math.isclose(float(a), float(b), abs_tol=1e-6)
    return canon(a) == canon(b)
