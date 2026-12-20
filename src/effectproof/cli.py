"""Command line.

    effectproof draft specs.json -o drafts.json        # draft checks from tool specs / OpenAPI
    effectproof show contracts.json                    # print checks in plain words
    effectproof bench --quick                          # run the offline benchmark
    effectproof demo                                   # the 'refund issued' demo

Mining needs live (or recorded) clean runs, so it is a library call:
``Recorder`` + ``mine`` (see README, "Use it on your own tools").
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .contracts import ContractSet
from .spec import load_specs
from .synth.heuristic import draft_checks, dump


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="effectproof", description="Auto-generated write-effect verifiers for agents.")
    sub = ap.add_subparsers(dest="cmd", required=True)

    d = sub.add_parser("draft", help="draft checks from tool specs (function defs, MCP tools/list or OpenAPI)")
    d.add_argument("specs")
    d.add_argument("-o", "--out")
    d.add_argument("--llm", action="store_true", help="draft with an LLM instead (needs EFFECTPROOF_LLM_* env)")

    s = sub.add_parser("show", help="print a contracts or drafts file in plain words")
    s.add_argument("path")

    sub.add_parser("bench", help="run the offline benchmark (same flags as python -m effectproof.bench.run)",
                   add_help=False)
    sub.add_parser("demo", help="run the 'refund issued' demo")

    args, rest = ap.parse_known_args(argv)
    if args.cmd == "draft":
        specs = load_specs(args.specs)
        if args.llm:
            from .synth.llm import draft_checks_llm
            drafts = draft_checks_llm(specs)
        else:
            drafts = draft_checks(specs)
        text = dump(drafts)
        if args.out:
            Path(args.out).write_text(text + "\n")
            n = sum(len(x.all) for x in drafts.values())
            print(f"drafted {n} checks for {len(drafts)} write tools -> {args.out}")
        else:
            print(text)
        return 0
    if args.cmd == "show":
        data = json.loads(Path(args.path).read_text())
        if "checks" in data:
            cs = ContractSet.from_dict(data)
            for tool, checks in sorted(cs.checks.items()):
                print(f"{tool}  ({len(checks)} checks)")
                for c in checks:
                    print(f"  [{c.category:6}] {c.describe()}")
            for t in sorted(cs.unverifiable):
                print(f"{t}  (unverifiable: nothing to read back)")
        else:
            for tool, tiers in data.items():
                print(f"{tool}  strong={len(tiers['strong'])} weak={len(tiers['weak'])}")
                for c in tiers["strong"]:
                    print(f"  {c['text']}")
        return 0
    if args.cmd == "bench":
        from .bench.run import main as bench_main
        return bench_main(rest)
    if args.cmd == "demo":
        from .demo import main as demo_main
        return demo_main()
    return 1


if __name__ == "__main__":
    sys.exit(main())
