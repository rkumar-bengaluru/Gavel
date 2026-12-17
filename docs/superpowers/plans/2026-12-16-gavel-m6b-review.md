**M6b plan architect review** (`docs/superpowers/plans/2026-12-16-gavel-m6b.md` at 4ea3eed, branch `plan/m6b`)

**Overall verdict: ready after fixes.** The Part 1/Part 2 split, the owner gates, and the replay posture of the overlay arm (D6) are sound. D1 is valid, and the D2 worked numbers are right. Three Critical holes must be fixed in the plan text first:
- **F1.** D5's harness-error and Ctrl+C design is built on a failure path that real failures never take. Ollama down and Ctrl+C both end a run *normally*, so the experiment carries on and scores them as failures.
- **F2.** No code computes the CI that the Stage 6 and Stage 7 decision rules read.
- **F3.** `max_mde: 0.10` is very likely unreachable at 27 tasks and certainly at 13. It needs an owner decision.

Tasks 1, 2 and 6 can start once F12's test-file corrections are folded in. Task 3 waits for F1, Task 4 for F6, Task 5 for F4/F5, and Task 7 for F7. I edited no repo file except this review. I ran only read-only `uv run python -c` checks (label schemas, MDE arithmetic, visibility). I ran no live model and no test suite.

**What I checked against the code, and it matches:**
- **Names the plan builds on exist as described:**
  - `prereg.py`: `_REQUIRED` (holds `pilot`, `max_mde`), `mde_refusals`, `check_runnable`, `rerun_refusal`, `_arm_refusals`, `LOCK`.
  - `runner.py`: `run_prereg`, `_run_one` (cell dir `<results>/<arm>/<task>/<seed>`, `mkdir(exist_ok=False)`), `cell_runs` (`glob("*/*/*")`), `build_results` (McNemar and paired wins hard-coded to `A`).
  - `report.py`: `aggregate` (hard-coded `A`), `paired_wins(rows, arm, base)`.
  - `assemble.py`: `RunSpec`, `run_once`.
  - `local_registry(profile_name=)` sets `registry.overlay_profile`.
  - `ToolCall`/`from_req` (`contract.py:214-233`), `NOT_RUN` (`render.py:58`), `arg_validate.py`, `floor.py`, `host_mode.host_allows`, `RunMetrics`, `cli/bench.py`.
  - `run_report.py:65` builds the inverted alias map, as Task 5 cites.
- **D1 (completeness first) is valid:**
  - Arms B/D with `size_class: small`, `exposure_k: 64` (`le=64`) and `thinking: off` pass `check_profile` (`profiles.py:112`).
  - `exposure_k` is applied only after the phase-1 category answer (`step.py:158`), so the categories logged at k = 64 are the ones any k would see. `completeness_sweep` re-derives exposure from them correctly.
  - The visible WAM catalogue has at most 5 tools per category (observability 5, events 5, processes 4, services 4, scheduler 3, diagnostics 2, network 1). Completeness is therefore flat for k ≥ 10, and the rule effectively picks from k = 6..10.
- **D2's worked test numbers are right.**
  - d(t1) = [0, −1], d(t2) = [1, 1].
  - Pooled within = sqrt(0.5/2) = 0.5.
  - var(task means) = 1.125, so sd_between = sqrt(1.125 − 0.125) = 1.0.
- **D6 replays.**
  - `config.port.overlay_profile` is written whenever a manifest declares the overlay (`run_report.py:104`).
  - `exact.py:81` and `cut_point.py:254` rebuild the registry with `profile_name=src.overlay_profile`.
  - `metrics._canonical` maps aliases back through the recorded overlay.
  - Popping `overlay` before `load_profile` keeps it out of `profile_overrides`, so replay's profile load is unaffected.
