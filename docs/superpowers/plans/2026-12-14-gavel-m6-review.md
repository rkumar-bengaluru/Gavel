**M6 plan architect review** (`docs/superpowers/plans/2026-12-14-gavel-m6.md` at 2615b6b, branch `plan/m6`)

**Overall verdict: ready after fixes.** The split, the task order, the line-cap discipline and the replay posture are sound, and most of the amended §7 maps cleanly to a task. But three Critical holes must be fixed in the plan text before execution. One of them (F1) needs an owner decision and changes M6a's scope by one task:
- F1: WinSim cannot host the bench the plan builds for.
- F2: the write-target pick and the clarification can never reach the human, and a pick card can be approved unrepaired.
- F3: several M6 run types cannot replay exactly.

Tasks 1–6 can start once the Important fixes that touch them (F9, F14) are folded in. I edited no repo file. I read JSON fixtures with plain `python -c`; nothing was synced or run.

Owner decisions applied as binding: the M6a/M6b split; the 40-task golden set (18 state / 16 call / 6 abstention; 27 dev, 13 sealed; k = 5 screening, k = 8 go/no-go); M6b on local Ollama only; the other owner-question defaults.

**What I checked against the code, and it matches:**
- **Line counts (`wc -l`):**
  - `loop.py` 253, `model_path.py` 247, `gates.py` 223, `pipeline.py` 275, `approvals.py` 261, `batch.py` 319, `eventing.py` 120, `dispatch.py` 572;
  - `executor.py` 527 (the plan says 528);
  - `run_report.py` 38.
  - The CAPS values in `tests/nobypass/test_static.py:410` are as the table states.
  - The per-task loop budget adds up: 228 + 2 + 14 + 8 + 4 = 256, and the Task 2/4/7/13 checks read ≤ 230, ≤ 244, ≤ 252 and ≤ 256.
  - `gates.py` ≤ 192 after Task 1 is reachable.
- **Names the plan builds on all exist:**
  - `_record_response`, `_put`, `_with_artifacts`, `fingerprint`;
  - `_evaluate` with its served-timeout check;
  - `RunReportMixin`, `GovernedPort` (`runtime_checkable`), `PipelineHalted(reason, response)`;
  - `ArgValidate` (`version = "1"`, a `Kind.TRANSFORM`);
  - `ENFORCERS`, `ToolRegistry.visible()`/`available()`/`resolve()`, `AWAITING_VM_PROOF`;
  - `validate_policy_refs`, `local_registry(..., artifacts=)`;
  - `ScriptedApprovalPort`, `FakeAdapter`, `DirectPort`, `unproven_registry`, `run_scenario`;
  - `escape_text`, `ESCALATION_RAISED` (unused so far, so `source: "model"` is free);
  - `ApprovalDecision("edit", …)` and the edit re-chain (`approvals.py:115-137`);
  - STFR's `stats.py` with `mde_tasks(n_tasks, sd_task_diff, alpha, power)`, `cluster_bootstrap_diff`, `holm`, `mcnemar_exact` (MIT).
- **Kinds:** no new kind is needed. Every new fact rides on an existing kind, as the plan lists.
- **Import contracts:** `gavel.study` must join contracts 1 and 2, as `test_import_contract_covers_every_subpackage` requires. `gavel/bench/stats.py` imports only the stdlib, so contract 3 holds.
- **Exact replay serves model calls by order** (`RecordedAdapter`: the k-th `context.rendered` hash, then the k-th response). Several model calls per step therefore replay without a new keying, apart from F6.

## Findings

### Critical

