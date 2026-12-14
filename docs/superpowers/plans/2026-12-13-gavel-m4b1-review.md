**M4b-1 plan architect review** (`docs/superpowers/plans/2026-12-13-gavel-m4b1.md`, uncommitted, branch `plan/m4b1`)

**Overall verdict: ready after fixes.** The structure, the task order and the safety posture on the laptop are mostly sound. But the plan as written has three Critical holes (F1–F3) and a number of interface mismatches that would fail during execution (F7–F9, F17). They should be fixed in the plan text before Task 1 starts. I edited no repo file. One side effect: running `uv run python` to test an XML parse made uv sync the venv (it reinstalled one package).

**What I checked against the code, and it matches:**
- **Line counts:** pipeline 298, batch 393, executor 537, dispatch 581, model_path 227, approvals 256. CAPS are as the plan states. `test_dispatch_under_600_lines` and `tests/unit/test_limits.py` both cap dispatch at 600.
- **Names the plan moves or builds on all exist:** `_tool_outcome`, `_outcome_error`, `_tool_replaced`, `final_report`, `specs`, `views`, `CANCELLED_TEXT`, `_from_outcome`, `_ctx`, `_tool_ctx`, `_append_deny`, `_ROW_PROBES`, `_row`, `_scope_row`, `Dispatcher._check`, `_refuse`, `McpProbes.for_servers`, `REVERSIBLE`, `unenforced()`, `REQUIRED_BUNDLE`, `RUN_IMPLS`, `IMPLS`, `READ_ONLY_IMPLS`, `SPILL_LINE`, `SPILL_CUT` (offset = shown−1).
- **Task 2 targets:** both line ranges are right.
- **Carryover:** every open [M4b] item in the carryover note is mapped.

## Findings

### Critical

