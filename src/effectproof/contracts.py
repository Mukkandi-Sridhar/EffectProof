"""A set of effect checks per write tool, saved as reviewable JSON."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from .checks import Check


@dataclass
class ContractSet:
    checks: dict[str, list[Check]] = field(default_factory=dict)
    unverifiable: set[str] = field(default_factory=set)  # writes with nothing to read back
    meta: dict[str, Any] = field(default_factory=dict)

    def for_tool(self, tool: str) -> list[Check]:
        return self.checks.get(tool, [])

    def covered(self, tool: str) -> bool:
        return bool(self.checks.get(tool))

    def tools(self) -> list[str]:
        return sorted(set(self.checks) | self.unverifiable)

    def filter(self, keep_categories: Iterable[str] | None = None,
               drop_kinds: Iterable[str] = ()) -> "ContractSet":
        cats = set(keep_categories) if keep_categories is not None else None
        drop = set(drop_kinds)
        return ContractSet(
            {t: [c for c in cs if (cats is None or c.category in cats) and c.kind not in drop]
             for t, cs in self.checks.items()},
            set(self.unverifiable), dict(self.meta))

    def size(self) -> int:
        return sum(len(v) for v in self.checks.values())

    def to_dict(self) -> dict[str, Any]:
        return {
            "meta": self.meta,
            "unverifiable": sorted(self.unverifiable),
            "checks": {t: [c.to_dict() for c in cs] for t, cs in sorted(self.checks.items())},
        }

    def save(self, path: str | Path) -> None:
        Path(path).write_text(json.dumps(self.to_dict(), indent=2, default=str) + "\n")

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "ContractSet":
        return cls({t: [Check.from_dict(c) for c in cs] for t, cs in d.get("checks", {}).items()},
                   set(d.get("unverifiable", [])), dict(d.get("meta", {})))

    @classmethod
    def load(cls, path: str | Path) -> "ContractSet":
        return cls.from_dict(json.loads(Path(path).read_text()))
