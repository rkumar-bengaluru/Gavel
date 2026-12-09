# M3 carryover from the M0–M2 build (2026-12-09)

Items the M0–M2 reviews found and deliberately deferred. Each says when it must land.

## Must land before a named point

| Item | Must land before |
|---|---|
| **History is writable (I6).** Interceptors get the writable `EventLog` as `ctx.history` (`intercept/pipeline.py`), but spec §4.3 says it is a read-only view. Pass a `Sequence[Event]` plus `blobs.get`. Give `ReplayWrap` a narrow re-record callback through `Pipeline.append`, so observers see it. | Any non-built-in interceptor is loaded (M3). |
| **Cached runs look live (I7).** A `--cache` run is indistinguishable from a live run. Record the cache in the fingerprint and have replay read it back. Mark hits on `model.response`. Decide whether hits count toward the token budget. | The M5 bench. |
| **`log show` hides and passes through too much.** It drops nested payloads (args and targets are invisible), and it does not escape control characters or ANSI codes. | M3, when real targets and untrusted tool output appear (spec §3.7). |
| **`_dumps` and deep results.** `_dumps` now catches `RecursionError`. Keep it hardened for attacker-shaped MCP JSON. | M3 MCP transport. |
| **Shadow-mode wraps run fully.** They can Substitute and skip the tool. Decide their semantics. | The M3 required wraps (Snapshot, SettleVerify, Rollback). |
| **Fingerprint semantics.** Decide which fields are environment, ignored by replay (`os_build`, `python_version`), and which are config, compared. Until then, cross-machine replay always reports DIFFERENT. | M3 cut-point replay. |
| **Budgets unenforced in bench mode.** With a lifecycle port and a shadow BudgetGate, bench runs have no budget enforcement. Keep a loop-side hard ceiling. | M5. |

## M3 design items

- **Double prompt on a destructive semantic transform.** Approving it prompts twice, and the first token is logged unused. Reuse the token when the re-chain escalates only for reasons already on the approved card.
- **Re-prompt after approval.** A non-semantic transform after approval gives a Deny `approval_mismatch` rather than a new prompt. Consider re-prompting.
- **Floor refusal text.** "Tool 'x' is not available." omits the list of available tools that ManifestGate gives. Use the same message, visible tools only.
- **Ctrl+C at an approval prompt** may hang up to 300 s on the non-daemon `to_thread(input)`. Unverified; check in a real console.
- **Gate timeouts are timing-dependent.** Record them as boundaries or declare them non-replayable, as was done for `budget:wall`.
- **A raising wrap** gives only error text: no `decision.made` Deny and no traceback blob. In `wrap_model` it errors the run.
- **Envelope gaps:**
  - `tool.dispatched` lacks `intent_key`;
  - `tool.result.parent_seq` points at `tool.proposed`, not `tool.dispatched`;
  - `tool.result` lacks `approval_id`.
- **Result-actor matching.** `Pipeline._result_actor` matches on (tool, args_hash). Switch to ticket_id once `intent_key` lets identical calls run in parallel.
- **Bytes after the seal.** A sealed log with bytes after `run.finished` and no trailing newline replays equal with a warning. Refuse it.
- **Manifests in the fingerprint.** The fingerprint lacks the manifest bundle hash (§3.5).
- **Layering.** `core/loop.py` imports `intercept.contract` (Deny, Halt), a core→intercept inversion.
- **Bundle and pins.**
  - `check_bundle` matches by id only.
  - ToolPin compares against a static dict; it must share the live `tools/list` view.
  - Keys are tool names; use (server, name).
- **Dispatch phase.**
  - A dispatch-phase failure does not cancel later calls, for example a token expiring during a long barrier wait.
  - Dedupe runs on pre-transform args.
  - Refusal envelopes carry the forged ticket's step_id and approval_id.
  - The `transport=` kwarg must not be used for the MCP session (§4.10).
- **Replay.**
  - Positional tool matching is fragile under async transports.
  - `ModelCacheWrap` ignores `mode`.
  - `loop_tick` decisions have `step_id=None`.
  - Derive the required `extra_interceptors` from the recorded fingerprint.
- **Startup and shutdown.** `KeyboardInterrupt` or `CancelledError` during startup/input leaves the log unsealed. A shutdown failure overwrites the halt reason.
- **No-bypass checks are cooperative.** The AST check cannot see dynamic access (`vars()`, computed getattr); the runtime MAC layer covers it. The `run_batch` and ToolTransport-shape checks go by name.
- **Size.** `intercept/pipeline.py` is about 650 lines. Split out `batch.py` when M3 touches it.

## Recommendations from the final review

- **One governed-run object.** Make "governed run" a single object, such as `run(task, pipeline=...)`, so a wiring error is impossible by construction.
- **`ToolResult` provenance.** Give it dispatched, substituted or harness-made, plus server, ticket seq and approval id.
- **Hash chain without a key.** A log rewritten with valid hashes passes `log verify`; replay catches it. Consider signing the chain.