**F1. The PID-reuse and task-identity guard checks the wrong baseline.** (D8, Task 8, also D9)
- `InProcessChangeExecutor.snapshot` is taken after approval, and its own docstring says "preview is not used for state: the snapshot is its own capture" (`gavel/change/executor.py:200-247`).
- The precheck compares the dispatch-time `pid@start_time` with the snapshot's. So if the PID is reused between approval and the snapshot, the snapshot records the new process, the precheck passes, and Gavel kills a process the human never saw. The same applies to a task deleted and re-created with a different action.
- Review Focus 3 claims the opposite, and `test_pid_reuse_refused_at_precheck` only restarts the process after the snapshot, so it cannot catch this.
- **Fix:**
  - Make the snapshot compare its target row with the approved preview (`executor.cached_preview(step, call, args_hash)`, which the token's `preview_hash` binds): `start_time`, `name` and `path` for a process; `exists` and `xml_core_hash` for a task. Refuse `target_changed` before the ledger entry opens.
  - The precheck keeps comparing dispatch time with the snapshot.
  - Add a test where the fake swaps the PID between approval and the snapshot.

**F2. A VM spec can still point at the laptop, and its "not read-only" proof is a string heuristic.** (D24, Task 14)
- Checking the hostname against loopback, `localhost` and `gethostname()` misses:
  - `::1` and `[::1]`, `127.0.0.2`, `0.0.0.0`, a trailing-dot `localhost.`, the FQDN;
  - the laptop's own LAN IPs, and above all the host-side vEthernet IP of the Hyper-V internal switch.
- The ssh argv also lets the user's environment change where the connection goes:
  - no `-F none`, so `~/.ssh/config` can remap the host or run a `ProxyCommand` or `LocalCommand` locally;
  - no `-o GlobalKnownHostsFile=none`, so a key in `C:\ProgramData\ssh\ssh_known_hosts` satisfies `StrictHostKeyChecking`.
- If OpenSSH Server is ever enabled on the laptop, any of these is a full mutation route. This is the single gate between mutations and the laptop in M4b-2.
- **Fix:**
  - Add `-F none -o GlobalKnownHostsFile=none -o ProxyCommand=none -o ProxyJump=none -o PermitLocalCommand=no -o ControlMaster=no`.
  - Require the host to be an IP literal.
  - Most important: make mutation capability depend on a guest attestation read at startup over the same connection, not on argv shape. That read returns the guest's MachineGuid, `Win32_ComputerSystem.Model == "Virtual Machine"`, and the `C:\gavel\wam\.gavel-pin.json` marker. Gavel compares the guest MachineGuid with the host's (read via `winreg`, no PowerShell) and treats the spec as read-only (or halts) on a match or any failure.
  - Add test cases for each bypass above.

**F3. Crash inheritance is keyed by server name only, and an inherited outcome can mutate without approval.** (D19, Task 11)
- `windows-admin-mcp` is the server name for WinSim, the fake, real WAM and the VM alike. A crashed WinSim run in `runs/` will be inherited by the next `gavel run --impl wam` on the laptop, or by a VM run after a revert, and reconciled against the wrong machine.
- D19 does not say what happens after an inherited `mismatch`. Today a mismatch drives the 6.7 response, which can mean `rollback_then_escalate`, so a WinSim entry could trigger an unapproved restore in the VM.
- Three more gaps:
  - Nothing checks that the other run is dead, so two concurrent runs (the bench, parallel tests) adopt and expire each other's live entries.
  - An inherited `unknown` that never settles makes the output gate halt every later run in that runs dir, and there is no resolution path.
  - The adoption order must be deterministic for replay.
- **Fix:**
  - Store the server fingerprint (impl plus launch facts: checkpoint, scenario hash, state file, guest identity) and inherit only exact matches.
  - Treat a VM revert as invalidating the open entries of earlier VM sessions: mark them `unknown`, with an escalate note.
  - Inherited outcomes escalate only and never roll back. Add a test for that.
  - Record the owning process's PID and start time, or hold an OS lock per run, and inherit only from dead owners.
  - Add an owner-only way to close an entry, or confine the store to a runs dir per backend.
  - Query with `ORDER BY run_id, intent_key`.

### Important

**F4. The rollback ticket rule for `implements` is too wide.** (D12, Task 9)
- Today `_check` requires `rollback_of.server == call.server` and the tool to be in `inverse[].tool` (`dispatch.py:436-438`). `task_restore_xml` needs that relaxed.
- As written, any hidden `risk: write` manifest carrying `implements: task_restore_xml` qualifies, WAM-server manifests included (the fake's is on `windows-admin-mcp`). A `--policies` manifest overlay could aim a no-approval rollback ticket at a WAM tool.
- **Fix:**
  - Require `(call.server, call.name) == harness_action_key(action, configured servers)` exactly.
  - In manifest validation, reject `implements` on any tool in `WAM_READ_TOOLS` or `WAM_MUTATING`, and on any name not shaped `action_<a>` or `sim_action_<a>`.

**F5. The Dispatcher's Lock 5 set defaults to fail-open.** (D24, Task 14)
- `Dispatcher(…, arg_guarded_servers=frozenset())` means any construction that forgets the argument turns Lock 5 off for the VM.
- **Fix:** derive the set inside the Dispatcher, or the transport, from the ServerSpecs' impls (`ARG_GUARDED_IMPLS`), and make it a required argument with no default.

**F6. M4a C11's fail-closed property disappears when Task 9 empties `unenforced()`.** (D14, Task 9)
- After that, `min`, `one_of`, `max_targets`, `deny_resolved_names` and `transform` are enforced only if `PolicyGate` and `TargetResolve` are present and enforcing. Bench allows shadow, and custom interceptor lists can omit them. A shadowed TargetResolve lets `processes_kill {name}` through, and WAM then kills every process by that name.
- **Fix:**
  - Make `unenforced()` depend on which interceptors are present: a field counts as enforced only when its enforcer is in the chain in enforce mode, or shadow in replay.
  - Add structural backstops: the floor or precheck refuses any `name_to_pids` tool still carrying `name` at dispatch, and the precheck re-applies `deny_resolved_names` to the snapshot row's name.

**F7. The ledger's target is None for the new tools.** (Tasks 7–8, `gavel/core/ledger.py:155`)
- `Ledger.open` takes `target = call.args.get("name")`. For `processes_kill {pid}` and `scheduler_delete {taskPath, taskName}` that is None. So the LedgerGate same-resource rule (9.5) and the executor backstop `open_ledger_same_resource` silently never apply to either tool.
- **Fix:** derive the target from the call's scope resource key (`task:<path><name>`, `process:<pid>@<start>`), and add a test with two kills of the same process across steps.

**F8. Replay refuses every run against the test fake.** (Tasks 8, 10, 11, 17)
- `gavel/replay/source.py:183` refuses an impl not in `IMPLS`, and the fakes are impl `test`. So "replay of a fake run equal" (Task 8), `test_restart_run_replays_equal` (Task 10), the crash test's `main(["replay","--exact",…])` (Task 11) and Task 17's evidence replays all fail with "unknown server impl 'test'".
- **Fix:** add a replay-only `REPLAY_IMPLS = IMPLS ∪ {"test"}`. Do not add `test` to `IMPLS`, which feeds the `tools pin --impl` choices.

**F9. Restore XML can exceed the Windows command-line limit.** (D10, D12, `gavel/windows/ps.py:35`, run at :186)
- The parameters ride inside `-EncodedCommand`, as base64 JSON inside a UTF-16LE base64 script, and `run` raises above 32,767 characters. Any task XML over roughly 8–9 KB cannot be restored, yet D10 accepts up to 256 KiB and the snapshot would still claim the call is reversible.
- **Fix:** at snapshot time, compute the encoded length of the restore command. If it does not fit, mark the snapshot not reversible, which under D13 refuses the call. Or pass large parameters through stdin. Test it with a 20 KB XML.

**F10. `xml_core_hash` and the task preview fields can be vacuous.**
- Exported task XML has a default namespace (`{http://schemas.microsoft.com/windows/2004/02/mit/task}`). I confirmed that `ET.fromstring(...).find('Actions')` returns None on such XML.
- A naive implementation hashes nothing on both sides, so the restore always "verifies" and the preview shows an empty Action.
- **Fix:** look elements up by namespace; raise `ProbeError` when `Actions` or `Principal` is missing; and add a fixture from a real `Export-ScheduledTask` taken by a read-only `windows_host` read of one laptop task.

**F11. `gavel-actions` on the laptop needs defence in depth.** (Task 9)
- `cli/tools.py:72` refuses elevation only for `READ_ONLY_IMPLS`, so `tools pin --impl actions`, which Step 3 says "is refused if elevated", is not refused.
- `python -m gavel.windows.actions` runs with the real runner.
- Nothing stops production code from building an `inproc=` spec, and `ServerSpec.read_only` returns False for any inproc spec (`servers.py:49`).
- **Fix:**
  - Treat `actions` as a real-machine impl for the elevation and read-only checks.
  - Add a `--list-only` mode that the pin command uses, whose handlers refuse.
  - Make the server refuse to run its real runner unless the guest marker is present.
  - Add a static test that no module under `gavel/` passes `inproc=`.

**F12. The Hyper-V scripts accept wildcards.** (D22, Task 13)
- `Stop-VM -TurnOff`, `Restore-VMSnapshot` and `Get-VM` take wildcard names. A bad or empty VM name could turn off or revert other host VMs (Docker Desktop's, for example).
- **Fix:**
  - Validate `vm` and `checkpoint` with a strict regex (`[A-Za-z0-9-]{1,64}`, no wildcards).
  - Have every script first require that `Get-VM -Name $vm` returns exactly one VM whose Notes carry a Gavel marker.
  - In `test_hyperv_scripts_touch_only_the_vm`, require `Invoke-Command` to name `-VMName` or `-Session`, and `Copy-Item` to name `-FromSession`.

**F13. The crash test kills by PID on the laptop.** (Task 11)
- `taskkill /T /F /PID <child>` can kill an unrelated laptop process if the PID is reused.
- **Fix:** kill through the `Popen` handle (`proc.kill()`, which is handle-based), with a job object for the tree, or let WinSim exit on stdin EOF. Never call taskkill by number.

**F14. Spec conflict that the plan does not list: the conformance gate.** (D15)
- §11.4 and §14 make conformance for all three worked-example tools a blocking M4b exit. D15 keeps WinSim services-only until M5. So M4b-2 cannot pass the gate for `scheduler_delete` or `processes_kill`.
- **Fix:** an owner decision, either:
  - (a) M4b-2 adds WinSim tasks and processes, or
  - (b) amend §11.4 and §14 so the M4b gate covers `services_stop`, and conformance for tasks and processes gates M5's use of them.

  Record it either way.

**F15. The restart trigger and mechanics need tightening.** (D16, Task 10)
- `protocol_error` is also returned for Gavel's own transport-boundary refusals (`dispatch.py` `_send`) and for parse failures. That spends the one allowed restart on non-hangs. Trigger only on `timeout`, or on a failed short liveness `tools/list`.
- `after_restart` must also re-run Lock 4, the agent_startup check that nothing visible fails `host_allows` (`model_path.py:119-122`).
- anyio cancel scopes must exit in the task that entered them, so per-server exit stacks mean one supervisor task per server. The dispatch +40 budget is tight, since SDK code cannot leave dispatch.py.

**F16. Nothing checks that the guest's code matches the host's.** (D20, D24)
- The `vm_probes` and `vm_actions` launch facts omit `scripts_sha256` and the Gavel version, and `EnvReady` checks only WAM's `dist_sha256`. The fingerprint would record host scripts while the guest runs another wheel.
- **Fix:** add `probes_scripts_sha256`, `actions_scripts_sha256` and `gavel_version` to `EnvReady` and the launch facts, and add a `check_ready` refusal `guest_code_mismatch`.

**F17. Static tests contradict each other across tasks.**
- Task 13's `test_no_module_builds_hyperv_with_the_real_runner` scans `tests/`, but Task 16's `tests/vm/conftest.py` builds `HyperVEnv` with the real runner.
- Task 16 allows `allow_unproven=True` only under `tests/vm` and `tests/fakes`, but Tasks 4, 7, 8 and 9 put it in tests under `tests/unit`, `tests/change` and `tests/pipeline`.
- M4b-2 wiring outside `gavel/windows/` will also trip the runner-import guard.
- **Fix:**
  - Expose one helper, `tests/fakes.unproven_registry()`.
  - Exempt `tests/vm/`.
  - Give `gavel.windows.hyperv` a factory that binds the real runner, and allowlist its single caller.

**F18. The VM suite needs guest-side setup writes that D22 does not provide.**
- Creating `GavelTestSvc` with a Unicode display name, creating the test task, starting the target process and `hang.cmd` are all writes. D22's out-of-band channel is read-only.
- **Fix:** add reviewed `vm_fixture_*` scripts to Task 13's design (or wherever the VM work lands).

**F19. Missing spec amendments:**
- §14's exit criterion "processes_kill (name → PIDs)" versus the single-PID default;
- §5.8's "by name kills all" row;
- §4.5's required bundle (add `target_resolve`);
- §15.2 (Gavel runs unelevated on the host via Hyper-V Administrators; the guest servers run elevated);
- §15.16 (leases move out of v1);
- §5.3 (`vm_probes`);
- §5.5 `recovery_tools` still lists `scheduler_get`, which Task 6 hides.

**F20. Missing coverage.**
- §13.3 "mutations refuse to run unelevated" can be written and tested now on WinSim, with a faked `host_info.elevated` and a refusal `not_elevated`. Move it into M4b-1.
- M4a's deferred list includes "derived stability window checked against real recovery/trigger behaviour" and "WAM audit-tail mirroring (optional)". Neither is in M4b-1's "Deferred to M4b-2" list. Add them.
- A WinSim scenario with a non-ASCII display name would test the render path now.

### Minor

**F21. Line-budget arithmetic.**
- dispatch: 530 + 4 (T9) + 40 (T10) = 574, but Task 10 Step 4 says ≤ 570. It is still under 600 after T14's +10, but the numbers disagree.
- pipeline ≤ 265 is exactly the arithmetic once the import lines are counted.
- Add `DenyMixin` and `RunReportMixin` to `test_static.GUARDED`. Otherwise `_append_deny`, `_ctx` and `_tool_ctx` stop being guarded privates.

**F22.** `winsim_spec`'s `state_file` launch fact must be omitted when None. Otherwise every WinSim fingerprint changes, contrary to D17's claim that existing runs stay byte-identical.

**F23.** `YamlRulesDecider` runs regexes on strings of any length. A CPU-bound gate cannot be pre-empted (§4.5). Apply the 4096 cap, and treat an over-long value as matching deny or escalate rules, never allow ones.

**F24.** `test_restore_script_never_interpolates` is vacuous: parameters are always base64. Add a static scan of the action script body (no `Invoke-Expression`, `iex`, `[scriptblock]::Create`, `Start-Process` or `-Force`), and validate path and name against the probes' `PATH` and `TASK` patterns in the server's schema.

**F25.** Task 6 should change `task_info.ps1` only if the read-only check actually observes the `next_run` sentinel. Otherwise leave it for M4b-2.

**F26.** `test_no_gavel_module_allows_unproven` only catches the literal `True`. Forbid any `allow_unproven` keyword under `gavel/`.

**F27.** The asymptotic KS p-value is poor at n = 20. Compute the exact two-sample distribution (a small pure-Python DP) when n is small.

**F28.** `WinSimEnv` out-of-band reads can be stale against WinSim's clock-driven pending states, which makes `test_oob_agrees_with_executor` weak. Also, `revert` must run only while the servers are closed.

**F29.** `tools/vm/autounattend.xml` must not commit a password. Use a template and inject it at build time.

**F30.** `harness_action_key` falls back to `sim_action_*` even when `windows-admin-mcp` is real WAM or the VM. Fall back only for winsim or test impls. Otherwise mark the snapshot not reversible, which refuses the call.

**F31.** The Task 1 proof runs should also cover `delayed` and `crash_after_start`, plus a recorded fake run in read-only host mode, since the moved code includes harness-read deny paths.

**F32.** TargetResolve's `name_matches_many` message carries process names from the machine. Sanitise them as the floor's `_shown` does.

**F33.** Launching through `C:\gavel\bin\*.cmd` over ssh puts back the cmd shim that M4a C7 removed. Add M4b-2 verification items: stdin EOF reaches WAM, and an ssh disconnect kills the guest process tree. The VM restart depends on the second.

## The drafter's resolutions

| Resolution | Verdict |
|---|---|
| D4: rules in a separate `rules.yaml`, lists stay in `lists.yaml`, case-insensitive `matches`, the non-string rule | Sound |
| D2: per-decider shadow deferred to M9 | Sound |
| D7: TargetResolve at priority 35 instead of ArgValidate | Sound |
| Single PID (Owner question 1) | Sound, with the F19 amendments |
| D12: a separate `gavel-actions` server | Sound, with F4 and F11 |
| D13: `snapshot_restore` reversible; `mismatch: rollback_then_escalate` | Sound; consistent with §6.7's destructive-reversible column |
| D15: WinSim stays services-only | Conflicts with the M4b conformance gate (F14); the owner must choose |
| D18: ledger at `<runs_dir>/ledger.sqlite` | Sound |
| D19: "the next run inherits" | Sound in concept, unsafe as scoped (F3) |
| D16: `requested` also expires on a WAM restart | Sound |
| D24: ssh with a pinned host key | Matches the spike; needs F2 |

## Owner questions

1. **Single PID:** agree. Amend §14 and §5.8 (F19).
2. **No leases:** agree. Amend §15.16 explicitly, since it reverses an owner decision.
3. **Five rules, verbatim, in enforce mode:** agree. They overlap with ApprovalGate and ManifestGate, which is harmless.
4. **Hide `scheduler_get`:** agree. Also drop it from `scheduler_delete`'s `recovery_tools`.
5. **Guest software:** agree, with additions: pin each offline installer by sha256, add the guest identity marker (F2), and record the guest code hashes (F16).

Three questions should be added:
- Which guest image? The spike suggests Windows 11 Enterprise LTSC evaluation, and possibly Server 2025.
- Host control of Hyper-V without elevation, via the Hyper-V Administrators group.
- WinSim tasks and processes for the M4b conformance gate (F14).

## Cut or split

Seventeen tasks is too many for a week in which Pro arrives. Tasks 13, 14 and 16 (the Hyper-V scripts, golden image, ssh specs and VM suite) are VM-blind code that will be reworked once a real Hyper-V exists. Recommendation:
- **M4b-1:** Tasks 1–12 and 15 (the library; the CLI is optional), with the fixes above and F20's elevation gate.
- **M4b-2:** Tasks 13, 14 and 16, written against real Hyper-V and run in the same milestone, plus the VM bring-up and evidence.

If the owner prefers to keep Task 14 in M4b-1, apply F2 and F5 to it first.
