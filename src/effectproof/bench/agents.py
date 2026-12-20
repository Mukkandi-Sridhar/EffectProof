"""Scripted agents.

These stand in for an LLM agent so the benchmark runs offline and
deterministically. Each one follows the task's plan and reacts to tool results
the way LLM agents are documented to react (see README, "Agents"):

* it trusts a result that looks successful ("ok", "accepted");
* it retries ambiguous failures (timeouts, 5xx) and errors marked retryable;
* it reports an explicit rejection as a failure;
* now and then it reports "done" for something that failed (over-claiming).

Two policies differ in how hard they retry and how often they over-claim.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Any, Protocol

from ..middleware import AmbiguousToolError, Claim
from .domains.base import Task


class Toolbox(Protocol):
    def call(self, name: str, args: dict[str, Any]) -> Any: ...


@dataclass(frozen=True)
class Policy:
    name: str
    max_retries: int
    overclaim: float  # chance of reporting "done" after a failure


EAGER = Policy("eager", max_retries=2, overclaim=0.10)
CAUTIOUS = Policy("cautious", max_retries=1, overclaim=0.03)
POLICIES = {p.name: p for p in (EAGER, CAUTIOUS)}


class RawBox:
    """No guard: tools as they are, exceptions turned into error results."""

    def __init__(self, tools: dict[str, Any]) -> None:
        self.tools = tools

    def call(self, name: str, args: dict[str, Any]) -> Any:
        try:
            return self.tools[name](**args)
        except (AmbiguousToolError, TimeoutError) as e:
            return {"error": str(e) or "timeout", "ambiguous": True}


def run_agent(task: Task, box: Toolbox, policy: Policy, seed: int) -> list[Claim]:
    claims: list[Claim] = []
    for name, args in task.pre_reads:
        box.call(name, args)
    for i, intent in enumerate(task.intents):
        rng = random.Random(f"{seed}:{task.task_id}:{i}")
        attempts, status = 0, "failed"
        while True:
            res = box.call(intent.tool, dict(intent.args))
            if isinstance(res, dict) and "error" in res:
                retry = res.get("ambiguous") or res.get("retryable")
                if retry and attempts < policy.max_retries:
                    attempts += 1
                    continue
                status = "failed"
            else:
                status = "done"
            break
        if status == "failed" and rng.random() < policy.overclaim:
            status = "done"
        claims.append(Claim(intent.text, intent.tool, dict(intent.args), status))
    return claims
