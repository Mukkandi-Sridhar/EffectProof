"""Run a write tool's effect checks against the live system.

``Verifier.before`` takes the reads a contract needs before the write (for
deltas and frame checks). ``Verifier.verify`` takes the reads after the write,
evaluates every check and returns a :class:`Verdict`.

Eventually consistent systems show a write late. When a check fails, the
verifier waits and reads again (``polls`` times) before calling it failed.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .checks import Check, ReadKey, canon, read_key
from .contracts import ContractSet

ReadFn = Callable[[str, dict[str, Any]], Any]

VERIFIED, FAILED, UNKNOWN = "verified", "failed", "unknown"


@dataclass
class Verdict:
    status: str  # verified | failed | unknown
    effect: str | None = None  # for failed: "none" (nothing changed, safe to retry) | "wrong"
    failed: list[str] = field(default_factory=list)  # descriptions of violated checks
    evaluated: int = 0
    reads: int = 0
    polls: int = 0
    reason: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {"status": self.status, "effect": self.effect, "failed": self.failed,
                "evaluated": self.evaluated, "reads": self.reads, "polls": self.polls,
                "reason": self.reason}


class Verifier:
    def __init__(self, contracts: ContractSet, read: ReadFn,
                 sleep: Callable[[float], None] = time.sleep,
                 polls: int = 3, poll_interval: float = 0.5) -> None:
        self.contracts = contracts
        self.read = read
        self.sleep = sleep
        self.polls = polls
        self.poll_interval = poll_interval

    def _safe_read(self, tool: str, args: dict[str, Any]) -> Any:
        try:
            return self.read(tool, args)
        except Exception as e:  # a failed read is an unknown, never a crash
            return {"error": f"read failed: {e}"}

    def before(self, tool: str, args: dict[str, Any]) -> tuple[dict[ReadKey, Any], int]:
        snap: dict[ReadKey, Any] = {}
        for c in self.contracts.for_tool(tool):
            if not c.needs_before:
                continue
            ba = c.before_args(args)
            if ba is None:
                continue
            k = read_key(c.read_tool, ba)
            if k not in snap:
                snap[k] = self._safe_read(c.read_tool, ba)
        return snap, len(snap)

    def _after(self, checks: list[Check], args: dict[str, Any], result: Any) -> dict[ReadKey, Any]:
        snap: dict[ReadKey, Any] = {}
        for c in checks:
            ra = c.read_args(args, result)
            if ra is None:
                continue
            k = read_key(c.read_tool, ra)
            if k not in snap:
                snap[k] = self._safe_read(c.read_tool, ra)
        return snap

    def verify(self, tool: str, args: dict[str, Any], result: Any,
               before: dict[ReadKey, Any]) -> Verdict:
        if tool in self.contracts.unverifiable:
            return Verdict(UNKNOWN, reason="unverifiable tool (nothing to read back)")
        checks = self.contracts.for_tool(tool)
        if not checks:
            return Verdict(UNKNOWN, reason="no checks for this tool")
        reads, polls = 0, 0
        while True:
            after = self._after(checks, args, result)
            reads += len(after)
            outcomes = [(c, c.evaluate(args, result, before, after)) for c in checks]
            evaluated = [(c, o) for c, o in outcomes if o is not None]
            bad = [c for c, o in evaluated if o is False]
            if not evaluated:
                return Verdict(UNKNOWN, reads=reads, polls=polls,
                               reason="no check could be evaluated (missing ids or reads)")
            if not bad:
                return Verdict(VERIFIED, evaluated=len(evaluated), reads=reads, polls=polls)
            if polls >= self.polls:
                return Verdict(FAILED, effect=_effect_kind(before, after),
                               failed=[c.describe() for c in bad], evaluated=len(evaluated),
                               reads=reads, polls=polls)
            polls += 1
            self.sleep(self.poll_interval * polls)


def _effect_kind(before: dict[ReadKey, Any], after: dict[ReadKey, Any]) -> str:
    """'none' when every read we can compare looks exactly as it did before."""
    common = [k for k in after if k in before]
    if not common:
        return "unknown"
    if all(canon(after[k]) == canon(before[k]) for k in common):
        return "none"
    return "wrong"