**F1. WinSim offers 4 WAM tools in one category, so the bench M6a builds cannot measure what M6b is for.** (Owner question 2, D7, D15, D16, Task 15's `real_wam_impl` refusal)
- `gavel/bench/winsim/wam_tools.json` lists 9 tools. The model-visible ones are `services_list`, `services_get`, `services_start` and `services_stop` (`windows-admin-mcp.winsim.json` pins only those plus the probes). On WinSim the model sees those 4 tools plus the `gavel` tools.
- Real WAM lists 42 tools, and 24 manifests are `model_visible: true`, so about 22 are visible after the two awaiting VM proof. §7.2 assumes about 30 tools across 7 categories.
- Consequences:
  - The 2×2's **exposure factor is degenerate.** Arms B and D choose among 2 categories (`services`, `gavel`), so completeness@k is 1.0 at any k ≥ 4. `exposure_k` cannot be "fixed once from the curve" (M6b step 3), because there is no curve.
  - The **16 `call` tasks "over the other categories"** have no visible tool to call.
  - **The arms are scored unequally.** D15 scores a `call` task on "the first non-core proposal matches an expected call", so a native arm that hallucinates `events_query{…}` is denied by ManifestGate yet scored a success. An NLT arm can never propose a name outside its candidates.
  - The **position probe** needs 10 non-core candidates (D16). WinSim has 4 WAM tools, or 7 with the canaries.
- **Fix (an owner decision):**
  - (a) **Recommended.** Add an M6a task, "WinSim catalogue mode". WinSim lists every model-visible WAM definition verbatim from `gavel/pins/windows-admin-mcp.wam.json`, which already holds the full definitions. They are pinned under `winsim` (re-pin `--review --yes`). Non-services read tools answer from fixture text per scenario. Non-services mutating tools stay hidden or refused, as today. Record the mode in the server launch facts.
  - (b) Run the `call` tasks on read-only real WAM. Mutating tools are then hidden by Lock 1, so the exposure differs between `state` and `call` tasks, and `check_runnable` must allow `impl wam` read-only for `call` tasks.

  With either option, add these to D15 and Task 14:
  - A proposal scores only when its tool was offered at that step: it was in the logged `exposure.tools`, or visible in arms A and C.
  - A test that a denied invisible-name proposal is never a success.

**F2. The write-target pick and the clarification never reach the human, and a pick card can be approved unrepaired.** (D12 check 3b, D13, Task 10, Task 11, Review Focus 2)

`Escalate` does not stop the chain (`gates.py:128-131`), so every later gate and the structural floor still judge the unrepaired arguments:
- **Missing argument.** `services_stop {}` and `services_start {}` are refused by the floor before any gate: a guarded `name` that is absent gives `wildcard_target` (`floor.py:108-120`, called at `batch.py:230`). `clarify:missing:name` is unreachable for every shipped write tool, so `test_missing_required_on_write_escalates_clarify` cannot pass. Where the floor does not catch it, `ManifestArgsDecider` denies `arg_required` at priority 60 (`manifest_args.py:82`).
- **A display name on a write tool.** `services_stop {name: "Print Spooler"}` fails the `name` pattern `^[A-Za-z0-9_.\-]{1,256}$`, so PolicyGate denies `arg_pattern` before any card is built. `test_display_name_on_write_escalates` cannot pass.
- **A near-miss name.** `resolve_escalation` computes the preview of the unrepaired target first (`approvals.py:85`, `_preview_for`). WinSim's probe answers `not_found: SpoolerX` (`server.py:495-496`), so the result is `Deny preview_failed` and no card. `test_spoolerx_stop_escalates_with_candidates_never_transforms` cannot pass either.
- **Approving a pick card.** The pick card also carries ApprovalGate's "destructive tool" reason. If any port returns `approve` on it (the CLI's `a`, a future UI or a scripted port), `_mint_token` binds the **unrepaired** args and the call is dispatched. On real Windows, `Get-Service -Name` also matches display names, so this is a real retarget path. The plan only says what a number and `r` do in the CLI.
- **Fix:**
  - Make `pick_target:*` and `clarify:*` stop the chain at ArgValidate's priority. For example, `evaluate_tool_call` resolves such an Escalate before running later gates, and the floor runs on the edited args (as `approvals.py:117` already does).
  - Build the pick and clarify card **without** a preview: it is a question about which target, not an approval.
  - The Pipeline, not the CLI, refuses any decision other than `edit` or `reject` on a card that carries a `pick_target:` or `clarify:` reason (`Deny("invalid_pick_decision")`).
  - Missing arguments: either amend §7.6 step 5 to say the floor's refusal stands for guarded arguments (clarification then applies only to unguarded required arguments), or run the clarify check ahead of the floor for an absent required argument.
  - Add tests for `approve` on a pick card (refused), a display name with a space, and a pick of a critical service (the re-chain denies it).

