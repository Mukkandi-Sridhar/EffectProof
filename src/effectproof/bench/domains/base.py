"""Shared machinery for the mock domains.

Each domain is a tiny system of record (a dict of tables) with read tools and
write tools. Write tools accept a ``mode``:

* ``full``: the correct effect;
* ``partial``: a realistic half-applied effect (one field written, another not);
* ``wrong_target``: the effect lands on the wrong record or with a wrong value.

The fault injector in :mod:`effectproof.bench.faults` picks the mode. Domains
know nothing about faults beyond these modes.

Reads go through ``view()``, which can serve an older copy of the database to
model eventual consistency (the "stale read" fault).
"""

from __future__ import annotations

import copy
import random
from dataclasses import dataclass, field
from typing import Any, Callable


class Rejected(Exception):
    """The tool refuses the request (a 4xx). Nothing changes."""


@dataclass
class Intent:
    tool: str
    args: dict[str, Any]
    text: str


@dataclass
class Task:
    task_id: str
    domain: str
    intents: list[Intent]
    pre_reads: list[tuple[str, dict[str, Any]]] = field(default_factory=list)


WriteImpl = Callable[[dict[str, Any], dict[str, Any], str, random.Random], dict[str, Any]]
ReadImpl = Callable[[dict[str, Any], dict[str, Any]], Any]


class Domain:
    name = "base"

    def __init__(self, seed: int) -> None:
        self.seed = seed
        self.rng = random.Random(seed)
        self.db: dict[str, Any] = self.initial_db(random.Random(seed))
        self.clock = 0.0
        self.pending: list[tuple[float, dict[str, Any]]] = []  # (visible_at, db before the write)
        self._ids = 0

    # ---------------------------------------------------------- to override
    def initial_db(self, rng: random.Random) -> dict[str, Any]:
        raise NotImplementedError

    def reads(self) -> dict[str, ReadImpl]:
        raise NotImplementedError

    def writes(self) -> dict[str, WriteImpl]:
        raise NotImplementedError

    def specs(self) -> list[dict[str, Any]]:
        raise NotImplementedError

    def make_task(self, rng: random.Random, task_id: str) -> Task:
        raise NotImplementedError

    def normalize(self, db: dict[str, Any]) -> Any:
        """Canonical form for comparing end states (ignores generated ids)."""
        raise NotImplementedError

    # ------------------------------------------------------------- machinery
    def new_id(self, prefix: str) -> str:
        self._ids += 1
        return f"{prefix}{self.seed % 1000:03d}{self._ids:04d}"

    def view(self) -> dict[str, Any]:
        stale = [snap for t, snap in self.pending if t > self.clock]
        self.pending = [(t, s) for t, s in self.pending if t > self.clock]
        return stale[0] if stale else self.db

    def read(self, name: str, args: dict[str, Any]) -> Any:
        return copy.deepcopy(self.reads()[name](self.view(), args))

    def write(self, name: str, args: dict[str, Any], mode: str = "full",
              stale_lag: float = 0.0) -> dict[str, Any]:
        before = copy.deepcopy(self.db)
        out = self.writes()[name](self.db, args, mode, self.rng)
        if stale_lag > 0:
            self.pending.append((self.clock + stale_lag, before))
        return out

    def advance(self, dt: float) -> None:
        self.clock += dt

    def is_read(self, name: str) -> bool:
        return name in self.reads()

    def tool_names(self) -> list[str]:
        return list(self.reads()) + list(self.writes())


def err(msg: str) -> dict[str, Any]:
    return {"error": msg, "code": 404}


def obj(props: dict[str, Any], required: list[str] | None = None) -> dict[str, Any]:
    d: dict[str, Any] = {"type": "object", "properties": props}
    if required:
        d["required"] = required
    return d


def fn(name: str, desc: str, params: dict[str, Any], required: list[str],
       returns: dict[str, Any], **extra: Any) -> dict[str, Any]:
    return {"type": "function",
            "function": {"name": name, "description": desc,
                         "parameters": obj(params, required), "returns": returns, **extra}}


S = {"type": "string"}
N = {"type": "number"}
NS = {"type": ["string", "null"]}
OK = obj({"status": S}, ["status"])
