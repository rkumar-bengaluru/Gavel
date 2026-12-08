# The silent-tool-fault-recovery paper and repo: what Gavel can reuse

Scope: the user's own repository at `C:\2026\rkumar\silent-tool-fault-recovery` (GitHub `rkumar-bengaluru/silent-tool-fault-recovery`, 11 commits, v1.0.0). I read everything tracked in git (60 files): README, CITATION.cff, PREREGISTRATION.md, all paper sections, all generated numbers and tables, every module in `stfr/`, and the test file list. Nothing was modified. Sources are local files, linked as `file:///` URLs. `.venv/` and `.pytest_tmp/` are untracked build and test artefacts and were ignored. The Gavel landscape report was read for context only.

Abbreviations: Qwen3-8B = `qwen3:8b-q4_K_M` (confirmatory model); Qwen3-4B = `qwen3:4b-q4_K_M`; Haiku = `claude-haiku-5-5`.

## Q1. Problem definition, fault taxonomy, method, headline results and stated limitations

### Takeaway
The paper is a narrow, pre-registered, controlled comparison. It holds the agent and a single generic recovery NOTICE fixed and varies only the **trigger** that decides when the agent is told a step may be wrong, across 7 triggers × 7 injected fault types on a mock record service. The headline result is that an independent world-state **read-back** beats a return-value **contract** on silent write faults by +0.133 success on Qwen3-8B (Holm p < 0.001), and almost all of that comes from dropped writes. The bigger lesson for Gavel is "detection is not repair": read-back flags silent write faults on every model, but only Haiku repairs most of them, and on Qwen3-4B the combined check lowers success overall.

### Cited Findings
**Problem and framing**
- Problem: a tool reports success but did something else (the write was dropped, went to the wrong field, or was applied only in part), and the agent sees exactly the result a correct call would have returned. Existing systems bundle "when to suspect a step" with "what to do about it". The paper separates the two by holding recovery fixed and varying only the trigger. — [intro.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/intro.tex)
- The paper explicitly says it is "a narrow controlled comparison on a mock record service, not a new method". Prior work it builds on: Outcome Monitors (arXiv 2608.19303), verified tool calls for non-atomic failures (2608.02645), LIMBO/exactly-once (2609.29095), RITE (2610.27777), SilentGuard (2611.20595) and RECEIPT (2611.01930). — [intro.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/intro.tex), [related.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/related.tex), [refs.bib](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/refs.bib)