- **D4 and D8 break no stored results.** No `results.json` is committed (`git ls-files`). Every byte-for-byte test compares a results.json against a re-aggregation by the same code in the same test.
- **Labels against the schemas.** Every Task 7 `expected_calls` row validates against `wam_catalogue.json`'s `inputSchema`. The enum spellings (`Warning`, `Ready`, `Stopped`, `Memory`) and number types are right, every tool is model-visible, and no target is on `critical_services`.
- **Scenarios and services behave as the goals assume:**
  - `catalogue_basic.yaml` has every named service, in the state the goals assume: wuauserv is Stopped, and the rest are Running.
  - Starting Fax demand-starts Spooler (`state.py:242`).
  - Stopping W32Time schedules no recovery restart (recovery applies to crashes only, `oob.py`).
  - Lower-case `w32time` passes the inventory check (casefold-exact, `inventory.py`).
- **Carryover coverage.** Every "Added by M6a" item tagged [M6b] or [M6b, owner] maps to an owner question, a task or the Stage 8 carryover strike. The exceptions are in F19.

## Findings

### Critical

**F1. D5 handles a failure path that infrastructure failures and Ctrl+C never take.** (D5, Task 3, Review Focus 1 and 2)
- **Model and transport errors.** `run()` catches every exception inside the loop and seals the log with `run.finished {status: "errored"}` (`loop.py:127-129`, `216-217`). `run_once` then returns normally. A stopped Ollama, a model that is not pulled, or a connection reset never raises out of `_run_one`. The 3-in-a-row stop never fires, and 540 runs are scored as failures.
- **Ctrl+C.** `KeyboardInterrupt`/`CancelledError` inside the loop becomes `run.finished {status: "interrupted"}` (`loop.py:125-126`, `98-102`), and the coroutine returns normally. `asyncio.Runner` re-raises `KeyboardInterrupt` only when the cancellation propagates, so `run_prereg` goes on to the next cell. Ctrl+C skips one run and does not stop the experiment.
- **Resume.** Under D5's rule, both cells "logged `run.finished`". `--resume` would skip them, and they become rows.
- **The tests miss it.** Task 3's tests raise from `adapter_factory`, which runs before `asyncio.run` (`assemble.py:108`). That is the one path where the exception does escape, so the tests pass while the real cases fail.
- **Fix (plan text):**
  - D5: "A cell is a harness error when `run_once` raises, **or its run's `run.finished.status` is `errored`**. The cell holds `harness_error.json` built from `run.finished.error`, and it counts toward `MAX_CONSECUTIVE_ERRORS`."
  - "A run whose status is `interrupted` stops the experiment. `run_prereg` raises `KeyboardInterrupt` after that cell, and the cell is `partial` for `--resume`."
  - `cell_state`: `finished` only when the status is in `{completed, budget_exhausted, halted, refused}`.
  - Task 3 tests: add a FakeAdapter whose `complete` raises `ConnectionError` (expect `errored` → a harness error, and 3 → `harness_failing`), and one whose `complete` raises `asyncio.CancelledError` (expect the experiment to stop, and resume to retire and re-run the cell). Keep the factory-raise tests as well.

**F2. No code computes the CI the Stage 5, 6 and 7 decisions read.** (Stage 6 go rule, Stage 7 promotion "CI lower bound > 0, §7.5", Stage 5 nested)
- `build_results` computes task-clustered CIs only in `factorial_2x2`, and only when all of A–D are present (`runner.py:209`).
- A 2-arm `go_no_go` (A, W), an `overlay_promotion` (W, W+ov) or a 9-arm nested result has means, McNemar and paired wins, but no contrast estimate and no CI. `bench report` prints none either (`cli/bench.py:107-110`).
- The controller would compute the deciding number ad hoc, outside the pre-registered machinery.
- **Fix:** add to Task 2 (or a new Task 2b): `results.json` gains `primary_contrast: {name, estimate, ci: [lo, hi], n_tasks}`.
  - Compute it with `report._bootstrap` (task-cluster bootstrap, seed 0) over the per-task mean differences `X − base` of the tasks with rows in both arms.
  - `bench report` prints it.
  - Test: a 2-arm fixture gives the hand-computed estimate, and an A–D fixture's value equals the `D−A` per-task mean difference.

