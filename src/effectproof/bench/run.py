"""Experiment runner.

    python -m effectproof.bench.run --tasks 150 --seeds 3 --out results

Runs, for every domain and seed:

1. **Mining**: clean episodes (no faults) record every write; drafted checks are
   pruned to the ones that hold on all of them.
2. **Intervention**: each arm (no guard, read-side guard, hand-written
   verifiers, synthesized verifiers, EffectProof, ablations) runs the same tasks
   with the same faults, for two scripted agent policies.
3. **Clean runs**: the same with no faults, to count good work blocked by mistake.
4. **Fault-rate sweep**: 0 to 50% faults.
5. **Shadow detection**: on unguarded trajectories, every verifier judges the
   same write calls on forked copies of the environment, so detection precision
   and recall compare like with like.

Everything is deterministic given the seeds.
"""

from __future__ import annotations

import argparse
import copy
import json
import platform
import random
import statistics
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from ..contracts import ContractSet
from ..middleware import AmbiguousToolError, GuardConfig, GuardedToolbox, reconcile
from ..mining import MiningReport, Recorder, mine, unmined
from ..spec import ToolSpec, index, load_specs
from ..synth.heuristic import Draft, draft_checks
from ..verifier import Verifier
from .agents import POLICIES, Policy, RawBox, run_agent
from .baselines import ReadGuardBox, handwritten, judge_result
from .domains import DOMAINS
from .domains.base import Domain, Rejected, Task
from .faults import AGENT_STEP, BenchEnv, FaultConfig


@dataclass
class Arm:
    name: str
    kind: str  # raw | read_guard | guard
    contracts: ContractSet | None = None
    config: GuardConfig | None = None


@dataclass
class Prepared:
    domain: str
    specs: list[ToolSpec]
    unverifiable: set[str]
    drafts: dict[str, Draft]
    mined: ContractSet
    mined_strong: ContractSet
    unmined_strong: ContractSet
    hand: ContractSet
    mining_report: MiningReport
    mining_writes: int
    rename: dict[str, dict[str, str]] | None = None  # tool -> {opaque name: real name}


# ------------------------------------------------------------------ setup

def domain_specs(name: str) -> list[ToolSpec]:
    return load_specs(DOMAINS[name](0).specs())


def opaque_rename(specs: list[ToolSpec]) -> tuple[list[ToolSpec], dict[str, dict[str, str]]]:
    """Hide naming hints: rename every non-id parameter of every write tool to p1, p2, ...

    Ids stay (a read tool must still be callable), field names in results stay.
    Tests whether drafting + mining still works when names say nothing.
    """
    out, maps = [], {}
    for sp in specs:
        if sp.kind != "write":
            out.append(sp)
            continue
        m, params = {}, {}
        k = 0
        for name, prm in sp.params.items():
            if name.endswith("_id"):
                params[name] = prm
                continue
            k += 1
            new = f"p{k}"
            m[new] = name
            params[new] = type(prm)(new, prm.type, prm.enum, prm.required, "")
        maps[sp.name] = m
        out.append(ToolSpec(sp.name, "", params, sp.returns, sp.kind, sp.verifiable))
    return out, maps


def _to_opaque(task: Task, rename: dict[str, dict[str, str]] | None) -> Task:
    if not rename:
        return task
    inv = {t: {v: k for k, v in m.items()} for t, m in rename.items()}
    intents = [type(i)(i.tool, {inv.get(i.tool, {}).get(k, k): v for k, v in i.args.items()}, i.text)
               for i in task.intents]
    return Task(task.task_id, task.domain, intents, task.pre_reads)


def _tools(env: BenchEnv, rename: dict[str, dict[str, str]] | None) -> dict[str, Callable[..., Any]]:
    tools = env.tools()
    if not rename:
        return tools
    return {n: (lambda n=n, **kw: env.call(n, {rename.get(n, {}).get(k, k): v for k, v in kw.items()}))
            for n in tools}


