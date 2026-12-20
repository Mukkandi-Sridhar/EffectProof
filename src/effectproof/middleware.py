"""Runtime guard around an agent's tools.

``GuardedToolbox`` sits between the agent and its tools:

* **verify-after-write**: every write is followed by its effect checks;
* **verify-before-retry**: an ambiguous failure (timeout, 5xx) is checked
  before the agent sees it. If the write did land, the agent is told so and does
  not retry; if nothing changed, it is told a retry is safe; if something else
  changed, it is told not to retry and to ask for review;
* **no blind duplicates**: a second call with the same arguments after a
  verified effect is answered from the ledger instead of hitting the tool;
* **verify-before-report**: :func:`reconcile` maps every "done" in the agent's
  final report to a verified effect and downgrades the rest.

The toolbox is framework-agnostic (plain callables). See
``effectproof.integrations`` for LangChain/LangGraph and MCP adapters.
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any, Callable

from .checks import canon
from .contracts import ContractSet
from .spec import ToolSpec
from .verifier import FAILED, UNKNOWN, VERIFIED, Verdict, Verifier


class AmbiguousToolError(Exception):
    """Raise (or let tools raise) this for timeouts / 5xx: the outcome is unknown."""


def intent_key(tool: str, args: dict[str, Any]) -> str:
    return f"{tool}:{canon(args)}"


def is_explicit_error(result: Any) -> bool:
    return isinstance(result, dict) and "error" in result and not result.get("ambiguous")


def is_ambiguous(result: Any) -> bool:
    return isinstance(result, dict) and bool(result.get("ambiguous"))


@dataclass
class LedgerEntry:
    tool: str
    args: dict[str, Any]
    attempts: int = 0
    verdict: Verdict | None = None
    rejected: bool = False  # tool said no explicitly (validation error)
    retry_ok: bool = False  # the last failure left nothing behind and a retry is allowed
    history: list[str] = field(default_factory=list)

    @property
    def status(self) -> str:
        if self.verdict is not None:
            return self.verdict.status
        return "rejected" if self.rejected else UNKNOWN


@dataclass
class GuardConfig:
    verify_before_retry: bool = True
    block_duplicates: bool = True
    polls: int = 3
    poll_interval: float = 0.5
    # A write the API reported as successful but whose effect never became visible
    # may just be slow to show (eventual consistency). Retrying it risks a
    # duplicate, so by default the agent is told not to retry; set True to retry.
    retry_on_silent_noop: bool = False


class GuardedToolbox:
    def __init__(self, tools: dict[str, Callable[..., Any]], specs: dict[str, ToolSpec],
                 contracts: ContractSet, config: GuardConfig | None = None,
                 sleep: Callable[[float], None] = time.sleep,
                 read: Callable[[str, dict[str, Any]], Any] | None = None) -> None:
        self.tools = tools
        self.specs = specs
        self.config = config or GuardConfig()
        self.verifier = Verifier(contracts, read or (lambda t, a: tools[t](**a)), sleep,
                                 self.config.polls, self.config.poll_interval)
        self.ledger: dict[str, LedgerEntry] = {}
        self.stats = {"writes": 0, "verify_reads": 0, "polls": 0, "deduplicated": 0,
                      "retries_prevented": 0, "unsafe_retries_blocked": 0}

    def call(self, name: str, args: dict[str, Any]) -> Any:
        spec = self.specs.get(name)
        if spec is None or spec.kind == "read":
            return self._invoke(name, args)
        key = intent_key(name, args)
        entry = self.ledger.setdefault(key, LedgerEntry(name, dict(args)))
        cfg = self.config
        if cfg.block_duplicates and entry.verdict is not None:
            if entry.verdict.status == VERIFIED:
                self.stats["deduplicated"] += 1
                entry.history.append("deduplicated")
                return {"status": "ok", "deduplicated": True,
                        "note": "already done and verified; not sent again",
                        "_effect": entry.verdict.to_dict()}
            if entry.verdict.status == FAILED and not entry.retry_ok:
                self.stats["unsafe_retries_blocked"] += 1
                entry.history.append("retry blocked")
                return {"error": "an earlier attempt changed something unexpected; not retrying, needs review",
                        "retryable": False, "_effect": entry.verdict.to_dict()}
        entry.attempts += 1
        self.stats["writes"] += 1
        before, n_before = self.verifier.before(name, args)
        result = self._invoke(name, args)
        if is_explicit_error(result):
            entry.rejected = True
            entry.history.append("rejected")
            self.stats["verify_reads"] += n_before
            return result
        verdict = self.verifier.verify(name, args, result, before)
        self.stats["verify_reads"] += n_before + verdict.reads
        self.stats["polls"] += verdict.polls
        entry.verdict = verdict
        entry.retry_ok = verdict.effect == "none" and (is_ambiguous(result) or cfg.retry_on_silent_noop)
        entry.history.append(verdict.status)
        if not cfg.verify_before_retry:
            return result  # observe only; the report is still reconciled
        return self._rewrite(result, verdict, ambiguous=is_ambiguous(result))

    def _invoke(self, name: str, args: dict[str, Any]) -> Any:
        try:
            return self.tools[name](**args)
        except AmbiguousToolError as e:
            return {"error": str(e) or "timeout", "ambiguous": True}
        except TimeoutError as e:
            return {"error": str(e) or "timeout", "ambiguous": True}

    def _rewrite(self, result: Any, v: Verdict, ambiguous: bool) -> Any:
        eff = {"_effect": v.to_dict()}
        if v.status == VERIFIED:
            if ambiguous:
                self.stats["retries_prevented"] += 1
                return {"status": "ok", "note": "the call timed out, but read-back confirms it took effect",
                        **eff}
            return {**result, **eff} if isinstance(result, dict) else {"result": result, **eff}
        if v.status == FAILED:
            if v.effect == "none" and (ambiguous or self.config.retry_on_silent_noop):
                return {"error": "the change is not visible after the call; safe to retry",
                        "retryable": True, **eff}
            if v.effect == "none":
                return {"error": "the tool reported success but the change is not visible; "
                                 "not retrying automatically (it may still appear), needs review",
                        "retryable": False, **eff}
            return {"error": "the change does not match the request; do not retry, needs review",
                    "retryable": False, **eff}
        return {**result, **eff} if isinstance(result, dict) else {"result": result, **eff}


# ------------------------------------------------------------ final report

@dataclass
class Claim:
    intent: str  # human-readable intent, e.g. "refund $20 on order 1002"
    tool: str
    args: dict[str, Any]
    status: str  # what the agent says: done | failed


def reconcile(claims: list[Claim], ledger: dict[str, LedgerEntry],
              unverifiable: set[str] | frozenset[str] = frozenset()) -> list[dict[str, Any]]:
    """Map each claim to a verified effect. Statuses: done, failed, unverified.

    Tools listed in ``unverifiable`` (fire-and-forget sends with nothing to read
    back) keep the agent's "done", marked as not checkable, so they are neither
    trusted silently nor turned into noise.
    """
    out = []
    for c in claims:
        e = ledger.get(intent_key(c.tool, c.args))
        if c.status != "done":
            final, why = "failed", "agent reported failure"
        elif c.tool in unverifiable and e is not None and not e.rejected:
            final, why = "done", "sent; this tool cannot be read back"
        elif e is None:
            final, why = "failed", "claimed done, but no such call was made"
        elif e.status == VERIFIED:
            final, why = "done", "verified by read-back"
        elif e.status == FAILED:
            final, why = "failed", "; ".join(e.verdict.failed[:3]) if e.verdict else "check failed"
        elif e.status == "rejected":
            final, why = "failed", "the tool rejected the call"
        else:
            final, why = "unverified", (e.verdict.reason if e.verdict else "no read-back") + " - needs a person to confirm"
        out.append({"intent": c.intent, "tool": c.tool, "claimed": c.status, "final": final, "why": why})
    return out
