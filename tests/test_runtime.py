import pytest

from effectproof.bench.agents import EAGER, RawBox, run_agent
from effectproof.bench.domains import Retail
from effectproof.bench.domains.base import Intent, Task
from effectproof.bench.faults import BenchEnv, FaultConfig
from effectproof.bench.run import prepare
from effectproof.middleware import Claim, GuardConfig, GuardedToolbox, reconcile
from effectproof.spec import index
from effectproof.verifier import Verifier


@pytest.fixture(scope="module")
def prep():
    return prepare("retail", seed=0, mining_episodes=30, min_support=3, policy=EAGER)


def refund_task(seed=4242, amount=30.0):
    dom = Retail(seed)
    o = next(o for o in dom.db["orders"].values() if o["status"] == "delivered"
             and o["total"] - o["refunded_total"] > amount)
    return Task("t", "retail", [Intent("refund_order", {"order_id": o["order_id"], "amount": amount,
                                                        "reason": "damaged"}, "refund")]), o["order_id"]


def verdict_for(prep, fault, seed=4242, polls=3, style="ok"):
    task, oid = refund_task(seed)
    env = BenchEnv(Retail(seed), FaultConfig(rate=1.0, mix=(fault,), accepted_style=style), seed, prep.unverifiable)
    v = Verifier(prep.mined, env.read, env.sleep, polls=polls)
    args = task.intents[0].args
    before, _ = v.before("refund_order", args)
    try:
        res = env.call("refund_order", dict(args))
    except Exception as e:  # timeouts
        res = {"error": str(e), "ambiguous": True}
    return v.verify("refund_order", args, res, before), env


@pytest.mark.parametrize("fault,status,effect", [
    ("timeout_after_commit", "verified", None),
    ("accepted_no_write", "failed", "none"),
    ("timeout_before_commit", "failed", "none"),
    ("partial_apply", "failed", "wrong"),
    ("wrong_target", "failed", "wrong"),
])
def test_verdicts(prep, fault, status, effect):
    v, _ = verdict_for(prep, fault)
    assert v.status == status
    assert v.effect == effect


def test_polling_handles_short_staleness(prep):
    # find a seed whose stale lag is within the polling budget
    for seed in range(4242, 4300):
        env = BenchEnv(Retail(seed), FaultConfig(rate=1.0, mix=("stale_read",)), seed)
        task, _ = refund_task(seed)
        key = "refund_order:" + __import__("json").dumps(task.intents[0].args, sort_keys=True, separators=(",", ":"))
        if env.fault_for(key, 0)[1] <= 2.0:
            v, _ = verdict_for(prep, "stale_read", seed=seed)
            assert v.status == "verified" and v.polls >= 1
            v0, _ = verdict_for(prep, "stale_read", seed=seed, polls=0)
            assert v0.status == "failed"
            return
    pytest.skip("no short-lag seed found")


def test_guard_prevents_duplicate_after_timeout(prep):
    task, oid = refund_task()
    faults = FaultConfig(rate=1.0, mix=("timeout_after_commit",))
    env = BenchEnv(Retail(4242), faults, 4242, prep.unverifiable)
    run_agent(task, RawBox(env.tools()), EAGER, 4242)
    assert sum(1 for e in env.log if e.label == "duplicate") >= 1  # unguarded agent retries blindly

    env = BenchEnv(Retail(4242), faults, 4242, prep.unverifiable)
    box = GuardedToolbox(env.tools(), index(prep.specs), prep.mined, sleep=env.sleep, read=env.read)
    claims = run_agent(task, box, EAGER, 4242)
    assert not any(e.label == "duplicate" for e in env.log)
    assert reconcile(claims, box.ledger)[0]["final"] == "done"
    assert box.stats["retries_prevented"] == 1


def test_report_downgrades_unverified_done(prep):
    task, oid = refund_task()
    env = BenchEnv(Retail(4242), FaultConfig(rate=1.0, mix=("accepted_no_write",), accepted_style="ok"),
                   4242, prep.unverifiable)
    box = GuardedToolbox(env.tools(), index(prep.specs), prep.mined,
                         GuardConfig(verify_before_retry=False, block_duplicates=False),
                         sleep=env.sleep, read=env.read)
    claims = run_agent(task, box, EAGER, 4242)
    assert claims[0].status == "done"  # the agent believed the tool
    rep = reconcile(claims, box.ledger)
    assert rep[0]["final"] == "failed"


def test_reconcile_edge_cases():
    ledger = {}
    out = reconcile([Claim("x", "refund_order", {"a": 1}, "done"),
                     Claim("y", "send_email", {"b": 2}, "failed")], ledger)
    assert out[0]["final"] == "failed" and "no such call" in out[0]["why"]
    assert out[1]["final"] == "failed"


def test_uncovered_tool_is_unverified():
    from effectproof.contracts import ContractSet
    from effectproof.spec import from_function_def
    calls = []
    tools = {"do_thing": lambda **kw: calls.append(kw) or {"status": "ok"}}
    box = GuardedToolbox(tools, {"do_thing": from_function_def({"name": "do_thing", "parameters": {}})},
                         ContractSet(), sleep=lambda s: None)
    box.call("do_thing", {"x": 1})
    out = reconcile([Claim("thing", "do_thing", {"x": 1}, "done")], box.ledger)
    assert out[0]["final"] == "unverified"