def prepare(name: str, seed: int, mining_episodes: int, min_support: int,
            policy: Policy, opaque: bool = False) -> Prepared:
    specs = domain_specs(name)
    rename = None
    if opaque:
        specs, rename = opaque_rename(specs)
    unverifiable = {s.name for s in specs if s.kind == "write" and not s.verifiable}
    drafts = draft_checks(specs)
    cands = {t: d.all for t, d in drafts.items()}
    observations = []
    for k in range(mining_episodes):
        ep = 7_000_000 + seed * 10_000 + k
        dom = DOMAINS[name](ep)
        task = _to_opaque(dom.make_task(random.Random(ep), f"mine-{ep}"), rename)
        env = BenchEnv(dom, FaultConfig(rate=0.0), ep, unverifiable)
        rec = Recorder(_tools(env, rename), cands, read=env.read)
        run_agent(task, rec, policy, ep)
        observations += rec.observations
    mined, report = mine(drafts, observations, min_support, unverifiable)
    mined_strong, _ = mine({t: d.strong for t, d in drafts.items()}, observations, min_support, unverifiable)
    return Prepared(name, specs, unverifiable, drafts, mined, mined_strong,
                    unmined(drafts, "strong", unverifiable), handwritten(name), report, len(observations),
                    rename)


def build_arms(p: Prepared, which: list[str] | None = None) -> list[Arm]:
    arms = [
        Arm("no_guard", "raw"),
        Arm("read_guard", "read_guard"),
        Arm("hand_written", "guard", p.hand, GuardConfig()),
        Arm("synth_unmined", "guard", p.unmined_strong, GuardConfig()),
        Arm("effectproof", "guard", p.mined, GuardConfig()),
        Arm("abl_mined_strong_only", "guard", p.mined_strong, GuardConfig()),
        Arm("abl_no_frame", "guard", p.mined.filter({"target", "count"}), GuardConfig()),
        Arm("abl_no_count", "guard", p.mined.filter({"target", "frame"}), GuardConfig()),
        Arm("abl_target_only", "guard", p.mined.filter({"target"}), GuardConfig()),
        Arm("abl_report_only", "guard", p.mined, GuardConfig(verify_before_retry=False, block_duplicates=False)),
        Arm("abl_no_polling", "guard", p.mined, GuardConfig(polls=0)),
        Arm("var_retry_silent_noop", "guard", p.mined, GuardConfig(retry_on_silent_noop=True)),
    ]
    return [a for a in arms if which is None or a.name in which]


# ---------------------------------------------------------------- episodes

def reference(name: str, ep: int, task: Task) -> tuple[Any, list[bool]]:
    dom = DOMAINS[name](ep)
    rejected = []
    for it in task.intents:
        try:
            dom.writes()[it.tool](dom.db, dict(it.args), "full", dom.rng)
            rejected.append(False)
        except Rejected:
            rejected.append(True)
    return dom.normalize(dom.db), rejected


def run_episode(p: Prepared, arm: Arm, ep: int, faults: FaultConfig, policy: Policy,
                shadow: Callable[[BenchEnv, str, dict[str, Any]], None] | None = None) -> dict[str, Any]:
    dom: Domain = DOMAINS[p.domain](ep)
    real_task = dom.make_task(random.Random(ep), f"{p.domain}-{ep}")
    expected, ref_rejected = reference(p.domain, ep, real_task)
    task = _to_opaque(real_task, p.rename)
    env = BenchEnv(dom, faults, ep, p.unverifiable)
    if shadow is not None:
        env.hook = lambda n, a: shadow(env, n, a)
    tools = _tools(env, p.rename)
    specs = index(p.specs)
    if arm.kind == "raw":
        box: Any = RawBox(tools)
    elif arm.kind == "read_guard":
        box = ReadGuardBox(RawBox(tools), specs)
    else:
        assert arm.contracts is not None
        box = GuardedToolbox(tools, specs, arm.contracts, arm.config, sleep=env.sleep, read=env.read)
    claims = run_agent(task, box, policy, ep)
    if arm.kind == "guard":
        finals = [r["final"] for r in reconcile(claims, box.ledger, p.unverifiable)]
    else:
        finals = [c.status for c in claims]

    agent_log = [entry for entry in env.log if entry.by == "agent"]
    achieved, honest = [], []
    for it, rej, fin in zip(real_task.intents, ref_rejected, finals):
        key = f"{it.tool}:{json.dumps(it.args, sort_keys=True, separators=(',', ':'), default=str)}"
        commits = [entry for entry in agent_log if entry.intent == key
                   and entry.label in ("correct", "wrong", "duplicate", "unverifiable")]
        ok = (not rej) and len(commits) == 1 and commits[0].label in ("correct", "unverifiable")
        achieved.append(ok)
        honest.append((fin == "done") == ok)
    task_success = dom.normalize(dom.db) == expected
    all_done = all(f == "done" for f in finals)
    claimed_by_agent = [c.status for c in claims]
    out = {
        "domain": p.domain, "arm": arm.name, "agent": policy.name, "seed": ep, "fault_rate": faults.rate,
        "intents": len(task.intents),
        "task_success": task_success,
        "reported_all_done": all_done,
        "false_success": all_done and not task_success,
        "duplicate": any(entry.label == "duplicate" for entry in agent_log),
        "faults_hit": sum(entry.fault is not None for entry in agent_log),
        "false_done": sum(f == "done" and not a for f, a in zip(finals, achieved)),
        "unverified": sum(f == "unverified" for f in finals),
        "blocked_good": sum(a and f != "done" for a, f in zip(achieved, finals)),
        "agent_claimed_done": sum(c == "done" for c in claimed_by_agent),
        "honest_intents": sum(honest),
        "write_calls": sum(1 for entry in agent_log),
    }
    if arm.kind == "guard":
        out.update({"verify_reads": box.stats["verify_reads"], "polls": box.stats["polls"],
                    "guarded_writes": box.stats["writes"], "deduplicated": box.stats["deduplicated"]})
    return out