**F3. Exact replay breaks for several M6 run types, and the M6a exit claims "every arm replays exactly".** (Tasks 4, 13, 14, 15, 16, 17)
- **(a) `call` tasks.** These run with `Budgets(steps=1)` (D15), but `run_replay` always builds `Budgets(tokens=…, wall_s=inf)` with the default 30 steps (`source.py:336`). Live halts `budget:steps` at step 2. Replay asks for a second model call, and the `RecordedAdapter` diverges. Every `call`-task run fails `replay --exact`.
  - **Fix:** record `config.budgets` (steps, tokens, parse_failures) when it differs from the default, and rebuild it in `prepare`.
- **(b) Registry flags.** The replay registry is built in `gavel/replay/exact.py:80` and `gavel/replay/cut_point.py:253`, not in `source.py`. Task 4 (`core=`) and Task 13 (`profile_name=`, which sets the overlay and the aliases) list neither file. A small-profile or overlay run would replay over a registry that lacks the core tools or shows different descriptions, so the request hash diverges at step 1.
  - **Fix:** add both files to Tasks 4 and 13. Add `config.port.overlay_profile` (when set) to the fingerprint, and `Source` fields for `core_tools`, `overlay_profile` and `qualify`.
- **(c) `models qualify` runs.** The canaries exist only under `local_registry(..., qualify=True)`, and the `rotate:<n>` overrides load only under `allow_probe=True`. Task 16's static test permits both only in `gavel/study/qualify.py`. Replay cannot rebuild either, yet §7.7 and D16 say a qualify run replays exactly.
  - **Fix:**
    - Record `config.port.qualify: true`.
    - Let `prepare` pass `qualify=src.qualify` and `allow_probe=src.qualify`.
    - Word the static test as "no `qualify=True` or `allow_probe=True` *literal* outside `qualify.py`; replay passes only the recorded value".
    - Add `test_qualify_run_replays_equal`.

### Important

**F4. The inventory harness read runs inside the concurrent read-batch decisions, so the log order is nondeterministic.** (D13, Task 11)
- An all-read batch decides its calls with `asyncio.gather` (`batch.py:244`). ArgValidate v2 is the first pre-tool gate on a read tool that awaits real I/O (`executor.inventory`, a harness read through WinSim or gavel-probes).
- Two `services_get` typos in one response interleave their `decision.made`, `tool.dispatched` and `tool.result` events according to which read returns first. `RecordedTransport` serves by `dispatched_seq` (`recorded.py:107-128`), so replay diverges at random. A per-step cache does not fix the race.
- **Fix:**
  - Prefetch the inventory once per batch, before the `gather`, whenever any call's manifest declares `inventory`. Then ArgValidate reads the cached rows and never awaits I/O.
  - Add a replay test with two typo reads in one response and a WinSim response delay.

**F5. Fail closed by risk has a replay gap and a downgrade hole.** (D12, Task 10)
- **The replay gap.** In replay, a recorded timeout is served by `_served_timeout`, which returns `Deny("host_error:timeout")` before any `Evaluation` exists (`gates.py:192-193`). Live wrote `Escalate`, so replay writes a different `decision.made` and a different approval flow.
  - **Fix:** apply the conversion after both paths, and add `test_argvalidate_timeout_on_destructive_replays_equal`. `recorded_timeouts` keys on the reason string, which does not change, so it still serves the occurrence.
- **The downgrade hole.** A `fail_closed_by_risk` class attribute that `gates.py` honours lets any interceptor, a third-party one included, turn its own `Deny` on a fault into a liftable `Escalate`.
  - **Fix:** honour it only for `i.id == "arg_validate"` (a frozenset in `gates.py`), and add a test that another interceptor setting the attribute still gets `Deny`.

**F6. `RecordedAdapter._reproduce_outcome` assumes one model call per step.** (Task 7)
- It reproduces an interrupt, refusal or error only when `fin["steps"] == k + 1` (`recorded.py:69`), where k is the model-call index. With phases, k is no longer the step count. A multi-call run that ended inside a model call (Ctrl+C mid-selection, an adapter error in the pack call) replays as a divergence instead of reproducing the outcome.
- **Fix:** test "the run ended inside this call" as "k is the last recorded `context.rendered` and it has no response". Add a test of an arm D run interrupted in the arguments phase.