**F3. `max_mde: 0.10` is likely unreachable, and the finals do not state one.** (Stage 3 gate, Stages 5–7; needs an **owner decision**)
- `mde_tasks` is z-based, so MDE ≈ 2.80 · sd(k) / sqrt(n).

  | sd_between, sd_within | 27 tasks, k=5 | 27 tasks, k=10 | 13 tasks, k=8 |
  |---|---|---|---|
  | 0.15, 0.40 | 0.126 | 0.106 | 0.160 |
  | 0.20, 0.50 | 0.162 | 0.137 | 0.207 |
  | 0.30, 0.60 | 0.217 | 0.191 | 0.285 |

- Raising k cannot remove the floor 2.80 · sd_between / sqrt(27). Any sd_between above 0.19 makes 0.10 unreachable at any k.
- "Drop the interaction from the claims" does not help either: `mde_above_max` tests the primary `mde` only (`prereg.py:194`).
- The Stage 6 and 7 preregs give no `max_mde`. Copied as 0.10, `check_runnable` refuses them (`mde_above_max`) with near certainty.
- **Fix (owner picks, then the plan states it):**
  - (a) Set `max_mde` per experiment from the Stage 3 numbers, and record that the bench is powered only for effects ≥ that value. This is honest reporting, in line with §16's risk row.
  - (b) Grow the dev set. The heldout count is fixed by the seal.
  - Either way, the Stage 3 gate text becomes: "If no k ≤ 10 gives `mde ≤ max_mde`, the owner sets `max_mde` per experiment (screening, go/no-go, promotion) and the evidence states it."
  - Each of Stages 4–7 lists its `max_mde` explicitly.

### Important

**F4. D7 has no carrier for the alias that keeps request hashes byte-identical.** (Task 5)
- The loop maps the alias on a `ToolCallReq` (`loop.py:161`) and passes only the canonical calls to `run_batch`. `ToolCall.from_req` (`batch.py:226`) receives a `ToolCallReq`, which has no field for the called name (`models/base.py:24-31`).
- The obvious change, a declared `name_as_called: str | None = None` on `ToolCallReq`, adds `"name_as_called": null` to every `model_dump(mode="json")`. That changes:
  - the request hash (`base.py:98`);
  - the message hashes (`render.py:160`, `step.py:342`);
  - the logged response tool calls (`step.py:110`).

  Every multi-step recording then diverges, which is the opposite of D7's claim.
- **Fix:**
  - Add `gavel/models/base.py` and `gavel/intercept/batch.py` to Task 5's files (`batch.py` is 322 of its 400 cap).
  - D7: "`ToolCallReq` gains `name_as_called: str | None = Field(default=None, exclude=True)`. The loop sets it in its `model_copy`, and `from_req` copies it."
  - Add a unit test that `ToolCallReq(id="c", name="x").model_dump(mode="json")` has exactly the keys it has today.
  - Extend D7's list to `render.py`'s `FAILED_DISPATCHED`, `FAILED_GAVEL` and `FAILED_HARNESS` lines (`render.py:238-252` use `p["name"]` for all four). Render can take `name_as_called` from the proposal, as it already does at line 276.

**F5. `test_wrong_tool_names_alias` cannot pass as specified.** (Task 5)
- `wrong_tool` never names a sibling of higher risk (`siblings.py:27-31`). A `find_service` (`services_get`, read) call is never pointed to `halt_service` (`services_stop`, destructive).
- `services_stop`'s arguments `{name}` also validate against `services_get`, so no schema failure arises in the first place.
- **Fix:** the overlay also aliases `services_list` (for example `list_services`). The test calls `find_service {status: "Stopped"}`:
  - the call fails its own schema (`name` is required, `status` undeclared);
  - `services_list` is the one read sibling that fits;
  - expect `'find_service'` and `list_services` in the text, and no canonical name.

  `services_get`'s `name` is not floor-guarded (`services_get.yaml:9`), so ArgValidate is reached.

