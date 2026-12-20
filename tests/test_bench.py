import json

from effectproof.bench.agents import EAGER
from effectproof.bench.faults import FaultConfig
from effectproof.bench.run import Arm, build_arms, main, prepare, run_episode


def test_same_faults_across_arms_and_determinism():
    p = prepare("helpdesk", seed=0, mining_episodes=20, min_support=3, policy=EAGER)
    a1 = run_episode(p, Arm("no_guard", "raw"), 1_000_003, FaultConfig(rate=0.5), EAGER)
    a2 = run_episode(p, Arm("no_guard", "raw"), 1_000_003, FaultConfig(rate=0.5), EAGER)
    assert a1 == a2
    arms = {a.name: a for a in build_arms(p)}
    g = run_episode(p, arms["effectproof"], 1_000_003, FaultConfig(rate=0.5), EAGER)
    assert g["intents"] == a1["intents"]


def test_clean_runs_never_blocked_by_mined_checks():
    for d in ("retail", "helpdesk", "calendar"):
        p = prepare(d, seed=1, mining_episodes=30, min_support=3, policy=EAGER)
        arm = {a.name: a for a in build_arms(p)}["effectproof"]
        for i in range(25):
            r = run_episode(p, arm, 2_000_000 + i, FaultConfig(rate=0.0), EAGER)
            assert r["task_success"] and r["blocked_good"] == 0, (d, i, r)


def test_quick_run_writes_results(tmp_path):
    assert main(["--quick", "--tasks", "6", "--mining-episodes", "15", "--out", str(tmp_path)]) == 0
    s = json.loads((tmp_path / "summary.json").read_text())
    arms = {r["arm"] for r in s["main"]}
    assert {"no_guard", "read_guard", "hand_written", "synth_unmined", "effectproof"} <= arms
    assert (tmp_path / "RESULTS.md").read_text().startswith("# Results")
    assert (tmp_path / "contracts" / "retail.mined.json").exists()