**F7. The wrong-tool check is close to vacuous on WAM's schemas, and its example steers a read toward a destructive tool.** (D12 check 3a, Task 10)
- WAM's input schemas set no `additionalProperties: false`. So `services_get {"name": "x", "force": true}` **passes** its schema, and a check that runs "only on schema failure" never fires: `test_wrong_tool_only_on_schema_failure` fails as written.
- The suggested sibling in the example is `services_stop`. "Did you mean services_stop?" nudges the model from a read to a destructive call.
- **Fix:**
  - For the sibling check only, count a key the called schema does not declare as a failure.
  - Never suggest a sibling of higher risk than the called tool (offer only an equal or lower risk).
  - Add a test: a read never gets a write suggestion.

**F8. `thinking: null` on a native qwen3 profile means "Ollama decides", which confounds arm A.** (D3, D4)
- When `think` is omitted, Ollama's default for qwen3 is to think, uncapped. D3 allows `thinking` ∈ {null, `off`, `both`} on `native`, and `ARMS["A"]` does not set it. So arm A would think without a cap while arms C and D are controlled.
- **Fix:**
  - `check_profile`: a `size_class: small` profile on `ollama` must set `thinking`.
  - `off` sends `think: false` explicitly, and `both` on `native` uses `think_budget.selection`.
  - Add the prereg refusal `null_arm_field` for `thinking` in every arm (Task 15 has the parameter; name the field).

**F9. Flipping the shipped qwen3 profiles to `small` in Task 4 breaks the scripted suite.** (Task 4)
- 40 test files use `qwen3-8b`, `qwen3-4b` or `PROFILE_NAME`, and `tests/scenario/harness.py:40` is `qwen3-8b`.
- With `small`, every FakeAdapter script that ends in prose gets an omission re-ask (Task 7). The extra request pops a script item, so the run is errored or fails with an IndexError. The core tools also change every `tools.listed` and every request.
- `DirectPort` (`tests/conftest.py:148`, the only other `GovernedPort`) fails `isinstance(port, GovernedPort)` once `catalogue` (Task 4) and `aliases` (Task 5) join the Protocol.
- The plan says only "qwen3 test recordings change, and are regenerated".
- **Fix:**
  - Add a test profile (for example `tests` overriding `size_class: frontier`), or flip the shipped profiles in M6b. Arms can set `size_class` through overrides.
  - Add `DirectPort.catalogue`/`aliases` to Tasks 4 and 5.
  - Budget the fallout explicitly in Task 4 Step 4.

**F10. Sealing and split hygiene are not built, though M6b needs them.** (§11.6, D15, M6b step 1)
- M6a builds `split: dev | heldout` but none of the following:
  - `SEALED.json` (sha256 per heldout file), checked at load;
  - the run-once lock for final runs;
  - seed separation between dev and heldout;
  - a `check_runnable` rule for which experiments may touch `heldout`.
- As written, the M6b primary 2×2 runs 40 tasks, so it reads the 13 sealed tasks before overlay promotion (§7.5) and before the go/no-go, which defeats the seal.
- **Fix:**
  - Add to Task 14: `golden/SEALED.json` with a `GoldenError` on a mismatch.
  - Add to Task 15:
    - `prereg.split` ∈ {`dev`, `heldout`, `all`};
    - a refusal of `heldout` or `all` unless `experiment` ∈ {`go_no_go`, `overlay_promotion`};
    - a run-once lock per prereg id;
    - `seed_base` ranges that are disjoint by split.
  - **Owner question:** which M6b experiments may read heldout (see Owner questions).

**F11. The MDE is computed at the pilot's k, not the planned k.** (D15 prereg, M6b step 2)
- `sd_task_diff` from a k = 2 pilot is the per-task SD of 2-repeat means. At k = 5 it shrinks by the within-task part, so `mde_tasks(n, sd)` overstates the MDE.
- The 2×2 interaction (D − C) − (B − A) has about twice the variance of a main effect, so its MDE is larger. The prereg states one `mde` only.
- **Fix:**
  - Record the pilot's between-task and within-task variance (`pilot: {sd_between, sd_within, k}`), and compute `sd(k) = sqrt(sd_between² + sd_within²/k)` in `bench mde`.
  - State the MDE for the primary contrast and for the interaction separately.
  - Name the primary contrast in the prereg.