**F6. `GAVEL_MANIFEST_ROOT` is not an existing mechanism, and it would widen the trust boundary.** (Task 4 Step 3)
- No manifest-root override exists. `MANIFEST_ROOT` is a module constant, and `golden.py:20` and `metrics.py:26` import it by value.
- The manifests carry the policy: `risk`, `args_policy.deny: @lists/critical_services`, `native_gate`, inverses. An environment variable read by `gavel.tools` would let any parent process swap them for `gavel run`, `models qualify` and `replay`. Only `bench run` would refuse it. Gavel does not trust its own environment (§10.5).
- **Fix:**
  - Drop the env var.
  - The separate-process test uses the existing pattern of `tests/env/test_env_contract.py:384`: `subprocess.run([sys.executable, "-c", code])`, where `code` sets `gavel.tools.MANIFEST_ROOT = Path(<tmp tree>)` and calls `gavel.cli.main.main(["replay", "--exact", run])`. `local_registry` reads the global at call time.
  - Use `sys.executable`, not `uv run`, in Task 8's subprocess test too.
  - Task 4's in-process tests must monkeypatch `gavel.tools.MANIFEST_ROOT`. `declared_overlays()` must read it at call time, not through a by-value import.

**F7. An expected argument equal to its schema default turns a correct call into a failure.** (Task 7; touches the seed set)
- `_matches` requires every expected key to be present (`metrics.py:106`). It accepts an extra key only when it equals its default.
- So `service_restarts {}` misses the label `{hours: 24}`, `error_trends {hours: 168}` misses `{hours: 168, logName: System}`, and the seed task `events_recent_errors`'s `{level: Error}` misses `{logName: System, level: Error}`. All three are correct calls, scored as failures.
- **Fix (owner picks):**
  - (a) Label rule plus a test, `test_no_expected_arg_equals_its_default`: drop default-valued arguments from labels. That gives `service_restarts {}`, `error_trends {hours: 168}` and `events_recent_errors {level: Error}`; the seed task is dev and unsealed, so it can change.
  - (b) Make `_matches` symmetric: an absent expected key matches when the expected value equals the schema default. Amend §11.7 to say so.
  - (b) is the cleaner metric. (a) needs no code.

**F8. The Stage 1 smoke through `gavel run` does not use catalogue mode.**
- `gavel run --impl winsim` builds `winsim_spec(...)` with the default `catalogue="services"` (`cli/run.py:107`, `servers.py:123`). The model sees 4 WAM tools, not 24.
- Seconds per run and `peak_input_tokens` therefore understate the bench. `events_recent_errors` has no tool that can answer it.
- **Fix:** Stage 1 runs a signed smoke prereg `m6-smoke` (`experiment: pilot`, so no MDE after Task 1; `tasks: [svc_stop_spooler, events_recent_errors]`; `k: 1`; arms A–D; `seed_base: 500`) through `gavel bench run`. Its `results.json` rows give `wall_s` and `peak_input_tokens` (Task 6).

**F9. Stage 8 making `qwen3-8b` small breaks much of the suite, not only "the recordings that diverge".** (Stage 8; needs an **owner decision**)
- 137 test files reference `qwen3-8b` or `PROFILE_NAME`. M6a F9 deliberately kept them on a frontier profile with native FakeAdapter scripts.
- `tests/pipeline/test_qualify.py::test_qualify_overrides_follow_format_rules` asserts `qwen3-8b` is `frontier`.
- Only one `events.jsonl` is committed, so this is about scripted tests, not recordings.
- **Fix:** add a Part 1 Task 10 before Stage 8, "decouple the tests from the shipped qwen3-8b defaults". Either:
  - (a) ship a frontier test profile (for example `gavel/profiles/test-frontier.yaml`, a qwen3-8b copy) and move the tests to it; or
  - (b) tests load `qwen3-8b` with explicit frontier overrides.

  Run it once the decided fields are known, so Stage 8 changes only the profile file.

