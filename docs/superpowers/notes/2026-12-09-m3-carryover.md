# M3 carryover from the M0–M2 build (2026-12-09)

Items the M0–M2 reviews found and deliberately deferred. Each says when it must land.

Marks (added by the M3a plan, `docs/superpowers/plans/2026-12-10-gavel-m3a.md`): **[M3a Tn]** means task n of that plan closes the item, and **[M3b]**, **[M3c]**, **[M5]** or **[M8]** means it moves to that milestone. M3a's last task strikes the items it closed.

## Must land before a named point

| Item | Must land before |
|---|---|
| **History is writable (I6).** Interceptors get the writable `EventLog` as `ctx.history` (`intercept/pipeline.py`), but spec §4.3 says it is a read-only view. Pass a `Sequence[Event]` plus `blobs.get`. Give `ReplayWrap` a narrow re-record callback through `Pipeline.append`, so observers see it. | Any non-built-in interceptor is loaded (M3). **[M3a T1]** |
| **Cached runs look live (I7).** A `--cache` run is indistinguishable from a live run. Record the cache in the fingerprint and have replay read it back. Mark hits on `model.response`. Decide whether hits count toward the token budget. | The M5 bench. **[M5]** |
| **`log show` hides and passes through too much.** It drops nested payloads (args and targets are invisible), and it does not escape control characters or ANSI codes. | M3, when real targets and untrusted tool output appear (spec §3.7). **[M3a T4]** |
| **`_dumps` and deep results.** `_dumps` now catches `RecursionError`. Keep it hardened for attacker-shaped MCP JSON. | M3 MCP transport. **[M3a T7, T11]** |
| **Shadow-mode wraps run fully.** They can Substitute and skip the tool. Decide their semantics. | The M3 required wraps (Snapshot, SettleVerify, Rollback). **[M3a T5]** |
| **Fingerprint semantics.** Decide which fields are environment, ignored by replay (`os_build`, `python_version`), and which are config, compared. Until then, cross-machine replay always reports DIFFERENT. | M3 cut-point replay. **[M3a T3]** |
| **Budgets unenforced in bench mode.** With a lifecycle port and a shadow BudgetGate, bench runs have no budget enforcement. Keep a loop-side hard ceiling. | M5. **[M5]** |

## M3 design items

- **Double prompt on a destructive semantic transform.** Approving it prompts twice, and the first token is logged unused. Reuse the token when the re-chain escalates only for reasons already on the approved card. **[M3b]**
- **Re-prompt after approval.** A non-semantic transform after approval gives a Deny `approval_mismatch` rather than a new prompt. Consider re-prompting. **[M3b]**
- **Floor refusal text.** "Tool 'x' is not available." omits the list of available tools that ManifestGate gives. Use the same message, visible tools only. **[M3a T8]**
- **Ctrl+C at an approval prompt** may hang up to 300 s on the non-daemon `to_thread(input)`. Unverified; check in a real console. **[M3b]**
- **Gate timeouts are timing-dependent.** Record them as boundaries or declare them non-replayable, as was done for `budget:wall`. **[M3c]**
- **A raising wrap** gives only error text: no `decision.made` Deny and no traceback blob. In `wrap_model` it errors the run. **[M3a T5]**
- **Envelope gaps:**
  - `tool.dispatched` lacks `intent_key`; **[M3b]**
  - `tool.result.parent_seq` points at `tool.proposed`, not `tool.dispatched`; **[M3a T7]**
  - `tool.result` lacks `approval_id`. **[M3a T7]**
- **Result-actor matching.** `Pipeline._result_actor` matches on (tool, args_hash). Switch to ticket_id once `intent_key` lets identical calls run in parallel. **[M3a T7]**
- **Bytes after the seal.** A sealed log with bytes after `run.finished` and no trailing newline replays equal with a warning. Refuse it. **[M3c]**
- **Manifests in the fingerprint.** The fingerprint lacks the manifest bundle hash (§3.5). **[M3a T8]**
- **Layering.** `core/loop.py` imports `intercept.contract` (Deny, Halt), a core→intercept inversion. **[M3a T2]**
- **Bundle and pins.**
  - `check_bundle` matches by id only. **[M3b]**
  - ToolPin compares against a static dict; it must share the live `tools/list` view. **[M3a T8, T13]**
  - Keys are tool names; use (server, name). **[M3a T8]**
- **Dispatch phase.**
  - A dispatch-phase failure does not cancel later calls, for example a token expiring during a long barrier wait. **[M3b]**
  - Dedupe runs on pre-transform args. **[M3b]**
  - Refusal envelopes carry the forged ticket's step_id and approval_id. **[M3b]**
  - The `transport=` kwarg must not be used for the MCP session (§4.10). **[M3a T11]**
- **Replay.**
  - Positional tool matching is fragile under async transports. **[M3c]** (see the M3a plan's "Open decisions for M3b")
  - `ModelCacheWrap` ignores `mode`. **[M3a T5]**
  - `loop_tick` decisions have `step_id=None`. **[M3c]**
  - Derive the required `extra_interceptors` from the recorded fingerprint. **[M3c]**
- **Startup and shutdown.** `KeyboardInterrupt` or `CancelledError` during startup/input leaves the log unsealed. A shutdown failure overwrites the halt reason. **[M3a T2]** for `aclose` on every exit path; the rest **[M3b]**
- **No-bypass checks are cooperative.** The AST check cannot see dynamic access (`vars()`, computed getattr); the runtime MAC layer covers it. The `run_batch` and ToolTransport-shape checks go by name. **[M8]**
- **Size.** `intercept/pipeline.py` is about 650 lines. Split out `batch.py` when M3 touches it. **[M3a T6]**

## Recommendations from the final review

- **One governed-run object.** Make "governed run" a single object, such as `run(task, pipeline=...)`, so a wiring error is impossible by construction. **[M3a T2]**
- **`ToolResult` provenance.** Give it dispatched, substituted or harness-made, plus server, ticket seq and approval id. **[M3a T7]**
- **Hash chain without a key.** A log rewritten with valid hashes passes `log verify`; replay catches it. Consider signing the chain. **[M8]**