**F12. The step driver bypasses the budget between its model calls, and tokens penalise the NLT arms by construction.** (D8, Review Focus 5)
- `BudgetGate` runs only at `loop_tick`, once per step. A step makes up to 5 calls (category, selection, reason, pack, plus a re-ask), each with `max_tokens` up to the profile's.
- `tokens_used` adds the input tokens of every phase. With `token_budget: 400000`, arms C and D will exhaust tokens on tasks that A finishes, which is an artifact of accounting on a free local model.
- **Fix:**
  - The driver checks `state.exceeded(budgets)` before each extra phase call, and halts `budget:tokens` mid-step (`StepContext` gains `budgets`).
  - The prereg fixes the budgets per experiment so the token budget is not binding, or bench runs count output and thinking tokens only. Record the choice.
  - Add `test_budget_checked_between_phases`.

**F13. A failed phased step leaves no trace, so the next step's prompt is identical.** (D9, D11 rule a)
- Rule (a) renders a phased step only through its `tool.proposed`, and an assistant message with no call and no text is omitted. After a failed selection or argument parse, the next step's render is byte-identical. `seed` is the profile's fixed seed, so Ollama returns the same failure and the run halts `parse_failures` after 3 identical tries.
- Under `seeded_shuffle` the order changes per step, so the prompt differs. Arms with `fixed` order (or the arguments phase) get no variation. That confounds the format comparison.
- **Fix:** render a fixed harness line for a step whose final parse failed ("Gavel: your answer could not be read as {format}."), logged in `context.rendered.included`, or derive the request seed from `order_seed`. Add an arm C test where a failed parse changes the next request.

**F14. A searched tool can be dropped by the k cap and never gets its closure.** (D7, §7.2)
- "`search_added` … count toward `exposure_k` after the category groups" means a tool the model found by `search_tools` is dropped when the categories fill k. The escape hatch then silently fails, and in an NLT arm the model cannot select a tool it just found.
- D7 does not apply dependency closure to a searched mutating tool, though §7.2 says exposing a mutating tool exposes its closure.
- **Fix:**
  - `search_added` groups (tool plus closure) are exempt from k, or k reserves room for them (state which).
  - Log `search_dropped` if any is ever cut.
  - Add tests for both.

**F15. Describe-don't-echo moves server text into a user-role message.** (D11 rule b, Task 12)
- "Gavel: your X call failed: {the tool.result text}" places server-supplied text in a `user` turn, where a small model reads it as instruction. That raises the injection surface §10.2 guards (taint is M8).
- **Fix:**
  - Quote the server text as data, for example `failed; the server said: "<text>"` with a JSON-escaped string.
  - Apply `shown_ascii` or a bidi and control-character escape.
  - Cap the length at the spill limit.
  - Add a test with an embedded "ignore previous instructions" line and a bidi override.

**F16. Bench runs are not independent, and `BenchApprovalPort` cannot tell its reasons apart.** (D15, Task 15)
- Runs go to `runs/study/<prereg id>/`, so they share `<runs_dir>/ledger.sqlite`. D19 inherits a dead owner's open entries when the server fingerprint matches, and the same task and seed recur across arms with the same WinSim fingerprint. One crashed or unknown run therefore makes the next run escalate, which BenchApprovalPort rejects, so the next run halts.
  - **Fix:** one runs_dir (and ledger) per run, or a ledger path per run.
- `ApprovalCard.reasons` are free strings ("destructive tool"), so "reasons all come from `approval_gate`/`policy_gate`" is not decidable from a card.
  - **Fix:**
    - Give BenchApprovalPort an exact allowlist of reason strings (and prefixes it rejects: `pick_target:`, `clarify:`, `host_error:`, `semantic_transform:`).
    - Have it refuse to construct unless every configured server is `winsim`.

### Minor

**F17. Line-budget arithmetic.**
- `model_path.py` after Task 1 is 247 − 36 (the two methods) − 1 (`artifact_tools` import) − 3 (the `views`, `artifacts` and `approval_port` attributes) = **207**, not ≤ 205. Task 1 Step 3 would fail on a pure move. Set it to ≤ 207 and Task 4 to ≤ 209 (still far under 260).
- `executor.py` is 527, not 528.
- `dispatch.py`'s effective cap is **600**, from `tests/unit/test_limits.py:21` and `tests/nobypass/test_read_only_host.py:554`, not 650. It is untouched, but the table should say so.

**F18. The selection parser and its test disagree.** D9 anchors `^\s*([A-Za-z0-9_\-]+)\s*:\s*(YES|NO)\b` at the start of a line, but Task 7 expects `"I'd say services_get: yes because"` to be `recovered`. Keep the anchor (a looser parse is an attack surface) and change the test to expect `failed`. Also define "fenced plus bare": a bare object is one outside every fence, otherwise the fenced object counts twice.