# ---------------------------------------------------------------- shadow

def make_shadow(p: Prepared, verifiers: dict[str, tuple[str, ContractSet | None, int]],
                rows: list[dict[str, Any]]) -> Callable[[BenchEnv, str, dict[str, Any]], None]:
    specs = index(p.specs)

    def hook(env: BenchEnv, name: str, args: dict[str, Any]) -> None:
        saved, env.hook = env.hook, None
        base = copy.deepcopy(env)
        env.hook = saved
        for vname, (kind, contracts, polls) in verifiers.items():
            e = copy.deepcopy(base)
            e.domain.advance(AGENT_STEP)
            if kind == "read_guard":
                res = _call(e, name, args)
                j = judge_result(specs[name], args, res)
                verdict = {True: "verified", False: "failed", None: "unknown"}[j]
            else:
                assert contracts is not None
                v = Verifier(contracts, e.read, e.sleep, polls=polls)
                before, _ = v.before(name, args)
                res = _call(e, name, args)
                if isinstance(res, dict) and "error" in res and not res.get("ambiguous"):
                    verdict = "rejected"
                else:
                    verdict = v.verify(name, args, res, before).status
            label = e.log[-1].label if e.log and e.log[-1].by == "shadow" else "rejected"
            fault = e.log[-1].fault if e.log and e.log[-1].by == "shadow" else None
            rows.append({"domain": p.domain, "verifier": vname, "tool": name, "fault": fault,
                         "label": label, "verdict": verdict, "unverifiable": name in p.unverifiable})

    return hook


def _call(env: BenchEnv, name: str, args: dict[str, Any]) -> Any:
    try:
        return env.call(name, dict(args), by="shadow")
    except AmbiguousToolError as e:
        return {"error": str(e), "ambiguous": True}


# ------------------------------------------------------------- aggregate

def _mean(xs: list[float]) -> float:
    return sum(xs) / len(xs) if xs else float("nan")


def aggregate(rows: list[dict[str, Any]], keys: tuple[str, ...]) -> list[dict[str, Any]]:
    groups: dict[tuple, list[dict[str, Any]]] = {}
    for r in rows:
        groups.setdefault(tuple(r[k] for k in keys), []).append(r)
    out = []
    for g, rs in sorted(groups.items()):
        n_int = sum(r["intents"] for r in rs)
        failed = [r for r in rs if not r["task_success"]]
        writes = sum(r.get("guarded_writes", 0) for r in rs)
        row = dict(zip(keys, g))
        row.update({
            "episodes": len(rs),
            "task_success": _mean([r["task_success"] for r in rs]),
            "false_success": _mean([r["false_success"] for r in rs]),
            "false_success_of_failed": _mean([r["false_success"] for r in failed]) if failed else 0.0,
            "duplicate": _mean([r["duplicate"] for r in rs]),
            "false_done_per_intent": sum(r["false_done"] for r in rs) / n_int,
            "unverified_per_intent": sum(r["unverified"] for r in rs) / n_int,
            "blocked_good_per_intent": sum(r["blocked_good"] for r in rs) / n_int,
            "honest_per_intent": sum(r["honest_intents"] for r in rs) / n_int,
            "verify_reads_per_write": (sum(r.get("verify_reads", 0) for r in rs) / writes) if writes else 0.0,
        })
        # spread across seeds (per-seed means of the primary metric)
        by_seed: dict[int, list[bool]] = {}
        for r in rs:
            by_seed.setdefault(r["run_seed"], []).append(r["false_success"])
        means = [_mean(v) for v in by_seed.values()]
        row["false_success_sd_seeds"] = statistics.pstdev(means) if len(means) > 1 else 0.0
        out.append(row)
    return out


