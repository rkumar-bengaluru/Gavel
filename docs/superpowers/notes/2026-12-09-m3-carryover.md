# M3 carryover from the M0–M2 build (2026-12-09)

Items the M0–M2 reviews found and deliberately deferred. Each says when it must land.

Marks (added by the M3a plan, `docs/superpowers/plans/2026-12-10-gavel-m3a.md`): **[M3a Tn]** means task n of that plan closes the item, and **[M3b]**, **[M3c]**, **[M5]** or **[M8]** means it moves to that milestone. M3a's last task strikes the items it closed (~~struck~~ = closed in M3a; Task 15 struck them).

M3b (`docs/superpowers/plans/2026-12-10-gavel-m3b.md`, "Carryover mapping"): **[M3b Tn]** means task n of the M3b plan closed the item; M3b Task 16 struck them. An item still open carries the milestone it moves to (**[M3c]**, **[M4]**, **[M5]**, **[M8]**).

M3c (`docs/superpowers/plans/2026-12-12-gavel-m3c.md`): **[M3c Tn]** means task n of the M3c plan closed the item; Task 10 struck them. No **[M3c]** item remains open. See "Added by M3c" for what M3c moved on.

M4a (`docs/superpowers/plans/2026-12-12-gavel-m4a.md`, "Carryover mapping"): M4 was split into M4a (no VM) and M4b (the VM; it waits for the owner's VM platform pick). **[M4a Tn]** means task n of the M4a plan closed the item; Task 16 struck them. **[M4b]** means the item moves to M4b. No **[M4]** item remains open. See "Added by M4a" for what M4a found and moved on.

## Must land before a named point

| Item | Must land before |
|---|---|
| ~~**History is writable (I6).** Interceptors get the writable `EventLog` as `ctx.history` (`intercept/pipeline.py`), but spec §4.3 says it is a read-only view. Pass a `Sequence[Event]` plus `blobs.get`. Give `ReplayWrap` a narrow re-record callback through `Pipeline.append`, so observers see it.~~ | Any non-built-in interceptor is loaded (M3). **[M3a T1]** |
| **Cached runs look live (I7).** A `--cache` run is indistinguishable from a live run. Record the cache in the fingerprint and have replay read it back. Mark hits on `model.response`. Decide whether hits count toward the token budget. | The M5 bench. **[M5]** |
| ~~**`log show` hides and passes through too much.** It drops nested payloads (args and targets are invisible), and it does not escape control characters or ANSI codes.~~ | M3, when real targets and untrusted tool output appear (spec §3.7). **[M3a T4]** |
| ~~**`_dumps` and deep results.** `_dumps` now catches `RecursionError`. Keep it hardened for attacker-shaped MCP JSON.~~ | M3 MCP transport. **[M3a T7, T11]** |
| ~~**Shadow-mode wraps run fully.** They can Substitute and skip the tool. Decide their semantics.~~ | The M3 required wraps (Snapshot, SettleVerify, Rollback). **[M3a T5]** |
| ~~**Fingerprint semantics.** Decide which fields are environment, ignored by replay (`os_build`, `python_version`), and which are config, compared. Until then, cross-machine replay always reports DIFFERENT.~~ | M3 cut-point replay. **[M3a T3]** |
| **Budgets unenforced in bench mode.** With a lifecycle port and a shadow BudgetGate, bench runs have no budget enforcement. Keep a loop-side hard ceiling. | M5. **[M5]** |

## M3 design items

- ~~**Double prompt on a destructive semantic transform.** Approving it prompts twice, and the first token is logged unused. Reuse the token when the re-chain escalates only for reasons already on the approved card.~~ **[M3b T14]**
- ~~**Re-prompt after approval.** A non-semantic transform after approval gives a Deny `approval_mismatch` rather than a new prompt. Consider re-prompting.~~ **[M3b T14]** (decided: no re-prompt, D19)
- ~~**Floor refusal text.** "Tool 'x' is not available." omits the list of available tools that ManifestGate gives. Use the same message, visible tools only. **[M3a T8]**~~
- **Ctrl+C at an approval prompt** may hang up to 300 s on the non-daemon `to_thread(input)`. Unverified; check in a real console. **[M3b T14] still pending (owner)**: the real-console check has not been reported at M3c close. The fix landed in Task 14; the check is the owner's, see "M3b evidence" in the M3b plan.
- ~~**Gate timeouts are timing-dependent.** Record them as boundaries or declare them non-replayable, as was done for `budget:wall`.~~ **[M3c T7]** (C9: recorded as replay boundaries)
- ~~**A raising wrap** gives only error text: no `decision.made` Deny and no traceback blob. In `wrap_model` it errors the run. **[M3a T5]**~~
- **Envelope gaps:**
  - ~~`tool.dispatched` lacks `intent_key`;~~ **[M3b T12a]**
  - ~~`tool.result.parent_seq` points at `tool.proposed`, not `tool.dispatched`; **[M3a T7]**~~
  - ~~`tool.result` lacks `approval_id`. **[M3a T7]**~~
- ~~**Result-actor matching.** `Pipeline._result_actor` matches on (tool, args_hash). Switch to ticket_id once `intent_key` lets identical calls run in parallel. **[M3a T7]**~~
- ~~**Bytes after the seal.** A sealed log with bytes after `run.finished` and no trailing newline replays equal with a warning. Refuse it.~~ **[M3c T7]**
- ~~**Manifests in the fingerprint.** The fingerprint lacks the manifest bundle hash (§3.5). **[M3a T8]**~~
- ~~**Layering.** `core/loop.py` imports `intercept.contract` (Deny, Halt), a core→intercept inversion. **[M3a T2]**~~
- **Bundle and pins.**
  - ~~`check_bundle` matches by id only.~~ **[M3b T5]**
  - ~~ToolPin compares against a static dict; it must share the live `tools/list` view. **[M3a T8, T13]**~~
  - ~~Keys are tool names; use (server, name). **[M3a T8]**~~
- **Dispatch phase.**
  - ~~A dispatch-phase failure does not cancel later calls, for example a token expiring during a long barrier wait.~~ **[M3b T6]**
  - ~~Dedupe runs on pre-transform args.~~ **[M3b T6]**
  - ~~Refusal envelopes carry the forged ticket's step_id and approval_id.~~ **[M3b T6]**
  - ~~The `transport=` kwarg must not be used for the MCP session (§4.10). **[M3a T11]**~~
- **Replay.**
  - ~~Positional tool matching is fragile under async transports.~~ **Won't fix** (M3c C7). M3b Task 2b keys transport results by seq, which removed it for tools. Model responses stay positional, which is safe: a run's model calls are strictly sequential and `RecordedAdapter` checks every request against the recorded `context.rendered.request_hash`, so a misalignment is a named divergence.
  - ~~`ModelCacheWrap` ignores `mode`. **[M3a T5]**~~
  - ~~`loop_tick` decisions have `step_id=None`.~~ **[M3c T8]**
  - ~~Derive the required `extra_interceptors` from the recorded fingerprint.~~ **[M3c T7]**
- **Startup and shutdown.** ~~`aclose` on every exit path **[M3a T2]**. `KeyboardInterrupt` or `CancelledError` during startup/input leaves the log unsealed **[M3a T2, ruling R4]**.~~ ~~A shutdown failure overwrites the halt reason.~~ **[M3b T16]** (`run.finished` keeps status and reason and adds `shutdown_error`)
- **No-bypass checks are cooperative.** The AST check cannot see dynamic access (`vars()`, computed getattr); the runtime MAC layer covers it. The `run_batch` and ToolTransport-shape checks go by name. **[M8]**
- ~~**Size.** `intercept/pipeline.py` is about 650 lines. Split out `batch.py` when M3 touches it. **[M3a T6]**~~

## Recommendations from the final review

- ~~**One governed-run object.** Make "governed run" a single object, such as `run(task, pipeline=...)`, so a wiring error is impossible by construction. **[M3a T2]**~~
- ~~**`ToolResult` provenance.** Give it dispatched, substituted or harness-made, plus server, ticket seq and approval id. **[M3a T7]**~~
- **Hash chain without a key.** A log rewritten with valid hashes passes `log verify`; replay catches it. Consider signing the chain. **[M8]**

## Added by M3a for M3b (2026-12-10)

From the M3a reviews and the ledger (`.superpowers/sdd/2026-12-10-gavel-m3a/progress.md`). Each lands in M3b unless it says otherwise; "Open decisions for M3b" in the M3a plan lists the design questions. Marks as above (M3b Task 16).

- ~~**Wildcard targets of destructive service tools (safety).** WAM's blocklist checks only the literal name, so `services_stop {"name": "*"}` or `"ls*"` passes it and stops every match, lsass included (WinSim acts on all matches too, ruling R17). Gavel's gates must expand-or-deny wildcard targets for destructive service tools before `services_stop`/`services_start` become model-visible.~~ **[M3b T5]** (decision 5)
- ~~**Replay cut level (final review I1; decide before Snapshot, SettleVerify and Rollback land).** Any non-neutral wrap decision breaks exact replay: a shadow wrap's pass-through Allow, an enforce wrap's `host_error` Deny and a shadow `wrap_model` decision are logged inside the chain ReplayWrap cuts off, so replay omits them and diverges (`tests/replay/test_exact.py::test_shadow_wrap_run_replays_equal`, strict xfail). Either ReplayWrap re-records the recorded wrap `decision.made` events as boundary events, or replay is cut at the transport (`RecordedTransport` innermost). See the plan's open decision 1.~~ **[M3b T2b]** (decision 1: cut at the transport)
- ~~**Pin status is not in the structural floor (final review M11, open question).** A shadow ToolPin in bench mode lets a call to a tool whose definition changed dispatch. Decide whether pin status joins the floor, so no mode lets a changed definition through.~~ **[M3b T5]** (decision 6)
- ~~**Mid-run `tools.listed` is not visible to observers (final review M10).** It goes straight to the log, as the startup `tools.listed` does (consistent with startup); decide whether observers should see both.~~ **[M3b T1]** (both go through `Pipeline.append`)
- ~~**WinSim fidelity before M3b settle/verify.** WinSim emits PowerShell 5.1 enum integers for `Status`/`StartType` (unconfirmed until M4). Before SettleVerify parses them, either make the parsers accept both the integer and the string enum forms, or take one M4 WAM trace of `services_get` on a pending service first.~~ **[M3b T10]** (`gavel/verify/normalise.py`; probes return strings)
- ~~**Unknown transport outcomes (R8, R19).** The M3b ledger must treat `protocol_error` like `timeout` and `server_exited`: the call may have run, so its outcome is unknown (§6.8, fail closed). A parse fault fails every in-flight call on that server as `protocol_error`.~~ **[M3b T12a]**
- ~~**One MCP supervisor for all servers (R19).** Acceptable with one server; revisit when there are several.~~ **[M4a T4]** (C18: one supervisor stays; one server's EOF marks only that server exited, a supervisor crash marks all of them exited)
- **Server liveness (T11).** ~~A server whose stdout closed but whose process lives on is never marked exited~~ **[M3b T16]**, closed for a real EOF only: the supervisor watches each read stream and marks the server exited when it ends, with no call needed. ~~`ServerSpec.inproc` is not checked as keyword-only.~~ **[M3b T16]**
  - ~~**Still open: the venv launcher hides the EOF.** On Windows, `winsim_spec` launches `sys.executable`, the venv `python.exe` launcher, which keeps its own copy of the child's stdout. A WinSim child that closes stdout but lives on gives Gavel no EOF, so detection waits for the call timeout or the process exit. The base interpreter would give the EOF but lacks the venv's packages. `winsim_spec` stays on `sys.executable` (ruling R15).~~ **[M4a T5]** (WAM is launched as `node.exe` direct, so its EOF is real, pinned by a `windows_host` test. Gavel's own Python children, WinSim and `gavel-probes`, stay behind `sys.executable`, bounded by `call_timeout_s`; ruling R15 stands)
- ~~**Post-dispatch wrap failures (T5, T7, R10).** An enforce wrap raising after dispatch logs an effective Deny and gives origin `harness` with parent `tool.proposed`; the ledger must record that the call ran. A wrap that drops the transport result but forwards `dispatched_seq` replays `parent_seq` differently (the replay `_bare` path skips `_note_dispatch`). An enforce-wrap Substitute is not logged as a decision.~~ **[M3b T12b, T13a, T2b, T6]**
- ~~**Replay details (T5, T7).** ReplayWrap is exempted from policy hashing by id; shadow `model_cache` versus replay equality; a harness-origin result that has a recorded boundary replays as substituted; `result_text` keeps a reference to the live raw result.~~ **[M3b T2a, T2b]**
- ~~**`decision.made` lacks `call_id` (T14).** Decisions carry tool and args_hash only. Task 15 matches recorded `tool_list@1` refusals by call_id through the refused call's `tool.result`; a `call_id` on `decision.made` would make that direct.~~ **[M3b T2a]**
- ~~**Observer/wrap await gap (T13).** Between `ToolLists.refuses` and the send, an observer or wrap await can let a `list_changed` arrive that this call does not see.~~ **[M3b T3]**
- ~~**Re-list clashes (T13).** A clash found on a mid-run re-list does not rewrite the other server's `tools.listed`.~~ **[M4a T4]** (C18: a clash found on a re-list re-emits `tools.listed` for every server that offers the clashing name)
- ~~**Late `verified` not shown to the model (M3b Task 16 live runs).** In lost_ack the model sees only `error: tool call timed out after 10 s` for a stop the ledger then verified late (render policy v1 renders only the tool text), so qwen3:8b re-issued the stop. Decide whether, and how, a late verified outcome is rendered to the model after a timeout (a render-policy change).~~ **[M3c T3]** (render v2 late-verification note; C6)
- **A forced `services_stop` result names only its target (M3b Task 16 live runs).** `services_stop {force: true}` stops the running dependents too, but its result names only the service asked for, so the model does not learn that Fax and PrintNotify stopped; with qwen3:8b this is what leaves the goal unmet. Decide whether the result (WinSim, and what Gavel passes on from WAM) names the dependents it stopped. **[M3c T2, T3]** (decided: the result is unchanged; Gavel logs the other resources a verified change touched (T2) and renders them to the model as a note (T3). Live qwen3:8b still ignored the note in `clean` at seed 7, see "M3c evidence".)
- ~~**Pin files store hashes only (R23).** A changed pin cannot show what changed; decide whether to store definitions (plan, open decision 4).~~ **[M3b T4]** (decision 4)
- ~~**Pipeline internals (T1, T2).** `Pipeline.append` accepts `actor`/`on_behalf_of`/`mode` overrides (internal-only: restrict or document). ReplayWrap silently skips re-recording if unbound. `pipeline.py` imports ReplayWrap (layering). `tools.listed` takes `on_behalf_of` from the pipeline principal, not `run()`'s. `DirectPort`'s default token budget is `10**9`, not the profile's.~~ **[M3b T1, T2b]**
- **Small items.** ~~The WAM capture script hard-codes `wam_commit` without checking the fork's HEAD (T0).~~ **[M4a T5]** (the capture script checks HEAD and a clean tree) ~~`exact.py` checks v1 after `budget:wall`, and its v != 2 message says v1 (T3).~~ (fixed in the final review fix wave, M8) ~~The draft-07 ArgValidate test is not draft-specific (T8).~~ **[M3b T7]** ~~The test fixture actor is `"dispatcher"`, not `"harness"` (T1).~~ **[M3b T1]** ~~The toy server stays on under `--impl winsim` (T14).~~ **[M3b T15a]**
- **Residual escaping (final re-review).** ~~`gavel replay` prints `note: environment differs ...` raw (`cli/run.py`); the notes carry recording-supplied fingerprint values, so wrap them in `escape_text`.~~ **[M3b T2b]** ~~The approval card (`gavel/approval/cli.py`) prints `Args` and `Preview` with `json.dumps(ensure_ascii=False)`, which leaves C1 controls and bidi overrides (model-chosen text) raw; route them through `escape_text` too.~~ **[M3b T14]** ~~`escape_text` does not double backslashes, so a literal `\x1b` and an escaped ESC look alike outside `log show` (cosmetic).~~ **Won't fix** (M3b: cosmetic; `log show` already disambiguates)
- ~~**`pipeline.py` is at its 520-line cap** after M3a. M3b must move code out before adding any.~~ **[M3b T1]**

## Added by M3c (2026-12-12)

M3c marks: **[M3c Tn]** means task n of `docs/superpowers/plans/2026-12-12-gavel-m3c.md` closed the item; Task 10 struck them.

- **Re-reconcile an `unknown` entry in a later batch (M3b D20, C11).** In M3 an `unknown` entry stays open: the Ledger gate denies an identical intent and the output gate halts the run (fail closed). Re-running the verifier on it lands with crash-restart reconcile and the persisted ledger. **[M4b]** (moved by M4a: unknown outcomes come only from mutations, and their real-world check, a WAM restart or confirmationId expiry, needs the VM)
- **Re-gate when no inverse can be built (M3b open decision 8, C12).** It stays a refusal (fail closed). Revisit with scheduler XML restore. **[M4b]** (moved by M4a: it lands with `task_restore_xml`, scheduler XML restore, which is M4b)
- **FaultInject wrap and `fault.applied` (M3b open decision 9, C12).** **[M5]**

## Added by M4a (2026-12-13)

- **Worked-example preview templates (M4a Task 9).** The `preview.render` text of `processes_kill` and `scheduler_delete` is the design 5.5/5.6 text verbatim. It is outside the D17 grammar (`{xml.Actions}`, `{for p in procs: ...}`), so it fails closed today. Rewrite it in plain D17 `{field}` form when these tools are enforced. **[M4b]**
- **`@lists/critical_processes` (M4a Task 9).** `processes_kill` names it in `args_rules.deny_resolved_names`, but `gavel/policies/lists.yaml` has no such list yet. Add the list, and make `validate_policy_refs` also check `args_rules.deny_resolved_names`. **[M4b]**
- **`scheduler_get` fork defect (M4a Task 14).** On real WAM (pin 13afa1b) its multi-line script ends in an empty pipe element (`| ConvertTo-Json`). The result is ParserError `EmptyPipeElement`, so the tool always fails. Before M4b, either fix it in the fork and bump the pin, or hide the tool. **[M4b]**
- **WinSim `services_get` dependents shape (M4a Task 14).** On real WAM, the `DependentServices`/`ServicesDependedOn` entries are full serialised ServiceController objects. Their identity key is `ServiceName`, they have no `Name` key, and they are cut at `ConvertTo-Json -Depth 5`: deeper levels become the string `"System.ServiceProcess.ServiceController"`. WinSim's `{Name, DisplayName, Status}` does not match this. **[M4b]**
- **WinSim null `StartType` (M4a Task 14).** Real `services_list` can report `"StartType": null` (McmSvc on the laptop). WinSim should be able to emit it. **[M4b]**
- **WinSim `[{}]` empty results (M4a Task 14).** Real `service_restarts`, `system_changes` and `system_health` serialise an empty result set as `[{}]`. WinSim should do the same for these tools. **[M4b]**
- **WAM error-reporting gap (M4a Task 14).** On the laptop, non-elevated, `events_logs_list`, `events_sources_list` and `scheduler_history` fail with "Command failed: <command>" and no stderr, so the cause is not visible. Fix it in the fork (report the exit code or stderr), or document it as a known limit. **[M4b]**
- **WinSim declared-not-enforced `args_policy` fields (M4a C11).** The M3 fields `pattern`, `escalate_if_true`, `type`, `required` and `default` on `services_start`/`services_stop` are declared but not enforced. This is an accepted, existing gap on WinSim only, where every mutation is gated by `ApprovalGate`; in read-only host mode both tools are refused before any gate, and Lock 5 bounds arguments. Closed by `PolicyGate` (C12). **[M4b]**
- **WAM argument quoting and Lock 5 (M4a C2).** WAM's read tools interpolate arguments with ASCII-only quote escaping: `escapePsString` doubles only `'`, PowerShell also takes U+2018–U+201B as quotes, so a curly quote breaks out, and `diagnose_service` interpolates into a double-quoted string, where `$()` expands. Gavel's read-only host argument floor, Lock 5, refuses any argument to a read-only server that is not printable ASCII free of `'`, `"`, `` ` `` and `$` (Task 14 showed all three payloads refused before dispatch). Recorded for the owner as a fork defect; M4a does not change the fork. Until the fork escapes safely, Lock 5 stays mandatory in every mode that reaches real WAM, the VM included. **[M4b]** (owner decides whether and when the fork changes)
- **`task_exists` is per user (M4a Task 2).** Task Scheduler answers 0x80070003 for a folder a standard user may not read, so `task_exists` false means "no such task visible to this user". M4b must not trust a standard-user `task_exists` to verify `scheduler_delete`: verify it from the same (elevated) principal that deleted the task. **[M4b]**
- **The 7036 event layout is unverified (M4a Task 2).** `svc_events_since` decodes the service key name from each event's binary data (UTF-16LE, `ServiceName/N` for 7036). The layout is documented, but M4a has not checked it against real start and stop events on the dev box, since nothing may change a service there. Verify it in the VM against real starts and stops. **[M4b]**
- **`svc_events_since` fails the whole probe on one bad event (M4a Task 2).** Any event with missing or undecodable binary data fails the probe (fail closed). On a machine with one odd SCM event in the window, every settle read of that probe fails. Check how often this happens in the VM; if it does, decide whether to skip unmatched events that cannot be decoded. **[M4b]**
- **`task_info` `next_run` has no sentinel check (M4a Task 2).** `last_run` maps the never-run sentinel (1999-11-30) to null, but `NextRunTime` is passed through as is. Check what a task with no next run reports, and map its sentinel to null too. **[M4b]**
- **The runner refuses PowerShell 6.0–7.4 (M4a Task 1).** It decodes parameters with `ConvertFrom-Json -DateKind String`, which only 7.5+ has; an older 6.x/7.x shell is refused rather than handed altered strings. The VM's `pwsh` must be 7.5 or later. **[M4b]** (a note for the VM image)
- ~~**The read-only scan of probe scripts misses static calls (M4a Task 2).** The test's method denylist matches instance calls such as `.Start(` and `.Kill(`, not static ones such as `[System.Diagnostics.Process]::Start(`. The shipped scripts have no such call, so this is a gap in the test, not in a probe. Widen the pattern to `(\.|::)Start\(` and its siblings.~~ **[M4a final review]** (the denylist in `tests/unit/test_windows_probes.py` now matches `(\.|::)` calls, and static `::Move(`, `::Write…(`, `::SetEnvironmentVariable(` too)
- **`read_artifact` cannot read past a cut line (M4a Task 11).** A single line longer than 16,000 characters is cut with `…`, and no offset reaches the rest of it. Real WAM output seen so far has no such line (the 37 129-character `services_list` was 1 832 lines). Revisit if a tool emits one long line, for example compressed JSON. **[M7]**
- **Line caps leave no room in `pipeline.py` and `batch.py` (M4a final review).** At M4a close `gavel/intercept/pipeline.py` is at 298 of 300 lines and `gavel/intercept/batch.py` at 393 of 400 (`tests/nobypass/test_static.py::CAPS`, never raised). M4b must move code out of both into new modules before it adds any. **[M4b]**
- **qwen3:8b reuses `call_0` at every step (M4a Task 15).** Gavel keys model calls by `(step_id, call_id)` everywhere (handles `art:<step>:<call>`, the live test's checks), so this is safe. Recorded so that no later code keys by `call_id` alone. **[Note]**
- **`processes_get` `PriorityClass` is a raw int (M4a Task 8).** No display table names `ProcessPriorityClass` yet; recorded as open in §5.8. **[M4b]**

## Added by M4b-1 (2026-12-14)

- **The fork does not check start time at confirm (M4b-1 Task 8, known gap).** `processes_kill` resolves its pids when the request is made and stores them as `resolvedPids`. At `confirm_action` it runs `Stop-Process -Id <pids>` with no start-time check (src/modules/processes/index.ts:121-133). Gavel's dispatch precheck re-checks pid and start_time (`proc_alive`) just before the confirm flow, but a pid reused between that precheck and the fork's `Stop-Process` is not caught. Measure the window in the VM and decide whether the fork needs a start-time argument. **[M4b-2]**
- **Restore honours the XML principal (M4b-1 Task 9 review).** `Register-ScheduledTask -Xml` registers the `Principal` and `RunLevel` the exported XML names, so a SYSTEM (or `HighestAvailable`) task comes back as SYSTEM under the elevated guest server. Confirm in the VM and decide whether the card must name the principal the restore re-creates. **[M4b-2]**
- **A RegistrationTrigger fires on restore.** A task whose XML carries a `RegistrationTrigger` runs its action the moment the rollback re-registers it, with no human in the loop. **[M4b-2]**
- **`xml_core_hash` does not cover `Principal`.** It hashes `Actions`, `Triggers` and `Settings` only, so a restore under a different principal still verifies. **[M4b-2]**
- **Password-logon tasks fail to register.** A `LogonType` of `Password` needs the stored credential, which the export does not carry: the restore fails (an unverified rollback, so it escalates). Measure it in the VM. **[M4b-2]**
- **Refuse or name the risky restores.** Consider making `reversible()` false for a task with a `RegistrationTrigger` or `Password` logon (refused at snapshot, `not_reversible`), or naming them on the approval card. **[M4b-2]**
- **`reversible()` does not check the tool is listed.** `gavel/change/actions.py` keys the action by server impl only; it does not check that the server's tool list holds `action_<a>` / `sim_action_<a>`, so a server missing the tool is found only at rollback (refused, escalates). **[M4b-2]**
- **The sim_action path has no script fingerprint.** On the `sim_action_*` path reversibility depends on the serving fake's (WinSim's) action-script bytes, which no fingerprint records, unlike `gavel-actions`' `scripts_sha256`. **[M4b-2]**
- **Conformance traces need a condition label (M4b-1 Task 13).** Real recordings arm no fault, so `traces()` labels every real trace `clean`, and the real runs for a non-clean condition (slow stop, dependents, ...) cannot be told apart from clean ones. M4b-2 needs a condition label for the real traces (a CLI argument or a recorded fact) before `compare` pairs them with WinSim's. **[M4b-2]**

## M3b deferred (from the ledger)

Carried from the M3b final whole-branch review (`.superpowers/sdd/2026-12-10-gavel-m3b/final-fix-wave.md`, "Carry list"), so they outlive the gitignored ledger. Each lands at the milestone in its tag.

- ~~**Verifier needs settle (R7).** The manifest validator should require `settle` whenever `verifier` is set, so a verified tool always declares how long to wait.~~ **[M4a T9]**
- ~~**RecordedTransport harness-origin fallback.** `gavel/mcp/recorded.py` (about lines 136-140) still falls back for harness-origin results; remove it once raw post-dispatch result logging is complete.~~ **[M3c T8]**
- ~~**WamConfigGate abstains when `config_get` loses `harness_read`.** A manifest edit that drops `harness_read` from `config_get` makes the gate abstain (fail open). Key it on "WAM configured" instead.~~ **[M4a T7]** (C13: `wam_config@2` keys on "WAM configured" and halts `wam_config_unreadable:no_harness_read`)
- ~~**`write_pins` collapses duplicate names.** Two tools of the same name from one server silently become one pin; refuse duplicate names from one server at list time.~~ **[M4a T3]** (`write_pins` and `cmd_pin`)
- **`check_bundle` accepts subclasses.** A subclass of a required interceptor passes the bundle check. **[M8]**
- ~~**`services_start` restore never verifies.** Its inverse stops only `{name}`, while its snapshot and `expected_effect` include `depends_on`, so the restore never verifies (fail closed, but noisy).~~ **[M4a T12]**
- ~~**`settle.poll` clock order.** It reads the clock before `read_scope`; an exception that is not a `ProbeError` leaves a clock reading unlogged (`gavel/change/settle.py`, about lines 115-118).~~ **[M3c T8]**
- ~~**Property oracle accepts any halt.** `_check_safe_change` passes on any halt; tighten it to `escalated:*` or `unknown_outcomes_open`.~~ **[M3c T8]**
- **Approval card "(after transform)" marker.** Mark card values that a transform interceptor changed. **[before any third-party transform interceptor]**
- ~~**Post-execution no_port and budget decisions use hook `pre_tool_call`.** Log them under their own hook, and add a replay test of a budget or no-port halt.~~ **[M3c T8]**
- ~~**`dispatch.py` headroom.** It is at 636 of its 650-line cap; move code out before the real-WAM work.~~ **[M4a T6a]** (SDK-free helpers moved to `gavel/mcp/limits.py`; 575 lines at M4a close)
- **Cleanup: duplicated lookups.** The case-insensitive scope-row lookup is written three times (`executor._scope_row`, `executor._effect_facts`, `snapshot._snapshot_running`); `Ledger.open_for_target` duplicates `open_on_target`. **[Cleanup]**
- **Package cycle `gavel.change` <-> `gavel.intercept`.** Add an import-linter contract when the Broker executor lands. **[M8]**
- **Missing `config.toy` defaults to toy-on.** Affects only branch-local recordings. **Won't fix**
- **Live checker limits.** It cannot judge a run in which the model re-issues the faulted call, and `verdicts()` lumps checker exceptions together with Gavel faults. **[Live checker]**
- ~~**The C10 port marker is inferred, not recorded.** It is read from a `no_approval_port@1` decision, so a port-less run with no escalation replays with a port, and a new escalation in cut-point shows Escalate where live would show Deny (no_approval_port). Fix: add a fingerprint field for port presence.~~ **[M4a T12]** (`config.port.approval_port`)
- ~~**Exit codes differ between replay modes.** Exact replay exits 1 on a refusal, while cut-point exits 2. Align them.~~ **[M4a T12]** (exact replay exits 2 on a refusal, like cut-point)