**F19. `_with_artifacts` raises when the core tools are on and the artifacts are off.** Its check `on != (registry.impls["gavel"] == "local")` (`model_path.py:191`) fails for `core=True, artifacts=False`. Generalise it to "the registry's `gavel` tools equal the served set".

**F20. An ArgValidate built with `executor=None` must fail closed.** Built that way, it should raise (so `host_error` applies, then fail closed by risk) when a manifest declares `inventory`, never skip the repair. `ENFORCERS` counts the field enforced by `arg_validate` alone.

**F21. Machine-supplied candidate names.**
- In the `unknown_target` model message they pass `shown_ascii`, as TargetResolve's do (M4b-1 F32).
- In the numbered pick list they pass `escape_text`.
- A repaired read should leave a render note ("Gavel read 'Spooler' for 'SpoolerX'"), so the model does not carry the typo into a write.

**F22. Thinking tokens.**
- Ollama's `eval_count` already includes thinking. Do not add `usage.thinking` to `tokens_used` again, and log `output` as `eval_count − thinking estimate` (§7.3 asks for the counts separately).
- A thinking phase's `max_tokens` should be `think_budget.<phase>` plus answer room, not `think_budget` alone. Otherwise a capped phase has no room to answer by construction.

**F23. `run_once` belongs outside `gavel/cli/`.** Put it in `gavel/study/assemble.py` or `gavel/core`-free wiring, so `gavel.study` does not import `gavel.cli`.

**F24. STFR has no `tests/test_stats.py`.** Its stats tests live in `test_9b.py` and `test_grade.py`. Name what Task 14 copies, or write new tests. `stats.py` draws from `random.Random(seed)`: that is fine for reporting, but say that the Global Constraint "no PRNG" is about replay only.

**F25. `completeness_sweep` re-derives exposure from today's manifests.** It must refuse a run whose `manifest_bundle_hash` differs from the current registry, since categories and closures are not logged per tool.

**F26. Spec amendments missing from the table:**
- §7.7's "every task is scored on the final WinSim state" versus D16's first-proposal scoring for `call` tasks;
- §7.5's "unit" lint check (dropped silently);
- §7.6 step 1's "path normalisation" (services only in M6);
- §7.6 step 2's task paths and process names (deferred).

**F27. The canary categories must be real.** `system_optimize` implies a category `system`, which is not one of the eight in §5.2. Use `diagnostics` or `services`.

**F28. Aliases should not collide with definition names.** Also refuse, at startup, an alias equal to any server definition name, a manifest-less one included (`system_health`, `services_restart`).

**F29. Task size.**
- Split Task 7 into:
  - 7a: the driver skeleton, arms A and B, and the v4 refusal;
  - 7b: arms C and D, with render rule (a);
  - 7c: omission and re-ask.
- Split Task 15's `run_once` extraction into its own task, with the "behaviour unchanged" proof.
- Name `tests/replay/fixtures/conformance_loop_run` in Task 7: it is the one committed recording.

**F30. Small items.**
- Order the terminal check after `port.halted` and the parse streak.
- `siblings.wrong_tool(..., catalogue: Mapping[str, dict])` reuses the name "catalogue" for a different type; rename it.
- The card's "Agent says" will show phase text such as `services_stop: YES`.
- The v4 refusal text names "v3" even for older recordings; say `render policy {x} (before M6)`.

## The planner's resolutions

The plan file has no numbered list of 13 gaps. Its "Spec amendments" table has 15 rows, and I judged each.

