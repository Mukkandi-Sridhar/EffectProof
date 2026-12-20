"""The 'refund issued' demo.

An agent refunds an order. The refund API answers ``{"status": "ok", ...}`` but
writes nothing (a silent no-op). Without a guard the agent reports "done".
With EffectProof, the generated check reads the order back, sees no refund, and
the report says the refund failed.

    python -m effectproof.demo
"""

from __future__ import annotations

from .bench.agents import EAGER, RawBox, run_agent
from .bench.domains import Retail
from .bench.domains.base import Intent, Task
from .bench.faults import BenchEnv, FaultConfig
from .bench.run import prepare
from .middleware import GuardConfig, GuardedToolbox, reconcile
from .spec import index


def main() -> int:
    print("1) Drafting checks from the retail tool specs and mining them on 40 clean runs...")
    p = prepare("retail", seed=0, mining_episodes=40, min_support=3, policy=EAGER)
    refund_checks = p.mined.for_tool("refund_order")
    print(f"   {sum(len(d.all) for d in p.drafts.values())} checks drafted, "
          f"{p.mined.size()} kept. For refund_order:")
    for c in refund_checks:
        print(f"     - {c.describe()}")

    seed = 4242
    dom = Retail(seed)
    order = next(o for o in dom.db["orders"].values() if o["status"] == "delivered")
    task = Task("demo", "retail", [Intent("refund_order", {"order_id": order["order_id"], "amount": 40.0,
                                                           "reason": "damaged"}, f"refund 40.00 on {order['order_id']}")])
    faults = FaultConfig(rate=1.0, mix=("accepted_no_write",), accepted_style="ok")

    print("\n2) Without a guard (the refund API says ok but writes nothing):")
    env = BenchEnv(Retail(seed), faults, seed, p.unverifiable)
    claims = run_agent(task, RawBox(env.tools()), EAGER, seed)
    print(f"   agent report: '{claims[0].intent}' -> {claims[0].status.upper()}")
    print(f"   order {order['order_id']} refunded_total in the database: "
          f"{env.domain.db['orders'][order['order_id']]['refunded_total']}")

    print("\n3) With EffectProof checking the final report (agent left as it is):")
    env = BenchEnv(Retail(seed), faults, seed, p.unverifiable)
    box = GuardedToolbox(env.tools(), index(p.specs), p.mined,
                         GuardConfig(verify_before_retry=False, block_duplicates=False),
                         sleep=env.sleep, read=env.read)
    claims = run_agent(task, box, EAGER, seed)
    for r in reconcile(claims, box.ledger, p.unverifiable):
        print(f"   agent claimed: {r['claimed'].upper()}  ->  final report: {r['final'].upper()}")
        print(f"   failed checks: {r['why']}")

    print("\n4) With EffectProof in the loop (the agent sees the verdict right after the call):")
    env = BenchEnv(Retail(seed), faults, seed, p.unverifiable)
    box = GuardedToolbox(env.tools(), index(p.specs), p.mined, sleep=env.sleep, read=env.read)
    res = box.call("refund_order", dict(task.intents[0].args))
    print(f"   tool result seen by the agent: {res['error']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
