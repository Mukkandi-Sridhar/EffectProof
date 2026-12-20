# EffectProof: auto-generated side-effect verification for LLM agents

[![CI](https://github.com/Mukkandi-Sridhar/EffectProof/actions/workflows/ci.yml/badge.svg)](https://github.com/Mukkandi-Sridhar/EffectProof/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.10+](https://img.shields.io/badge/python-3.10%2B-blue.svg)
![No runtime dependencies](https://img.shields.io/badge/dependencies-none-brightgreen.svg)

When an agent says "refund issued", did the refund actually happen?

Most of the time nobody checks. The tool returned `{"status": "ok"}`, so the agent moved on. EffectProof checks. It reads your tool specs, writes its own read-back checks for every tool that changes data, keeps only the checks that hold on clean runs, and then runs them after every write. A "done" that the system can't back up becomes "failed" or "needs a person" before anyone sees it.

You don't write the checks by hand. That is the point of this project.

## Results

Same agent, same tasks, same faults. 30% of write calls are faulted. 1,800 episodes per row (3 domains × 200 tasks × 3 seeds).

| | Says "done" but the end state is wrong | Duplicate writes | Checks written by hand |
|---|---|---|---|
| No guard | **24.3%** | 4.7% | 0 |
| Guard that only looks at tool responses | 21.8% | 4.9% | 0 |
| Hand-written read-back checks | 0.0% | 0.0% | 54 |
| **EffectProof (generated checks)** | **0.0%** | **0.0%** | **0** |

Generated checks did as well as the hand-written ones. Mining is what makes that safe: the raw drafts wrongly failed 12.4% of correct writes on fault-free runs, and the mined checks failed 0%.

**Before you quote these numbers:** the agents are scripted, not LLMs, and the three systems (orders, helpdesk tickets, calendar) are mocks I built for this benchmark. The script behaves the way LLM agents are known to behave: it trusts "ok", retries timeouts, and sometimes claims success after a failure. So the 24.3% belongs to that script. The comparison between rows is fair, because every row sees exactly the same faults on exactly the same calls. Real LLM runs on tau2-bench come next.

## See it in 10 seconds

```bash
pip install -e .
python -m effectproof.demo
```

The refund API answers `ok` but writes nothing:

```
2) Without a guard (the refund API says ok but writes nothing):
   agent report: 'refund 40.00 on O1001' -> DONE
   order O1001 refunded_total in the database: 0.0

3) With EffectProof checking the final report (agent left as it is):
   agent claimed: DONE  ->  final report: FAILED
   failed checks: Δ get_order(order_id=arg:order_id).refunds.#len == const:1; ...

4) With EffectProof in the loop (the agent sees the verdict right after the call):
   tool result seen by the agent: the tool reported success but the change is not
   visible; not retrying automatically (it may still appear), needs review
```

Nobody wrote a check for `refund_order`. EffectProof drafted 40 for it from the tool specs, and mining kept 15.

## Why this matters

Agents fail worst on writes. A tool says ok but writes nothing. A write lands on the wrong record. A timeout hides a write that did go through, so the agent retries and refunds the customer twice.

- In the [False Success](https://arxiv.org/html/2606.09863) study, 35.6% of failed tau2-bench runs and 75.8% of failed AppWorld runs claimed a success the final state didn't support.
- [Verified Tool Calls](https://arxiv.org/html/2608.02645v1) showed that reading the system back after a write fixes a lot of this: duplicate side effects fell from 72% to 20% under heavy faults. But every check there was written by hand, for two workflows, and the authors list automatic generation as open work.

A real company has hundreds of write tools. Nobody will hand-write checks for all of them, so the checks have to write themselves.

## How it works

**1. Draft.** For each write tool, EffectProof finds the read tools it can call with the same ids, and drafts checks in a [small check language](docs/checks.md):

- **target:** the record exists (or is gone, for a delete); fields named like the arguments match them; `refunded_total` goes up by `amount`; the `refunds` list grows by one; `cancel_order` leaves `status` as `cancelled`
- **frame:** nothing else on the record changed, and no other record in the list changed
- **count:** a create adds one record, a delete removes one, anything else adds none

It drafts on purpose more checks than it needs: the obvious ones from names, plus every combination the types allow. An LLM can draft too (optional, OpenAI-compatible or Anthropic API); its drafts go through the same filter.

**2. Mine.** Run the tools on known-good traffic and record what each check sees before and after. A check survives only if it holds every time, at least 3 times. On the retail tools this throws out `refunded_total unchanged` (simply wrong), `status in [refunded]` (only true for full refunds), and `refunded_total == amount` (true only by accident, while every order starts unrefunded).

**3. Guard.** `GuardedToolbox` sits between the agent and its tools:

- after each write, it runs the checks, and waits and reads again if the store is slow
- after a timeout, it checks before the agent retries: if the write landed, the agent hears "done"; if nothing changed, it hears "safe to retry"; if something else changed, it hears "don't retry, needs review"
- a repeat of a write that was already confirmed is not sent again
- `reconcile()` turns every "done" in the final report into `done`, `failed` or `unverified`

Tools with nothing to read back, like sending an email, are labelled as such. EffectProof never pretends to have checked them.

## Quick start on your own tools

```python
from effectproof import GuardedToolbox, Recorder, draft_checks, load_specs, mine, reconcile

specs = load_specs("tools.json")       # function definitions, MCP tools/list, or OpenAPI
drafts = draft_checks(specs)

rec = Recorder(tools, {t: d.all for t, d in drafts.items()})
for name, args in known_good_calls:    # replay good traffic against a sandbox
    rec.call(name, args)
contracts, report = mine(drafts, rec.observations, min_support=3)
contracts.save("contracts.json")       # plain JSON: review it, diff it in PRs

box = GuardedToolbox(tools, {s.name: s for s in specs}, contracts)
box.call("refund_order", {"order_id": "O1001", "amount": 40.0, "reason": "damaged"})
print(reconcile(claims, box.ledger))   # done / failed / unverified for each claim
```

A full runnable version is in [examples/quickstart.py](examples/quickstart.py).

| You use | Plug in with |
|---|---|
| LangChain or LangGraph | `effectproof.integrations.langchain.guard_tools(tools, contracts)` gives back normal `StructuredTool`s |
| MCP | `effectproof.integrations.mcp.MCPGuard(session, contracts)` wraps any client session |
| An LLM to draft checks | `effectproof draft tools.json --llm` with `EFFECTPROOF_LLM_API_KEY` and `EFFECTPROOF_LLM_MODEL` |
| The command line | `effectproof draft`, `effectproof show contracts.json`, `effectproof bench`, `effectproof demo` |

## How it compares

| Work | What it checks | Where the checks come from | During the run? |
|---|---|---|---|
| [SilentGuard](https://arxiv.org/html/2611.20595), [Outcome Monitors](https://arxiv.org/html/2608.19303v1) | what a tool returns | rules on the response | yes |
| [Verified Tool Calls](https://arxiv.org/html/2608.02645v1) | what a write did | written by hand | yes |
| [AgentSkeptic](https://pypi.org/project/agentskeptic/) | what a write did, mostly SQL | a hand-made registry per tool | partly |
| FailLoud, truth, tool-truth | the agent's words against evidence | snapshots or diffs you supply | after the run |
| [Agent-Diff](https://arxiv.org/html/2602.11224v1) | the final state | benchmark graders | after the run |
| **EffectProof** | what every write did: target, frame, count | **generated from specs, filtered on clean runs** | **yes** |

Checking tool responses is useful, but it is the easy side. [One prompt sentence](https://arxiv.org/abs/2609.14758) asking the model to report a retrieval status cut dishonesty from 14.10% to 0.87%. No prompt tells you whether the refund exists in the database. You have to read it back.

## More results

All from `python -m effectproof.bench.run --tasks 200 --seeds 3` (about 3 minutes). Every table, including the second agent and each domain on its own, is in [results/RESULTS.md](results/RESULTS.md).

**Catching bad writes.** I ran every checker on the same 3,301 write calls, using copies of the system so they couldn't affect each other. 724 of those calls really failed.

| Checker | Precision | Recall | Recall on tools that can be read back | Good writes wrongly flagged |
|---|---|---|---|---|
| Response-only guard | 100.0% | 12.4% | 11.4% | 0.0% |
| Hand-written checks | 87.2% | 91.0% | 99.8% | 3.8% |
| Generated, not mined | 58.0% | 91.0% | 99.8% | 18.5% |
| **EffectProof** | **86.4%** | **91.0%** | **99.8%** | **4.0%** |
| EffectProof, no frame checks | 91.2% | 90.7% | 99.5% | 2.4% |
| EffectProof, no re-reads for slow stores | 73.4% | 91.0% | 99.8% | 9.3% |

64 of the bad calls were emails and notifications, which nothing can read back, so recall tops out below 100%. Of the 104 good writes EffectProof flagged by mistake, 33 were still invisible after the 3-second re-read window, 64 had their "before" snapshot taken from a lagging store, and 7 came after timeouts. Frame checks cause most of these. Dropping them cuts wrong flags from 4.0% to 2.4% and loses only 0.6 points of recall on wrong-record writes. That trade is yours to make. The default keeps them.

**Without helpful names.** I renamed every non-id parameter to `p1, p2, ...` so names give no hints. Checks drafted from names alone then let 9.7% false successes through. With the type-based drafts added and mined, EffectProof stays at 0.4%. The broad drafting plus mining does the work, not good naming.

**Auto-retry trade-off.** By default, a write that says "ok" but shows no change is reported as failed and not retried, because on a slow store the retry could be a duplicate. Turning auto-retry on raises task success from 75.7% to 82.0% but brings duplicates back to 3.6%.

**Effort.** 410 checks drafted for 12 write tools, 140 kept after mining 200 clean writes, every tool covered. The hand-written baseline needed 54 checks typed by hand.

## Reproduce

```bash
git clone https://github.com/Mukkandi-Sridhar/EffectProof && cd EffectProof
pip install -e ".[dev]"            # nothing needed at runtime; dev adds pytest and ruff
pytest -q                          # 30 tests
python -m effectproof.demo
python -m effectproof.bench.run --tasks 200 --seeds 3 --out results   # all numbers above
python -m effectproof.bench.run --quick --out /tmp/quick              # smoke run, a few seconds
```

Runs are deterministic. A fault depends only on the episode, the call and the attempt number, so every row sees the same faults.

## The benchmark

- **Systems:** retail orders (refund, cancel, change address, email the customer), helpdesk tickets (create, change status, assign, comment, close), team calendar (create, move, delete, invite, notify). Each task has 1 to 3 steps. Some steps are invalid on purpose (refunding more than was paid, ending an event before it starts) so the tool has to reject them.
- **Faults:** timeout before the write, timeout after the write, "accepted" with nothing written (half the time it looks exactly like success), half-applied write, write to the wrong record, and stale reads that lag 0.5 to 5 seconds.
- **Agents:** `eager` retries twice and claims success after 10% of failures. `cautious` retries once and does it 3% of the time.
- **Ground truth:** every write is labelled by the fault injector, and every final state is compared with a fault-free replay of the same task.
- **Rows compared:** no guard, response-only guard, hand-written checks, generated checks without mining, EffectProof, and seven variants that each change one piece.

## Defaults I picked

- Drafting uses spec heuristics, so it runs with no API key. The LLM drafter is optional.
- A check must hold on every clean observation and be seen at least 3 times.
- Slow stores get 3 re-reads, after 0.5, 1 and 1.5 seconds.
- A write that says "ok" but shows nothing is not auto-retried (see the trade-off above).
- Fire-and-forget tools are passed through and marked "cannot be read back".

## Limits

- Mock systems and scripted agents, as said above. I also wrote both the mocks and the drafter, so the specs here are cleaner than many real ones. The renamed-parameter run is a first check on that, not proof.
- Mining is only as good as the clean traffic you give it. Re-mine when tools or data change, and read `contracts.json` before trusting it.
- On an eventually consistent store, the "before" snapshot can be stale. That is the biggest source of wrong flags. Read the baseline from the primary, or drop frame checks for that store.
- Frame checks read a whole list before and after each write. On big tables, filter the list read or turn frame checks off.
- A single call can't tell a duplicate from a first write. Duplicates are stopped by the ledger, not detected by the checks.
- Two identical calls on purpose (the same comment twice) count as a duplicate. Add an idempotency key argument if you need that.

## Next

1. Run every row on tau2-bench retail and airline and one Agent-Diff service.
2. Replace the scripted agents with two real LLMs, with traces in Langfuse.
3. Run the LLM drafter for real (so far it is only tested with a fake backend).
4. Ship an MCP proxy server (the adapter is tested only against a fake session).

## Project layout

```
src/effectproof/
  spec.py          tool specs from function definitions, MCP and OpenAPI
  checks.py        the check language and how checks are evaluated
  synth/           drafting from specs (and optionally an LLM)
  mining.py        record clean runs, keep checks that always hold
  verifier.py      run checks against the live system, with re-reads
  middleware.py    GuardedToolbox, the ledger, reconcile()
  integrations/    LangChain/LangGraph and MCP
  bench/           mock systems, fault injector, agents, baselines, runner
results/           summary.json, RESULTS.md, mined and hand-written checks
tests/             30 tests
```

## Citing

```bibtex
@software{sridhar2026effectproof,
  author = {Mukkandi Sridhar},
  title  = {EffectProof: auto-generated side-effect verification for LLM agents},
  year   = {2026},
  url    = {https://github.com/Mukkandi-Sridhar/EffectProof}
}
```

## License

MIT. See [LICENSE](LICENSE).
