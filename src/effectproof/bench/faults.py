"""Fault injection and the benchmark environment.

``BenchEnv`` exposes a domain's tools as plain callables, injects faults into
write calls, and logs a ground-truth label for every write it executes.

Fault decisions are a pure function of (episode seed, intent, attempt number),
so every arm of an experiment sees exactly the same faults on the same calls.

Faults (each one observed in real agent stacks; see README):

=====================  ==========================================  ==============
fault                  what happens                                true effect
=====================  ==========================================  ==============
timeout_before_commit  times out, nothing written                  none
timeout_after_commit   write lands, then the call times out        correct
accepted_no_write      says ok/accepted, nothing written            none
partial_apply          says ok, only part of the change is written  wrong
wrong_target           says ok, change lands on another record      wrong
stale_read             write lands, reads lag behind for a while    correct
=====================  ==========================================  ==============

A second commit of an intent that already landed is labelled ``duplicate``.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass
from typing import Any, Callable

from ..checks import canon
from ..middleware import AmbiguousToolError
from .domains.base import Domain, Rejected

FAULTS = ["timeout_before_commit", "timeout_after_commit", "accepted_no_write",
          "partial_apply", "wrong_target", "stale_read"]
STALE_LAGS = [0.5, 1.0, 1.5, 2.0, 5.0]  # seconds of simulated time
AGENT_STEP = 0.2  # simulated time that passes per agent tool call


def _u(*parts: Any) -> float:
    h = hashlib.sha256(canon(parts).encode()).digest()
    return int.from_bytes(h[:8], "big") / 2**64


@dataclass
class CallLog:
    tool: str
    args: dict[str, Any]
    intent: str
    attempt: int
    fault: str | None
    label: str  # correct | none | wrong | duplicate | rejected | unverifiable
    by: str = "agent"


@dataclass
class FaultConfig:
    rate: float = 0.3
    mix: tuple[str, ...] = tuple(FAULTS)
    weights: tuple[float, ...] | None = None
    accepted_style: str = "mixed"  # "mixed" | "ok" (always looks like success) | "accepted"


class BenchEnv:
    def __init__(self, domain: Domain, faults: FaultConfig, episode_seed: int,
                 unverifiable: set[str] | None = None) -> None:
        self.domain = domain
        self.faults = faults
        self.seed = episode_seed
        self.unverifiable = unverifiable or set()
        self.attempts: dict[str, int] = {}
        self.committed: dict[str, int] = {}
        self.log: list[CallLog] = []
        self.hook: Callable[[str, dict[str, Any]], None] | None = None  # runs before each agent write

    # --------------------------------------------------------------- faults
    def fault_for(self, intent: str, attempt: int) -> tuple[str | None, float]:
        if self.faults.rate <= 0 or _u(self.seed, intent, attempt, "p") >= self.faults.rate:
            return None, 0.0
        mix = list(self.faults.mix)
        w = list(self.faults.weights or [1.0] * len(mix))
        x, acc = _u(self.seed, intent, attempt, "kind") * sum(w), 0.0
        kind = mix[-1]
        for k, wk in zip(mix, w):
            acc += wk
            if x < acc:
                kind = k
                break
        lag = STALE_LAGS[int(_u(self.seed, intent, attempt, "lag") * len(STALE_LAGS))]
        return kind, lag

    # ---------------------------------------------------------------- tools
    def read(self, name: str, args: dict[str, Any]) -> Any:
        return self.domain.read(name, args)

    def sleep(self, dt: float) -> None:
        self.domain.advance(dt)

    def call(self, name: str, args: dict[str, Any], by: str = "agent") -> Any:
        if self.domain.is_read(name):
            if by == "agent":
                self.domain.advance(AGENT_STEP)
            return self.read(name, args)
        if by == "agent" and self.hook is not None:
            self.hook(name, args)
        if by == "agent":
            self.domain.advance(AGENT_STEP)
        return self.write(name, args, by)

    def write(self, name: str, args: dict[str, Any], by: str = "agent") -> Any:
        intent = f"{name}:{canon(args)}"
        attempt = self.attempts.get(intent, 0)
        self.attempts[intent] = attempt + 1
        fault, lag = self.fault_for(intent, attempt)

        def commit(mode: str, stale: float = 0.0) -> dict[str, Any]:
            out = self.domain.write(name, args, mode, stale)
            n = self.committed.get(intent, 0)
            self.committed[intent] = n + 1
            if name in self.unverifiable:
                label = "unverifiable"
            elif n >= 1:
                label = "duplicate"
            else:
                label = "correct" if mode == "full" else "wrong"
            self._log(name, args, intent, attempt, fault, label, by)
            return out

        try:
            if fault == "timeout_before_commit":
                self._validate(name, args)
                self._log(name, args, intent, attempt, fault, "none", by)
                raise AmbiguousToolError("upstream timeout after 30s")
            if fault == "timeout_after_commit":
                commit("full")
                raise AmbiguousToolError("upstream timeout after 30s")
            if fault == "accepted_no_write":
                self._validate(name, args)
                self._log(name, args, intent, attempt, fault, "none", by)
                return self._fake_success(name, args, intent)
            if fault == "partial_apply":
                return commit("partial")
            if fault == "wrong_target":
                return commit("wrong_target")
            if fault == "stale_read":
                return commit("full", stale=lag)
            return commit("full")
        except Rejected as e:
            self._log(name, args, intent, attempt, fault, "rejected", by)
            return {"error": str(e), "code": 400}

    def _validate(self, name: str, args: dict[str, Any]) -> None:
        """Run the write on a scratch copy so faults that skip the write still reject bad input."""
        import copy
        scratch = copy.deepcopy(self.domain)
        scratch.writes()[name](scratch.db, args, "full", scratch.rng)

    def _fake_success(self, name: str, args: dict[str, Any], intent: str) -> dict[str, Any]:
        # Half the time the API says "accepted"; half the time it looks exactly like success.
        style = self.faults.accepted_style
        if style == "accepted" or (style == "mixed" and _u(self.seed, intent, "fake") < 0.5):
            return {"status": "accepted"}
        spec = next(s["function"] for s in self.domain.specs() if s["function"]["name"] == name)
        out: dict[str, Any] = {"status": "ok"}
        for k in spec["returns"].get("properties", {}):
            if k == "status":
                continue
            out[k] = args.get(k, f"{k[:1].upper()}-pending-{int(_u(intent) * 1e6)}")
        return out

    def _log(self, name, args, intent, attempt, fault, label, by) -> None:
        self.log.append(CallLog(name, dict(args), intent, attempt, fault, label, by))

    def tools(self) -> dict[str, Callable[..., Any]]:
        return {n: (lambda n=n, **kw: self.call(n, kw)) for n in self.domain.tool_names()}

    def verifier_read(self, name: str, args: dict[str, Any]) -> Any:
        return self.read(name, args)
