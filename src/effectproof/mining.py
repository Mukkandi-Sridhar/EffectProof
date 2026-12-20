"""Prune drafted checks against clean runs.

Record every write call made during episodes known to be fault-free, together
with the reads each candidate check needs before and after. A candidate
survives only if it holds on every observation where it can be evaluated, and
can be evaluated on at least ``min_support`` of them. Wrong drafts (a status
that only changes sometimes, a field that legitimately moves) are removed
before they can block anything.

This is the same idea as mining invariants from passing runs (Daikon-style
likely invariants), applied to tool effects.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Iterable

from .checks import Check, ReadKey, read_key
from .contracts import ContractSet
from .synth.heuristic import Draft


@dataclass
class Observation:
    tool: str
    args: dict[str, Any]
    result: Any
    before: dict[ReadKey, Any]
    after: dict[ReadKey, Any]


class Recorder:
    """Wraps raw tools and records observations for every candidate check."""

    def __init__(self, tools: dict[str, Callable[..., Any]], candidates: dict[str, list[Check]],
                 read: Callable[[str, dict[str, Any]], Any] | None = None) -> None:
        self.tools = tools
        self.candidates = candidates
        self.read = read or (lambda t, a: tools[t](**a))
        self.observations: list[Observation] = []

    def _safe(self, t: str, a: dict[str, Any]) -> Any:
        try:
            return self.read(t, a)
        except Exception as e:
            return {"error": str(e)}

    def call(self, name: str, args: dict[str, Any]) -> Any:
        cands = self.candidates.get(name)
        if not cands:
            return self.tools[name](**args)
        before: dict[ReadKey, Any] = {}
        for c in cands:
            if c.needs_before:
                ba = c.before_args(args)
                if ba is not None and read_key(c.read_tool, ba) not in before:
                    before[read_key(c.read_tool, ba)] = self._safe(c.read_tool, ba)
        try:
            result = self.tools[name](**args)
        except Exception as e:
            result = {"error": str(e)}
        if not (isinstance(result, dict) and "error" in result):
            after: dict[ReadKey, Any] = {}
            for c in cands:
                ra = c.read_args(args, result)
                if ra is not None and read_key(c.read_tool, ra) not in after:
                    after[read_key(c.read_tool, ra)] = self._safe(c.read_tool, ra)
            self.observations.append(Observation(name, dict(args), result, before, after))
        return result


@dataclass
class MiningReport:
    per_tool: dict[str, dict[str, int]] = field(default_factory=dict)

    def totals(self) -> dict[str, int]:
        keys = ("drafted", "observations", "kept", "violated", "low_support")
        return {k: sum(v.get(k, 0) for v in self.per_tool.values()) for k in keys}


def mine(candidates: dict[str, list[Check]] | dict[str, Draft], observations: Iterable[Observation],
         min_support: int = 3, unverifiable: Iterable[str] = ()) -> tuple[ContractSet, MiningReport]:
    obs_by_tool: dict[str, list[Observation]] = {}
    for o in observations:
        obs_by_tool.setdefault(o.tool, []).append(o)
    report = MiningReport()
    kept: dict[str, list[Check]] = {}
    for tool, cands in candidates.items():
        cl = cands.all if isinstance(cands, Draft) else list(cands)
        obs = obs_by_tool.get(tool, [])
        k, violated, low = [], 0, 0
        for c in cl:
            outcomes = [c.evaluate(o.args, o.result, o.before, o.after) for o in obs]
            if any(x is False for x in outcomes):
                violated += 1
                continue
            if sum(x is True for x in outcomes) < min_support:
                low += 1
                continue
            k.append(c)
        kept[tool] = k
        report.per_tool[tool] = {"drafted": len(cl), "observations": len(obs), "kept": len(k),
                                 "violated": violated, "low_support": low}
    cs = ContractSet(kept, set(unverifiable),
                     {"min_support": min_support, "mined": True})
    return cs, report


def unmined(candidates: dict[str, Draft], tier: str = "strong",
            unverifiable: Iterable[str] = ()) -> ContractSet:
    """Use a draft as-is, without mining (the 'synthesized only' arm)."""
    pick = (lambda d: d.strong) if tier == "strong" else (lambda d: d.all)
    return ContractSet({t: list(pick(d)) for t, d in candidates.items()}, set(unverifiable),
                       {"mined": False, "tier": tier})
