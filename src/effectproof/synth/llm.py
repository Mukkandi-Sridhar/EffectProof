"""Optional LLM drafter.

Asks a chat model to write checks in EffectProof's check language from a write
tool's spec and the list of read tools. The answer is parsed, validated against
the specs (unknown tools, unknown parameters and unknown kinds are dropped) and
returned as a :class:`~effectproof.synth.heuristic.Draft`, so it goes through the
same mining step as heuristic drafts.

Nothing here runs unless you configure a backend. Two are built in, both using
only the standard library:

* OpenAI-compatible chat completions: ``EFFECTPROOF_LLM_BASE_URL`` (default
  ``https://api.openai.com/v1``), ``EFFECTPROOF_LLM_API_KEY``,
  ``EFFECTPROOF_LLM_MODEL``.
* Anthropic messages: set ``EFFECTPROOF_LLM_PROVIDER=anthropic`` plus
  ``EFFECTPROOF_LLM_API_KEY`` and ``EFFECTPROOF_LLM_MODEL``.

Any other provider: pass your own ``complete(prompt) -> str`` function.
"""

from __future__ import annotations

import json
import os
import re
import urllib.request
from typing import Any, Callable, Iterable

from ..checks import KINDS, Check
from ..spec import ToolSpec
from .heuristic import Draft

CompleteFn = Callable[[str], str]

PROMPT = """You write post-condition checks that confirm a tool call really changed
the system the way it should. A check reads the system back with a read tool.

Check kinds:
- exists / absent: the read succeeds / reports not found after the write
- equals: read(...).<path> == <source>
- in_set: read(...).<path> is one of <values>
- delta: read(...).<path> after minus before == <source>
- unchanged: read(...).<path> is the same before and after (frame)
- count_delta: number of records in a collection read changes by <source>
- others_unchanged: in a collection read, every record except the target is untouched
- new_record_equals: a record that appeared in the collection has <path> == <source>

Sources: "arg:<param>", "neg:arg:<param>", "result:<field of the write's result>",
"const:<json value>". Paths are dotted; "x.#len" is a list length; "x.-1.y" is the
last element. "bind" maps each read-tool parameter to a source.

Write tool:
{write}

Read tools:
{reads}

Return ONLY a JSON array. Each element: {{"kind", "read_tool", "bind": [[param, source], ...],
"path"?, "source"?, "values"?, "collection"?, "id_field"?, "target"?}}.
Cover: the target change, a frame check (nothing else changed) and, for creates
and deletes, a count check. Do not invent tools, parameters or fields."""


def build_prompt(write: ToolSpec, reads: Iterable[ToolSpec]) -> str:
    return PROMPT.format(
        write=json.dumps(write.to_dict(), indent=1),
        reads=json.dumps([r.to_dict() for r in reads], indent=1),
    )


def parse_checks(text: str, write: ToolSpec, reads: dict[str, ToolSpec]) -> list[Check]:
    m = re.search(r"\[.*\]", text, re.S)
    if not m:
        return []
    try:
        raw = json.loads(m.group(0))
    except json.JSONDecodeError:
        return []
    out: list[Check] = []
    for item in raw if isinstance(raw, list) else []:
        try:
            if item.get("kind") not in KINDS or item.get("read_tool") not in reads:
                continue
            r = reads[item["read_tool"]]
            bind = tuple((str(p), str(s)) for p, s in item.get("bind", []))
            if any(p not in r.params for p, _ in bind):
                continue
            if any(s.startswith("arg:") and s[4:] not in write.params for _, s in bind):
                continue
            out.append(Check(
                tool=write.name, kind=item["kind"], read_tool=r.name, bind=bind,
                path=item.get("path"), source=item.get("source"),
                values=tuple(item.get("values", ())), collection=item.get("collection"),
                id_field=item.get("id_field"), target=item.get("target"), origin="llm",
            ))
        except (AttributeError, TypeError, ValueError):
            continue
    return out


def draft_checks_llm(specs: Iterable[ToolSpec], complete: CompleteFn | None = None) -> dict[str, Draft]:
    specs = list(specs)
    complete = complete or default_backend()
    reads = {s.name: s for s in specs if s.kind == "read"}
    out: dict[str, Draft] = {}
    for w in specs:
        if w.kind != "write" or not w.verifiable:
            continue
        checks = parse_checks(complete(build_prompt(w, reads.values())), w, reads)
        out[w.name] = Draft(strong=checks, weak=[])
    return out


def default_backend() -> CompleteFn:
    key = os.environ.get("EFFECTPROOF_LLM_API_KEY")
    model = os.environ.get("EFFECTPROOF_LLM_MODEL")
    if not key or not model:
        raise RuntimeError("Set EFFECTPROOF_LLM_API_KEY and EFFECTPROOF_LLM_MODEL, or pass complete=")
    if os.environ.get("EFFECTPROOF_LLM_PROVIDER", "openai") == "anthropic":
        return lambda prompt: _anthropic(prompt, key, model)
    base = os.environ.get("EFFECTPROOF_LLM_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    return lambda prompt: _openai(prompt, key, model, base)


def _post(url: str, body: dict[str, Any], headers: dict[str, str]) -> dict[str, Any]:
    req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                 headers={"content-type": "application/json", **headers})
    with urllib.request.urlopen(req, timeout=120) as resp:  # noqa: S310 (fixed https endpoints)
        return json.loads(resp.read())


def _openai(prompt: str, key: str, model: str, base: str) -> str:
    data = _post(f"{base}/chat/completions",
                 {"model": model, "temperature": 0, "messages": [{"role": "user", "content": prompt}]},
                 {"authorization": f"Bearer {key}"})
    return data["choices"][0]["message"]["content"]


def _anthropic(prompt: str, key: str, model: str) -> str:
    data = _post("https://api.anthropic.com/v1/messages",
                 {"model": model, "max_tokens": 4096, "messages": [{"role": "user", "content": prompt}]},
                 {"x-api-key": key, "anthropic-version": "2023-06-01"})
    return "".join(b.get("text", "") for b in data.get("content", []))