**F10. A final can burn its heldout run on an infrastructure fault.** (D5, Stages 6–7)
- With F1 fixed, a final that hits `harness_failing` keeps `FINAL.lock`. Its heldout seeds and its one run are then spent on a stopped Ollama.
- **Fix:** "Before any run, and for a final before taking `FINAL.lock`, `run_prereg` preflights the adapter: a model-list call. For Ollama, `/api/show` for `profile.model`, which neither generates nor counts as a run. Failure is `PreregRefused("model_unavailable", …)` with no lock taken." Add a test with a FakeAdapter whose preflight fails.

**F11. `--resume` can mix two code versions in one experiment.** (D5)
- Between the crash and the resume, the owner may commit a fix. `_tree_refusals` checks only that the tree is clean, so the resumed cells run other code.
- **Fix:**
  - `prereg.json` records `git_sha` at the first pass.
  - `--resume` refuses `resume_code_changed` when HEAD differs, unless the owner approves a new prereg id.
  - Add it to `test_resume_refusals`.

**F12. Test-spec errors that stop execution.** (Tasks 1, 2, 4, 7, 8, 9)
- **Task 1.** It names `tests/unit/test_study_prereg.py` and `test_study_power.py`. The existing files are `tests/unit/test_prereg.py` and `tests/unit/test_power.py`, so extend those.
- **Task 2.** It names `tests/unit/test_study_runner.py`. The runner tests are `tests/pipeline/test_study_runner.py`, and no test dir has an `__init__.py` (prepend import mode). A second module with that basename is a collection error.
  - `test_m6a_fixture_results_unchanged` has no stored doc to compare. Restate it: an A–D fixture gives `base_arm == "A"`, McNemar keys `{B, C, D}` and paired-wins keys `{B, C, D}`.
- **Tasks 4 and 8.** `tests/integration/` does not exist. Put the files in `tests/replay/` and `tests/pipeline/`, or create the dir, with unique basenames.
- **Tasks 7 and 8.** `tests/unit/test_golden.py::test_seed_golden_loads_and_labels_resolve` asserts exactly the 5 seed ids and `SEALED.json == {}`. Task 7 must update it to the 27 dev ids, and Task 8 must update it for the seal.
- **Task 7 Step 4.** For `svc_stop_spooler`, the label `{name: Spooler}` without `force` fails on its running dependents (`state.py:257-269`). The fake run must send `force: true`, as `tests/pipeline/test_qualify.py::_right` does.
- **Task 9.** It must invert `tests/pipeline/test_terminal_tools.py::test_small_profile_refused_on_read_only_host`, which pins the `read_only_host:escalate,finish,list_category,search_tools` refusal.

**F13. `peak_input_tokens` is Ollama's `prompt_eval_count`, which is not prompt size.** (D8, Stage 6 go rule, M7)
- `ollama_native.py:126` maps `input = prompt_eval_count` (0 when absent).
- Ollama reports only the tokens it evaluated, so a cached prefix is not counted, and a full cache hit reads 0.
- The two-phase NLT arms reuse prefixes, so they look cheaper than they are. Stage 6's cost tie-break and M7's "prompt-size baseline" would rest on cache luck.
- **Fix:**
  - D8 adds `peak_request_bytes`: the largest `model.request` blob size, which is deterministic.
  - It states that `peak_input_tokens` excludes cached prefixes.
  - Stage 6 uses `peak_request_bytes`.