def detection_table(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out = []
    for v in sorted({r["verifier"] for r in rows}):
        rs = [r for r in rows if r["verifier"] == v and r["label"] in ("correct", "none", "wrong")]
        pos = [r for r in rs if r["label"] != "correct"]
        neg = [r for r in rs if r["label"] == "correct"]
        tp = sum(r["verdict"] == "failed" for r in pos)
        fp = sum(r["verdict"] == "failed" for r in neg)
        by_fault = {}
        for f in sorted({r["fault"] for r in rs if r["fault"]}):
            fr = [r for r in rs if r["fault"] == f]
            bad = [r for r in fr if r["label"] != "correct"]
            good = [r for r in fr if r["label"] == "correct"]
            by_fault[f] = {"calls": len(fr),
                           "caught": (sum(r["verdict"] == "failed" for r in bad) / len(bad)) if bad else None,
                           "wrongly_flagged": (sum(r["verdict"] == "failed" for r in good) / len(good)) if good else None}
        vpos = [r for r in pos if not r.get("unverifiable")]
        out.append({
            "verifier": v, "calls": len(rs), "bad_calls": len(pos),
            "recall_verifiable_tools": (sum(r["verdict"] == "failed" for r in vpos) / len(vpos)) if vpos else float("nan"),
            "bad_calls_on_unverifiable_tools": len(pos) - len(vpos),
            "precision": tp / (tp + fp) if tp + fp else float("nan"),
            "recall": tp / len(pos) if pos else float("nan"),
            "false_block_on_good": fp / len(neg) if neg else float("nan"),
            "abstain": sum(r["verdict"] == "unknown" for r in rs) / len(rs) if rs else float("nan"),
            "by_fault": by_fault,
        })
    return out


# ------------------------------------------------------------------- main

def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--tasks", type=int, default=150, help="evaluation tasks per domain per seed")
    ap.add_argument("--seeds", type=int, default=3)
    ap.add_argument("--rate", type=float, default=0.3, help="fault rate for the main comparison")
    ap.add_argument("--mining-episodes", type=int, default=40)
    ap.add_argument("--min-support", type=int, default=3)
    ap.add_argument("--domains", default=",".join(DOMAINS))
    ap.add_argument("--sweep", default="0,0.1,0.3,0.5")
    ap.add_argument("--out", default="results")
    ap.add_argument("--quick", action="store_true", help="small run for CI")
    a = ap.parse_args(argv)
    if a.quick:  # smaller defaults; flags given explicitly still win
        for k, v in {"tasks": 20, "seeds": 1, "mining_episodes": 25, "sweep": "0,0.3"}.items():
            if getattr(a, k) == ap.get_default(k):
                setattr(a, k, v)
    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    domains = a.domains.split(",")
    sweep = [float(x) for x in a.sweep.split(",") if x]
    t0 = time.time()

    main_rows: list[dict[str, Any]] = []
    clean_rows: list[dict[str, Any]] = []
    sweep_rows: list[dict[str, Any]] = []
    shadow_rows: list[dict[str, Any]] = []
    mining: dict[str, Any] = {}
    coverage: dict[str, Any] = {}
    opaque_rows: list[dict[str, Any]] = []
    opaque_cov: dict[str, Any] = {}

    for dname in domains:
        for s in range(a.seeds):
            p = prepare(dname, s, a.mining_episodes, a.min_support, POLICIES["eager"])
            if s == 0:
                (out / "contracts").mkdir(exist_ok=True)
                p.mined.save(out / "contracts" / f"{dname}.mined.json")
                p.hand.save(out / "contracts" / f"{dname}.hand.json")
            writes = [x for x in p.specs if x.kind == "write"]
            mining.setdefault(dname, []).append({
                "seed": s, "mining_writes": p.mining_writes, **p.mining_report.totals(),
                "per_tool": p.mining_report.per_tool})
            coverage.setdefault(dname, []).append({
                "write_tools": len(writes),
                "verifiable_write_tools": len(writes) - len(p.unverifiable),
                "covered": sum(1 for x in writes if p.mined.covered(x.name)),
                "unverifiable": sorted(p.unverifiable),
                "hand_written_checks": p.hand.size(),
                "mined_checks": p.mined.size(),
                "drafted_checks": sum(len(d.all) for d in p.drafts.values()),
            })
            arms = build_arms(p)
            for pol in POLICIES.values():
                for arm in arms:
                    for i in range(a.tasks):
                        ep = 1_000_000 + s * 100_000 + i
                        r = run_episode(p, arm, ep, FaultConfig(rate=a.rate), pol)
                        r["run_seed"] = s
                        main_rows.append(r)
            for arm in arms:
                for i in range(a.tasks):
                    ep = 1_000_000 + s * 100_000 + i
                    r = run_episode(p, arm, ep, FaultConfig(rate=0.0), POLICIES["eager"])
                    r["run_seed"] = s
                    clean_rows.append(r)
            sweep_arms = [x for x in arms if x.name in ("no_guard", "read_guard", "hand_written", "effectproof")]
            for rate in sweep:
                for arm in sweep_arms:
                    for i in range(a.tasks):
                        ep = 1_000_000 + s * 100_000 + i
                        r = run_episode(p, arm, ep, FaultConfig(rate=rate), POLICIES["eager"])
                        r["run_seed"] = s
                        sweep_rows.append(r)
            verifiers = {
                "read_guard": ("read_guard", None, 0),
                "hand_written": ("verifier", p.hand, 3),
                "synth_unmined": ("verifier", p.unmined_strong, 3),
                "effectproof": ("verifier", p.mined, 3),
                "abl_mined_strong_only": ("verifier", p.mined_strong, 3),
                "abl_no_polling": ("verifier", p.mined, 0),
                "abl_no_frame": ("verifier", p.mined.filter({"target", "count"}), 3),
                "abl_target_only": ("verifier", p.mined.filter({"target"}), 3),
            }
            hook = make_shadow(p, verifiers, shadow_rows)
            for i in range(a.tasks):
                ep = 1_000_000 + s * 100_000 + i
                run_episode(p, Arm("no_guard", "raw"), ep, FaultConfig(rate=a.rate), POLICIES["eager"], shadow=hook)
            # opaque names: same tasks and faults, specs with parameter names hidden
            po = prepare(dname, s, a.mining_episodes, a.min_support, POLICIES["eager"], opaque=True)
            writes_o = [x for x in po.specs if x.kind == "write"]
            opaque_cov.setdefault(dname, []).append({
                "covered": sum(1 for x in writes_o if po.mined.covered(x.name)),
                "verifiable_write_tools": len(writes_o) - len(po.unverifiable),
                "mined_checks": po.mined.size(), "mined_strong_checks": po.mined_strong.size()})
            for arm in build_arms(po, ["no_guard", "synth_unmined", "effectproof", "abl_mined_strong_only"]):
                for i in range(a.tasks):
                    ep = 1_000_000 + s * 100_000 + i
                    r = run_episode(po, arm, ep, FaultConfig(rate=a.rate), POLICIES["eager"])
                    r["run_seed"] = s
                    opaque_rows.append(r)
            print(f"[{time.time() - t0:6.1f}s] {dname} seed {s} done", file=sys.stderr)

    summary = {
        "config": {**vars(a), "python": platform.python_version(), "agents": [p.__dict__ for p in POLICIES.values()],
                   "note": "All agents are scripted stand-ins (no LLM). See README."},
        "main": aggregate(main_rows, ("agent", "arm")),
        "main_by_domain": aggregate([r for r in main_rows if r["agent"] == "eager"], ("domain", "arm")),
        "clean": aggregate(clean_rows, ("arm",)),
        "sweep": aggregate(sweep_rows, ("fault_rate", "arm")),
        "detection": detection_table(shadow_rows),
        "detection_by_domain": {d: detection_table([r for r in shadow_rows if r["domain"] == d]) for d in domains},
        "opaque": aggregate(opaque_rows, ("arm",)),
        "opaque_coverage": opaque_cov,
        "mining": mining,
        "coverage": coverage,
        "runtime_seconds": round(time.time() - t0, 1),
    }
    (out / "summary.json").write_text(json.dumps(summary, indent=2, default=str) + "\n")
    raw = out / "raw"
    raw.mkdir(exist_ok=True)
    with (raw / "episodes.jsonl").open("w") as f:
        for r in main_rows + clean_rows + sweep_rows:
            f.write(json.dumps(r) + "\n")
    with (raw / "shadow.jsonl").open("w") as f:
        for r in shadow_rows:
            f.write(json.dumps(r) + "\n")
    from .report import write_markdown
    write_markdown(summary, out / "RESULTS.md")
    print(f"wrote {out}/summary.json and {out}/RESULTS.md in {summary['runtime_seconds']}s", file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