| Row | Verdict |
|---|---|
| §7.1: names kept; masking in M7, `price` in M5; `topk` refused; format and provider rules; overrides recorded | Sound, with F8 (`thinking` null on a small Ollama profile) |
| §7.4: schema and think mapping; estimated thinking tokens | Sound, with F22 |
| §9.4, §7.2: `finish`/`escalate` local, small only; `escalated:model`; the search algorithm | Sound. `finish` goes through `port.output`, so LedgerGate's output check still applies; `escalate` halts and seals the ledger report. Plus F9 and F19 |
| §5.2: closure rules and the shipped closures | Sound. Members must be visible reads of the same server, and the catalogue drops invisible ones, so closure cannot expose a hidden tool |
| §7.2: grouping, k, category parse, core order, search additions, seed | Sound, except the search additions (F14) |
| §7.3, §8.1: `phase: category`, `part`, re-ask, render rule (a) | Sound, with F6 and F13 |
| §7.3: `PACK_MAX_TOKENS`, thinking per phase, cap handling, inclusion rule | Sound, with F22 |
| §7.3: two candidates is `failed` | Sound, with F18 |
| §4.5, §4.6, §7.6: fail closed by risk; findings; `terminal_not_alone`; wrong tool only on schema failure; two checks deferred | Sound in intent. F5 and F7 must be fixed. The deferrals of the diagnose session and of goal-missing are right for v1 |
| §4.6, §5.2, §7.6: inventory through the executor; the `inventory` field; thresholds; two prompts; services only | The direction is right: probes stay harness-only and are logged, and write targets are never transformed. As specified it does not work (F2) and is not deterministic (F4) |
| §8.1, §7.6: describe text | Sound, with F15 |
| §5.2, §7.5: Overlay shape; the `Privilege:` line; `returns` against recorded results; alias refusals | Sound. Aliases map to canonical names before `tool.proposed`, so ManifestGate, ToolPin, the floor, dedupe and the card see canonical names. Plus F3b and F28 |
| §11.6, §11.7, §14: golden schema, metrics, `stats.py` in M6a, prereg refusals | Sound in shape. It needs F1 (scoring and catalogue), F10 (sealing) and F11 (MDE at k) |
| §7.7: qualify defaults, `rotate:<n>`, canaries | Sound, with F3c, F26 and F27 |
| §14, §16: the M6a/M6b split; troubleshooting notes move to M7 | Sound |

## Owner questions

1. **Split:** agree (binding).
2. **Golden set 18/16/6, 27/13, k = 5/8:** agree (binding). It is only feasible with F1 resolved.
3. **Models:** agree.
4. **Local Ollama only:** agree (binding). See F12 for token budgets.
5. **`finish`/`escalate` for small profiles only:** agree. The frontier path is unchanged and `test_frontier_registry_has_no_core_tools` pins it.
6. **Syntactic coercion on write tools:** agree.
   - Coercion touches only `boolean`, `integer` and `number` fields (`arg_validate.py:62-68`), never a string target. It rejects malformed, non-finite and out-of-range numbers.
   - The token binds the coerced `args_hash`, and PolicyGate sees the coerced value (so `force: "true"` still escalates "stops dependents").
   - The semantic carve-out is sound.
7. **BenchApprovalPort:** agree, with F16's reason allowlist.
8. **Fan-out not in M6:** agree.
9. **Troubleshooting notes in M7:** agree.
10. **Prompt text reviewed with the prereg, and hashed:** agree. Also hash the phase request structure: where the phase prompt sits (system or trailing user message), and which tools each phase carries. D8 leaves that to the implementer, and it is as much a bench factor as the words.

Four questions should be added:
- **A. WinSim catalogue (F1):** (a) WinSim serves the full model-visible WAM catalogue from the pinned real definitions, with fixture reads (recommended); or (b) `call` tasks run on read-only real WAM.
- **B. Heldout use in M6b (F10):** do the primary 2×2 and the nested experiment run on the 27 dev tasks only, leaving the 13 sealed tasks for the go/no-go and overlay promotion? (Recommended. It also shrinks the nested grid that Owner question 4 already proposes cutting.)
- **C. When the shipped qwen3 profiles become `small` (F9):** in M6a Task 4 with a test profile for the old suite, or in M6b.
- **D. Clarification for guarded arguments (F2):** accept that the structural floor's refusal stands for an absent guarded argument (amend §7.6 step 5), or let clarification run ahead of the floor.

## Cut or split

M6a at 17 tasks is large but coherent. Recommendation:
- Add one task after Task 6, **"WinSim catalogue mode"** (F1, option a).
- Split Task 7 into three and Task 15 into two (F29).

The risk concentrates in Tasks 10–11 (F2, F4, F5). Review them as a pair before execution. Tasks 1–6 do not depend on F1 and can start after F9's test-profile decision and the F17 numbers.

## Verdict

**Ready after fixes.** The fixes:
- F1, F2 and F3 (Critical) must be fixed in the plan text before execution; F1 needs owner question A answered.
- F4–F16 (Important) should be folded into their tasks before those tasks start.