**Environment**
- An in-memory record service with three collections: orders(customer, item, qty, status), inventory(sku, stock, price) and accounts(owner, balance, tier).
- Six tools: `get_record` and `list_records` (reads); `update_field`, `transfer`, `create_record` and `delete_record` (writes).
- Writes echo their effect: an update returns the record after the write, a transfer returns both balances, and a create returns the id and the record. — [svc.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/svc.py), [method.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/method.tex)
- Tasks come from six templates, for example "restock and mark ready", "transfer funds and ship", "cancel and restock", "create an order and decrement stock", and "apply a 10% discount". Splits:
  - dev: 30 tasks
  - testA: 60 tasks (10 per template); the only split behind the results
  - testB: 60 tasks, sealed and never run — [tasks.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/tasks.py), [README.md](file:///C:/2026/rkumar/silent-tool-fault-recovery/README.md)

**Fault taxonomy (7 types, at most one per episode)**
- `clean`: nothing injected.
- `loud`: the write is rolled back and the tool returns "503 service unavailable".
- `silent_drop`: the write is not applied, but the correct echo is returned.
- `silent_wrong`: the value is written to a different, randomly chosen field of the record; correct echo.
- `silent_partial`: a transfer applies only the debit, or a create stores only the first half of the record's fields; correct echo.
- `silent_read`: one field of a returned record is corrupted. About half the time the value is implausible (an int `v` becomes `-(v+1)`, or the order status becomes `status_invalid`), which a contract can catch; otherwise it is a plausible wrong value.
- `delayed`: the write is applied but reads return the old record for 2 more agent calls. This is a false-alarm control, since there is nothing to repair. — [faults.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/faults.py), [method.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/method.tex)
- Fault slots are matched across arms. For each (task, fault, seed) a slot k is drawn and shared by every arm. The fault arms at the k-th successful call of its kind and fires once, on the first eligible call at or after it. Calls that raise a ToolError never consume the fault. — [faults.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/faults.py), [tasks.py `fault_slot`](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/tasks.py)

**Triggers (7)**
- `never` and `always`: the bounds.
- `on_error`: fires on a tool error.
- `on_uncertainty`: fires when the agent's stated confidence is below 0.9.
- `on_contract`: sees only (tool, args, result). It checks `ok`, the schema fields, field types, non-negative ints, the order-status domain, and whether the echo matches the request.
- `on_readback`: computes the expected effect from a pre-call state snapshot and a hand-written effect model per tool. It then re-reads every affected record through a path that the read fault does not corrupt and that does not count toward fault slots, and fires on any difference.
- `readback_contract`: fires if either of the two above does. — [triggers.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/triggers.py), [contracts.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/contracts.py)

**Responses**
- Every flag gets one fixed NOTICE: "NOTICE: a check flagged a possible problem with step {k} ({tool}). Its result may not match the real state. Decide how to continue: you may re-read state, re-issue the call, or change your plan." The agent never sees what the check found.
- `recover`: the agent continues with the NOTICE. `abstain`: the episode ends and counts as a failure.
- 9 arms in all: 7 triggers with recover, plus contract and read-back with abstain. — [agent.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/agent.py)

**Grading and protocol**
- Success = the agent declares `done`, every goal (coll/id/field = value) holds in the final state, nothing outside the allowed records changed, and there are no unintended field changes. No LLM judge.
- Other metrics: `wrong_commit` (done but not successful), `abstained`, `unintended_changes`, `duplicates`, `false_flags`, `extra_calls`, `readback_calls`, `fault_applied`. — [grade.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/grade.py)
- Agent setup: a JSON-in-text action format with fields thought, tool, args and confidence, or `done`. Max 15 steps. 3 invalid replies in a row ends the episode as `parse_failure`. Ollama runs at temperature 0.7 with `think: False`; Claude runs with effort "low" and thinking disabled. — [agent.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/agent.py), [llm.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/llm.py), [frozen_qwen3_8b.json](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/configs/frozen_qwen3_8b.json)
- Statistics:
  - Primary tests are a two-sided sign-flip permutation test on per-task mean paired differences (10,000 flips), Holm-corrected across P1–P3.
  - A task-cluster bootstrap CI is reported descriptively.
  - Rescue/harm counts are pairs where only the first or only the second arm succeeded. — [stats.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/stats.py), [setup.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/setup.tex)
- Episode counts: Qwen3-8B and Qwen3-4B have 6,840 episodes each (380 pairs × 9 arms × 2 seeds). Haiku has 3,420 (1 seed) and cost $0.91. There are 120 episodes per cell for Qwen (40 on partial) and 60 for Haiku (20 on partial). — [README.md](file:///C:/2026/rkumar/silent-tool-fault-recovery/README.md), [numbers.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/generated/numbers.tex)

**Confirmatory results (Qwen3-8B, recover)**
- P1, read-back minus contract on silent write faults: diff **+0.133**, 95% CI [0.097, 0.174], Holm p < 0.001, rescue/harm 35/0, 280 pairs. By fault, drop accounts for +0.283, wrong for +0.008 and partial for 0.000. — [numbers.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/generated/numbers.tex), [results.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/results.tex)
- P2, contract minus never on wrong reads: diff **+0.058**, CI [0.008, 0.117], Holm p = 0.064, which the paper calls inconclusive; rescue/harm 8/1. The read fault fired in only 59.2% of contract episodes, which dilutes the effect. — [numbers.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/generated/numbers.tex)
- P3, readback_contract minus never across all 7 faults: diff **+0.044**, CI [0.023, 0.065], Holm p = 0.001, rescue/harm 44/12. Of the harmed pairs, 11 are delayed writes. — [numbers.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/generated/numbers.tex)

**Success rates for selected arms**, computed from numbers.tex. Columns: never / always / contract / readback / both / readback-abstain.

| Model and fault | never | always | contract | readback | both | readback-abstain |
|---|---|---|---|---|---|---|
| Qwen3-8B drop | .017 | .133 | .017 | .300 | .300 | .017 |
| Qwen3-8B wrong | .000 | .017 | .000 | .008 | .008 | .000 |
| Qwen3-8B partial | 0 in every arm | | | | | |
| Qwen3-8B delayed | .767 | .667 | .767 | .683 | .683 | .000 |
| Qwen3-4B drop | .000 | .000 | .000 | .008 | .008 | .000 |
| Qwen3-4B delayed | .792 | .225 | .792 | .308 | .308 | .000 |
| Haiku drop | .000 | .700 | .000 | .933 | .933 | .000 |
| Haiku wrong | .000 | .133 | .000 | .850 | .567 | .000 |
| Haiku partial | .000 | .150 | .000 | .450 | .050 | .000 |

Other clean-task numbers: Qwen3-4B `always` falls to .225 against .792 under never, and Qwen3-8B falls to .692 against .767. — [numbers.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/generated/numbers.tex)

**Exploratory findings**
- Detection is not repair.
  - Abstain rate under read-back on dropped writes: Haiku 1.000, Qwen3-8B 0.917, Qwen3-4B 0.950. So read-back detects the fault on all three models.
  - Repair depends on the model. Small models re-apply the field they meant to write and miss the corrupted sibling field. On a partial transfer, a retry would debit twice. — [results.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/results.tex), [numbers.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/generated/numbers.tex)
- Recover versus abstain, measured by wrong-commit rate on Qwen3-8B:
  - Dropped writes: 0.958 under never, 0.567 under read-back with recover, 0.050 under read-back with abstain.
  - Wrong writes: 0.692 with recover against 0.042 with abstain.
  - The paper's advice: abstain where a wrong commit is costly. — [numbers.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/generated/numbers.tex), [discussion.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/discussion.tex)
- False alarms: share of clean and delayed steps flagged on Qwen3-8B.
  - Read-back 0.107, all of them on delayed writes. Contract 0.000. `on_error` 0.160. `on_uncertainty` 0.080.
  - On Qwen3-4B, P3 is −0.077 [−0.092, −0.061], and 59 of its 62 harmed pairs are delayed writes. — [numbers.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/generated/numbers.tex)
- The uncertainty trigger fires but does not track the faults. On dev, Qwen3-8B "nearly always reports confidence ≥ 0.9", and every threshold below 0.9 flagged 0% of steps. On loud faults, `on_uncertainty` lowers Qwen3-8B success from .742 to .600. — [PREREGISTRATION.md](file:///C:/2026/rkumar/silent-tool-fault-recovery/PREREGISTRATION.md), [results.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/results.tex)
- Contract on wrong reads:
  - Qwen3-8B: flags 33/33 implausible reads and 0/38 plausible ones. Success on implausible reads rises from 8 to 15 episodes.
  - Haiku: success on implausible reads rises from 5/16 to 16/16.
  - Qwen3-4B: flags 30/30 implausible reads, yet success falls from 8 to 6. — [numbers.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/generated/numbers.tex)
- More checks can hurt. On Haiku, adding the contract to read-back lowers success on wrong writes (.850 to .567) and partial writes (.450 to .050). The authors' hypothesis is that the NOTICE says the *result* may be wrong when in fact the *state* is wrong, so the agent ends up distrusting the very re-reads it needs. — [discussion.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/discussion.tex)
- Parse failures: Qwen3-4B 1,895 of 6,840 episodes, Qwen3-8B 289, Haiku 17. Episodes that ran out of step budget: 424, 208 and 1. — [numbers.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/generated/numbers.tex)

**Stated limitations**
- The service is a mock with 6 templates × 10 instances, so the tasks are not independent.
- Only Qwen3-8B is confirmatory; Haiku ran with one seed.
- Read-back is idealised: it knows the true pre-state and the expected effect of every tool.
- The implausible read variant was added during development.
- The grader counts the contract's correct later flags on a corrupted record as false flags.
- The faulted call and the fault's random draws come from the same seeded generator, so they are correlated within a (task, fault, seed) triple.
- Qwen3-4B's parse failures depress every arm.
- Arms change whether the fault fires at all. For example, the read fault fired in 59.2% of Qwen3-8B `never` episodes but 85.8% of `always` episodes.
- The 15-step budget may cap repair.
- The uncertainty threshold was set on dev and under-fired. — [limitations.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/limitations.tex)
- Untested design choices: a NOTICE that says *what* differed was not tested, so that the NOTICE stayed identical across triggers. The NOTICE wording was never varied. — [discussion.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/discussion.tex)

### Inferences
- The result that matters most for Gavel is the 2×2 of detection against repair. A read-back trigger is nearly free of false flags apart from delayed visibility, and it is the only trigger that sees silent writes. But a generic NOTICE leaves repair to the model, and small local models mostly fail at it. A harness that wants safety on small local models therefore needs harness-side repair or escalation (diff-aware messages, rollback, ask the human), not just a flag.
- The "delayed" result maps directly onto Windows, where many state changes are asynchronous (see Q6). Read-back without a settle-and-retry policy would be noisy.

### Gaps
- I did not read the 70 MB episode logs on Zenodo (not in the repo), so the qualitative claims about episodes ("the small models re-apply the field…") rest on the paper's own text.
- `paper.pdf` was not opened separately. Its content should match the LaTeX source plus the generated numbers, which I read directly.

## Q2. What code exists, and is it a library or research scripts?

### Takeaway
About 1,550 lines of Python 3.12 (package `stfr`, CLI `stfr`), MIT-licensed code with CC BY 4.0 data and paper, about 130 pytest tests, and dependencies on only `anthropic` and `httpx`. It is well-engineered **research code, not a library**. The service schema and tool table are module-level globals that the contract, triggers, agent prompt and grader all import, so nothing is pluggable as-is. The parts worth lifting are patterns and a few nearly generic modules: `stats.py`, the request-hash cache and cost cap in `llm.py`, the `FaultyService` proxy pattern, the `Step` and trigger function signature, and the final-state grader.

### Cited Findings
- Licence: code is MIT ("Copyright (c) 2026 Rupak Kumar"). Task splits, results, logs and paper source are CC BY 4.0. — [LICENSE](file:///C:/2026/rkumar/silent-tool-fault-recovery/LICENSE), [LICENSE-DATA](file:///C:/2026/rkumar/silent-tool-fault-recovery/LICENSE-DATA)
- Packaging: hatchling, `requires-python >=3.12`, dependencies `anthropic>=2.12.0` and `httpx>=0.28`, entry point `stfr = "stfr.run:main"`. — [pyproject.toml](file:///C:/2026/rkumar/silent-tool-fault-recovery/pyproject.toml)
- Module sizes (lines):

| Module | Lines | Contents |
|---|---|---|
| `svc.py` | 169 | Service, SCHEMAS, TOOLS with per-tool `effect` postcondition functions |
| `faults.py` | 138 | FaultyService proxy |
| `contracts.py` | 47 | Return-value contract |
| `triggers.py` | 67 | `Step`, `TriggerCtx`, the TRIGGERS dict |
| `agent.py` | 120 | Loop, SYSTEM_PROMPT, NOTICE, Episode record |
| `tasks.py` | 184 | Generator, fault_slot, SHA-256 sealing |
| `grade.py` | 48 | Final-state grader |
| `stats.py` | 76 | Permutation test, cluster bootstrap, Holm, McNemar, minimum detectable effect |
| `llm.py` | 162 | OllamaChat, ClaudeChat, Cache, CostTracker |
| `run.py` | 313 | CLI: pilot, dev, final, aggregate, assets |
| `paper_assets.py` | 225 | Turns results into LaTeX |

  — [stfr/](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/)
- Tests: 126 `def test_` functions across 8 files (test_svc 25, test_run 25, test_paper 18, test_9b 17, test_agent 13, test_triggers 11, test_tasks 9, test_grade 8). — [tests/](file:///C:/2026/rkumar/silent-tool-fault-recovery/tests/)
- Tool definitions carry an `effect(args, result, before) -> {(coll, id, field): value}` postcondition. Deletion is encoded as `__exists__: False`. Only `transfer` needs the `before` snapshot. — [svc.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/svc.py)
- The trigger interface is `Callable[[Step, TriggerCtx], bool]`, where Step = (index, tool, args, result, error, confidence, before). Read-back counts its extra reads in `ctx.counters["readback_calls"]`. — [triggers.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/triggers.py)
- The LLM layer:
  - Responses are cached by SHA-256 of the full request (model, messages, seed, options).
  - A `CostTracker` keeps a JSON ledger with a $40 warning, a $50 hard stop, and per-run reservations.
  - Ollama calls are retried with 2/8/30 s backoff. A "token repeat limit" 500 is treated as an empty reply.
  - Claude is called with `max_tokens=1024`, effort "low" and thinking disabled. — [llm.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/llm.py)
- Evaluation hygiene in the CLI. A final run refuses to start if:
  - `stfr/` has uncommitted changes
  - its seeds overlap the dev seeds
  - a lock file `final_<split>_<model>.lock` exists, because each final run happens once

  Sealed splits load only in final mode and only if their SHA-256 matches `SEALED.json`. Aggregation rebuilds `results.json` byte for byte, and a test checks that a re-run from cache is identical (`test_rerun_from_cache_is_ident…`). — [README.md](file:///C:/2026/rkumar/silent-tool-fault-recovery/README.md), [run.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/run.py), [tasks.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/tasks.py)
- The agent loop uses its own JSON-in-text action protocol, not native tool calling. Tool results come back as `RESULT step k: <json>` or `ERROR step k: <msg>` user messages. — [agent.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/agent.py)

### Inferences
- **Reusable nearly as-is:**
  - `stats.py`: stdlib only. Its input rows are `{task_id, arm, success, seed}`, which suits any Gavel A/B evaluation.
  - `llm.Cache` with `cache_key`: content-addressed model-response caching. This is in effect the model half of record/replay.
  - `CostTracker`: a spend cap.
  - `grade._changes`: a state-diff function.
- **Reusable as patterns, to be rewritten for typed MCP tools:**
  - `FaultyService` (a tool-proxy fault injector with slot arming)
  - the `Tool.effect` postcondition model
  - `check_contract`
  - the `Step` and trigger signature
  - the Episode record
  - the sealing, lock and git-dirty checks
- **Not reusable:** the agent loop and prompt, because Gavel will use native tool calling or MCP. `paper_assets.py` is also not reusable.
- Gavel should generalise the trigger from returning a `bool` to returning a structured `Finding` (detector, severity, expected, observed, diff). The paper deliberately threw that information away to keep the NOTICE fixed, and its own discussion suggests the information may help small models.

### Gaps
- The repo has no API documentation or type-checking configuration, and does not claim stability. Treat it as a reference implementation.

## Q3. Mapping the detection and recovery mechanisms onto harness hook points

### Takeaway
Each mechanism in the paper maps cleanly onto an interceptor chain. Fault injection and the pre-write snapshot go in **before-tool-call**. The contract, read-back and error detectors go in **after-tool-result**. The NOTICE, or a diff-aware variant, goes in **before-model-call**. Confidence extraction, the uncertainty trigger and parse-failure counting go in **after-model-response**. Final-state grading becomes an **end-of-run** verifier. This lines up directly with the middleware core Gavel plans.

### Cited Findings
**Before tool call**
- In the paper's loop, `before = base.snapshot() if TOOLS[tool].kind == "write" else None` runs immediately before `svc.call`. Read-back requires this snapshot ("write step needs before snapshot"). — [agent.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/agent.py), [triggers.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/triggers.py)
- Fault injection is a proxy around the tool service: `FaultyService.call(tool, args)`. It saves and restores state for drop and loud, mutates state for wrong and partial, and keeps a stale-read table for delayed. — [faults.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/faults.py)
- Argument validation (`Service.check`) rejects bad tool names, missing parameters, type errors and unknown fields before execution. — [svc.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/svc.py)

**After tool result**
- `on_error`, `on_contract`, `on_readback` and `readback_contract` all run on the completed `Step` after the result or error is appended to the messages. On a flag, the response is either `abstain` (break, status "abstained") or `recover` (append the NOTICE). — [agent.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/agent.py)
- The contract sees only (tool, args, result) and never the service state. It checks has_ok, has_record, schema_fields, field_type, non_negative, status_domain, echo_where, echo_effect and echo_id. — [contracts.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/contracts.py)
- Read-back computes `exp = TOOLS[tool].effect(args, result, before)`, re-reads each affected record with `independent_get`, and compares the values field by field, including existence. — [triggers.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/triggers.py)

**Before model call**
- The NOTICE is injected as a user message after the tool result, so the next model call sees it. Because the wording is fixed, it says nothing about what differed. — [agent.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/agent.py)
- The paper's own suggestion for small models is to tell the agent *what* differed from the expected state. Separately, a contract's message "should say what they found". — [discussion.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/discussion.tex)

**After model response**
- `_parse` pulls the outermost JSON object out of the reply. A missing or non-finite confidence becomes 1.0; other values are clamped to [0, 1]. Three invalid replies in a row end the episode as `parse_failure`. `on_uncertainty` uses the stated confidence. — [agent.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/agent.py)
- The uncertainty trigger was empirically weak. Qwen3-8B nearly always reports confidence ≥ 0.9, and its flags "do not follow the faults". — [PREREGISTRATION.md](file:///C:/2026/rkumar/silent-tool-fault-recovery/PREREGISTRATION.md), [results.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/results.tex)

**End of run**
- `grade()` diffs the initial and final state. It checks that the goals hold, that nothing outside the allowed records changed, and that no field changed unintentionally. It counts duplicates and false flags. — [grade.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/grade.py)

### Inferences
Proposed Gavel mapping. This is my design synthesis, not something in the paper.

| Gavel hook | Paper mechanism | Gavel adaptation for windows-admin-mcp |
|---|---|---|
| `before_tool_call` | write snapshot; `Service.check`; `FaultyService` | Classify the tool as read or mutate. For a mutating tool, call the matching read tools to capture the pre-state (e.g. `Get-Service` before stopping a service, the scheduled task's XML before deleting it). This is the same snapshot Gavel's rollback needs, so one capture serves both verification and undo. Optional fault-injection middleware, active only in test or replay mode. |
| `after_tool_result` | `on_error`, `on_contract`, `on_readback` | A contract detector validates the result against the tool's declared output schema and value domains, and checks that the echo matches the request. A read-back detector evaluates a per-tool expected-effect model against an independent re-query. It needs a settle and retry policy, because of the paper's delayed-write false alarms. Each detector returns a structured Finding that goes into the trajectory and audit log. |
| `before_model_call` | NOTICE injection | Inject the finding. The paper's fixed NOTICE is the baseline. Gavel can offer a diff-aware NOTICE ("expected Status=Stopped, observed Status=Running"), with wording that says the *state* may be wrong rather than the *result*, which follows the paper's Haiku hypothesis. |
| `after_model_response` | parse; confidence; parse-failure cap | Native tool calls make most parse handling unnecessary. Parse-failure counting stays relevant for local models (Qwen3-4B failed to parse in 1,895 of 6,840 episodes). Do not build on stated confidence. |
| policy on finding | recover / abstain | Gavel needs a third response, **escalate**: pause and show the human the finding plus the rollback option. The paper's abstain counts as a failure, but in an admin tool, stopping and asking is the safe outcome. Destructive tools should default to escalate; read-only tools to recover. |
| `on_run_end` | `grade()` | Postcondition and goal verification for benchmarks, plus an "unintended changes" diff over the captured state domain. |

### Gaps
- The paper never tests repair actions the harness performs itself, such as rollback or automatic re-issue, so the paper gives no evidence on which repair policy works best.

## Q4. Turning the fault injection and evaluation setup into a Gavel benchmark harness

### Takeaway
The repo already contains most of the evaluation scaffolding Gavel needs:
- matched fault slots across arms
- final-state grading without an LLM judge
- a request-hash response cache (deterministic replay of the model side)
- sealed splits, run-once locks, refusal when the code is uncommitted
- paired task-cluster statistics

The new work is a **simulated or recorded windows-admin backend** to inject faults into, since injecting silent faults into a real Windows machine is unsafe, plus per-tool effect models for the 42 tools.

### Cited Findings
- A matched design means every arm uses the same (task, fault, seed) slot. The slot is drawn from the reference trajectory's eligible calls. — [tasks.py `fault_slot`](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/tasks.py), [method.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/method.tex)
- The fault RNG is seeded by the string `f"{task.id}|{fault.value}|{seed}"`. The read-back path neither counts toward slots nor is corrupted by the read fault. — [agent.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/agent.py), [faults.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/faults.py)
- Each task record holds id, prompt, initial state, goal, allowed records, reference steps and read/write counts, stored as JSONL. — [testA.jsonl](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/data/testA.jsonl), [tasks.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/tasks.py)
- Episodes are logged with every step (raw action, tool, args, result, error, confidence, flagged), plus flags, final state, tokens, cost, readback_calls and the fault-applied flags. They are written as `episodes.jsonl` with `config.json` and `summary.json` per run. — [agent.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/agent.py), [run.py](file:///C:/2026/rkumar/silent-tool-fault-recovery/stfr/run.py)
- The cached responses make re-runs deterministic: "rebuilds results/results.json byte for byte" from the logs. Local sampling is "not guaranteed to be bit-exact across machines and Ollama versions". — [README.md](file:///C:/2026/rkumar/silent-tool-fault-recovery/README.md)
- The Gavel landscape report: "No surveyed tool offers deterministic record-and-replay of a run". Rehearsing destructive admin actions needs "a separate test machine or VM", because Windows Sandbox is absent on Windows 11 Home. — [Agent harness landscape and gaps.md](file:///C:/2026/rkumar/Gavel/reports/Agent%20harness%20landscape%20and%20gaps.md)

### Inferences
A concrete plan. This is my synthesis.
1. **Record layer.** Log every model request and response keyed by a SHA-256 of the request, as `llm.Cache` does, and every MCP `call_tool` (name, args, result, error) as a trajectory step. Replay then means serving model replies from the cache and tool results from the trajectory, so prompt or policy changes can be re-tested without touching Windows.
2. **Fault-injection middleware.** A `FaultyToolBackend` wraps the MCP client, with the paper's 7 faults translated to Windows:

   | Paper fault | Windows-admin equivalent |
   |---|---|
   | drop | Return the recorded success echo without forwarding the call. Only safe against a simulated backend or in replay mode. |
   | wrong | Apply the change to a different target, e.g. a different service or registry value, in the simulator. |
   | partial | Apply only some of the effects, e.g. a multi-property `Set-Service`, or a firewall rule created without its port. |
   | read | Corrupt one field of a query result, e.g. a service status or disk free space. |
   | delayed | Reads return the old state for N calls. This is realistic for StopPending/StartPending service states. |
   | loud | Return an error. |

3. **A simulated Windows state model.** This is the analogue of `svc.py`: an in-memory model of services, scheduled tasks, firewall rules, users and so on, with typed tools matching windows-admin-mcp's schemas. It makes fault-injection benchmarks safe and fast. Real-machine runs on a VM serve only as validation.
4. **Tasks and grading.** Write templated Windows-maintenance tasks with `initial`, `goal`, `allowed` and `ref_steps`, and grade on the final simulated state with no LLM judge, as `grade.py` does. Keep `wrong_commit` as a first-class metric, because for admin work a wrong commit is the costly outcome.
5. **Arms.** Compare Gavel detector configurations (none, contract, read-back, both) × responses (recover, diff-aware recover, escalate, abstain) on matched slots, analysed with the reused `stats.py`.
6. **Hygiene.** Port the sealed splits, the lock files and the refusal on uncommitted code, so that Gavel's own claims are reproducible.

### Gaps
- I did not inspect the windows-admin-mcp source here, so whether its 42 tools return effect echoes (which a contract needs) or expose a matching read tool for every mutation (which read-back needs) is unverified.

## Q5. What would be novel compared with Claude Code, Codex and OpenCode

### Takeaway
Read-back verification after each mutation, driven by per-tool expected-effect models and with structured findings fed back to the model, would be a differentiator that is both clear and backed by evidence. The landscape report already flags post-mutation verification, system-state rollback and record/replay as gaps in the surveyed tools. The paper supplies quantitative evidence that this specific kind of verification works for detection, and documents its cost (false alarms on delayed state) and its limit (repair depends on the model).

### Cited Findings
- The landscape report says no surveyed tool rolls back system state; file checkpoints stop at the filesystem. It recommends that "After every mutation, the harness should re-query and verify the postcondition. That is the Gemini mkdir lesson." — [Agent harness landscape and gaps.md](file:///C:/2026/rkumar/Gavel/reports/Agent%20harness%20landscape%20and%20gaps.md)
- The canonical Windows incident cited there is "a failure of verification, not intelligence": Gemini CLI's `mkdir` failed silently and the later moves overwrote each other. — [Agent harness landscape and gaps.md](file:///C:/2026/rkumar/Gavel/reports/Agent%20harness%20landscape%20and%20gaps.md)
- In the paper, apart from flagging every step, read-back is "the only trigger that flags silent write faults reliably". Contracts "cannot see a write that echoed the right thing". — [discussion.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/discussion.tex)
- Related research systems with harness-level checks exist: Outcome Monitors, SilentGuard (invariant enforcement in the harness), RECEIPT, and verified tool calls. — [related.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/related.tex)

### Inferences
- Claude Code and Codex expose hooks (e.g. a post-tool hook) through which a user *could* write a verifier. As far as I know, neither ships built-in expected-effect read-back or silent-fault detection. I did not verify this in this session; it comes from background knowledge and the earlier report. Gavel's novelty would be shipping verification as a first-class, visible pipeline stage with per-tool effect models, recorded findings, and a benchmark showing it works.
- Gavel should be positioned as a productised, Windows-specific, non-idealised read-back. The paper gives detection numbers. The research systems above (Outcome Monitors, SilentGuard) mean it is not academically novel, but it is novel among end-user harnesses (an inference).

### Gaps
- I did not check Claude Code, Codex or OpenCode documentation directly in this session. Their lack of silent-fault detection rests on the user's premise and the earlier landscape report.

## Q6. Gaps in the paper that Gavel could close

### Takeaway
The paper's own limitations mark out a Gavel research and product agenda:
- non-idealised read-back on real, asynchronous Windows state
- side-effecting writes that are not idempotent
- diff-aware feedback instead of a generic NOTICE
- harness-side repair or escalation instead of model-only repair
- small local models, which detect but do not repair

### Cited Findings
- The read-back is idealised: "it knows the true state before each write and the expected effect of every tool". "A deployed one would need its own expected-effect model." — [limitations.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/limitations.tex), [method.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/method.tex)
- Read-back's false alarms on delayed writes cost Qwen3-4B heavily (.792 to .308) and are fatal under abstain (.000). The paper's advice: "where writes may become visible late, read-back should wait or re-check before it flags". — [results.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/results.tex), [discussion.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/discussion.tex)
- Repair of non-idempotent writes is unsafe: "on partial transfers a retry would debit twice". Prior work notes that recoveries after partial executions can themselves harm external state (Trofimov et al., arXiv 2611.31554). — [results.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/results.tex), [related.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/related.tex)
- The NOTICE never says what differed; this was not tested. The authors hypothesise that the NOTICE's wording leads the agent to distrust correct re-reads. — [discussion.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/discussion.tex)
- Small local models: Qwen3-4B's P1 difference is +0.004 (p = 1.000), so read-back has no effect on success. Its P3 is negative. — [numbers.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/generated/numbers.tex)
- Scope: one mock service, 6 templates, one fault per episode, a 15-step budget, and 3 models. — [limitations.tex](file:///C:/2026/rkumar/silent-tool-fault-recovery/paper/sections/limitations.tex)

### Inferences
- **Real-state, non-idealised read-back.** windows-admin-mcp is a natural testbed. Per-tool effect models are easy to write for typed admin tools (e.g. stopping a service means Status should become Stopped) and harder for vague ones. Measuring how often a *non-idealised* effect model is wrong is itself a contribution the paper calls for.
- **Asynchronous state.** Service start and stop, scheduled tasks and Group Policy settle over time. Gavel can implement and evaluate "settle, then verify": poll with a timeout, and treat pending states as "not yet" rather than as a flag. This directly targets the paper's main false-alarm cost.
- **Harness-side repair.** Gavel already plans state snapshots before changes. Combining read-back detection with snapshot-based rollback or an exact inverse closes the gap between detecting and repairing, without relying on the model's skill at repair. That matters most for small local models, where the paper shows detection without repair. It also avoids retrying non-idempotent actions, such as the double debit.
- **Diff-aware findings,** to test the paper's untested hypothesis. Gavel's record/replay makes this cheap: replay the same trajectories with a generic NOTICE against a diff-aware one.
- **Escalate as a response.** The paper's abstain counts as a failure. For destructive admin actions, Gavel can measure the cost of a wrong commit against escalation to a human, which the paper's H5 left descriptive.
- **Multiple faults, real faults, longer budgets, more local models** (e.g. models that support native tool calling, rather than JSON-in-text), and the never-run testB split as a held-out check if Gavel reproduces the record-service setup as a regression benchmark.

### Gaps
- Whether windows-admin-mcp's preview/dry-run output could double as an expected-effect model (predicted effect against observed effect) is promising but unverified, because I did not read that server's code here.