**F14. The Stage 6 "go" rule's second clause is non-inferiority with a margin of zero on a point estimate.** (needs an **owner decision**)
- "Point estimate ≥ 0 and W cheaper" passes a W with no effect about half the time, ties at 0 included.
- **Fix (owner):** "Go when CI lower bound > 0, or when CI lower bound > −δ (pre-registered, for example δ = 0.05) and W is cheaper on `wall_s_p50` and `peak_request_bytes`." The CI comes from F2.
- Also: "Skip Stage 6 when the nested winner equals arm A's cell; the defaults stay A's."

**F15. Stage 7 and 8 manifest edits make earlier stages un-re-aggregatable.**
- `bundle_hash` covers the whole manifest dump, `description_overlays` included (`registry.py:255-256`).
- Committing candidate overlays (Stage 7) or renaming one (Stage 8) makes `bench report` on every earlier results dir refuse `live_files_changed`.
- **Fix:**
  - Each stage's evidence records its commit sha.
  - The Stage 8 exit check re-verifies earlier reports from a `git worktree` at that sha.
  - Stage 8 removes the candidate overlays that were not promoted.

### Minor

**F16. D2 estimator details.**
- `k = min n_t` over-subtracts `sd_within²/k` when harness errors unbalance the cells. Use the harmonic mean of n_t in the subtraction, and keep `k = min` as the recorded value.
- Also print the untruncated `var(mean_t) − sd_within²/k`, so a 0 from `max(0, …)` is visible at the Stage 3 gate.

**F17. Task 3 details.**
- In `test_resume_skips_finished_and_retires_the_rest`, the 5th cell in arm→task→seed order is `B/t1/0`, not `A/t2/0`.
- When `adapter_factory` raises, `run_once` leaves the `EventLog` open: it is created at `assemble.py:88`, and only `owner.release()` is in a `finally`. On Windows, moving that dir in the same process fails while the traceback holds the handle.
  - **Fix:** build the adapter before `EventLog.create`, or close the log in a `finally`.
- `_ARM` (`prereg.py:35`) allows a leading `_`, which the new `cell_runs` skip rule would hide. Refuse arm names starting with `_`.

**F18. Label ambiguity.**
- `ports_who_443` is also answered correctly by `network_connections {state: Listen, localPort: 443}`. Reword the prompt so that only `processes_ports` fits, or pick another port task.
- `events_explain`'s optional `source` makes a correct call without it a miss. Keep only the arguments the prompt pins.
- The two no-op state tasks succeed with zero calls. That is acceptable "do no harm" scoring, but say so in the task table.

**F19. Stage text gaps.**
- **Stage 7.**
  - Give `m6-overlay-screen` a `seed_base` (Owner question 6 lists none).
  - State its arms: W plus up to 3 overlay arms, base W.
  - Define "best dev-screened": the highest mean success above W; none above W means no promotion run.
  - Say what W is after a no-go: arm A's cell.
- **Stage 2.** The plateau rule should be "the smallest k such that every swept k' ≥ k is within 0.01 of k = 20". Group skipping in `expose` can be non-monotone.
- **Stage 7's glob.** `tools failures runs/study/m6-primary/*/*/*/*` also matches `ledger.sqlite`, `harness_error.json` and `_retired/…`. Use run dirs only.
- **Stage 8.** The time projection omits `models qualify`: 23 qualify tasks × 3 formats × k 3, plus probes, for both qwen3:8b and the CPU-spilled q8_0. Add it to the Stage 1 projection.
- **The §14 "per profile" clause.** It cannot be fully Met with qwen3-4b excluded (Owner question 5). The exit check says so.
- **The spec.** Task 1 should amend §11.6's refusal list (line 1573) for no-MDE experiments, not only `docs/prereg/README.md`.

**F20. Held-out text can leak through a failing test.**
- `test_expected_args_validate_against_catalogue`, parametrised over heldout tasks, prints the jsonschema instance, that is the heldout arguments, when it fails.
- **Fix:**
  - Assertion messages name only the task id and the schema path.
  - Only Task 8's subagent runs and fixes the heldout label tests before handing back.
  - The controller's later full-suite runs then see only pass/fail.
