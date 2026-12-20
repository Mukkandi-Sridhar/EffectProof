# EffectProof: auto-generated side-effect verification for LLM agents

**Auto-generated write verifiers for LLM agents.** EffectProof proves that a tool's side effects really happened before an agent reports "done". It stops false success and duplicate writes, and comes with LangChain and MCP adapters.

Checks that write themselves, so an agent can't say "refund issued" when no refund happened.

EffectProof reads each write tool's spec (function definition, MCP `tools/list`, or OpenAPI), drafts read-back checks for it, keeps only the checks that hold on clean runs, and then uses them live: after every write it reads the system back, and before the agent's final report it turns every unproven "done" into "failed" or "needs a person".

```
agent ──call──▶ GuardedToolbox ──▶ tool (refund_order)
                    │  before: read what the checks need
                    │  after:  read back, poll if the store is slow
                    ▼
            verified · failed (nothing changed → safe to retry)
                     · failed (something else changed → don't retry)
                     · unknown (nothing to read back → a person decides)
```

## The problem

Agents fail most dangerously on writes. When a tool says `{"status": "ok"}` but nothing was written, or the write landed on the wrong record, or a timeout hid a write that did land, the agent reports success anyway, or retries and does it twice.

- In the [False Success](https://arxiv.org/html/2606.09863) study, 35.6% of failed tau2-bench runs and 75.8% of failed AppWorld runs claimed a success the final state did not support.
- [Verified Tool Calls](https://arxiv.org/html/2608.02645v1) showed that reading the system back after a write fixes much of this (duplicate side effects fell from 72% to 20% under heavy faults), but every check there was written by hand, for two workflows, and the authors list automatic generation as open work.

Nobody can hand-write checks for the hundreds of write tools in a real client estate. EffectProof generates them.

## What is new

| Work | What it checks | Where checks come from | Live? |
|---|---|---|---|
| [SilentGuard](https://arxiv.org/html/2611.20595), [Outcome Monitors](https://arxiv.org/html/2608.19303v1) | what a tool **returns** | invariants on results | yes |
| [Verified Tool Calls](https://arxiv.org/html/2608.02645v1) | the **effect** of a write | **hand-written** | yes |
| [AgentSkeptic](https://pypi.org/project/agentskeptic/) | the effect, mostly SQL | a hand-made `tools.json` registry | partly |
| FailLoud, truth, tool-truth | the agent's **words** vs evidence | snapshots or diffs you supply | post-hoc |
| [Agent-Diff](https://arxiv.org/html/2602.11224v1) | end-state diff | benchmark graders | offline |
| **EffectProof** | the **effect** of every write: target, frame, count | **generated from specs, pruned by mining** | yes |

The read-side approaches matter, but the [retrieval_status result](https://arxiv.org/abs/2609.14758) (one prompt sentence cut dishonesty from 14.10% to 0.87%) shows the read side can be patched cheaply. The write side cannot: a status flag does not tell you whether the refund exists.

## How it works

**1. Draft** (`effectproof.synth.heuristic`). For each write tool, pair it with every read tool it can call (by parameter or result names) and draft checks in a small, data-only [check language](docs/checks.md):

- *target*: the record exists (or is gone, for deletes); fields named like the arguments equal them; numeric fields move by an argument (`Δ refunded_total == amount`); list fields named like the tool grow by one (`Δ refunds.#len == 1`, `refunds.-1.amount == amount`); a status matches the verb (`cancel_order → status in [cancelled]`);
- *frame*: everything else on the record is unchanged, and every other record in the collection is untouched;
- *count*: the collection grows by one on a create, shrinks by one on a delete, and stays the same otherwise.

Drafts come in two tiers. **Strong** drafts are what a careful engineer would write from the spec. **Weak** drafts are type-compatible over-generation (every numeric argument as a possible delta of every numeric field, every enum value as a possible status). An optional LLM drafter (`effectproof.synth.llm`, OpenAI-compatible or Anthropic API) writes drafts in the same language; its output goes through the same mining.

**2. Mine** (`effectproof.mining`). Record writes from clean runs, with the reads each check needs before and after. A check survives only if it holds on every observation and can be evaluated on at least 3. This is likely-invariant mining (as in Daikon) applied to tool effects. It removes wrong drafts before they can block anything: on the retail tools it drops `refunded_total unchanged` (a wrong strong draft), `status in [refunded]` (only true on full refunds), and a coincidence like `refunded_total == amount` once the data includes orders that were already partly refunded.

**3. Guard** (`effectproof.middleware.GuardedToolbox`), framework-agnostic, with adapters for LangChain/LangGraph and MCP:

- *verify after write*, polling with backoff for eventually consistent stores;
- *verify before retry*: a timeout whose write did land is reported as done, so the agent does not retry; a timeout that changed nothing is marked safe to retry; anything else is marked "do not retry, needs review";
- *no blind duplicates*: a repeat of an already verified write is answered from the ledger;
- *verify before report*: `reconcile()` maps each "done" to a verified effect. Unproven ones become `failed` or `unverified`.

Tools with nothing to read back (send email, notify) are marked unverifiable and reported as such, never faked.

## Results

All numbers below come from `python -m effectproof.bench.run --tasks 200 --seeds 3` on this repo (3 mock domains × 200 tasks × 3 seeds = 1,800 episodes per arm, fault rate 30%, runtime about 3 minutes in the build environment). Full tables, including the second agent policy, per-domain numbers and the fault-rate sweep: [results/RESULTS.md](results/RESULTS.md).

> **Read this first.** The agents are **scripted stand-ins, not LLMs**, and the domains are **mock systems built for this repo** (tau2-bench-style retail, a ServiceNow-style helpdesk, a team calendar). The scripted agent trusts any "ok", retries timeouts and sometimes over-claims, which is how LLM agents are documented to behave, so the unguarded false-success rates are a property of that script, not of any model. What the numbers do measure fairly: how much each guard reduces false "done" reports for the same agent on the same faults, and how verifiers compare when they judge the very same write calls. Running real LLM agents on tau2-bench and Agent-Diff is the next step (see [What remains](#what-remains)).

**Main comparison** (`eager` agent, 30% of write calls faulted):

| Arm | False success | Duplicate writes | Task success | Extra reads per write |
|---|---|---|---|---|
| No guard | 24.3% | 4.7% | 74.3% | 0 |
| Read-side guard (checks tool results only) | 21.8% | 4.9% | 77.0% | 0 |
| Hand-written verifiers (upper bound) | 0.0% | 0.0% | 75.7% | 4.1 |
| Synthesized verifiers, not mined | 0.0% | 0.0% | 75.7% | 4.9 |
| **EffectProof** (synthesized + mined) | **0.0%** | **0.0%** | 75.7% | 4.3 |
| Variant: also auto-retry writes that said "ok" but show no change | 1.3% | 3.6% | 82.0% | 4.3 |

*False success* = the final report says every step is done but the end state is wrong. Unguarded, 94.6% of failed episodes claimed success. Spread across seeds is under 1 point (`false_success_sd_seeds` in `summary.json`).

**Detection on identical write calls.** On the unguarded runs, every verifier judged the same 3,301 write calls on forked copies of the environment (724 of them really failed):

| Verifier | Precision | Recall | Recall, readable tools | Good writes wrongly flagged |
|---|---|---|---|---|
| Read-side guard | 100.0% | 12.4% | 11.4% | 0.0% |
| Hand-written verifiers | 87.2% | 91.0% | 99.8% | 3.8% |
| Synthesized, not mined | 58.0% | 91.0% | 99.8% | 18.5% |
| **EffectProof** | **86.4%** | **91.0%** | **99.8%** | **4.0%** |
| EffectProof without frame checks | 91.2% | 90.7% | 99.5% | 2.4% |
| EffectProof without polling | 73.4% | 91.0% | 99.8% | 9.3% |

64 of the 724 bad calls hit email/notify tools that have nothing to read back; every verifier abstains there.

Where the wrong flags come from (EffectProof, 104 of 2,577 good writes): 33 are stale writes still invisible after the 3-second polling budget (one in five stale reads here lags 5 s); 64 are writes with no fault of their own whose *before* snapshot was read from a lagging store, so a "nothing else changed" check saw an earlier write appear; 7 follow timeouts. Frame checks cause most of these: dropping them cuts wrong flags from 4.0% to 2.4% and loses only 0.6 points of recall on wrong-record writes, because target checks already catch most of those. Keeping or dropping frame checks is a real precision-recall choice; this repo keeps them by default and reports both.

**Clean runs** (no faults): the unmined drafts turned 12.4% of correct writes into failures; after mining, 0.0%.

**Without naming hints.** Renaming every non-id parameter of every write tool to `p1, p2, ...` breaks the name-based strong drafts: mined strong-only drafts let 9.7% false success through. With the weak tier added and mined, EffectProof stays at 0.4%. Over-generation plus mining, not naming conventions, does the work.

**Effort.** Seed 0: 410 checks drafted across 12 verifiable write tools, 140 kept after mining 200 clean writes, every verifiable tool covered. The hand-written baseline took 54 checks written by hand; EffectProof took none.

What the results support: in these mock domains, generated-and-mined verifiers match hand-written ones on false success, duplicates and detection (within one point), and mining is what makes generated checks safe to run. What they do not show yet: behaviour with real LLM agents, real APIs, or tool sets whose specs are poorer than the ones here.

## Reproduce

```bash
git clone https://github.com/Mukkandi-Sridhar/effectproof && cd effectproof
python -m pip install -e ".[dev]"          # no runtime dependencies; dev = pytest + ruff
pytest -q                                   # 30 tests
python -m effectproof.demo                  # the "refund issued" demo
python -m effectproof.bench.run --tasks 200 --seeds 3 --out results   # all tables above (~3 min)
python -m effectproof.bench.run --quick --out /tmp/quick              # 10-second smoke run
```

Everything is deterministic given the seeds; faults are a pure function of (episode, intent, attempt), so every arm sees exactly the same faults.

## Use it on your own tools

```python
from effectproof import GuardedToolbox, Recorder, draft_checks, load_specs, mine, reconcile

specs = load_specs("tools.json")            # function defs, MCP tools/list, or an OpenAPI file
drafts = draft_checks(specs)

# Record clean runs (replay known-good traffic against a sandbox), then mine.
rec = Recorder(tools, {t: d.all for t, d in drafts.items()})
for name, args in known_good_calls:
    rec.call(name, args)
contracts, report = mine(drafts, rec.observations, min_support=3)
contracts.save("contracts.json")            # reviewable JSON, diff it in PRs

box = GuardedToolbox(tools, {s.name: s for s in specs}, contracts)
result = box.call("refund_order", {"order_id": "O1001", "amount": 40.0, "reason": "damaged"})
report = reconcile(claims, box.ledger)      # done / failed / unverified for each claim
```

A complete runnable version is in [examples/quickstart.py](examples/quickstart.py). Specs without output schemas can be filled from one example response with `spec.fill_returns`.

- **LangChain / LangGraph**: `effectproof.integrations.langchain.guard_tools(tools, contracts)` returns ordinary `StructuredTool`s for `ToolNode` or `create_react_agent`.
- **MCP**: `effectproof.integrations.mcp.MCPGuard(session, contracts)` wraps any MCP client session (`list_tools` / `call_tool`).
- **LLM drafts**: `effectproof draft tools.json --llm` with `EFFECTPROOF_LLM_API_KEY` and `EFFECTPROOF_LLM_MODEL` set (OpenAI-compatible by default, `EFFECTPROOF_LLM_PROVIDER=anthropic` for Anthropic).
- **CLI**: `effectproof draft`, `effectproof show contracts.json`, `effectproof bench`, `effectproof demo`.

## Benchmark design

- **Domains** (`src/effectproof/bench/domains/`): retail orders (refund, cancel, change address, email), helpdesk tickets (create, status, assign, comment, close), calendar (create, reschedule, delete, add attendee, notify). Each task has 1 to 3 steps. Some steps are invalid on purpose (a refund above the refundable amount, closing a ticket through the status tool, an event that ends before it starts) so the tool must reject them.
- **Faults** (`bench/faults.py`), each seen in real agent stacks: timeout before commit, timeout after commit, "accepted" with no write (half the time it looks exactly like success), partial apply, write to the wrong record, and stale reads that lag 0.5 to 5 s.
- **Agents** (`bench/agents.py`): `eager` (retries twice, over-claims 10% of failures) and `cautious` (retries once, over-claims 3%).
- **Ground truth**: every write is labelled by the injector (correct, no effect, wrong effect, duplicate), and every episode's end state is compared with a fault-free replay.
- **Arms**: no guard; read-side guard; hand-written verifiers; synthesized unmined; EffectProof; ablations (strong drafts only, no frame checks, no count checks, target checks only, report-only without the retry guard, no polling); and the auto-retry variant.

## Choices where the design left room

- **Name**: EffectProof (proof of a tool's effect).
- **Default drafter**: schema heuristics, so everything runs with no API key; the LLM drafter is optional and goes through the same mining.
- **Mining**: a check must hold on every clean observation and be evaluated at least 3 times.
- **Polling**: 3 polls with growing waits (0.5 s, 1 s, 1.5 s).
- **Silent no-ops** (tool said ok, nothing visible): reported as failed but **not** auto-retried by default, because a slow store would turn the retry into a duplicate. The variant row above shows the trade (+6 points task success, 3.6% duplicates).
- **Unverifiable tools**: passed through and labelled "cannot be read back", not counted as verified.
- **License**: MIT.

## What remains

- **Real benchmarks**: wire tau2-bench retail and airline and one Agent-Diff service into the harness (the design plan's first step) and rerun every arm.
- **Real agents**: run two LLMs in place of the scripted policies, and send traces to Langfuse. The harness only needs a `Toolbox.call` loop, so an LLM agent drops in, but none was run here (no model key in the build environment).
- **LLM drafter**: implemented and unit-tested with a fake backend; not yet run against a real model.
- **MCP proxy server**: `MCPGuard` is tested against a fake session; serving the guarded tools as an MCP server is a few lines with your SDK version but is not included.

## Limitations

- The mock domains and the drafter were written by the same person, so specs here are cleaner than many real ones. The opaque-names run is a first check on that, not a substitute for real APIs.
- Mining is only as good as the clean data. When every order started unrefunded, mining kept the coincidence `refunded_total == amount`; varied clean traffic fixed it. Re-mine when tools or data change, and review `contracts.json`.
- Frame checks that snapshot a whole collection cost one list read before and after each write; on large tables, bind them to a filter or drop them (the no-frame ablation lost almost nothing here because target checks already caught wrong targets).
- A write that is still invisible after the polling budget is flagged as failed. That is the safe side, but it is a wrong flag.
- On an eventually consistent store, the *before* snapshot can itself be stale, and frame checks then see an earlier write appear. This is the largest source of wrong flags above. Reading the baseline from the primary, or dropping frame checks for such stores, avoids it.
- Per-call checks cannot tell a duplicate from a first write; duplicates are prevented by the ledger, not detected.
- Repeating an identical call on purpose (two identical comments) is treated as a duplicate; use an idempotency token argument if you need that.

## Layout

```
src/effectproof/
  spec.py           tool specs from function defs, MCP, OpenAPI
  checks.py         the check language and its evaluator
  synth/            heuristic drafter, optional LLM drafter
  mining.py         record clean runs, prune drafts
  verifier.py       run checks live, with polling
  middleware.py     GuardedToolbox, ledger, reconcile()
  integrations/     LangChain/LangGraph, MCP
  bench/            mock domains, fault injector, agents, baselines, runner
results/            summary.json, RESULTS.md, mined and hand-written contracts
tests/              30 tests
```

## License

MIT, see [LICENSE](LICENSE).
