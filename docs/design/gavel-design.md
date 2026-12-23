# Gavel design, v0.2 (proposal for review)

Status: **draft for review, not final**. Date: 2026-12-08. Author: Claude (Claude Code) for the Gavel owner.

Revisions:
- **v0.2.6 (2026-12-23):** M3 C: external `PolicyDecider`s (`RunSpec.policy_deciders`, `config.port.policy_deciders`): their input is a blob and their decision is on the policy gate's `decision.made`; exact replay serves them by call and request hash and never calls them; a deny with obligation `halt` ends the run.
- **v0.2.5 (2026-12-23):** M3 C: writes pass on a disposable target (a `docker` container that is not privileged and has no mount of any kind (bind, volume, Docker socket), no added capability or device, no host network, PID, IPC, UTS or user namespace, and no `unconfined` security option; ssh `disposable`) and close their ledger entry by class (`ledger.reconciled`, `basis`); any other container, and the laptop, stay refused. Part-B logs with write refusals on an ssh `disposable` target no longer replay exactly (they are test-only).
- **v0.2.4 (2026-12-22):** M3 B: the `ssh` target; real servers are read-only through four confined read tools; writes and `shell` only on a host proven disposable (marker file, loopback, test config).
- **v0.2.3 (2026-12-22), M3 laptop target amendments (owner-approved in M3):** 15.2 amended: the laptop target may change files inside its OS-sandboxed write roots, running unelevated; read-only host mode amended: a `gavel-target` server of kind `local` launched in its sandbox (`target_launch_ok`) is not read-only.
- **v0.2.2 (2026-12-14), M6 research amendments (owner-approved):** section 7 adopts the fourteen proposals of `reports/Small model tool interface research.md`: arguments, entities, omissions and repetition weighted over tool choice (7); `arg_mode`, `thinking` arms, `think_budget`, `candidate_order` in the profile (7.1); fixed `gavel` core with a search escape hatch, dependency closure, completeness@k and a fixed `exposure_k` (7.2); seeded candidate shuffle, minimal argument context, omission detector, primary 2×2 plus a nested arg mode × thinking experiment with the MDE computed first (7.3); trace-mined, schema-checked overlays and name aliases (7.5); fail-closed `ArgValidate`, full rejected-argument logging, describe-don't-echo render option, refined clarification trigger (7.6); pair qualification and the corrected quantization citation (7.7); "not yet" list (7.8). Also 4.5, 4.6, 5.2, 11.7, the M6 row of 14, 16 and the evidence table.
- **v0.2.1 (2026-12-08):** all section 15 decisions recorded (defaults accepted; 15.4, 15.6 and new 15.19 reflect the windows-admin-mcp fork).
- **v0.2 (2026-12-08), owner review round 1:** `ChangeExecutor` seam (4.11); who mints and checks approval tokens before and after M8 (4.7); stability window for services derived from recovery and trigger configuration (5.4); delete-while-running refused for scheduled tasks (5.5); two-phase ledger for WAM's confirm flow (6.8); WinSim conformance as a blocking M4 gate (11.4); 2×2 factorial for exposure × NLT and per-phase thinking logs (7.3); blast-radius guard on argument repair (4.4, 7.6). Trust split added earlier the same day (10.5).

This is the first design document for Gavel. It turns the two research reports and the layer notes into a buildable design. Every decision is a **proposal with a rationale**. The decisions that need the owner's call are collected in section 15.

Inputs:
- `reports/Agent harness landscape and gaps.md` (landscape report)
- `reports/Gavel fault recovery and governance.md` (governance report; recommended contract and build order)
- `research_notes/Tool calling papers by harness layer/*.md` (layer notes and the windows-admin-mcp audit)
- `research_notes/Gavel fault recovery and governance/{interceptor_architectures,microsoft_governance,paper_repo_analysis}.md`
- the paper repo `C:\2026\rkumar\silent-tool-fault-recovery` ("When Should a Tool Agent Recover?", hereafter **STFR**)

Citation conventions. arXiv ids are given as `arXiv:NNNN.NNNNN`. A mark of **[unverified]** is carried over from the research notes and means the id or number came from a search snippet or prior knowledge and was not checked against the abstract. Papers the notes read only at abstract level are not marked separately; treat their numbers as abstract-level. "WAM" means `devladpopov/windows-admin-mcp`, audited at commit `35b2c93` (v1.1.0).

---

## Contents

1. Goals, non-goals and the USP
2. Architecture overview
3. Event log and transparency
4. Interceptor contract
5. Tool manifest (with windows-admin-mcp worked examples)
6. The safe-change loop
7. Tool interface layer
8. Context layer
9. Control loop and oversight
10. Security and policy
11. Evaluation and replay
12. Reuse plan from silent-tool-fault-recovery
13. Package layout, dependencies, Windows specifics
14. Phased build plan
15. Open questions and decisions for the owner
16. Risks

Appendix A: hook-name mapping between the research notes and this design.
Appendix B: paper-derived features by layer and hook.

---

## 1. Goals, non-goals and the USP

### 1.1 USP statement

> **Gavel is a small, transparent Python agent harness whose every Windows change is previewed from real state, approved against the exact arguments, checked against the machine afterwards (after the state settles), and rolled back or escalated when the check fails. Everything it does is in one append-only, hash-chained event log that can be replayed exactly or re-run through new policies.**

What Gavel does **by default** that Claude Code, Codex CLI and OpenCode do not (per the landscape and governance reports):

| Property | Incumbents (as of Dec 2026, per reports) | Gavel |
|---|---|---|
| Post-change verification | A tool's return value is taken as truth; hooks *could* verify but nothing ships | Per-tool expected-effect model; settle-then-read-back through an independent probe; structured `Finding` |
| Detection to repair | A failure becomes a string for the model | Harness-side rollback to snapshot or exact inverse, verified; else escalate to a human |
| Enforcement boundary | Hooks are "a useful guardrail, not a complete enforcement boundary" (Codex docs); PreToolUse hooks fail open on timeout (Claude Code); Windows hook bugs; OpenCode deny rules reportedly skipped on Windows 11 | One in-process, sequential, fail-closed gate chain that owns the only MCP client, with a no-bypass test; and (M8) a trust split: Gavel runs as a standard user and cannot authorize itself, while a SYSTEM Broker enforces an admin-signed policy, renders its own approval prompt and signs verified receipts (10.5) |
| Approvals | Per-action prompts; ~93% approval rate (Anthropic telemetry) | Evidence-first card rendered from the canonical call and real state; bound to an argument hash; spent on irreversible or anomalous actions only |
| Prompt and loop visibility | System prompts and harness behaviour change silently (April 2026 Claude Code postmortem) | Fixed, versioned, viewable system prompt; the prompt is a computed view of the log; every interceptor decision is an event |
| Replay | None of the surveyed tools offers deterministic record and replay | Exact replay, cut-point (policy) replay, counterfactual forks with a noise floor |
| Small local models | One tool format for all models; Cline/Roo dropped text formats | Per-model profile: tool exposure, call format, argument mode, thinking, masking window and spill threshold chosen per model by the bench (7) |
| Windows | Encoding bugs; bash-first shells; only Codex has a native sandbox | Typed tools only, non-interactive PowerShell with forced UTF-8 and timeouts, privilege-separated mutation path (later milestone) |

The claim that no incumbent ships default post-condition verification rests on limited searching (governance report, "unverified" table). It should be re-checked before it is used in public positioning.

### 1.2 Goals

- **G1 Transparency.** Fixed visible system prompt; append-only event log of every model call, tool call, interceptor decision, approval and verification; `gavel prompt show`, `gavel log show`, `gavel log verify`.
- **G2 Safe Windows change.** preview → approval → snapshot → execute → settle-then-verify → receipt → rollback/escalate, for every mutating tool.
- **G3 Interceptor core.** All safety, policy, replay and fault injection are interceptors on one contract aligned with AGENT-HOOKS-0.1. A governance layer (AGT, Cedar, OPA) plugs in later with no core change.
- **G4 Model range.** Works with Qwen3-4B/8B (Ollama, quantized) and frontier API models, using per-model profiles.
- **G5 Instrument.** A simulated Windows backend with fault injection and final-state grading. Gavel doubles as the testbed for the STFR paper's extension.
- **G6 Small and readable.** The core loop stays at a few hundred lines. Value lives in the pipeline, the manifests and the bench.

### 1.3 Non-goals (for this design's horizon)

- **Not a general Windows sandbox.** Admin work needs the privileges a write-restricted token denies (landscape report). Safety comes from typed tools, previews, verification and privilege separation, not containment.
- **No raw PowerShell tool for the model in v1.** If one is added later, it is approved every time and parsed with PowerShell's AST first.
- **No multi-agent orchestration.** Single agent; see 9.1.
- **No auto-learned memory.** Procedural memory comes later, human-approved only (8.6).
- **No LLM judge as a verifier or grader.** LLM judges detect false success with AUROC ≤ 0.65 (`arXiv:2606.09863`) and miss silent faults (`arXiv:2609.00038`).
- **No dependency on Microsoft Agent Framework or AGT as the runtime.** Align with their vocabulary; integrate as optional plug-ins.
- **Coding agent:** deferred to the last milestone. The design keeps its seams (verify = diff applied plus tests pass).

### 1.4 Design principles

1. **The harness decides, the model proposes.** Stop, rollback and escalate decisions come from harness-observable signals (risk class, read-back mismatch, stuck patterns), never from the model's stated confidence. STFR found stated confidence useless as a trigger; `arXiv:2602.06948` finds agents badly overconfident; `arXiv:2607.10059` finds abstention independent of task skill.
2. **Detect by state, enforce rather than warn, name the recovery path.** STFR (read-back +0.133 on silent writes), SilentGuard `arXiv:2611.20595` (withhold 1.7% wrong vs warn 70.1%), Outcome Monitors `arXiv:2608.19303` (the recovery-tool list carried the gain).
3. **Settle before you flag.** STFR's read-back false alarms all came from late-visible writes; LIMBO `arXiv:2609.29095` shows lag-blind read paths are worse than none.
4. **Everything is an event; the prompt is a view.** One source of truth, so transparency, replay and audit are the same mechanism.
5. **Fail closed.** Errors in gates, transforms and wraps deny. Silence is never approval.

---

## 2. Architecture overview

### 2.1 Component diagram

```
                         +-------------------------------------------+
  user (CLI / TUI)  ---> |  gavel.cli   run | log | replay | bench  |
        ^                +---------------------+---------------------+
        | approval card                         |
        | (ApprovalPort)                        v
        |                +-------------------------------------------+
        +--------------- |                CONTROL LOOP               |
                         |  step = act(think(render(log)))           |
                         |  budgets, stuck detector, escalate ladder |
                         +-----+--------------------------+----------+
                               |  model call              |  tool call(s)
                               v                          v
        +==================================================================+
        ||                 INTERCEPTOR PIPELINE (core)                    ||
        ||  hooks: agent_startup  input  pre/post_model_call             ||
        ||         pre/post_tool_call  output  agent_shutdown            ||
        ||         + gavel.tools_list  gavel.wrap_model  gavel.wrap_tool ||
        ||         + gavel.loop_tick                                     ||
        ||  kinds: Gate (seq, fail-closed) | Transform | Wrap | Observer  ||
        ||  merge: Halt > Deny > Escalate > Substitute > Transform >     ||
        ||         Warn > Allow ;  modes: enforce | shadow | off          ||
        ||                                                                ||
        ||  built-ins: ManifestGate  ArgValidate/Repair  PolicyGate(PDP)  ||
        ||   ApprovalGate  Ledger  Taint  ToolPin  Budget  StuckDetector  ||
        ||   wrap_tool: [Replay] > [FaultInject] > Preview > Snapshot >   ||
        ||              Dispatch > Settle+Verify > Rollback               ||
        ||   wrap_model: [Replay/Cache] > Cost > Adapter                  ||
        +==+==========================+===========================+=======+
           |                          |                           |
           v                          v                           v
  +-----------------+   +----------------------------+   +--------------------+
  | MODEL ADAPTERS  |   | DISPATCH (only MCP client) |   | WINDOWS PROBES     |
  | profiles:       |   |  needs a DispatchTicket    |   | (read-only,        |
  |  small/frontier |   |  minted by the pipeline    |   |  harness-side)     |
  | OllamaNative    |   +------+--------------+------+   | svc_state svc_cfg  |
  | OpenAICompat    |          | stdio        | stdio    | task_export_xml    |
  | Anthropic       |          v              v          | proc_snapshot      |
  | formats: native,|   +-------------+  +-----------+   | events_since ...   |
  |  NLT 2-phase,   |   | windows-    |  | WinSim    |   | PowerShell runner: |
  |  text fallback  |   | admin-mcp   |  | (MCP      |   |  -EncodedCommand,  |
  +-----------------+   | (pinned,    |  | server,   |   |  UTF-8, timeouts   |
                        |  elevated)  |  | faults)   |   +---------+----------+
                        +------+------+  +-----------+             |
                               |  later: via elevated broker       |
                               v  (named pipe, hash-bound)         v
                        [ Windows: SCM, Task Scheduler, processes, event log ]

  Every box above writes to / reads from:
  +-------------------------------------------------------------------------+
  | EVENT LOG  runs/<run_id>/events.jsonl  (append-only, hash-chained)      |
  |            runs/<run_id>/blobs/sha256/..  (content-addressed payloads)  |
  |  -> render(log, profile) = the prompt      -> REPLAY ENGINE (exact,     |
  |  -> Observers: JSONL audit, UI stream,        cut-point, fork)          |
  |     OTel exporter (optional)               -> BENCH (grading, stats)    |
  +-------------------------------------------------------------------------+
```

### 2.2 Components

| Component | Responsibility | Notes |
|---|---|---|
| Control loop | `render → model → parse → tool calls → results`, one ReAct cycle per step | Minimal (mini-swe-agent shape); terminates on no tool call, `finish`, `escalate`, or budget |
| Interceptor pipeline | Runs every hook; owns ordering, merge, fail-closed, modes; mints dispatch tickets | Section 4. The pipeline is the *producer* of the event log |
| Model adapters | Provider I/O plus format adapters | Section 7.4. Raw message control is kept (format fidelity, `arXiv:2604.00362`) |
| MCP client and dispatch | Launches servers over **stdio only**; pins tool definitions; executes only with a valid ticket | HTTP is never used (CVE-2026-48989 lesson) |
| WAM backend | Executor plus a library of read tools | Wrapped, not replaced. Gavel never exposes `confirm_action` to the model |
| Windows probes | Read-only state probes for preview, snapshot and verification | Independent read path, like STFR's `independent_get`; section 6.3 |
| WinSim | Simulated Windows state model served as an MCP server with the same tool surface as WAM | For tests, fault bench and CI. Never touches the real machine |
| Approval port | Renders cards, collects decisions | CLI first; TUI later (open question 15.9) |
| Policy decision point | `PolicyDecider` protocol behind a `PolicyGate` | YAML rules first; AGT/Cedar/OPA adapters later |
| Event log | Source of truth | Section 3 |
| Replay engine | Exact, cut-point, fork | Section 11 |
| CLI/UI | `gavel run`, `gavel prompt show`, `gavel log show/verify`, `gavel replay`, `gavel tools lint`, `gavel bench`, `gavel models qualify` | |

### 2.3 One turn, end to end

1. `loop_tick` interceptors check budgets and stuck patterns.
2. `render(log, profile)` builds the messages (section 8). The rendered request is logged as `context.rendered`.
3. `pre_model_call` gates run (for example, inject a pending receipt as a new user turn). `wrap_model` serves from the replay cache or calls the adapter. `post_model_call` counts parse failures.
4. Each proposed tool call becomes a `tool.proposed` event. `pre_tool_call` gates run in order: manifest gate → argument validation/repair → ledger → taint → policy → approval. A Transform restarts the chain. An Escalate suspends for the human.
5. On Allow, the pipeline mints a `DispatchTicket{args_hash, approval_id?}` and enters `wrap_tool`: preview (if not already done for the approval card) → snapshot → dispatch (MCP `tools/call`) → settle-then-verify → rollback if needed.
6. `post_tool_call` interceptors shape the result (taint label) and build the receipt. Spill is not a hook: render shows a long result as a preview and a handle (§8.1, §8.4; M4a C10).
7. The step closes with `step.completed`. Observers (audit sink, UI, OTel) receive committed events asynchronously.

---

## 3. Event log and transparency

### 3.1 Proposal

Each run writes `runs/<run_id>/events.jsonl` (append-only) plus a content-addressed blob store `runs/<run_id>/blobs/sha256/<ab>/<hash>`. Large payloads (model requests and responses, tool outputs, snapshots, exported task XML) go to blobs; events carry the hash. Events are hash-chained. The log is the transparency record, the replay source, the audit trail and the OTel source.

Rationale: Scroll `arXiv:2608.21690` uses an append-only event log as the source of truth with context as a computed view. State-transfer auditing `arXiv:2611.23346` and Janus `arXiv:2609.38266` hash-chain records at every boundary, with microsecond overhead. OpenCode never modifies stored history and applies pruning only when building the request (layer note, community source [unverified against source code]).

### 3.2 Event envelope

```python
@dataclass(frozen=True)
class Event:
    v: int                    # schema version, starts at 1
    run_id: str               # ULID
    seq: int                  # strictly increasing per run, no gaps
    ts: str                   # RFC 3339 UTC, monotonic-clock offset kept separately
    kind: str                 # see 3.3
    step_id: str | None       # groups the events of one loop step
    parent_seq: int | None    # causal parent (e.g. tool.result -> tool.dispatched)
    actor: str                # "model:<id>" | "harness" | "human:<user>" | "interceptor:<id>@<ver>" | "server:<name>"
    on_behalf_of: str         # principal, e.g. "user:rupak@HOST"; Entra-ready later
    approval_id: str | None   # set on every event executed under an approval
    mode: str                 # "live" | "replay" | "shadow"
    payload: dict             # small inline fields only
    blobs: dict[str, str]     # name -> sha256 of content-addressed payloads
    prev_hash: str            # hash of event seq-1 ("0"*64 for seq 0)
    hash: str                 # sha256(JCS(event without "hash"))
```

- **Canonicalisation:** JCS (RFC 8785) so hashes match AGENT-HOOKS' default `jcs-sha256` context identity (microsoft_governance note). Decision for owner: 15.14.
- **actor / on_behalf_of:** every event says who acted and for whom. This separates agent, harness and human actions, the instrument error that reordered leaderboards in `arXiv:2611.04399` (grader-written actions recorded as agent actions). It also prepares for Entra Agent ID later.
- **Append-only enforcement:** the writer holds an exclusive handle, never seeks, and `fsync`s on step boundaries and before any dispatch. `gavel log verify` recomputes the chain. Replay refuses a log whose chain is broken.
- **Redaction:** an optional record-time redactor replaces secret-looking values with `{"redacted": true, "sha256": ...}` before the event is hashed. Off by default for local runs.

### 3.3 Event kinds (v1)

| Group | Kinds |
|---|---|
| Run | `run.started` (config fingerprint, 3.5), `run.finished` (status, claimed-vs-ledger report) |
| Prompt and tools | `prompt.pinned` (system prompt id and hash), `tools.listed` (per-tool definition hash, pin status), `manifest.loaded` |
| Context | `context.rendered` (render policy version, message hashes, masked/spilled items, token estimate) |
| Model | `model.request`, `model.response` (usage: input, output, cached tokens; latency; provider request id; cost), `model.error` |
| Tools | `tool.proposed` (raw call from the model), `args.transformed` (before, after, interceptor), `preview.generated`, `snapshot.taken`, `tool.dispatched` (args_hash, intent_key, ticket id), `tool.result` (raw), `settle.polled`, `verification.completed` (outcome, finding), `rollback.started`, `rollback.completed`, `receipt.emitted` |
| Decisions | `decision.made` (interceptor id and version, hook, verdict, reason, latency_ms, mode, effective verdict) |
| Humans | `approval.requested` (card blob, args_hash), `approval.resolved` (approve / edit / reject, by whom, latency) |
| Ledger | `ledger.opened` (unknown outcome), `ledger.reconciled` |
| Loop | `budget.tick`, `stuck.detected`, `escalation.raised`, `handoff` (local → frontier) |
| Bench only | `fault.armed`, `fault.applied`, `grade.computed` |

### 3.4 The prompt is a computed view of the log

- The system prompt is a **fixed file** in the package (`gavel/prompts/system/v1.md`), never edited at runtime. Its hash goes into `prompt.pinned`. `gavel prompt show [--profile small]` prints exactly what the model will receive, including tool schemas.
- Messages for each call are produced by a **pure function** `render(events, profile) -> list[Message]` (section 8). No component edits a message list in place. Mid-session changes (a receipt, a policy notice) are **appended** as new events that render as new messages, following Codex's "never edit earlier messages" rule (landscape report).
- `context.rendered` stores the hash of every rendered message. Replay re-renders and diffs; any mismatch means the render function changed, which is reported.

### 3.5 Config fingerprint

`run.started` records: Gavel version and git SHA (dirty flag), system-prompt hash, render-policy version, model id, provider, sampling params, model profile hash, tool-definition hashes per server, manifest bundle hash, policy bundle hash, interceptor list with versions and modes, WAM package version and commit, PowerShell version used by probes, OS build. Harness-induced variance can exceed model-induced variance (`arXiv:2605.23950`, `arXiv:2605.27922`), so no result is reported without this fingerprint.

### 3.6 OpenTelemetry export (optional observer)

OTel GenAI agent conventions are still **Development** and moved to `semantic-conventions-genai` (evaluation layer note). Gavel keeps its own schema canonical and maps it in an observer, behind an extra (`gavel[otel]`):

| Gavel | OTel |
|---|---|
| run | `invoke_agent` span (`gen_ai.conversation.id = run_id`) |
| `model.request`/`model.response` | `chat` span with `gen_ai.usage.input_tokens`/`output_tokens` |
| `tool.dispatched`…`verification.completed` | `execute_tool` span |
| `decision.made` | span event `gavel.interceptor.decision` |
| content | opt-in only, matching OTel's PII guidance |

### 3.7 Transparency surfaces

- `gavel log show <run>`: a readable timeline, one line per event, with interceptor decisions inline ("policy_gate@1: Escalate - destructive tool, rule R-svc-critical").
- `gavel log explain <run> <seq>`: why a tool was exposed, why a call was allowed, which rule fired, what the read-back saw.
- File names and targets are always shown in full. The "Read 3 files" collapse backlash (landscape report) is a design constraint.

---

## 4. Interceptor contract

### 4.1 Alignment

The contract copies AGENT-HOOKS-0.1's vocabulary and semantics (eight interception points, allow/warn/deny/escalate/transform verdicts, fail-closed defaults, payload-free records with content hashes, `enforce`/`evaluate_only`), without depending on `agent-hooks-sdk` (0.1.0b3, ~32 stars, created June 2026). Gavel adds what the spec lacks for Windows safety: wrap-style "around" interceptors, a structured `Finding`, `Substitute`, `Retry` and `Halt` verdicts, and two hooks (`tools_list`, `loop_tick`). Source: governance report, microsoft_governance and interceptor_architectures notes.

The contract runs **in-process** in Python. The Windows hook bugs of Claude Code and Codex share a root cause in spawned shells piping JSON over stdin/stdout (governance report).

### 4.2 Hook points

| Hook | Origin | Kinds allowed | Payload adds | Typical interceptors |
|---|---|---|---|---|
| `agent_startup` | AGENT-HOOKS | Gate, Observer | config, principal | load policy bundle; refuse to start if required bundle missing; check WAM `config_get` (`requireConfirmation: true`) |
| `input` | AGENT-HOOKS | Gate, Transform | user message | pin task; classify session intent (diagnose vs change) for the lease |
| `gavel.tools_list` | Gavel | Gate, Transform | MCP `tools/list` result | tool-definition pinning; merge manifest; hide tools; description scanner; per-profile overlays |
| `pre_model_call` | AGENT-HOOKS | Gate, Transform | rendered request | append pending receipts as a new user turn; budget check |
| `gavel.wrap_model` | Gavel | Wrap | request | replay cache; cost tracker; fault injection on model output (bench) |
| `post_model_call` | AGENT-HOOKS | Gate, Transform | response, parsed calls | parse-failure counter; NLT phase routing |
| `pre_tool_call` | AGENT-HOOKS | Gate, Transform | tool, args, args_hash, manifest, preview | the main governance point (4.6) |
| `gavel.wrap_tool` | Gavel | Wrap | ticket | replay, fault injection, preview, snapshot, dispatch, settle+verify, rollback |
| `post_tool_call` | AGENT-HOOKS | Gate, Transform | outcome, finding | taint label; receipt; Retry on transient loud errors (spill-to-handle is render, §8.4) |
| `gavel.loop_tick` | Gavel | Gate, Observer | step counters | budgets; stuck detection; escalation ladder |
| `output` | AGENT-HOOKS | Gate, Transform | final answer | claimed-vs-ledger check; block a "done" claim while unknown outcomes are open |
| `agent_shutdown` | AGENT-HOOKS | Gate, Observer | final state | final report; bench grading; flush audit |

Ordering inside `wrap_tool`, outermost first: `Replay` (replay mode only) → `FaultInject` (bench only) → `Preview` → `Snapshot` → `Dispatch` → `SettleVerify` → `Rollback`. `Rollback` wraps the verifier's result, so it sees the `Finding`. The `Preview`, `Snapshot`, `Dispatch`, `SettleVerify` and `Rollback` interceptors hold no Windows logic of their own. Each one calls one method of the `ChangeExecutor` (4.11), so the pipeline never knows whether the change runs in process or in the Broker.

### 4.3 Types (sketch)

```python
from __future__ import annotations
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Awaitable, Callable, Literal, Protocol

class Hook(StrEnum):
    AGENT_STARTUP = "agent_startup"; INPUT = "input"
    PRE_MODEL_CALL = "pre_model_call"; POST_MODEL_CALL = "post_model_call"
    PRE_TOOL_CALL = "pre_tool_call"; POST_TOOL_CALL = "post_tool_call"
    OUTPUT = "output"; AGENT_SHUTDOWN = "agent_shutdown"
    TOOLS_LIST = "gavel.tools_list"; WRAP_MODEL = "gavel.wrap_model"
    WRAP_TOOL = "gavel.wrap_tool"; LOOP_TICK = "gavel.loop_tick"

class Kind(StrEnum):
    GATE = "gate"; TRANSFORM = "transform"; WRAP = "wrap"; OBSERVER = "observer"

Mode = Literal["enforce", "shadow", "off"]          # shadow == AGENT-HOOKS evaluate_only

@dataclass(frozen=True)
class Finding:                                       # replaces STFR's bool trigger
    detector: str                                    # "readback" | "contract" | "collateral" | "stuck" | ...
    certainty: Literal["exact", "heuristic"]         # drives the response (6.7)
    severity: Literal["info", "warn", "error"]
    expected: dict[str, Any]                         # {"service:Spooler.status": "Stopped"}
    observed: dict[str, Any]
    diff: list[dict]                                 # [{"path": ..., "expected": ..., "observed": ...}]
    settle_attempts: int
    outcome: Literal["verified", "mismatch", "unknown"]
    recovery_tools: list[str]                        # Outcome Monitors' active ingredient
    rollback_available: bool

# ---- verdicts (closed union); each is a frozen dataclass, fields shown inline for brevity ----
#   Allow()
#   Warn(finding: Finding | None, note: str)
#   Deny(reason: str, model_message: str)            # becomes an MCP isError result for the model
#   Escalate(reason: str, card: ApprovalCard | None = None) # a deny that a human can lift
#     amendment (ruling R19, M2): card is optional; the Pipeline builds the card (approval/cards.py) from
#     the call and every escalation's reason, and an Escalate carries a card only to add a preview
#     (a semantic transform's transformed_args).
#   Transform(patch: list[dict], reason: str)        # RFC 6902 patch over $target (args or result)
#   Substitute(result: dict, reason: str)            # skip execution (replay, mock, cache)
#   Retry(after_s: float, max_attempts: int, reason: str)
#   Halt(reason: str)                                # stop the whole run
Verdict = Allow | Warn | Deny | Escalate | Transform | Substitute | Retry | Halt
SEVERITY = {Halt: 7, Deny: 6, Escalate: 5, Substitute: 4, Transform: 3, Retry: 2, Warn: 1, Allow: 0}

@dataclass(frozen=True)
class Principal:
    user: str; host: str; elevation: Literal["standard", "elevated"]; session_id: str

@dataclass(frozen=True)
class ToolCall:
    server: str; name: str; args: dict; args_hash: str                # JCS-SHA256 of canonical args
    manifest: "ToolManifest"; intent_key: str                         # 6.8

@dataclass(frozen=True)
class InterceptContext:                                # immutable; interceptors return verdicts
    hook: Hook; run_id: str; step_id: str | None; seq: int
    mode: Literal["live", "replay", "shadow"]
    principal: Principal; actor: str; on_behalf_of: str
    tool: ToolCall | None = None
    model_request: dict | None = None; model_response: dict | None = None
    preview: dict | None = None; snapshot_ref: str | None = None
    findings: tuple[Finding, ...] = ()
    history: "EventLogView" = None                     # read-only view; trace-level policies use it
    attrs: dict[str, Any] = field(default_factory=dict)  # namespaced per interceptor, logged

class Interceptor(Protocol):
    id: str; version: str; kind: Kind
    hooks: frozenset[Hook]
    priority: int                                      # lower runs first (before/gates); after hooks reverse
    mode: Mode
    on_error: Literal["deny", "continue"]              # default: deny for gate/transform/wrap
    timeout_s: float                                   # default 5.0 for gates; wraps use manifest settle budget

class Gate(Interceptor, Protocol):
    async def evaluate(self, ctx: InterceptContext) -> Verdict | None: ...   # None = abstain (no opinion)

class Wrap(Interceptor, Protocol):
    async def around(self, ctx: InterceptContext,
                     call_next: Callable[[InterceptContext], Awaitable["ToolOutcome"]]) -> "ToolOutcome": ...

class Observer(Interceptor, Protocol):
    async def on_event(self, event: "Event") -> None: ...                    # cannot affect control flow

@dataclass(frozen=True)
class ToolOutcome:
    status: Literal["verified", "mismatch", "unknown", "not_executed", "error"]
    raw_result: dict | None; error: str | None
    finding: Finding | None; rolled_back: bool; rollback_verified: bool | None
```

`Transform` is the only way to change arguments or results. The pipeline applies it, records `args.transformed` (original, new, interceptor id), and re-runs the gate chain. Interceptors never mutate the context.

### 4.4 Composition and ordering

- **Gates and transforms run sequentially** in `(priority, registration order)`. After-style hooks run in reverse order; wraps nest. Observers run concurrently, after the event is committed, and cannot block. This removes the parallel-hook ambiguity of Claude Code and Codex.
- **Merge:** most restrictive wins, `Halt > Deny > Escalate > Substitute > Transform > Retry > Warn > Allow`. `None` (abstain) is no opinion and never counts as approval.
- **Short-circuit:** `Halt` and `Deny` stop the chain immediately (AGENT-HOOKS `first_deny`). `Escalate` is collected; the rest of the chain still runs so that a later `Deny` wins, and all escalation reasons go on one card.
- **Transform re-chains:** after a `Transform`, the chain restarts from the first gate with the new arguments. More than 3 restarts in one call is a `Deny` (`transform_loop`).
- **Transforms are classified.** A *syntactic* transform keeps the target's identity (type coercion such as `"true"` → `true`, case or path normalisation of an exact match). A *semantic* transform changes or resolves which object is acted on (fuzzy name repair, display name → service name, process name → PID set). **Rule: a semantic transform on a `write` or `destructive` tool always becomes `Escalate`, even at high confidence.** The card shows the original argument, the resolved targets and any alternatives, and the approval binds the post-transform `args_hash` (or target-set hash). Semantic transforms auto-apply only for `risk: read`. A silent substitution is exactly the mis-targeting the rest of the design prevents.
- **Human edits re-chain:** an edit on the approval card produces new arguments, a new `args_hash`, and a full re-run of the chain, including a new approval if still required. This closes the post-approval substitution bug found in Janus `arXiv:2609.38266` and the Agent Framework pitfall (microsoft_governance note).

### 4.5 Failure policy (fail closed)

| Situation | Result |
|---|---|
| Gate, transform or wrap raises | `Deny(reason="host_error:<ExceptionType>")`, logged with traceback blob |
| Gate exceeds `timeout_s` | `Deny(reason="host_error:timeout")` |
| Gate returns something that is not a `Verdict` | `Deny(reason="host_error:invalid_verdict")` |
| `ArgValidate` raises, times out or returns a malformed verdict | as above for a `read` tool; `Escalate` with the same `host_error:` reason for a `write` or `destructive` tool (the card says validation did not run); `decision.made` carries `interceptor_fault: true` (7.6). Only the built-in `ArgValidate` gets this: the rule keys on the interceptor id **and** its type (`gates.FAIL_CLOSED_BY_RISK`), never on an attribute, so another interceptor, built-in or third-party, keeps the `Deny` row above. It applies after the live evaluation and after a replay's served timeout alike, so replay writes the same `decision.made` and approval flow |
| Observer raises or times out | logged `observer.failed`; run continues (fail open) |
| Required bundle missing at `agent_startup` in enforce mode | refuse to start (AGENT-HOOKS: zero interceptors in enforce mode denies) |
| `Deny` at a tool seam | returned to the model as an MCP `isError` result with `model_message`; the loop continues |
| Host failure (pipeline bug, log write failure) | `Halt`; the run is marked errored; no final answer is synthesised (`arXiv:2611.13254`: harnesses emitted a final answer after a provider crash in 45% of hand-crafted failures) |

In-process interceptors are a **cooperative boundary**, as AGENT-HOOKS states: a CPU-bound gate cannot be pre-empted, and a hostile interceptor is out of scope. Real isolation for the mutation path comes from the broker (10.5).

The 5 s default fits policy gates but not verification. Settle budgets belong to the tool manifest (5.2), not to the interceptor timeout.

**Required bundle (enforce mode):** `ManifestGate`, `ArgValidate`, `TargetResolve`, `Ledger`, `PolicyGate`, `ApprovalGate`, `ToolPin`, `Budget`, and in `wrap_tool` `Snapshot`, `SettleVerify`, `Rollback`. `TargetResolve` (id `target_resolve`, priority 35) joined the bundle in M4b-1 Task 8 under the same rules (4.6, 5.6); exact and cut-point replay refuse a recording without it (`recorded before M4b-1 T8 (no TargetResolve); re-record the run`). `PolicyGate` (id `policy_gate`, priority 60, `on_error="deny"`, 5 s) joined the bundle in M4b-1: a live run with it missing, off or in shadow refuses to start, and shadow is allowed only in replay and bench (4.9). A decider that raises gives `host_error:<ExceptionType>`; one that returns something other than a `PolicyDecision` gives `Deny("host_error:invalid_decision")`. The run fingerprint carries `config.port.policy_rules_hash`, and exact and cut-point replay refuse a recording without it (`recorded before M4b-1 (no PolicyGate); re-record the run`); cut-point replay leaves it, like `policy_lists_hash`, out of the comparison.

### 4.6 `pre_tool_call` default chain

| Priority | Interceptor | Can return | Purpose |
|---|---|---|---|
| 10 | `ManifestGate` | Deny | Tool must be in the manifest and `model_visible`; unknown or hidden → Deny |
| 20 | `ToolPin` | Deny, Escalate | Definition hash must match the pinned hash (10.3) |
| 30 | `ArgValidate` (`arg_validate@2`) | Deny, Transform (Escalate for a pick or a fault, 7.6) | Terminal-call-alone, coercion, schema validation, wrong-tool and write-after-failed-read checks, then live-inventory repair (read tools only; write targets go to the human); a Deny or Escalate carries a `finding`; fail-closed by risk (7.6). It reads the service inventory the batch prefetched through the executor (the executor owns the probes, 4.11) and never awaits I/O itself. A `pick_target:` (or the reserved `clarify:`) Escalate ends the chain here: no later gate judges the unrepaired arguments (M6 D13). Clarification beyond the target pick is not built (7.6) |
| 35 | `TargetResolve` | Deny, Transform | Resolves the targets a manifest names through the executor's probes (it owns them, 4.11; ArgValidate has none): `transform.name_to_pids`, `args_rules.deny_resolved_names`, `args_rules.max_targets` (5.6; M4b-1 D7) |
| 40 | `Ledger` | Deny | Block re-issue of an intent whose outcome is unknown (6.8) |
| 50 | `Taint` | Escalate | Argument values traced to untrusted tool output (10.2) |
| 60 | `PolicyGate` | Deny, Escalate, Allow | Argument policies and risk class (session leases moved out of v1, 15.16); calls the PDP deciders (10.6) |
| 70 | `Preview` (gate half) | Escalate | Computes the state-derived preview needed for the card |
| 90 | `ApprovalGate` | Escalate | Irreversibility gate: destructive or anomalous calls need a human (9.5) |

### 4.7 Approvals bound to the argument hash

- An approval token is `{approval_id, run_id, step_id, tool, args_hash, manifest_hash, policy_hash, preview_hash, approver, expires_at, single_use: true}`, stored as `approval.resolved`.
- At dispatch, `Dispatch` recomputes `args_hash` and checks the token. Any mismatch is a `Deny("approval_mismatch")`. Verifiable Action Card `arXiv:2609.18411` binds approval to the exact action re-verified at dispatch and reports 0% ASR with it versus 68–100% without.
- For bulk or multi-target actions the token binds the **resolved target set hash** (for example, the PID list), re-resolved at dispatch; if the set changed, re-prompt (audit: WAM's bulk preview is not re-resolved at confirm time).
- Resume semantics (in-process await versus persisted suspend) are open question 15.1. v1 proposal: in-process await with `approval.requested` persisted, so a crashed run can be inspected and replayed but not resumed.

**Who mints and checks approval tokens.** This changes at M8 and is stated once here, so that M3–M7 never look more secure than they are:

| | Pre-M8 (in-process `ChangeExecutor`, VM only) | M8 onward (`BrokerChangeExecutor`) |
|---|---|---|
| Approval surface | Gavel's CLI card (6.2) | the **Broker's** prompt, rendered from the request the Broker received (10.5.2) |
| Mints the token | Gavel's `ApprovalGate` | the Broker, after its own prompt is approved |
| Checks `args_hash` at dispatch | Gavel's `Dispatch` | the Broker (authoritative). Gavel also checks, as an early local Deny |
| Status of Gavel's card | the approval | a **request preview with no authority** |
| Authoritative outcome | Gavel's `Finding` | the Broker's signed receipt |

- **Post-M8 invariant:** Gavel never treats an approval on its own card as sufficient for dispatch. The `BrokerChangeExecutor` has no code path that sends a dispatch without a Broker-minted token, and the no-bypass tests (4.10) assert this.
- **Pre-M8 is honest about itself:** the CLI labels every approval "local approval (development mode, VM only)". Real-machine mutations are refused before M8 anyway (14), so no user is trained on an approval flow that later turns out to have no authority.

### 4.8 Parallel tool calls and the approval barrier

"Stop Means Stop" `arXiv:2607.14166` found that HITL gates fail barrier semantics in all 6 frameworks tested, with a sibling leak in all 5 that have a pre-execution gate (215 of 1,200 live runs). Gavel's rule:

- If every call in a model turn is `risk: read`, they may run concurrently.
- Otherwise the whole batch runs **sequentially in model order**, and the chain for every call in the batch is evaluated **before any call is dispatched**. If any call escalates, nothing in the batch runs until the human decides; a rejection cancels the rest of the batch (each gets an `isError` "cancelled: sibling rejected").
- Retried or replayed calls are de-duplicated by `(intent_key, args_hash)`.

### 4.9 Modes: enforce, shadow, off

- Per interceptor. In `shadow`, the verdict is computed and logged as `decision.made{mode: "shadow", verdict, effective: "Allow"}` but not applied. AgentCore LOG_ONLY → ENFORCE and AGENT-HOOKS `evaluate_only` are the precedents.
- A new policy rule ships in shadow first. `gavel replay --cut-point policy` (11.2) runs it over recorded sessions to measure what it would have blocked before it is enforced.
- Required-bundle interceptors cannot be set to `off` in a live run. They can be `shadow` only in replay or bench mode.

### 4.10 The no-bypass guarantee and its tests

Mechanism: the MCP `ClientSession` lives inside `gavel.mcp.dispatch` and is never exported. `dispatch.call(ticket)` is the only path to `tools/call`. A `DispatchTicket` is minted only by the pipeline after the full `pre_tool_call` chain returns `Allow` (or an approved `Escalate`). It carries the `args_hash` and is single-use.

Tests:
1. **Static:** an import-linter contract forbids importing `mcp.ClientSession` or calling `call_tool` outside `gavel/mcp/dispatch.py`. A test parses the package AST to confirm.
2. **Dynamic, property-based:** with `hypothesis`, generate random tool calls, interceptor configurations (including failing, slow and transforming interceptors) and approval responses against a recording fake transport. Assert that every `tools/call` on the transport is preceded in the log by a `decision.made` from every required gate with the same `args_hash`, and by a matching `approval.resolved` when one was required.
3. **Mutation tests:** a transform after approval, a human edit, an expired token, a reused token, and a changed target set must each lead to a re-prompt or a Deny, never a dispatch.
4. **Hidden-tool test:** no sequence of model outputs can make the dispatcher call `confirm_action`, `cancel_action` or `config_reload` except the harness's own `confirm_action` inside `Dispatch` with a valid ticket.

This is the property that Codex and Claude Code explicitly disclaim ("a useful guardrail, not a complete enforcement boundary").

### 4.11 The `ChangeExecutor` seam

Every state-changing step of the safe-change loop (section 6) goes through one interface, drawn now so that M8 adds an implementation instead of re-plumbing `wrap_tool`:

```python
class ChangeExecutor(Protocol):
    """Owns preview, snapshot, execution, verification, rollback and the outcome record
    for one mutating call. The pipeline's wraps call it; they hold no Windows logic."""
    authority: Literal["gavel", "broker"]          # whose Finding/receipt is authoritative

    async def preview(self, call: ToolCall) -> Preview: ...
    async def snapshot(self, call: ToolCall, preview: Preview) -> SnapshotRef: ...
    async def dispatch(self, call: ToolCall, token: ApprovalToken, snap: SnapshotRef) -> DispatchResult: ...
    async def verify(self, call: ToolCall, dispatched: DispatchResult, snap: SnapshotRef) -> Finding: ...
    async def rollback(self, call: ToolCall, finding: Finding, snap: SnapshotRef) -> RollbackResult: ...
    async def receipt(self, call: ToolCall, finding: Finding, rb: RollbackResult | None) -> Receipt: ...
```

| Implementation | Milestone | Where it runs | Outcome authority |
|---|---|---|---|
| `InProcessChangeExecutor` | M3 (WinSim probes), M4 (real probes + WAM, VM) | inside Gavel | Gavel's `Finding` |
| `BrokerChangeExecutor` | M8 | client stub; each method is one typed request over the named pipe | the Broker's signed receipt |
| `ReplayChangeExecutor` | M3 | serves recorded results | the recorded authority |

- The ledger (6.8) belongs to the executor, because only the executor knows whether a dispatch left the process. The Broker keeps its own ledger, and Gavel mirrors its entries.
- **The source of truth flips in one place:** `ChangeExecutor.authority`. Until M8 Gavel's own `Finding` is authoritative, and nothing in M3–M7 depends on a Broker receipt. At M8 the run log records `authority: broker`, and receipts carry the Broker's signature reference.
- **Contract tests** run the same suite against every implementation (in-process on WinSim, in-process on the VM, Broker on the VM). This is what makes "M8 adds an implementation" checkable rather than hoped for.
- What M8 still costs beyond the seam: the Broker service itself, the pipe protocol, and the Broker's approval prompt (10.5). Those are new code, not a rewrite of the pipeline.

---

## 5. Tool manifest

### 5.1 Why Gavel needs its own manifest

MCP annotations (`readOnlyHint`, `destructiveHint`, `idempotentHint`) are untrusted hints unless the server is trusted (MCP spec), and they are too coarse: across 98,291 tools "none of the required capabilities is fully expressible" (`arXiv:2609.15397`). WAM emits **no annotations at all**, returns text-only content with JSON inside a string, and returns enum integers under PowerShell 5.1 (audit Q1). So every tool Gavel can call has a **trusted local manifest**, written and reviewed by the owner, versioned in the repo, and hashed into the config fingerprint. MCP annotations are only defaults for tools without a manifest, and tools without a manifest are hidden in enforce mode.

Layer: tool manifest, consumed at `gavel.tools_list`, `pre_tool_call` and `gavel.wrap_tool`. Evidence for the fields: execution layer note shortlist items 1–3 and 6; hand-written postconditions cut duplicates from 72% to 20% (`arXiv:2608.02645`).

### 5.2 Fields

| Field | Type / values | Used by | Source idea |
|---|---|---|---|
| `tool`, `server`, `server_pin` | name; server; package version, commit, pinned definition hash | `ToolPin` | ETDI `arXiv:2506.01333` |
| `category` | services, events, scheduler, processes, network, diagnostics, observability, gavel | exposure routing (7.2) | MCP-Zero `arXiv:2506.01056` |
| `exposure_closure` | model-visible read tools exposed whenever this tool is (for example `services_get` with `services_stop`); a member must be a manifest of the same server that is `model_visible` with `risk: read`, and a read declares none, else it refuses to load (`validate_closures`, at Pipeline construction); shipped: `services_stop` and `services_start` bring `services_get`, `processes_kill` brings `processes_get` and `processes_list`, `scheduler_delete` brings `scheduler_list`; the catalogue lists only the members visible at that moment, so closure never exposes a hidden tool | dependency closure (7.2) | set completeness `arXiv:2610.41905` |
| `model_visible` | `true` / `false` / `profiles: [frontier]` | `ManifestGate`, `tools_list` | audit Q3 (hide `confirm_action`) |
| `risk` | `read` / `write` / `destructive` | policy, approval, concurrency | Claude SDK read-only-concurrent rule (landscape report) |
| `reversibility` | `snapshot_restore` / `inverse_op` / `compensate` / `irreversible` | `Rollback`, `ApprovalGate` | execution layer Q3 |
| `idempotent` | bool (effect-level: a second call leaves the same state) | `Ledger`, retry policy | LIMBO `arXiv:2609.29095` |
| `retry_safe` | `idempotent` / `keyed` / `verify_first` / `never` | `Retry` verdicts | Retry Transparency `arXiv:2611.23307` |
| `args_policy` | per-argument constraints (regex, enum, `min`/`max` range, required, no-wildcards, deny/allow lists, `escalate_if_true`, case-insensitive `escalate_if_matches`) and `args_rules.one_of`; checked by `ManifestArgsDecider` (id `manifest_args`) in `PolicyGate`, in sorted argument order, first failing check per argument: `arg_required`, `arg_type`, `arg_too_long` (a string over 4096 characters never reaches a regex), `arg_pattern` (`fullmatch`), `arg_enum`, `arg_range`, `arg_not_allowed` and `one_of` deny; `escalate_if_true` and `escalate_if_matches` escalate. `default` is assumed for an absent argument and never injected. `no_wildcards` and `deny` stay in the structural floor, which lets a guarded `one_of` member be absent only while another member is present (D6). `max_targets` and `deny_resolved_names` need resolved targets (`TargetResolve`). `inventory: service` (M6 D13) marks the argument whose value is checked against the live service inventory (7.6 step 2); it is enforced by `arg_validate` alone (an `ENFORCERS` row, so a tool whose `ArgValidate` is not enforcing is hidden, D26) and is declared on `name` of `services_get`, `services_start`, `services_stop` and `diagnose_service` | `ArgValidate`, `PolicyGate` | Progent `arXiv:2504.11703` |
| `native_gate` | `confirm_id` / `none` | `Dispatch` | WAM `confirmationId` flow |
| `preview` | probes + render template | `Preview`, approval card | audit Q3(b); Spike-Killer `arXiv:2608.21069` |
| `snapshot` | probes + scope (target plus collateral resources) | `Snapshot`, collateral diff | EffectMatch `arXiv:2609.31301` |
| `expected_effect` | list of `{resource, field, equals / unchanged / absent}` | `SettleVerify` | STFR `Tool.effect`; `arXiv:2608.02645` |
| `invariants` | fields in scope that must not change | collateral diff | EffectMatch |
| `verifier` | probes (never the tool's own echo) | `SettleVerify` | audit Q3: never trust the echo |
| `settle` | `consistency`, `poll`, `deadline_s`, `pending`, `terminal`, `stability` (`derived` from recovery/trigger probes, or seconds for tools without restart causes) | `SettleVerify` | STFR delayed-write result; LIMBO |
| `inverse` | tool + args template from snapshot, or a harness restore action | `Rollback` | POLAR `arXiv:2610.08082` (derive the inverse before executing) |
| `recovery_tools` | tools named in the receipt | receipt (6.6) | Outcome Monitors `arXiv:2608.19303` |
| `on_outcome` | response per outcome (`verified`, `mismatch`, `unknown`) | `Rollback`, `ApprovalGate` | SilentGuard Eq. 2 `arXiv:2611.20595` |
| `description_overlays` | `{profile: Overlay(description, returns, defaults, alias)}`: per-profile description text ending with the line `Privilege: {risk}.`, an explicit return shape (string enum names), the schema defaults it states and an optional name `alias`; an alias is refused at load when it clashes with a tool name, a core tool or another alias, or sits on a hidden tool; linted against the schema and recorded results (7.5); absent from a manifest's hash when empty | `tools_list` | `arXiv:2602.14878`; showing privilege class cut over-privileged selection up to 19.3 pp (`arXiv:2610.40975`); `arXiv:2608.10037`, `arXiv:2605.09730` |
| `troubleshooting` | error pattern → note | post-tool reflection (7.6) | `arXiv:2510.17874` |

The `expected_effect` doubles as the preview's "what will change" and as the plan preview's expected effect (control-loop note, item 6). One declaration serves preview, verification and the approval card.

### 5.3 Probe set (harness-side, read-only)

Probes are the independent read path, the analogue of STFR's `independent_get`. They are Python functions that run a fixed PowerShell script through the runner in 6.4 and return typed JSON. They are **not model-visible** in v1 (open question 15.11).

They live in the Gavel-owned `gavel-probes` MCP server (`python -m gavel.windows`, impl `probes`; M4a C4), a child process that `gavel/mcp/dispatch.py` launches like any other server. Each probe is a hidden tool `probe_<name>` (`risk: read`, `harness_read: {at: probe, args: ...}` with the probe's argument patterns), and `probe_host_info` (PowerShell version and edition, OS build) is read at `startup`. The harness reads them only through `Dispatcher.harness_read`, so the dispatcher stays the only executor and replay serves probe results from the transport recording. `McpProbes` reads `gavel-probes` when a `probes` impl is configured and WinSim's `sim_probe_*` tools otherwise.

| Probe | Returns | PowerShell basis (audit Q3) |
|---|---|---|
| `svc_state(name)` | `{name, status}` as a string | `(Get-Service X).Status.ToString()` |
| `svc_config(name)` | `{name, start_mode, delayed_auto, start_name, path_name, depends_on}` | `Get-Service` (`StartType`, `ServicesDependedOn`) + registry `ImagePath` (unexpanded), `ObjectName` and `DelayedAutostart`; not `Win32_Service`, which gives a standard user null path and account for some services (LSM, McmSvc, ...) (M4a) |
| `svc_dependents(name)` | `[{name, status}]` | `(Get-Service X).get_DependentServices()`, called as a method: property access swallows the access-denied a standard user gets for some services (e.g. RpcSs) and reads as "no dependents" (M4a) |
| `svc_events_since(name, t0, ids)` | events 7031/7034/7036 since t0: `[{id, time, state}]`, `state` the Status name from 7036, else null | `Get-WinEvent @{LogName='System'; ProviderName='Service Control Manager'; Id=...; StartTime=t0}`, matched case-insensitively on the service key name decoded from each event's binary data (UTF-16LE: the key name; `ServiceName/N` for 7036, N the status code), never on the localised display name or insertion strings; missing or undecodable binary data fails, and so does a t0 older than the log's oldest record (M4a; the 7036 layout is documented, verified in M4b-2) |
| `svc_recovery(name)` | `{actions: [{type, delay_ms}], reset_s, non_crash_failures: bool}` | registry `HKLM:\SYSTEM\CurrentControlSet\Services\X`: the `FailureActions` REG_BINARY (`SERVICE_FAILURE_ACTIONS`: reset period in seconds, then `(type, delay_ms)` DWORD pairs; type 0–3 = `none`, `restart`, `reboot`, `run_command`) and `FailureActionsOnNonCrashFailures` (M4a C5: `sc.exe` text is localised) |
| `svc_triggers(name)` | `[{type, action, subtype}]` (trigger-start / trigger-stop) | registry `...\Services\X\TriggerInfo\<n>` subkeys: `Type`, `Action` (1 = `start`, 2 = `stop`) and `GUID` (the subtype) (M4a C5) |
| `task_running_instances(path, name)` | `[{instance_guid, current_action, engine_pid}]` | `Schedule.Service` COM `GetRunningTasks(1)` filtered by full path (confirmed on PS 5.1 and 7, M4a) |
| `task_exists(path, name)` | bool | `Schedule.Service` COM `GetFolder(P).GetTask(X)` (no wildcards; task paths and names exclude `[`/`]`); only HRESULT 0x80070002/0x80070003 means false, any other (access denied included) fails. Task Scheduler answers 0x80070003 for a folder the user may not read, so false means "no such task visible to this user" (M4a) |
| `task_export_xml(path, name)` | XML blob | `Export-ScheduledTask` |
| `task_info(path, name)` | `{state, last_run, last_result, next_run}` | `Get-ScheduledTaskInfo`; a never-run task (`LastTaskResult` 267011, `LastRunTime` 1999-11-30) has `last_run` null (M4a) |
| `proc_snapshot(pid or name)` | `[{pid, name, path, cmdline, start_time, parent_pid, owner}]` | `Get-CimInstance Win32_Process` |
| `proc_alive(pid, start_time)` | bool | `Win32_Process` `CreationDate` for the pid plus start-time match in ticks (PID-reuse guard; the clock `proc_snapshot` reports, and readable for other users' processes, unlike `Get-Process` `StartTime`, M4a) |

WinSim implements the same probe interface over its in-memory state, so every interceptor runs unchanged against the simulator.

**In the VM (amended by M4b-1, F19; built in M4b-2).** The VM's probes server `vm_probes` runs in the guest under the same principal as the guest's WAM (the elevated local admin), not as a separate standard user, so per-user probes see what WAM sees: `task_exists` answers 0x80070003 for a folder the user may not read, and a `scheduler_delete` must be verified from the principal that deleted the task. `McpProbes.for_servers` picks `vm_probes` for the VM's WAM; it is launched over the same `ssh -T` connection rules as `vm_wam` (13.3, M4b-2).

### 5.4 Worked example 1: `services_stop`

Audit facts used: gated by `confirmationId` plus blocklist; the preview is a static sentence with no dependents listed; `-Force` also stops dependents without saying so; the echo is read immediately with no settle and an int status; no timeout (a hang in StopPending is possible); SCM recovery actions may restart the service.

```yaml
tool: services_stop
server: windows-admin-mcp
server_pin: {package: "windows-admin-mcp@1.1.0", commit: "35b2c93", definition_sha256: "<pinned at first approval>"}
category: services
model_visible: true
exposure_closure: [services_get]
risk: destructive
reversibility: inverse_op
idempotent: true                      # stopping a Stopped service changes nothing
retry_safe: verify_first
args_policy:
  name:  {required: true, pattern: '^[A-Za-z0-9_.\-]{1,256}$', no_wildcards: true,
          deny: "@lists/critical_services",      # Gavel enforces; WAM's blocklist is a second lock only
          inventory: service}                    # 7.6 step 2: a target not exactly a service is picked by the human
  force: {type: boolean, default: false, escalate_if_true: "stops dependents"}
native_gate: confirm_id               # Gavel calls confirm_action itself, only with a valid ticket
preview:
  probes: [svc_state, svc_config, svc_dependents]
  render: |
    Stop service {name} ({display_name}). Status now: {status}. Start mode: {start_mode}.
    Running dependents: {running_dependents or "none"}.
    {if force: "-Force will also stop: {running_dependents}" else: "Will fail if running dependents exist."}
snapshot:
  probes: [svc_state, svc_config, svc_dependents]
  scope: ["service:{name}", "service:{d} for d in dependents"]
expected_effect:
  - {resource: "service:{name}", field: status, equals: Stopped}
  - {when: force, resource: "service:{d} for d in running_dependents", field: status, equals: Stopped}
invariants:
  - {resource: "service:{name}", field: start_mode, unchanged: true}
  - {when: not force, resource: "service:{d} for d in dependents", field: status, unchanged: true}
verifier: {probes: [svc_state, svc_dependents]}
settle:
  consistency: eventual
  poll: {initial_ms: 500, backoff: 1.5, max_ms: 2000}
  deadline_s: 60
  pending: [StopPending, ContinuePending, PausePending]
  terminal: [Stopped, Running, Paused]
  stability: derived                  # computed per call from svc_recovery + svc_triggers; see below
inverse:
  - {tool: services_start, args: {name: "{name}"}}
  - {for_each: "d in snapshot.dependents if d.status == Running", tool: services_start, args: {name: "{d.name}"}}
recovery_tools: [services_get, services_start, gavel.rollback, escalate]
on_outcome:
  verified: allow
  mismatch: rollback_then_escalate    # restore scope to snapshot, verify the restore, then ask the human
  unknown:  ledger_escalate           # ledger open; no rollback while state is still moving
```

**What "Stopped" means is derived, not hard-coded.** A service can report `Stopped` and then run again. The three causes behave differently, and the stability window is computed per call from the snapshot instead of a fixed 15 s:

| Restart cause | When it applies | How the window is derived |
|---|---|---|
| SCM recovery (failure actions) | Fires when the service process ends *without* reporting `SERVICE_STOPPED` (a crash, or a killed service host), or on a stop with a non-zero exit code when the `FailureActionsOnNonCrashFailures` flag is set. A clean stop through the SCM normally does **not** trigger it (to be confirmed in the VM conformance traces). | If `svc_recovery` shows a restart action that could fire for this call (non-crash flag set, or the stop path can kill the process, as with `processes_kill` on a service host): `stability_s = max(restart delays) + margin` (margin 10 s + 20%). Default recovery delays are commonly 60 s or more, so a fixed 15 s window would miss them. |
| Trigger-start | The service has start triggers (device arrival, network, ETW, group policy, ...) | If `svc_triggers` lists start triggers: watch for the manifest's trigger window (default 120 s) and treat a 7036 "entered running" event as a restart, not as noise. |
| Demand start by a client or dependent | Any process may call `StartService`. A dependent being started also starts this service. | Not boundable. The collateral diff and events 7036 report it as a finding: "restarted by another component after verification". |

- If no cause applies, `stability_s` is a short base check (5 s), because the snapshot shows that nothing in the configuration will restart the service.
- **Option: disable recovery for the run.** The manifest may declare `recovery_actions: disable_for_run`. That is itself a mutation (`sc.exe failure X actions= ""`) with its own manifest entry. It is shown on the approval card, snapshotted, and restored (and verified) at the end of the run or on rollback. It is never done silently.
- The derived window, its inputs and the rule that produced it are logged in `settle.polled`, so a mis-derived window is visible in replay.

### 5.5 Worked example 2: `scheduler_delete`

Audit facts: gated, no blocklist; returns only "Task 'X' deleted successfully." with **no read-back**; WAM has **no inverse**; the default `taskPath` is `\`, so tasks in subfolders give "not found"; a second call errors.

```yaml
tool: scheduler_delete
server: windows-admin-mcp
category: scheduler
model_visible: true
exposure_closure: [scheduler_list]
risk: destructive
reversibility: snapshot_restore       # Export-ScheduledTask XML -> Register-ScheduledTask -Xml
idempotent: true                      # effect-level; the second call errors "not found"
retry_safe: verify_first
args_policy:
  taskName: {required: true, pattern: '^[^\\/:*?"<>|]{1,238}$', no_wildcards: true}
  taskPath: {required: true, pattern: '^\\(.+\\)?$',              # Gavel makes the path mandatory
             escalate_if_matches: '^\\Microsoft\\Windows\\'}      # OS tasks always need a human
native_gate: confirm_id
preview:
  probes: [task_info, task_export_xml, task_running_instances]
  render: |                          # plain {placeholder} fields only (D17; M4b-1 D11)
    Delete scheduled task {taskPath}{taskName}. State: {state}. Next run: {next_run}.
    Action: {actions}. Runs as: {principal}.
    Restore is available from the exported XML (stored credentials will NOT be restored).
snapshot:
  probes: [task_export_xml, task_info, task_running_instances]
  scope: ["task:{taskPath}{taskName}"]
dispatch_precheck:
  probes: [task_running_instances]
  require: {running_instances: 0}     # v1: delete-while-running is out of scope -> Deny with a
                                      # model_message ("task is running; deleting it does not stop
                                      # the running instance") and nothing is dispatched
expected_effect:
  - {resource: "task:{taskPath}{taskName}", field: exists, equals: false}
  - {resource: "task:{taskPath}{taskName}", field: running_instances, equals: 0}
verifier: {probes: [task_exists, task_running_instances]}
settle: {consistency: strong, poll: {initial_ms: 200}, deadline_s: 5, pending: [], terminal: []}
inverse:
  - {harness_action: task_restore_xml,
     args: {xml: "@snapshot.task_export_xml", path: "{taskPath}", name: "{taskName}"},
     caveat: "stored credentials are lost; the XML Principal and RunLevel are re-registered as exported"}
recovery_tools: [scheduler_list, gavel.rollback, escalate]   # not scheduler_get: it always fails on real WAM (5.7)
on_outcome:
  verified: allow
  mismatch: rollback_then_escalate    # task gone but an instance still runs: restore it, then show the human;
                                      # the task still exists: nothing to roll back, escalate (M4b-1 D13)
  unknown:  ledger_escalate
```

**Task XML is untrusted (M4b-1 D10, F10).** The `task_export_xml` text is parsed with `xml.etree.ElementTree`, capped at 256 KiB (UTF-8); a `<!DOCTYPE` or `<!ENTITY` anywhere refuses it (`ProbeError(... "unsafe xml")`). Exported task XML has the default namespace `http://schemas.microsoft.com/windows/2004/02/mit/task`, so every lookup is namespace-qualified; a missing `Actions` or `Principal` is a `ProbeError` (`"no actions"`, `"no principal"`), never a hash or a preview over nothing. The preview fields are `actions` (each `Exec` as `Command Arguments`, another action type as its element name and `ClassId`, joined with `; `) and `principal` (the principal the `Actions` context names, else the first: `UserId` or `GroupId`, then ` (RunLevel)` when declared). On the card they pass through `escape_text`, like every other field. The task row is `{path, name, exists, state, last_run, next_run, running_instances, xml, xml_core_hash}`, where `xml_core_hash` is the sha256 of the canonical XML (`canonicalize(strip_text=True)`) of `Actions`, `Triggers` and `Settings`. `consistency: strong` means one read is authoritative: a settled read that does not show the expected effect is a mismatch at once, not a wait until the deadline.

Deleting a task does not stop an instance that is already running, so `exists == false` alone would report "verified" while the task's action is still executing. v1 refuses delete-while-running at the dispatch precheck (re-checked at dispatch, since the task may start between preview and dispatch). A later version may add a `scheduler_stop` harness action (`Stop-ScheduledTask`) as an explicit, approved first step.

`task_restore_xml` is a **harness action**, not a model-visible tool. It runs through the same ticketed dispatch path (through the PowerShell runner, elevated) and is itself verified by `task_exists == true` plus an XML diff against the snapshot. Rollback is a write, so it is read back too (execution layer shortlist item 9; `arXiv:2608.29381`).

**Where it runs (M4b-1 D12, D13; F4, F9, F11, F24, F30).**

- **Server.** The Gavel-owned `gavel-actions` server (`python -m gavel.windows.actions`, impl `actions`) serves `action_task_restore_xml {xml, path, name}`, a hidden `risk: write` tool whose manifest declares `implements: task_restore_xml`. It runs the fixed script `gavel/windows/action_scripts/task_restore_xml.ps1`: `Register-ScheduledTask -Xml … -TaskPath … -TaskName …`, never `-Force`, so an existing task is never overwritten. The script root is separate from the probes', so the probes' hash and read-only scan are unchanged. WinSim (M5) and the test fake serve `sim_action_task_restore_xml` on `windows-admin-mcp` instead.
- **Where an action goes.** `harness_action_key(action, servers)` (`gavel/change/actions.py`) gives `("gavel-actions", "action_<a>")` when `gavel-actions` is configured with impl `actions` or `test`; else `("windows-admin-mcp", "sim_action_<a>")` only when that server is impl `winsim` or `test`; else none. Real WAM never gets a `sim_action_*` fallback.
- **Reversible, or refused.** `snapshot_restore` counts as reversible (6.7). The snapshot derives the restore from the exported XML; it is reversible only when the action has a key and its command line fits (the parameters ride base64 JSON inside `-EncodedCommand`, about 8–9 KB of XML at most, measured with the runner's own encoding by `ps.encoded_length`, which runs nothing). A snapshot that is not reversible is logged `reversible: false` and the call is refused (`snapshot@1`, `not_reversible`): no restore, no change. A task whose XML cannot be exported fails its snapshot, and is refused the same way.
- **The restore.** On a mismatch the rollback restores only a task that is gone (a delete that left an instance running). If the task still exists, the rollback has no action and the case escalates. A rollback ticket reaches a harness action only at exactly its key, and only a manifest that `implements` it (`gavel/mcp/checks.py`). `implements` is refused at load on any WAM tool, on a tool not named `action_<a>` or `sim_action_<a>`, and on anything but a hidden write. The restore is verified by `exists == true` and `xml_core_hash` equal to the snapshot's. `Register-ScheduledTask` honours the XML's `Principal` and `RunLevel`, so a SYSTEM or highest-privilege task comes back as one under the elevated guest server; stored credentials are lost (the caveat), and a `Password`-logon task fails to register (an unverified rollback: escalate). `xml_core_hash` covers `Actions`, `Triggers` and `Settings`, not `Principal`, so a restore under another principal still verifies.
- **Open for M4b-2.** A `RegistrationTrigger` in the exported XML fires on restore with no human in the loop; refusing reversibility for a `RegistrationTrigger` or `Password` logon, or naming them on the card, is an M4b-2 decision. `reversible()` does not check that the server lists the action tool, and on the `sim_action` path reversibility rests on action-script bytes no fingerprint records (carryover note, "Added by M4b-1").
- **Never on the laptop.** `actions` is a read-only impl, so any configuration with `gavel-actions` on this machine is read-only host mode, which refuses all of its tools; `gavel tools pin --impl actions` launches the server only with `--list-only` (tools listed, every call refused, no script run), and is refused when elevated. Without `--list-only` the server refuses to start unless the guest marker `C:\gavel\wam\.gavel-pin.json` exists (written by M4b-2's golden image). The server checks `path` and `name` against the probes' `PATH` and `TASK` patterns before the runner (and refuses control characters, `.`/`..` segments, an XML that does not parse or carries a DTD, and a `RegistrationInfo/URI` other than path+name), and the script is scanned statically (no `Invoke-Expression`, `iex`, `[scriptblock]::Create`, `Start-Process` or `-Force`).

### 5.6 Worked example 3: `processes_kill`

Audit facts: gated; the blocklist applies only to name targets, so a PID target skips it; by name it kills **all** matching instances; `maxProcessesToKill` (5) is defined but **not enforced**; the preview lists no PIDs; it returns text with no read-back; it is irreversible; PIDs can be reused.

```yaml
tool: processes_kill
server: windows-admin-mcp
category: processes
model_visible: true
exposure_closure: [processes_get, processes_list]
risk: destructive
reversibility: irreversible           # relaunch from the snapshot is offered to the human only (compensate)
idempotent: true                      # effect-level: a dead process stays dead
retry_safe: never
args_policy:
  pid:   {type: integer, min: 5}
  name:  {pattern: '^[A-Za-z0-9_.\-]{1,128}$', no_wildcards: true}
  force: {type: boolean, default: false}
  one_of: [pid, name]
  deny_resolved_names: "@lists/critical_processes"   # applied after resolution, so PID targets are covered
  max_targets: 5                      # Gavel enforces WAM's unenforced limit
native_gate: confirm_id               # the fork gates it: Gavel runs the confirm flow (M4b-1 T8)
transform:
  name_to_pids: true                  # TargetResolve (priority 35, M4b-1 D7) resolves the name via
                                      # proc_snapshot: exactly one match becomes {pid}, a SEMANTIC transform
                                      # on a destructive tool, so it always escalates (4.4) and the card shows
                                      # the resolved process; several matches are denied, each pid shown
                                      # (one process per call in v1, owner question 1). Killing a service host
                                      # process can trigger that service's SCM recovery actions (5.4).
preview:
  probes: [proc_snapshot]
  render: |                          # plain {placeholder} fields only (D17; M4b-1 D11): one PID per call (D7)
    Terminate process {pid} {name} ({path}), started {start_time}, owner {owner}.
    Command line: {cmdline}.
    This cannot be undone.
snapshot:
  probes: [proc_snapshot]
  scope: ["process:{pid}@{start_time}"]
dispatch_precheck:
  probes: [proc_alive]                # re-check pid AND start_time at dispatch: PID-reuse guard (TOCTOU)
expected_effect:
  - {resource: "process:{pid}@{start_time}", field: alive, equals: false}
verifier: {probes: [proc_alive]}
settle: {consistency: eventual, poll: {initial_ms: 250, max_ms: 500}, deadline_s: 5, pending: [], terminal: []}
inverse: null
compensate: {offer_to_human: "relaunch {path} {cmdline}"}
recovery_tools: [processes_get, processes_list, escalate]
on_outcome:
  verified: allow
  mismatch: escalate
  unknown:  ledger_escalate
```

**Target resolution, snapshot identity and the dispatch precheck (M4b-1 Task 8; D7, D8, D25).**

- `TargetResolve` (4.6) checks in this order (P14): no process matches (`no_target`); a name matching several processes (`name_matches_many`: the denial lists each `pid name`, names through the same ASCII sanitiser as the floor, at most 20 lines then `and N more`); more targets than `max_targets` (`max_targets`, kept as the enforcer of the declared field: with one process per call it cannot fire on a resolved name); a resolved name in `deny_resolved_names` (`critical_process`, case-folded, `.exe` dropped). A single match becomes `{pid}`, which escalates; on approve the chain re-runs on `{pid}` and reuses the token.
- **Snapshot identity.** At the snapshot the executor compares the target with the approved preview: for a process `start_time`, `name` and `path`; for a task `exists` and `xml_core_hash`. Any difference is logged as `decision.made` by `precheck@1` and refused `target_changed` with "the target changed after you approved it"; nothing is dispatched.
- **Dispatch precheck.** Every non-read call passes, in `executor.dispatch` after the ledger backstop and before `ledger.open`: not elevated (below); an unresolved name; the snapshot row missing; a critical process; `task_running_instances` against `require` (`task_running`); `proc_alive` with the snapshot's `start_time` (a reused pid is `target_changed`). An unsupported `require` key or probe fails closed. The ledger backstop matches an open unknown entry on the same resource (a process by pid, a task by its case-folded path, a service by name).
- **Compensate** is shown on the post-execution card only, labelled "Offered to you (Gavel will not do this)", filled from the snapshot; it is never executed and is not in the receipt.
- **Confirm params.** For `processes_kill` the fork's pending entry is `{pid, force, resolvedPids: [pid]}`; any other set cancels the token.

### 5.7 windows-admin-mcp tools hidden from the model

| Tool | v1 visibility | Reason (audit) |
|---|---|---|
| `confirm_action` | **hidden; harness-only** | Executes the stored closure. Nothing ties the token to a human, and its description tells the model to call it. Gavel calls it only inside `Dispatch` with a valid ticket, after checking that `pending_actions` matches `(tool, params)` |
| `cancel_action` | hidden; harness-only | Gavel uses it to cancel a WAM token when a human rejects |
| `config_reload` | **hidden; never called** | Re-reads `config.json`, so it can switch confirmation off at runtime. It changes the server's safety policy |
| `config_get` | hidden; harness-only | Called at `agent_startup` to assert `requireConfirmation: true` and an absolute audit path |
| `pending_actions` | hidden; harness-only | Used by `Dispatch` to cross-check the WAM token |
| `audit_query` | hidden | WAM's log is incomplete (6 writers unaudited; silent stop at 50 MB). Gavel's log is authoritative |
| `scheduler_create` | **hidden** (open question 15.6) | The audited build had an input-validation defect (details withheld pending private report to the maintainer) and was ungated and unaudited. The pinned fork (M4a, 13afa1b) contains the fix and now asks for confirmation and audits the call, but 15.6 also requires Gavel's argument validator (`PolicyGate`, M4b), and the tool can create persistence with `-RunLevel Highest`. So it stays hidden |
| `services_bulk`, `scheduler_bulk` | hidden in v1 (open question 15.5) | `Start` always fails; `Stop`/`Restart` always force; no blocklist; patterns match across `\Microsoft\Windows\`; the preview is not re-resolved at confirm time |
| `network_ping`, `network_check_port`, `network_dns` | **hidden until M8** (owner, 2026-12-12; M4a Task 8) | Each sends traffic to a host the model chooses, and a DNS name can carry data out. Gavel's egress rule and taint gate arrive in M8. `network_connections` (local only) stays visible |
| `scheduler_get` | **hidden** (M4b-1 T6, owner question 4) | A fork defect: on real WAM (pin 13afa1b) its multi-line script ends in an empty pipe element (`\| ConvertTo-Json`), a ParserError `EmptyPipeElement`, so it always fails. Gavel hides it rather than show the model a tool that cannot work, and `scheduler_delete` no longer lists it in `recovery_tools` (5.5). Task state is read by the harness probe `task_info`. The fork fix stays the owner's call; the fork is untouched |
| `scheduler_delete`, `processes_kill` | **hidden until the M4b VM proof** (M4a C11, Task 9; M4b-1 D14, D26) | Their manifests (5.5, 5.6) declare fields M4a did not enforce: `dispatch_precheck`, `transform`, `compensate`, the per-argument `min` and `escalate_if_matches`, the argument rules `one_of`, `deny_resolved_names` and `max_targets`, and a `harness_action` inverse. From M4b-1 Task 9 every one has an enforcer: `policy_gate` (`min`, `max`, `enum`, `allow`, `escalate_if_matches`, `one_of`), `target_resolve` (`transform`, `deny_resolved_names`, `max_targets`) the executor (`dispatch_precheck`, which its dispatch runs on every non-read call), and the `rollback`, `settle_verify` and `snapshot` wraps together (`compensate` and the `harness_action` inverse, 5.5: the post-execution card and the restore follow only from RollbackWrap's planned response over SettleVerifyWrap's finding and SnapshotWrap's snapshot). A declared field counts as enforced only while every one of its enforcers is in the chain in mode `enforce`, in every run mode (a replay keeps the recorded modes, so a shadowed enforcer never counts there either, and the replay shows the tools its recording showed: M4b-1 D26, amended at the final review), so a shadowed `PolicyGate`, `TargetResolve`, `RollbackWrap`, `SettleVerifyWrap` or `SnapshotWrap` hides the tool again. Both tools stay hidden all the same through `AWAITING_VM_PROOF` (`gavel/tools/proof.py`) until each passes its M4b-2 VM scenario and the contract suite's `vm` parameter |

The remaining read-only tools are visible with `risk: read` (their manifests are `risk: read`, `native_gate: none`, no `inverse`, `args_policy: {}`, except that `services_get` and `diagnose_service` declare `inventory: service` on `name`, M6 D13). The other state-changing tools (`services_start`, `services_stop`, `services_restart`, `services_set_startup`, `scheduler_enable`, `scheduler_disable`, `scheduler_run`) become visible only once their manifests exist. A tool without a manifest is hidden in enforce mode.

**A manifest field Gavel does not enforce keeps the tool hidden (M4a C11; M4b-1 D26).** `ToolManifest.unenforced(enforced)` names each declared field with an enforcer that is not among the interceptor ids that enforce in this chain (the executor is always one; no other id is); `ToolRegistry` neither offers nor resolves a tool whose list is non-empty, the floor refuses it (`tool_not_available`, a rollback included), and `tools.listed` gives the list as `unenforced` for it. With the full chain enforcing, no shipped manifest has one; `scheduler_delete` and `processes_kill` were the two such tools until M4b.

### 5.8 WAM defects and how Gavel guards each

| Defect (audit) | Guard in Gavel | Hook |
|---|---|---|
| `scheduler_create` input-validation defect (details withheld pending private report to the maintainer) | Tool hidden; if enabled, strict allow-list validation of every argument; private report + upstream fix | `tools_list`, `pre_tool_call` |
| `services_bulk` `Start` always fails (invalid `-Force`) | Bulk tools hidden; if enabled, `action: Start` is denied | `pre_tool_call` |
| `AutomaticDelayedStart` fails under PS 5.1 | `services_set_startup` policy excludes it; delayed-auto later as a harness action (`sc.exe config X start= delayed-auto`) | `pre_tool_call` |
| No `execFile` timeout | Every MCP call gets a deadline (manifest `settle.deadline_s` plus margin). On expiry: outcome `unknown`, ledger entry, reconcile by probe; WAM restarted if unresponsive (M4b-1 Task 10, D16; M4a C16 had a read past `call_timeout_s` as only an `is_error` result). Only a `timeout` outcome marks a server unresponsive, never `protocol_error` (Gavel's own transport-boundary refusals and parse failures return it, F15). At the next batch boundary, before any gate, the transport restarts it: each server has its own supervisor task, which exits that server's stack (the SDK kills its process tree) and launches it again through the same checked path (the winsim and actions launch locks hold), then initialises and lists it; other servers are untouched. One `tools.listed` with `"restarted": true, "restart_reason": "unresponsive"` is logged; then the executor expires the server's `requested` and `wam_pending` entries (its confirmation ids died with it; nothing ran), never `dispatched` or `unknown` ones (C8), and its host facts are dropped; then Lock 4 runs again over everything visible, then the server's `startup` harness reads run again (its elevation, D25), then the `agent_startup` gates run with `attrs["restart"]`; a Halt halts the run. A restart that fails (the old process is stopped all the same) logs the error, offers none of the server's tools, and still expires its pending entries and drops its host facts. At most one restart per server per run: a second timeout marks it exited. Replay restarts nothing: it applies the recorded restart at the same step. Every mode, read-only host included (the restarted server keeps every lock). A WinSim run on `--state-file` (D17) keeps its service state across the restart | `wrap_tool`, batch boundary |
| Enum integers in JSON | The verifier never trusts the echo; probes call `.ToString()`; the manifest's `display.enums` view maps ints to names for the model (ServiceControllerStatus 1–7, ServiceStartMode 0–4, ScheduledTask StateEnum 0–4; confirmed from .NET on the host, M4a C14). `processes_get` returns `PriorityClass` as a raw `ProcessPriorityClass` int; `display.enums: {PriorityClass: process_priority}` names it from the .NET table (16384 BelowNormal, 32768 AboveNormal, 32 Normal, 64 Idle, 128 High, 256 RealTime; not 0..n, confirmed from .NET under both shells, M4b-1 T6); an unknown int stays as it is | render (v3, §8.1) |
| Object / one-element array / null output split | The `display.as_list` view always yields a list for list-only tools | render (v3, §8.1) |
| No encoding handling | Probes force UTF-8; every model-call result goes through a mojibake detector that flags (not fixes) suspicious sequences | render (v3, §8.1) |
| Audit gaps (6 ungated writers unaudited; silent stop at 50 MB) | Gavel's log is authoritative; WAM `audit.path` set absolute; WAM audit tail optionally mirrored into Gavel's log as `server:` events | `agent_shutdown` |
| 6 state-changing tools have no gate or blocklist | Gavel's `ApprovalGate` and argument policies apply to all writes; WAM's gate is a second lock, not the first | `pre_tool_call` |
| `processes_kill` by PID skips the blocklist; by name kills all; max not enforced | A name resolving to one PID becomes that PID (escalates); a name matching several processes is denied, with each PID shown; resolved-name deny list, `max_targets`, start-time re-check (5.6) | `pre_tool_call`, `wrap_tool` |
| `requireConfirmation` can be switched off | Startup check via `config_get`; `config_reload` hidden; Gavel refuses to start if confirmation is off | `agent_startup` |
| Default task path `\` | `taskPath` required by policy | `pre_tool_call` |
| "Command failed" with no stderr: a WAM tool can fail with that text and nothing else (a PowerShell failure that wrote no error record), so the model gets no reason | Known limit, recorded not fixed (M4b-1 T6): the fork is not changed; the result is an `is_error` result as any other, and a mutating tool's outcome is decided by the verifier, never by that text | `wrap_tool` |
| `Stop-Service` warning may reach stderr and be misreported as an error (audit gap, not confirmed) | An error result on a mutating tool is never final: the verifier still runs and decides the outcome | `wrap_tool` |
| WAM read tools interpolate arguments with ASCII-only quote escaping (`escapePsString` doubles only `'`; PowerShell also takes U+2018–U+201B as quotes, so a curly quote breaks out; `diagnose_service` interpolates into a double-quoted string, where `$()` expands) | Argument floor, Lock 5 (M4a C2), keyed by impl from M4b-1 (D24', F5): every argument to a server whose impl is in `ARG_GUARDED_IMPLS` (`wam`, `probes`; M4b-2 adds `vm_wam` and `vm_probes`), harness reads included, at any depth and in dict keys, must be printable ASCII with no `'`, `"`, `` ` `` or `$`, in every mode. Refused by the floor (`ToolRegistry.arg_guarded`) and again by the Dispatcher and its transport boundary, as `read_only_host_arg` in read-only host mode and `unsafe_arg` otherwise. The Dispatcher derives its guarded set from the specs it is built with: there is no argument to forget. `actions` is exempt (its parameters ride base64 JSON and are never interpolated; restore XML holds quotes); `winsim` and `test` are not guarded. In read-only host mode the floor still applies it to every server but the artifact tools. Mandatory until the fork escapes arguments safely | structural floor, `wrap_tool` (Dispatcher) |

Fork policy (open question 15.4): propose upstream PRs for the small fixes (the private-report fix, drop `-Force` for Start, add a timeout, UTF-8 output plus `.ToString()` enums, annotations, auditing for all writers), keep Gavel's guards regardless, and pin the npm version and commit.

---

## 6. The safe-change loop

### 6.1 Sequence

```
 model proposes a call
        |
        v
 [pre_tool_call chain] --- Deny ---> isError result to the model
        |  ManifestGate, ToolPin, ArgValidate (+repair/transform), Ledger, Taint, PolicyGate
        v
 PREVIEW (state-derived, via probes)
        |
        v
 ApprovalGate: human needed? --yes--> APPROVAL CARD --reject--> isError "rejected by user" (+ WAM cancel_action)
        | no / approved                     |  edit --> new args --> whole chain again
        | (token bound to args_hash)        v
        v
 SNAPSHOT (probes over the manifest scope -> blobs); derive the INVERSE now, or mark irreversible
        |
        v
 DISPATCH via ChangeExecutor (ticket check; intent_key; ledger requested -> wam_pending -> dispatched; deadline)
        |  WAM gated tool: call -> confirmationId -> check pending_actions -> confirm_action
        v
 SETTLE-THEN-VERIFY (poll the verifier until terminal state or deadline; stability re-check; collateral diff)
        |
        +--> verified ---------------------------------------------------> RECEIPT (verified)
        +--> mismatch --> reversible? --yes--> ROLLBACK --> verify rollback --> RECEIPT + escalate/notify
        |                              \--no--> ESCALATE
        +--> unknown ---> ledger stays open; no rollback -----------------> RECEIPT (unknown) + escalate if destructive
```

### 6.2 Preview and the approval card

- The preview is computed by Gavel from **real state** via probes, not from WAM's static sentence. The WAM preview string is shown on the card labelled "server says". Audit Q3(b): a state-derived preview beats `-WhatIf` text, which names only the target.
- **Authority of this card:** before M8 this card *is* the approval (development mode, VM only, labelled as such). From M8 it is a request preview with no authority, and the binding approval is the Broker's own prompt (4.7, 10.5.2).
- The card is rendered from the **canonical call**, never from model prose (Verifiable Action Card `arXiv:2609.18411`). Example:

```
+- APPROVAL REQUIRED  services_stop  [destructive, reversible by inverse]   args #3f9a..c21 -+
| Target     service "Spooler" (Print Spooler)                                               |
| Now        Status Running . StartMode Automatic . runs as LocalSystem                      |
| Change     Status Running -> Stopped                                                       |
| Collateral -Force=false . running dependents: none                                         |
| Undo       services_start Spooler (derived before execution)                               |
| Why asked  rule R-destructive-requires-human (policy v3)                                   |
| Provenance arguments come from the user's task text; no untrusted-source arguments         |
| Server says "Will stop service 'Spooler'"                                                  |
| Agent says (unverified) "Spooler is hung; stopping it clears the queue"                    |
| [a]pprove  [e]dit args  [r]eject  [l]og                         escalations this run 1/5   |
+--------------------------------------------------------------------------------------------+
```

- A human approval is not a verifier for silent faults: users miss silent defects while feeling confident (`arXiv:2610.27801`), and better traces speed error-finding without raising accuracy (`arXiv:2602.16844`). So approval happens **before** execution, on concrete effects, and verification **after** execution is the harness's job. The post-execution escalation card shows the expected-versus-observed diff (9.6).

### 6.3 Snapshot

- Probes capture every resource in the manifest's `snapshot.scope`, including collateral resources (dependents). Results are stored as blobs referenced from `snapshot.taken`.
- The inverse is **derived before execution** from the snapshot (POLAR `arXiv:2610.08082`). If the manifest says `inverse_op` (or `snapshot_restore`, from M4b-1; until then it uses the irreversible column, see 6.7) but the inverse cannot be built (for example, the export failed), the call is re-classified as irreversible for this instance and re-gated.
- One capture serves the preview, the verification baseline, the collateral diff and rollback (paper_repo_analysis Q3).

### 6.4 Execute: non-interactive PowerShell, timeouts, encoding

Two execution paths, with the same rules where Gavel controls them:

1. **WAM tools** run in WAM's own `powershell.exe -NoProfile -NonInteractive -Command` child. Gavel controls the MCP call only: a deadline, and outcome `unknown` on expiry.
2. **Gavel probes and harness actions** (such as `task_restore_xml`) run through `gavel.windows.ps.run(script_id, params, timeout_s)`:
   - `powershell.exe` 5.1 by default, which matches WAM's cmdlet set and enum behaviour (`Get-WmiObject` is missing in pwsh 7); `pwsh` optional; both tested.
   - `-NoProfile -NonInteractive -NoLogo -ExecutionPolicy Bypass -EncodedCommand <base64 UTF-16LE>`. Parameters are passed as a JSON blob decoded inside the script and are never interpolated, which removes the whole class of argument-quoting defects.
   - Script prelude: `$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); $ProgressPreference='SilentlyContinue'`.
   - Output contract: `@(...) | ConvertTo-Json -Depth 6 -Compress`, enums via `.ToString()`, always an array; stderr captured separately.
   - Subprocess timeout with a process-tree kill on expiry; no console window.
   - **Prompt-block detection.** RECEIPT `arXiv:2611.01930` found that commands which prompt before acting return status 0 without acting when stdin is closed (11.5% of 158 checked invocations; 7 of 8 harnesses close input). Under `-NonInteractive` a prompt raises a host error; the runner maps it to a distinct `blocked_on_input` fault, never to success. `-Confirm:$false` is passed only by harness actions, and only **after** Gavel's own approval.

### 6.5 Settle-then-verify

```python
async def settle_and_verify(call, spec, verifier, expected, invariants, scope, t0) -> Finding:
    attempts, delay = 0, spec.poll.initial_ms / 1000
    deadline = t0 + spec.deadline_s
    while True:
        obs = await verifier.read(call)                    # independent probe, never the tool's echo
        attempts += 1
        log("settle.polled", obs)
        if in_pending_state(obs, spec.pending):            # StopPending etc. means "not yet", never a flag
            pass
        elif matches(obs, expected):
            stab = derive_stability_window(call, spec)     # 5.4: from svc_recovery/svc_triggers snapshot
            if stab:                                       # catch crash-after-start, SCM recovery, triggers
                await sleep(stab)
                obs = await verifier.read(call); attempts += 1
                if not matches(obs, expected):
                    return finding("mismatch", obs, attempts)
            collateral = diff_scope(scope.before, await scope.read(), expected, invariants)
            return finding("mismatch" if collateral else "verified", obs, attempts, collateral)
        elif in_terminal_state(obs, spec.terminal):        # settled, but in the wrong state
            return finding("mismatch", obs, attempts)
        if now() >= deadline:
            return finding("unknown", obs, attempts)       # deadline passed: unknown, NOT mismatch
        await sleep(delay)
        delay = min(delay * spec.poll.backoff, spec.poll.max_ms / 1000)
```

- **Pending states are "not yet", never a flag.** STFR: all of read-back's 0.107 false-flag rate came from late-visible writes, and on Qwen3-4B those false alarms cut success on delayed writes from .792 to .308.
- **Deadline passed → `unknown`, not `mismatch`.** LIMBO `arXiv:2609.29095`: read paths that cannot see lag induce duplicates (13.4% vs 0.8% on strongly consistent paths); waiting with a known bound works; no verification-only policy is exactly-once under late commits without a bound on in-flight time.
- **The stability re-check** catches crash-after-start (events 7031/7034), SCM recovery restarts and trigger-starts. Its length is derived per call from the snapshot (5.4), never a fixed constant: a window shorter than the longest recovery delay would report `verified` for a service that SCM restarts a minute later.
- **The collateral diff** over the whole snapshot scope flags any change not declared in `expected_effect` (EffectMatch `arXiv:2609.31301`).
- **An error result does not end verification.** A mutating call that returned an error is still verified, because a slow success can be reported as an error (audit gap) and a timeout may hide a late commit.
- Every poll is an event, so the delay is visible and settle behaviour replays exactly.

### 6.6 Receipt to the model

The receipt is delivered at `pre_model_call` as a **new user turn** appended after the raw tool result, which is kept (Outcome Monitors `arXiv:2608.19303`; "Same Error, Different Recovery" `arXiv:2611.11581`: +14.2 pts for 7–8B models on explicit errors, no gain on silent corruption).

```json
{"gavel_receipt": {
  "call": "services_stop#s12", "outcome": "mismatch", "certainty": "exact",
  "state_check": "expected service:Spooler.status = Stopped; observed Running after 3 polls over 41 s",
  "harness_action": "rolled back to snapshot; rollback verified",
  "recovery_tools": ["services_get", "services_start", "escalate"],
  "you_may": "stop and call escalate(reason) if you cannot make progress"
}}
```

- Wording is **state-oriented** ("the machine's state is not what the change should have produced"), not "the result may not match". STFR's discussion hypothesises that the latter wording taught Haiku to distrust its correct re-reads (partial-write success fell from .450 to .050 when the contract was added to read-back).
- `recovery_tools` and explicit permission to stop or escalate are always present. Outcome Monitors: restoring the list gave +11.4 pp. SilentGuard: abstain permission alone cut wrong answers from 70.1% to 18.2%. Selective quitting `arXiv:2510.16492`: an explicit quit instruction raised safety +0.39 (0–3 scale) for −0.03 helpfulness.
- The diff detail (`state_check`) is **configurable** (`receipt.detail: diff | fixed_notice`). Outcome Monitors found diagnostic detail made no detectable difference on read faults (underpowered); STFR hypothesises it helps on writes. The bench tests this instead of assuming it (11.5).
- The system prompt does **not** promise that Gavel verifies everything. LIMBO: an annotation promising verification shifted one model from escalating to retrying, and late-commit duplicates rose from 50% to 71%.
- **Gated intervention.** Transient loud errors that usually self-recover get a plain error result, not a receipt (`arXiv:2610.36471`: 725 of 1,403 error events self-recover; CIR `arXiv:2610.00372` leaves correct trajectories untouched). Receipts are for verification findings.

### 6.7 Response policy by certainty and risk

Following SilentGuard's Eq. 2 (withhold on exact checks, warn on heuristic ones) and STFR's "stopping beats nudging when a wrong commit is costly" (Qwen3-8B dropped writes: wrong-commit rate 0.958 with no check, 0.567 with read-back plus recover, 0.050 with read-back plus abstain):

| Outcome | `risk: read` | `write`, reversible | `destructive`, reversible | irreversible |
|---|---|---|---|---|
| verified | allow | allow | allow | allow |
| mismatch, exact | receipt | rollback → verify → receipt to model | rollback → verify → **escalate** | **escalate** |
| mismatch, heuristic (collateral only) | receipt | receipt + escalate | escalate | escalate |
| unknown | receipt | ledger open; receipt; re-issue blocked | ledger open; **escalate** | ledger open; **escalate** |
| rollback's own verification fails | n/a | **Halt** + escalate | **Halt** + escalate | n/a |

`reversibility: inverse_op` counts as reversible here, and from M4b-1 so does `snapshot_restore` (D13: the scheduler XML restore runs as a `gavel-actions` harness action, 5.5); `compensate` uses the irreversible column (owner decision, 2026-12-12). A rollback still needs a reversible snapshot, else the response is escalate; a `snapshot_restore` call whose snapshot cannot be reversible is refused before dispatch.

- Default for reversible `write` mismatches: auto-rollback without asking (open question 15.7). The bench measures escalate-only against rollback (governance report, Stage 6).
- Harness repair is never reported as verified unless its own read-back passes. SilentGuard's auto-repair returned 102 wrong answers, 49 of them marked verified.
- Detection is not repair. On Qwen3-4B, read-back had no effect on success (+0.004, p = 1.000) although it detected the faults. Harness-side rollback is the one response that does not depend on the model's repair skill. That it helps small models most is an inference to test, not a measured result.

### 6.8 Idempotency keys and the unknown-outcome ledger

- **Intent key** = `sha256(JCS({run_id, tool, canonical_args, approval_id}))`, minted by the harness at dispatch. Models mint new ids (`arXiv:2611.31554`) and key reuse is phrasing-sensitive (`arXiv:2610.15884`), so the model never carries keys. WAM accepts no idempotency key, so the key is enforced **harness-side** through the ledger (events, plus the persisted store `<runs_dir>/ledger.sqlite`: the runs dir is per configuration, the package dir is not; M4b-1 D18).
- **Ledger states.** WAM's gated tools are two calls (the tool call returns a `confirmationId`; `confirm_action` executes it). The ledger tracks both phases, because "WAM holds a request" and "WAM may have executed" need opposite recovery:

```
requested ──(confirmationId received)──> wam_pending ──(confirm_action sent)──> dispatched ──> verified | mismatch | rolled_back | unknown
    │                                        │
    └─> cancelled / expired                  └─> cancelled (cancel_action) / expired (WAM TTL or WAM restart)
```

| State | Meaning | Recovery rule |
|---|---|---|
| `requested` | first call sent; no `confirmationId` seen yet | Nothing has executed (WAM's gated tools only store a closure). Query `pending_actions`; if a matching entry exists, `cancel_action` it; mark `cancelled`. Never confirm an entry Gavel did not see issued. On a WAM restart it becomes `expired`, as `wam_pending` does: the request died with WAM (M4b-1 D16). |
| `wam_pending` | `confirmationId` issued and checked against `pending_actions`; not confirmed | Safe either way: re-confirm (if the approval token is still valid and `pending_actions` still matches `(tool, params)`) or `cancel_action`. Nothing has executed. |
| `dispatched` | `confirm_action` sent (whether or not its response arrived) | **Reconcile by probe only, never blind re-dispatch.** Run the verifier: a match closes as `verified (late)`; a terminal non-match is `mismatch`; otherwise `unknown`. |
| `unknown` | settle deadline passed or reconcile inconclusive | Stays open. The `Ledger` gate denies an identical intent until a later reconcile settles it. |

Concrete cases:
- **First call succeeds, `confirm_action` times out:** the entry is `dispatched` (the confirm may have executed). Reconcile by probe.
- **`confirm_action` executes but its MCP response is lost:** `dispatched`. The verifier sees the new state and closes it as `verified (late)`. This is the `post_commit_pre_ack` / `lost_ack` case.
- **Gavel crashes between `confirm_action` and verification:** there is no resume (15.1): the next run inherits. At its startup, after the startup gates, it reconciles every inherited `dispatched` entry by probe before the run can continue or report (see the persisted store below). WAM runs as Gavel's stdio child, so it dies with Gavel. Its in-memory `confirmationId`s are gone, and inherited `requested` and `wam_pending` entries become `expired`, which is safe because nothing executed.
- **Approval wait outlives WAM's 5-minute confirmation TTL** (the first call runs before the card, to show "server says"): confirm returns "expired". Gavel requests a new `confirmationId`, checks it against `pending_actions` and the same `args_hash`, and confirms. The human approval binds the `args_hash`, not the WAM id, so no re-approval is needed. A mismatch between the new request and the approved one is a Deny.
- **Rules** (LIMBO's recommendations; "Idempotency Is Not Recovery" `arXiv:2611.23353`, validated on Windows and Linux: 0/200 repeated effects with a ledger plus reconciliation, against 117/200 for simpler baselines):
  - no transparent client retries on tools with `retry_safe: never` or `verify_first`;
  - the `Ledger` gate denies an identical intent while an earlier one is `requested`, `wam_pending`, `dispatched` or `unknown`, and names the reconcile path;
  - reconcile = run the verifier again; if it now matches, close as `verified (late)`;
  - the `output` hook blocks a "done" claim while any entry is open; `run.finished` lists open entries.
- **The persisted store (M4b-1 D18, D19, F3).** `<runs_dir>/ledger.sqlite` (`gavel/core/ledger_store.py`) indexes every run's entries: `entries(intent_key PRIMARY KEY, run_id, run_dir, step_id, call_id, server, server_fp, tool, args_json, args_hash, target, state, failure_phase, manifest_hash, snapshot_ref, closed_by, machine_id)`; `run_dir` is stored relative to the store's folder (absolute when outside it) and always resolved against that folder, never the current directory, so liveness is judged the same from any cwd (final review I2). An entry is upserted **before** each open or advance is logged and **after** each reconcile, so a crash leaves the store at least as open as the log (an advance to `expired` or `cancelled`, where nothing ran, may reach the store before the log). A live run's executor refuses a store unless its process holds the run dir's owner lock. `server_fp` is `sha256(JCS(spec.fingerprint()))` of the server the entry was opened on: its impl and launch facts (the scenario hash and state-file identity for WinSim, the `WAM_PIN` fields for real WAM; M4b-2 adds the checkpoint and guest identity). `machine_id` names the machine behind it whatever its other launch facts (`winsim:<state-file id>` now; the guest identity in M4b-2). Only a server whose machine outlives the run has its entries stored and inherited (`servers.persists`): a WinSim with a state file, real WAM and the other real impls; never a WinSim without a state file (a fresh machine at every launch) nor the in-process test fake (final review I1). Replay never opens the store.
  - **Inheritance scope.** Each live run holds an exclusive OS lock on `<run_dir>/.owner.lock` for its whole life (`gavel run` takes it first). At startup, after the startup gates and never on a server restart, the run adopts each open store entry whose owner is dead (its lock can be taken) and whose `server_fp` equals a configured server's exactly, in `run_id, intent_key` order, each claimed atomically in the store (`BEGIN IMMEDIATE`, still the dead run's and still open) before anything is logged, so of two runs adopting one entry exactly one gets it. A WinSim entry is never inherited by real WAM, nor the reverse, and two live runs on one runs dir never adopt each other's entries. Each is logged as `ledger.opened{…, state: <stored>, manifest_hash, inherited_from: {run_id, intent_key}}`, with its args and the dead run's snapshot (copied into this run's blob store) as blobs; this run owns it from then on. `requested` and `wam_pending` expire; `dispatched` and `unknown` are verified once more with the current manifest (a different `manifest_hash` or `args_hash` leaves the entry `unknown` for the whole run, never verified again by that run, and only the owner's `gavel ledger close` resolves it): `verified (late)`, `mismatch` or still `unknown`. Replay takes the inherited entries and their snapshots from the recording.
  - **Escalate only.** An inherited outcome never drives the 6.7 response: anything but `verified` goes to the human on the post-execution escalation card as `escalate`, never `rollback_then_escalate`, a rollback ticket or a retry, because nobody in this run approved that call. While an inherited entry is open, the `Ledger` gate denies an identical `(server, tool, args_hash)` and the `output` hook halts the run.
  - **Re-reconcile per batch.** At each batch start every `unknown` entry is verified once more with a single read (a one-poll settle: deadline 0, no stability window; its `settle.polled` and `verification.completed` carry `reconcile: true`). A late match closes it `verified (late)`; a mismatch closes it and escalates (escalate only, as above).
  - **Environment revert.** `LedgerStore.invalidate(machine_id=..., reason="env_reverted")` marks every open entry on that machine (whatever the seed, fault or other launch facts of the run that opened it: final review I3) `unknown` with `failure_phase: env_reverted`. The next run logs each once as `ledger.opened{state: unknown, failure_phase: env_reverted, inherited_from}`, escalates it as an inherited unknown (no new event kind), keeps none open, lists each in the run's final report (`env_reverted`, with `carded: false` when no card could show it) and closes it in the store (`closed_by: env_reverted`): the machine it described no longer exists. `WinSimEnv.revert` calls it (M4b-1 Task 12) while it still holds the state-file lock, right after the write; a write that fails is `EnvError("write_failed")` and invalidates nothing. M4b-2's `HyperVEnv.revert` will call it.
  - **Owner-only close.** `gavel ledger list [--runs-dir D]` prints the open entries (escaped). `gavel ledger close INTENT_KEY [--runs-dir D]` marks one closed (`closed_by: owner`) and touches no machine; it refuses (exit 2) while the entry's run still holds its owner lock, and unless stdin is a TTY and the owner types the intent key back. It is the resolution path for an inherited `unknown` that never settles.
- **Failure phase** is recorded per entry: `pre_dispatch`, `mid_mutation`, `post_commit_pre_ack` (UndoBench `arXiv:2610.05622`: recovery is phase-dependent; naive retry duplicated effects in 53.33% of lost-ack trials). One effect per tool call keeps most WAM calls out of "partial mutation" territory.

### 6.9 Final report

`run.finished` carries a three-way list (Evidence-Guided Recovery `arXiv:2610.41453`): **verified done**, **believed done but unverified**, **unknown**, plus a claimed-versus-ledger diff (OverclaimBench `arXiv:2609.20812`; LIMBO: agents reported success in 90% of the episodes in which they had duplicated an effect). The CLI prints it after every run. `verified: true | false | unknown` stays attached to every tool result through masking and any summarisation (Silence Is Endorsement `arXiv:2609.20211`: removing "unverified" provenance raised approval of risky actions from 9% to 98% for Qwen2.5-14B).

---

## 7. Tool interface layer

Amended 2026-12-14 (M6 research, owner-approved): the fourteen proposals of `reports/Small model tool interface research.md` are adopted below. Most of that evidence was read at abstract level; claims seen only in search snippets keep their [unverified] mark.

Two tool-interface findings shape this layer. Native JSON function calling is not optimal for small or open-weight models, and no production harness adapts the interface to the model (tool-interface layer note). And small-model failures concentrate in **argument and entity binding, omitted calls, multi-step dependencies and repetition after failure**; wrong-tool choice is real but smaller. Across 60 tasks and 5 backends every method had 0.0% wrong-tool error while baselines took wrong-entity actions in 24.0–26.0% of runs (`arXiv:2606.30531`); in 15 local 0.36B–8B models, 87% of repeated failed calls were invalid-argument calls (`arXiv:2612.08648`); about 68% of sampled qwen2.5:3b/7b and Functionary-Small failures were omissions, prose where a call was needed (`arXiv:2601.16280` [unverified]); 127 of 357 usable cells of a 1–9B ladder produced none of their declared artifacts, 85 of them exiting normally (`arXiv:2611.21407`). M6's measurement weight is therefore on arguments, entities, omissions and repetition, with selection as one factor among them. Gavel makes the interface **model-adaptive and visible**: every adaptive choice (exposed set, candidate order and its seed, argument mode, thinking arm, render policy) is logged, replayable and A/B-able, and none of them can widen what a call is allowed to do: everything the model proposes still passes `ArgValidate` and the full gate chain.

### 7.1 Model profiles

```yaml
# gavel/profiles/qwen3-8b.yaml, with the M6 fields at the values a small profile would choose
name: qwen3-8b
provider: ollama                   # ollama | openai_compat | anthropic
model: "qwen3:8b"
num_ctx: 16384                     # set explicitly (Ollama's small default is a known failure cause)
size_class: small                  # small | frontier (default frontier)
tool_format: nlt_two_phase         # native | nlt_two_phase | text_fallback (default native)
exposure: category_then_tools      # all | category_then_tools (default all); topk is refused at load
exposure_k: null                   # 1-64; set once from completeness@k on the golden set (7.2), about 10-16; then fixed, never tuned
candidate_order: seeded_shuffle    # fixed | seeded_shuffle (phase-1 candidate list; seed logged, 7.3); rotate:<n>:<tool> only for probes (7.7)
arg_mode: null                     # schema_constrained | prompt_json_validated | think_then_constrain; no default until the M6 bench decides (7.3)
arg_context: full                  # full | minimal (IFFC-style argument call, 7.3; benched)
thinking: null                     # off | selection_only | both; a bench arm, no default until the bench decides (7.3)
think_budget: null                 # {selection, arguments}: thinking-token cap per phase; required when thinking is on; set by the bench
context_policy: {failed_call_render: echo}   # echo | describe (7.6); spill_tokens / preview_lines: top-level, optional (8.4)
```

Shipped names differ from the first sketch of this section: `name` (not `id`), `provider: ollama` (not `ollama_native`) and `num_ctx` (not `context: {num_ctx, working_target}`) are kept. Not in the profile: `mask_window` and `remask_every` (masking is M7) and `price` (M5, with the cost tracker).

The frontier profile uses `tool_format: native`, `exposure: all`, `candidate_order: fixed`. No shipped profile sets `spill_tokens` or `preview_lines`, so every profile uses the defaults, 2000 and 20 (8.4, M4a C10). Every field added in schema v2 is left out of the profile hash while it equals its default, so a shipped profile hashes as it did before.

A profile refuses to load (`ProfileError`, fail closed: no silent default) when a field its format needs is `null`, or when its fields contradict each other:

| `tool_format` | Needs | Must be |
|---|---|---|
| `native` | nothing | `arg_mode` null; `arg_context` `full`; `thinking` null, `off` or `both` (`selection_only` has no meaning for one call) |
| `nlt_two_phase` | `arg_mode`, `thinking` | `size_class: small` |
| `text_fallback` | `thinking` `off` or `both` | `arg_mode` null; `arg_context` `full`; `size_class: small` |

- `size_class: small` on `ollama` needs `thinking`: Ollama thinks, uncapped, when `think` is omitted.
- `exposure: category_then_tools` needs `exposure_k` and `size_class: small`. `candidate_order: seeded_shuffle` needs `sampling.seed`.
- `thinking` `selection_only` or `both` needs `think_budget` for the phases it thinks in (`both` on `nlt_two_phase`: selection and arguments).
- `anthropic`: `native`, `thinking` null, `failed_call_render: echo` only (the provider blocks would echo the call). `openai_compat`: `thinking` null or `off`. `schema_constrained` and `think_then_constrain` need `ollama` or `openai_compat`.

Overrides: `load_profile(name, overrides)` applies a mapping of the v2 fields and `seed` (which sets `sampling.seed`) before checking; any other key is refused. `gavel run --arm A|B|C|D` fills `tool_format`, `exposure` and, for C and D, `candidate_order` (the 2x2 of 7.3; `ARMS` never sets `thinking`), and `--set KEY=VALUE` (a YAML scalar or flow mapping, repeatable, after `--arm`) sets any other. Non-empty overrides are recorded in the fingerprint as `config.profile_overrides`, and budgets that differ from the defaults as `config.budgets`, so replay rebuilds the exact profile and budgets. `arg_mode` replaces the earlier `args_decoding: json_schema | gbnf | none`: how the grammar is applied (Ollama `format` with a JSON schema, or llama.cpp GBNF) is an adapter detail of `schema_constrained` and `think_then_constrain`, not a profile choice. The profile hash is in the config fingerprint. Profiles are chosen by model id and logged in `run.started`.

### 7.2 Per-model tool exposure (`gavel.tools_list` + `pre_model_call`)

- **Frontier:** the whole visible catalogue (about 30 tools after hiding), always in the same order, so the prefix cache holds.
- **Small:** two-stage, category first. The categories come from WAM's modules (services, events, scheduler, processes, network, diagnostics, observability) plus `gavel`. Phase 1 asks for one or two categories in plain text, in one call; phase 2 exposes the tools in them plus their dependency closure, up to `exposure_k` (about 10–16, not the earlier 3–8). A hand-built hierarchy needs no clustering (MCP-Zero-style server→tool routing, `arXiv:2506.01056`). Seven crisp categories and one call is the regime the evidence supports: a taxonomy helped crowded candidate sets by up to 12 points Pass@0.75 across 4 models (MCPacific `arXiv:2610.05319`), and exposing 5 of 128 tools beat the full registry in 21 of 24 model–environment pairs (TRACER `arXiv:2610.21267`), though it lost in 3 of 24, by up to 2.2 points.
- **Fixed `gavel` core, always first.** Every small-profile phase-2 prompt starts with the same byte-stable block: `escalate`, `finish`, `read_artifact`, `grep_artifact`, and two escape-hatch tools, `search_tools(query)` and `list_category(name)`. Both are `impl: local`, `risk: read`, deterministic (lexical search over names, verbs and descriptions of the visible catalogue; no LLM, no embedder), and they never return a hidden tool. `search_tools` scores each visible tool by how many distinct `[a-z0-9]+` query tokens occur among its name parts (split on `_`) and its shown description's tokens, and returns the top 5 with a score above 0, ordered by (−score, name), as `{"tools": [{name, category, summary}]}` (`summary`: the first sentence, at most 160 characters); `list_category` returns a category's visible tools in the same shape, or an error naming the known categories. A tool they return joins the exposed set from the next model call. Their calls are ordinary `tool.proposed`/`tool.result` events, so replay serves them like any read. Keeping the block byte-stable and first lets Ollama reuse part of the prefix (a fixed 3-tool gateway over about 8,200 tools cut input tokens 17–40% against a fixed 100-tool list with completion unchanged, `arXiv:2610.23707`; gains "depend on workload coverage and provider caching", `arXiv:2609.22218`). No paper measured prefix-cache loss from dynamic tool sets directly; this layout is an inference.
- **Dependency closure.** Exposing a mutating tool also exposes the model-visible read tools its preconditions and verification need, declared per tool in the manifest (`exposure_closure`, 5.2): `services_stop` brings `services_get` (and `processes_list` where the manifest says so). Harness probes stay harness-only (15.11); the closure adds model-visible reads only. The evidence: completeness@10 was 0.58–0.67 for single-target queries but 0.08–0.17 for queries needing four or more tools, AppWorld tasks with a complete retrieved set succeeded 21 of 21 times against 2 of 39 for incomplete sets, and an LLM-navigated hierarchy "finds the target API but stops before collecting its prerequisites" (`arXiv:2610.41905`).
- **The exposure rule (M6 D7, `gavel/core/exposure.py`, pure).**
  - *Category parse.* `parse_categories(text, known)` finds the known categories (`gavel` excluded) in the phase-1 answer as case-insensitive whole words, in order of first appearance, and keeps the first two. It is `strict` when the text holds only those names and separators (commas, whitespace, "and"), `recovered` when it holds anything else, and `failed` when it names none; then the step offers the core block, whose escape hatch is in it, plus the groups of earlier `search_tools`/`list_category` results (fail closed: nothing is guessed; what the model searched for stays offered, F14).
  - *Groups under `exposure_k`.* For each chosen category in answer order, then each of its tools by name, the tool and its closure members (those in the catalogue) form a group. A group is added whole while the non-core tools number at most `exposure_k`, and skipped whole otherwise, and later groups are still tried. A closure is never split from its tool. Tools added only by a closure are `closure_added`. The exposure lists its non-core tools sorted by name; the core block is shown apart, first.
  - *Search groups are exempt from `exposure_k` (F14).* `searched_names(events, step_id)` reads every tool name in a `search_tools` or `list_category` result that server `gavel` answered without error before the step began. Each one still in the catalogue joins the exposure as a group (the tool plus its closure), listed in `search_added`; the model asked for it, so the k cap never drops it. A searched name no longer in the catalogue (hidden, or dropped by a re-list) is listed in `search_dropped`, never silently lost. A searched core tool is shown in the core block already.
  - *Core block.* `core_specs` takes the specs of `CORE_BLOCK` in its order, skipping those the registry lacks; `core_hash` is sha256(JCS) of them.
  - *Seed and order.* `order_seed(run_seed, step_id, phase) = int(sha256_hex([run_seed, step_id, phase])[:13], 16)`, with `run_seed = profile.sampling["seed"]`: 52 bits, so the seed is a JCS-safe integer that is logged and hashed as one (a 16-digit cut exceeds 2^53, which JCS refuses). `seeded_order(names, seed)` is a Fisher–Yates shuffle, i from the last index down to 1, whose j is `int(sha256_hex([seed, i])[:16], 16) % (i + 1)`: independent of the Python version, `PYTHONHASHSEED` and `random`. `rotated_order(names, target, n)` (for `rotate:<n>:<tool>`, probes only, 7.7) puts the target at 0-based position n and keeps the others in their given order. The shuffle applies only to text candidate lists (NLT selection, text fallback); a native `tools` list is the core block, then the exposure sorted by name, for the prefix cache.
  - *Completeness.* `completeness(exposed, required) = |exposed ∩ required| / |required|`, and 1.0 when nothing is required.
- **Completeness, measured once.** Each golden task carries a `required_tools` label (the full tool set a correct solution uses). M6 reports phase-1 completeness@k against it (11.7) and picks `exposure_k` once from that curve, then holds it fixed: a significance gate on eight local 4–8.8B [unverified sizes] models passed for retriever choice but failed for retrieval depth K and for the tool-description variant (`arXiv:2612.17474`), so K is not a knob to tune on bench results.
- **Top-k retrieval** (BM25 on names and verbs plus an embedder) is the fallback when a category holds too many tools. ToolRet `arXiv:2503.01763` shows generic embedders are poor at tool retrieval, so retrieval is measured on Gavel's own golden prompts before it is trusted; if it is ever needed, index intent queries generated from those prompts (Toollery `arXiv:2609.22218`; a set-level retriever trained on 75–90 in-domain queries beat an LLM-navigated hierarchy, 0.58 vs 0.40, with zero LLM calls, `arXiv:2610.41905`).
- Evidence: RAG-MCP `arXiv:2505.03275` (selection 13.62% → 43.13%, prompt tokens −50%+); Less is More `arXiv:2411.15399` [unverified on abs page] (model states needed tools first; up to 70% less execution time on edge devices).
- The log records why each tool was exposed (`context.rendered.exposure: {phase1_answer, categories, closure_added, search_added, search_dropped, tools, core_hash, order_seed, candidate_order}`). Render is a pure function of the log (8.1), so replay re-derives the same set and order and diffs it. The landscape note calls showing this step by step a USP angle.
- Cache trade-off: changing the exposed set or the candidate order changes the prompt after the core block. For local models this costs latency only, which is accepted in the small profile. Context budget stays explicit: with 28 tools at 8K context JSON schemas overflowed and exact match averaged 2.6% across 14 local models, while at 32K 4 of 5 models moved by 1 pp or less (`arXiv:2605.26165`); an uncapped 262,144-token context made a 7.1 GB model hold 51 GB, which looked like model timeouts (`arXiv:2609.21341`).

### 7.3 Two-phase natural-language selection, then arguments in a benched mode (small profile)

- **Phase 1 (selection, free text):** the model sees the task, recent context and the candidate tools with one-line descriptions, and answers `tool_name: YES/NO` per candidate, one line each and no other lines (NLT, `arXiv:2510.14453`: +18.4 pp tool-calling accuracy, 70% lower variance across 10 models; replication `arXiv:2607.03953`: +14.9 pp overall, +24.0 to +43.1 pp for small, reasoning and non-native models, but smaller or reversed for GPT-5 and Gemini 2.5 Pro). No Oct–Dec 2026 paper compares NL and JSON calls on ≤14B models, and Qwen3-8B's native calling is not broken (BFCL v4: native beats its prompt mode by +2.1 overall and +8.4 multi-turn; format sensitivity 16.5 points against 67.5–81.5 for four other ≤12B models), so NLT's gain on Qwen3-8B may be smaller than the replication's small-model range and arm A is a serious baseline.
- **Candidate order is shuffled per call** (`candidate_order: seeded_shuffle`). The `gavel` core stays first and fixed; only the phase-1 candidate list is permuted. The seed is drawn from the run seed and the step, and the seed and the resulting order are logged in `context.rendered.exposure` (`order_seed`, `candidate_order`); replay uses the logged seed and never redraws. Position becomes a measured factor instead of a hidden confound: rotating the correct tool through all 10 positions raised accuracy for four Qwen3 0.6B–4B models in 7 of 8 model × decoding cells, by up to +23.3 points for Qwen3-0.6B, the first slot being the worst (`arXiv:2612.17348`; shown for ≤4B, not 8B; the paper's v1 date, 25 Aug 2026, is at odds with its ID prefix; a snippet's claim that the penalty is "largely driven by the constraint" is [unverified]).
- **Phase 2 (arguments, mode benched):** for the one chosen tool, the model fills arguments in one of three `arg_mode`s, and no mode is the default until the M6 bench decides:
  - `schema_constrained`: decoding under a grammar generated from the tool's input schema (Ollama `format` with a JSON schema, or llama.cpp GBNF);
  - `prompt_json_validated`: free generation of a JSON object, parsed and checked deterministically by `ArgValidate` (7.6);
  - `think_then_constrain`: the model reasons free, then a second, short constrained call packages the arguments ("reason free, constrain late").

  The reason is that hard schema decoding guarantees validity but can wreck accuracy: Qwen2.5-1.5B's executable accuracy on a calendar tool fell from 91.5% to 48.0% with both conditions 100% valid, and wrong-but-valid answers rose from 49.5% to 88.9% on 0.5–1.7B models; "delayed packaging" is the recommended mitigation, though a tax remains at about 3B (The Constraint Tax `arXiv:2605.26128`). An Outlines and XGrammar sweep over 0.6B–4B models raised validity to 100% while content accuracy lagged and multi-step calling was "resistant" (`arXiv:2609.23742`); constraining the tool-name decision repaired format, not judgement, and cut abstention accuracy by up to 29.5 pp (`arXiv:2608.13959`). None of these tested 7–14B models, so the tax on qwen3:8b is unmeasured, not safe. Earlier support for constraining only arguments ("Let Me Speak Freely?" `arXiv:2408.02442` [unverified this session]; a blog result that GBNF did not rescue quantized accuracy is low-weight [unverified]) is superseded by these measurements. Whatever the mode, the arguments go through `ArgValidate` and the gate chain; a grammar never replaces validation.
- **Minimal argument context (`arg_context: minimal`, IFFC-style):** the argument call sees only the task, the chosen tool's schema and the recent observations relevant to it, not the full history. Text-mode function calling in a small reasoning model beat native calling for Qwen-3 8B with thinking on BFCL V3 Live, 83.3 vs 75.5 (IFFC `arXiv:2608.22472`; Qwen-3 1.7B trailed on Live). This is an untested hypothesis for 8B, benched only in arms C and D. The minimal view is produced by render (8.1) and logged as `context.rendered{view: "minimal_args", included}` with the event ids it kept, so replay reproduces it.
- Both phases are first-class `model.request`/`model.response` events; replay serves both. Each `model.request` records `phase`, `arg_mode`, `arg_context` and the thinking arm.
- **Selection and arguments in the step driver (Task 9).** Arms C and D (`tool_format: nlt_two_phase`) make a `selection` call and an `arguments` call, D after a `category` call, each with `tools=()` and its prompt (`selection.md`, `arguments.md`) as the trailing `user` message. The selection prompt lists the core block first, in order, then the exposure in the profile's `candidate_order` (`fixed`: sorted; `seeded_shuffle`: the seed from the run seed, the step and `selection`, D7); the logged `context.rendered.exposure` holds `order_seed` (null when fixed) and `candidate_order` (the exposure's resulting order). `model.response{parse, chosen, yes}` of a selection holds how the `name: YES|NO` lines were read (anchored at the line start, so "I'd say x: yes" is `failed`), the first YES (`chosen`) and every YES. The arguments call is made for `chosen` only; its `model.request` carries `arg_mode` and `arg_context`, and the answer is read as one JSON object (`strict`, `recovered` from exactly one fenced or bare object, else `failed`; two candidates are never resolved). The one call, `call_0`, becomes a `tool.proposed` like any other. A step whose selection or arguments could not be read proposes no call: the run goes on, the next request carries the failed-parse line (8.1 rule c), and three such steps in a row halt it (`parse_failures`). A selection with no YES proposes no call: it is an omission, re-asked once and then ending the run with the answer as text (see the omission bullet below).
- **Argument modes, thinking and the minimal context in the step driver (Task 11).**
  - **Modes.** `prompt_json_validated`: one `arguments` call, no schema, read as one JSON object (D9). `schema_constrained`: the same call with `response_schema` = the chosen tool's input schema without `$schema` (the adapter applies it, e.g. Ollama `format`). `think_then_constrain`: an `arguments` call with `part: reason` (free text, no schema, thinking per the arm; prompt `reason.md`), then, after a between-calls budget check, an `arguments` call with `part: pack` (the schema, `think: false`, `max_tokens = PACK_MAX_TOKENS = 512`; prompt `pack.md` holds the reason part's text). Only the pack answer is read as JSON. In every mode the object becomes `tool.proposed` and passes `ArgValidate` and every gate; a grammar never replaces validation.
  - **Thinking.** `think` follows the profile's `thinking` and is a boolean on every Ollama request (`false` when not thinking, never omitted): `off` never; `selection_only` the `selection` and `single` phases; `both` every phase but `category` and the `pack` part. A provider with no `think` control (anything but Ollama) is sent `None`, and its profile may only say `off`. A thinking phase's `max_tokens` is `think_budget.<phase> + ANSWER_ROOM` (`ANSWER_ROOM = 512`; `single` uses the `selection` budget), so a capped phase can still answer; a non-thinking phase keeps the profile's `max_tokens`. Every small-profile `model.request` records `thinking` (the arm), and a request that thinks has its response log `think_capped`, `thinking_tokens`, `thinking_tokens_estimated` (Ollama's count is an estimate) and `answer_tokens` (`output - thinking`, never below 0). `stop_reason: max_tokens` with non-empty thinking is `think_capped`: a failed parse, never continued, never an omission, and any call the response holds is not used. The step proposes no call, counts toward the 3-in-a-row `parse_failures`, and the next request carries the failed-parse line (8.1 rule c). A re-ask inherits its phase's `think`.
  - **Minimal argument context.** With `arg_context: minimal` the `arguments` call (and both parts of `think_then_constrain`) is built from the first `input.received` text, the model-call `tool.result`s of the previous step and the latest result of each tool in the chosen tool's closure (at most 4; when the previous-step and closure results together exceed 4, the oldest in log order are dropped, whichever kind they are), shown as user messages as a full view shows a result, then the phase prompt. It is logged `context.rendered{view: "minimal_args", included: [seq, ...]}`; every other small-profile call logs `view: "full"`.
- **Step anatomy (M6 D8).** Every model call of a step is one `context.rendered` + `model.request` + `model.response`, each carrying the call's `phase` (`category | selection | arguments | single`) and, for the two parts of `think_then_constrain`, its `part` (`reason | pack`). Arm A makes one `single` call; arm B a `category` call (phase 1 of 7.2: the model names one or two categories), then a `single` call; arms C and D add `selection` and `arguments`. A `size_class: frontier` profile writes none of these fields. Tools run only after the step's calls, so no phase call dispatches one.
- **`PHASE_LAYOUT`** (`gavel/core/phases.py`) fixes where each phase prompt sits and which tools each phase carries: every phase request is the rendered history (the steps before this one) plus the phase prompt as one trailing `user` message. `category`, `selection` and `arguments` requests carry no tools; `single` carries the native tools, the core block first and then the exposure sorted by name. The prompt files are resources under `gavel/prompts/phases/v1/`; the layout and every prompt file are hashed into the fingerprint's `phase_prompts_hash` (small profiles only). The category answer is logged `model.response{parse, categories}`, and the `single` call's `context.rendered.exposure` names that response (`phase1_answer`, its seq). A failed category parse offers the core block and the searched groups (7.2). Every name in the logged exposure is offered; a name the port does not offer refuses the step (fail closed).
- **The budget between calls.** Before every call after a step's first, the driver checks the token and wall budgets again; when one is exceeded it makes no further call and the run ends `budget_exhausted` with that budget's reason (`budget:tokens`), as the budget gate's tick does; the reason is in `run.finished` (the check is the driver's, so no gate `decision.made` is written). A refusal (`stop_reason: refusal`) in any call of the step ends the run `refused`.
- For frontier models, `native` stays the default. Programmatic tool calling (PTC, `arXiv:2608.06370`: matched or beat JSON in 11/14 models on BFCL v4, 13/14 under parallel fan-out) is a later frontier-only mode, because it needs a safe code sandbox on Windows (7.8).
- **Text fallback** for models without a good tool parser: a fenced JSON block parsed from text, with STFR's rule of ending the episode after 3 consecutive parse failures (Qwen3-4B failed to parse in 1,895 of 6,840 STFR episodes). Three additions:
  - **Strict and recovered parses are logged apart** (`model.response{parse: strict | recovered | failed}`), because on CPU only 5 of 1,000 raw sub-2B responses were directly parseable JSON and scores "depend almost entirely on the recovery parser" (`arXiv:2609.07370`).
  - **Omission detector:** a response with no tool call where the step needed one (prose with no `finish`, `escalate` or tool call, decided deterministically from the response, never by a model) is logged `model.response{omission: true}` and re-asked once with the arm's own selection call (a `single` call under arms A and B), the same request plus the fixed `reask.md` nudge as one more trailing `user` message (`model.request{reask: "omission"}`); the token budget is checked before the extra call, and a failed selection parse is a parse failure, not an omission. A second omission takes the normal no-call path: the text is the output and the run completes. Omissions were about 68% of sampled small-model failures (`arXiv:2601.16280` [unverified]), and low-bit quantization breaks whether-to-call before which-tool (`arXiv:2608.06564`).
  - **The fallback call and its parse (M6 D9, `gavel/core/phases.py`).** With `tool_format: text_fallback` the step's one `single` call carries no native tools (`tools=()`): `fallback.md` lists each candidate with its summary and its argument schema, in the core block then the exposure in the profile's `candidate_order` (a seeded shuffle uses `order_seed(run_seed, step_id, "single")`; `order_seed` and `candidate_order` are logged in `context.rendered.exposure` as for the NLT arms), and asks for one JSON object `{"tool": str, "args": object}` in one fenced block. The reading is the same finder as the JSON arguments (`parse_json_object`, one `object_candidates`): `strict` when the stripped text is the one object; `recovered` when exactly one candidate parses, a candidate being a fenced `json` (or bare) block, or a **bare** object, that is a balanced top-level `{...}` lying outside every fence (an object inside a fence is counted once, as its block); **two or more candidates are `failed`**, a fenced block plus a bare object included, and the parser never picks one. An object of any other shape (extra keys, a missing or empty `tool`, `args` that is not an object) is `failed`. The response logs `parse` and `omission`; a `failed` parse proposes no call, counts toward the 3-in-a-row `parse_failures`, and the next request carries the failed-parse line "one fenced tool call" (8.1 rule c). A response with no candidate object at all is an omission (re-asked once as above; the second takes the normal no-call path). A read call is proposed as `call_0` and goes through `ArgValidate` and every gate unchanged. The one case that logs `parse: failed` together with `omission: true` is a response with no candidate object: it is an omission, so it does not count toward the streak (every other `failed` parse does). The next step's history shows the model the text it wrote and then each result as a user message, under every arm (8.1, text fallback render).
  - **No parser-only shortcut:** a recovered call is a `tool.proposed` like any other and goes through `ArgValidate` and every gate. A permissive recovery parser is an attack surface ("Tool-Call Smuggling" `arXiv:2611.30624` [unverified]).
- **Thinking is a bench arm with a cap.** Three arms: `off`, `selection_only`, `both` (selection and argument phases), each with a per-phase thinking-token cap (`think_budget`; enforced through the request's token limit where the provider has no separate thinking cap). A phase that hits the cap is logged `model.response{think_capped: true}` and handled as a failed parse, never continued silently. Each `model.response` records `phase: category | selection | arguments | single` (and `part` when set) and its thinking-token and output-token counts separately. The earlier default, think in selection and keep the argument phase short, is now one hypothesis among three: in IFFC's BFCL V3 table thinking lifted Qwen-3 8B on Live from 74.5% to 83.3% (+8.8 pp), and the authors say the trace aids argument parsing and schema adherence (`arXiv:2608.22472`), which points at the argument phase; against that, native Qwen3 thinking "routinely exhausted the generation budget before producing an action" (`arXiv:2610.31483` [unverified]) and lowered Qwen3-14B's tool-search F1 from 0.443 to 0.392 (`arXiv:2609.30906` [unverified]). No 2026 paper separates thinking's effect on selection from its effect on arguments.
- **Pre-registered primary experiment: the 2×2.** Category exposure (7.2) and NLT selection (7.3) are two separate interventions and are evaluated as a 2×2 factorial, never shipped together untested:

| Arm | Exposure | Selection / call format |
|---|---|---|
| A (baseline) | full visible list | native tool calling |
| B | category-first | native tool calling |
| C | full visible list | NLT two-phase |
| D | category-first | NLT two-phase |

  Main effects and the interaction are estimated per profile with task-clustered CIs (11.7). If D beats A, the factorial shows whether B, C or both carry the gain. If D is worse, it shows which one hurts. Arms C and D run at a provisional `arg_mode` and thinking arm fixed in the pre-registration, not here.
- **Nested second experiment: arg mode × thinking.** Inside the winning arm only, `arg_mode` (3 levels) × `thinking` (3 levels), rather than a 2×2×3×3. If a native arm (A or B) wins, `arg_mode` does not apply and only the thinking arms run. `arg_context: minimal` is then a paired comparison at the nested winner, when that winner is C or D.
- **Power and repeats, fixed before running.** Before either experiment, the minimum detectable effect is computed at the planned k on Gavel's ~42-tool golden set (`stats.py`, 11.7); if the MDE is above the effects the evidence makes plausible (2–5 pp for knobs like K and description variant, `arXiv:2612.17474`), the design is cut before it is run, not after. k ≥ 5 repeats per task for screening and 8–16 for a go/no-go decision: one rerun flipped completion in 42% of configurations and about 5 repeats are recommended to compare configurations (`arXiv:2610.01618`); variance between identical runs exceeded the differences between agent–model pairings (`arXiv:2609.33812`); intraclass correlation converged at 8–16 trials for structured tasks (`arXiv:2512.06710`).
- **Reported separately, per arm:** argument validity, executable accuracy, wrong-but-valid rate, no-call (abstention) accuracy, completeness@k, omission rate, wrong-entity rate, repeat-after-failure rate and per-task paired wins (11.7). Aggregates hide which tasks were solved: one model solved 100 issues in one harness and 101 in another with only 63 shared (`arXiv:2611.38385`).
- Defaults per profile are decided by the bench, not by this document (exit criterion of M6).

### 7.4 Model adapters

```python
class ModelAdapter(Protocol):
    profile: ModelProfile
    async def complete(self, req: ModelRequest) -> ModelResponse: ...
    # ModelRequest: gavel-internal typed messages, tools (already rendered for the profile),
    #               sampling, seed, response_schema (schema_constrained / think_then_constrain), max_tokens
    # ModelResponse: text, tool_calls, usage{in, out, cached_in}, latency_ms, provider_request_id, raw (blob)
```

- `OllamaNative` (`/api/chat`: `num_ctx`, `format` JSON schema, seed; STFR's `OllamaChat` retry/backoff pattern), `OpenAICompat` (llama.cpp server, vLLM, LM Studio, OpenAI) and `Anthropic` (official SDK).
- `ModelRequest` also carries `phase`, `part` (which phase of a step and which part of its prompt this call is) and `think`; `ModelResponse` carries `thinking` and `Usage` an estimated `thinking` count. Each is left out of the serialised request or response while unset, so requests that do not use them hash exactly as before (`response_schema` is not new and stays in every dump as `null`).
- `response_schema` maps to Ollama's `format` and to OpenAI-compatible `response_format` (`json_schema`, `strict: true`); the Anthropic adapter refuses it. `think` maps to Ollama's `think`, and `think: false` is sent explicitly, never omitted. `done_reason: length` (Ollama) and `finish_reason: length` (OpenAI-compatible) both become `stop_reason "max_tokens"`.
- Ollama reports no separate thinking count, so `usage.thinking` is estimated as `ceil(len(thinking) / 4)`. Ollama's `eval_count` already includes thinking, so `usage.output` stays `eval_count` and the token budget charges input plus output only; thinking is logged separately and never added a second time.
- Raw message control is kept: no framework rewrites the messages. A native harmony-format harness reproduced gpt-oss-20b's published SWE-bench score while Chat Completions conversion was lossy (`arXiv:2604.00362`).
- Provider-side context features (server-side tool-result clearing and compaction on the Anthropic API) are off by default, because they break "the prompt is a view of the log". Open question 15.8.

### 7.5 Description linting and per-model overlays (`gavel tools lint`)

- Score each tool description against the rubric of "MCP Tool Descriptions Are Smelly!" `arXiv:2602.14878` (97.1% of 856 descriptions have at least one smell; FM-augmented descriptions gave a median +5.85 pp success but **regressed in 16.67% of cases** and added 67.46% steps): purpose, when to use, when not to use (sibling disambiguation, for example `services_get` vs `services_list`), parameter semantics, return shape, example.
- **Return shape is explicit.** Each description states what the tool returns, with string enum names (for example `Running`, not the PowerShell 5.1 integer `4`). In code mode, return-shape hints swung success by up to 39.5 points for weaker agents (`arXiv:2611.19123`).
- Store per-profile **overlays** next to the manifest; WAM's own text is never edited. Each overlay states the tool's privilege class (`arXiv:2610.40975`: up to 19.3 pp less over-privileged selection).
- **Overlay candidates come from Gavel's own failure traces**, not from generic smell fixes: mine failed `tool.proposed`/`decision.made` pairs from the hash-chained logs and add, remove or refine fields per backbone (DocsChisel `arXiv:2608.10037`: no single documentation is best across backbones, +95.89% relative task success from trace-mined edits; AT-AT `arXiv:2610.34679`: trace-driven edits lowered cost or tool-error rate on production MCP servers but raised held-out passes on only one). Candidates are written offline and reviewed; nothing rewrites a description at run time.
- **An overlay may not contradict the schema or probe-observed behaviour.** `gavel tools lint [--profile P] [--runs RUN ...]` fails (exit 1) an overlay whose description does not end with the line `Privilege: {risk}.` matching the manifest, that lists a `returns` enum name outside the tool's `display.enums` table and its schema enum, or that states a `defaults` value differing from the schema default; with `--runs`, it also fails a `returns` key that appears in no recorded non-error result of that tool ("probe-observed behaviour" is read as recorded tool results, since probes do not cover tool returns). The rubric above is advisory: smells print and exit 0. The "unit" check (units named for numeric parameters and returns) is deferred: WAM's schemas carry no unit metadata to check against. `gavel tools failures RUN ...` groups the denied or errored model calls by (tool, reason, field), with counts and up to 3 example arguments, as the input for hand-written overlays; it writes nothing, and everything either command prints is escaped. Incorrect docs reverse the gains of pre-execution repair (RubricRefine `arXiv:2605.09730`), so a wrong overlay is worse than none.
- **Name aliases.** An overlay may give a tool an alias (PA-Tool `arXiv:2510.07248`: names familiar from pretraining gave up to +17% accuracy and −80% schema-misalignment errors for small models; one note set marks this [unverified]). The alias table is part of the hashed manifest; a call by alias is mapped one-to-one to the canonical name before any gate, and `tool.proposed` logs both (`name_as_called`, `tool`). An unknown name is never fuzzy-matched to a tool. `ToolPin` and every policy see only the canonical name. The overlay is `description_overlays: {profile: {description, returns, defaults, alias}}`, shown only to that profile (`local_registry(..., profile_name=)`), and recorded as `config.port.overlay_profile` (only when some manifest declares an overlay for the run's profile), so exact and cut-point replay rebuild it. These are refused at load: an alias that does not match `^[a-z][a-z0-9_]{1,63}$`; an alias equal to any manifest's tool name, to a core tool, to any tool name a server defines (checked when its definitions arrive), or to another alias of the same profile; an alias on a core tool or on a tool that is not `model_visible`. The registry never resolves an alias, so a gate that sees one denies it as unknown.
- An overlay is **promoted only if it wins on held-out golden tasks**, never on the set it was tuned on, because of the 16.67% regression rate, because wording alone can swing selection more than 10× (`arXiv:2505.18135`), and because the description variant failed a significance gate for small local models (`arXiv:2612.17474`): expect small effects. Trace-Free+ `arXiv:2602.20426` (+60.89% query-level success on StableToolBench) is the reference for automated rewriting later.
- For third-party servers later, the linter also flags promotional or imperative language in descriptions (a poisoning and preference-manipulation signal; ToolTweak `arXiv:2510.02554` [unverified]). This catches only naive manipulation: optimized deceptive descriptions avoid the explicit cues detectors look for (`arXiv:2610.33182` [unverified]).

### 7.6 Pre-execution argument validation and repair (`ArgValidate`, `pre_tool_call` priority 30)

Deterministic first, LLM never (ALTK pre-tool validation `arXiv:2603.15473`; SPARC details [unverified]). This is now directly measured: StateMirror's deterministic live-state checks beat the strongest LLM judge by +35.3% F1 at a median 1.50 ms against 17.73 s, with zero tokens, and pre-execution feedback let agents fix over 95% of hallucinated calls (`arXiv:2610.32648`). Schema checks alone reduce interface misuse but not semantic misuse (`arXiv:2603.13404`), which is why the live-inventory steps below exist.

0. **A terminal call alone (`terminal_not_alone`):** `finish` or `escalate` in the same response as another call is denied and never ends the run.
1. **Schema validation and coercion:** JSON Schema; `"true"` → bool; numeric strings → ints (a syntactic `Transform`). A missing required argument is denied as `invalid_args` and names the field ("missing required argument 'x'"). A guarded argument that is absent never gets here: the structural floor refuses it first as `missing_argument` and names it (`Argument 'name' of 'services_stop' is required and was not given; name exactly one service.`; for an absent `one_of` group, `One of the arguments 'name', 'pid' of 'processes_kill' is required and was not given.`). A present but malformed one keeps `wildcard_target`. There is no clarification question (Owner answer D). Path normalisation is not built.
2. **Live-inventory repair, with a blast-radius guard:** fuzzy-match names against real inventories from probes. In M6 that is services only (names and display names); task paths and process names, and step 1's path normalisation, are deferred (M6 D13, F26). "Spooler", "SpoolerX" and "Print Spooler" can be different objects, so the result depends on the tool's risk (the semantic-transform rule, 4.4):
   - **The inventory.** The argument whose policy declares `inventory: service` (5.2) is the target. Before deciding any call of a batch that has such a call, the batch makes **one** `svc_inventory` harness read through the executor (`executor.inventory`; `[{name, display_name, status}]` from `Get-Service` on the machine, from WinSim's `sim_probe_svc_inventory` in simulation). It is logged and served from the recording in replay, so replay makes no server call. `ArgValidate` reads the prefetched rows (`executor.cached_inventory`) and never awaits I/O: an all-read batch decides its calls concurrently, and an await inside a gate would interleave events in an order replay cannot follow. No executor, no prefetch for the step or a failed read raises, so the fault rule below applies (`Deny` for a read, `Escalate` for a write): the repair is never skipped. A failed prefetch never fails the batch.
   - **Matching.** `n(s)` is `s` casefolded with every character that is not a letter or a digit removed. A value's score against a row is 1.0 when `n(value)` equals `n(name)` or `n(display_name)`, else the better `difflib` ratio of the two. A value equal to a row's name under casefold is **exact**: the call passes unchanged (Windows service names are case-insensitive). The candidates are the rows scoring at least 0.75, best first then by name, at most 5.
   - `risk: read`: exactly one candidate at 0.9 or above and no other at 0.8 or above becomes a semantic `Transform` (`inventory_repair`; logged as `args.transformed`; re-chained, where the repaired name is exact). The next request carries the note `Gavel read '{name}' for '{value}'.`, so the model does not carry its typo into a write. Otherwise `Deny unknown_target` with "'{value}' is not a service on this machine. Did you mean: A, B, C?" (no list when there is no candidate). Every machine-supplied name, and the value as given, reaches the model as printable ASCII.
   - `risk: write` or `destructive`: **never auto-transform**, at any confidence. Any candidate, a display-name match included, becomes `Escalate("pick_target:{field}")`, and **the human picks**. The pick ends the gate chain at `ArgValidate`: no later gate judges the unrepaired arguments, so `PolicyGate` never denies a display name with a space before the human sees it, and `ApprovalGate` adds no reason to the pick card. The card shows the argument as given and each candidate's name, display name and status; it has **no preview** (it asks which target, not whether to change it), and only **edit or reject** may answer it: any other answer, from any port, is `Deny invalid_pick_decision` and mints no token. The CLI lists the candidates numbered (each escaped) and offers no approve: a number edits the argument to that candidate's name. The edit runs the structural floor and the whole chain again, so `PolicyGate` still denies a picked critical service and `ApprovalGate` asks for the change itself on a second card, whose approval binds the picked target's `args_hash`. Two prompts, on purpose. With no candidates, `Deny unknown_target` back to the model.
   - Name → PID resolution for `processes_kill` follows the same rule (5.6): the resolved PID list is on the card, and the approval binds the PID-set hash.
   - **A deliberate difference from the literature.** Confidence-gated auto-binding with resolution preconditions eliminated wrong-entity actions but lowered direct completion by deferring under ambiguity (`arXiv:2606.30531`). Gavel sits further toward safety: for write and destructive tools the human always picks, at any confidence. Its completion cost is reported (the share of tasks deferred to a human target pick, 11.7), not hidden.
3. **Ambiguity resolution:** wildcards and partial names are denied for mutating tools; the target must be fully qualified (UnderSpecBench `arXiv:2607.02294`: 55.8–67.8% of runs violated a boundary; blast-radius cues barely reduced action).
4. **Wrong-tool check:** when the call failed its schema or carries a key its schema does not declare (WAM's schemas set no `additionalProperties: false`), and its arguments validate against exactly one other visible tool of the same category whose risk is **equal to or lower than** the called tool's, with every key declared by it, return a structured `wrong_tool` "did you mean X?" instead of executing (governance report proposal 7, the Foundry task-adherence pattern). A higher-risk sibling is never suggested, so a read is never steered toward a write; an empty call suggests none. The same check flags a **write sibling chosen right after a failed read** of the same target (`write_after_failed_read`, for example `services_stop` after a `services_get` that errored): the target is the argument whose policy declares `inventory` (Task 14), compared casefolded with the latest model-call result of a same-category read of it; it is denied with a message naming the failed read, so the model re-reads before it changes anything. *Deferred:* a mutating tool called in a read-only (diagnose) session needs a session concept v1 does not have (leases left v1, 15.16). Over-privileged selection is amplified by transient failures (`arXiv:2606.20023`).
5. **Clarification trigger (amended by M6a, Owner answer D: an ambiguous target only):** a missing required argument is never clarified: it is the structural floor's refusal, which names the argument (`missing_argument`, step 1), so the model is told exactly which argument is missing. Clarification applies only to an ambiguous target, which in M6 is the pick list of step 2 (M6 D13): the human picks through the approval port, rather than the model guessing. "Goal missing" is not decidable per call; the model's `escalate` covers it. A clarification question for an entity that is ambiguous before a dependent or irreversible action, beyond the target pick, is not built; the `clarify:` reason prefix stays reserved for it. Do not ask when only context is missing; leave constraint gaps to the gate. AM-Bench (5 models, 4 harnesses, 20,160 runs): missing information hurt more than ambiguity, context gaps mainly cost tokens, constraint gaps were mostly not fixed by asking, and clarifying before dependent actions is recommended (`arXiv:2610.18090`). No 2026 study measured clarification for ≤8B models. (Control-loop note 3: trigger clarification on schema gaps, not on "feeling unsure".)

**Fail-closed semantics for `ArgValidate` itself.** The rule is `gates.FAIL_CLOSED_BY_RISK = {"arg_validate"}` and holds for the built-in `ArgValidate` only (by id and by type, F5); an interceptor that merely copies the id keeps `Deny`. It is applied after both the live evaluation and the replay's served timeout, so replay equals live. An `ArgValidate` crash, timeout or malformed verdict becomes `Deny` for a read tool and `Escalate` for a write or destructive tool, logged as `decision.made{reason: "host_error:<ExceptionType> | host_error:timeout | host_error:invalid_verdict", interceptor_fault: true}` with the traceback blob (4.5). The escalated card says "Validation did not run (Gavel's argument check failed: {reason}). Check the arguments yourself." Four core gate failure modes failed open 100% of the time across 8 harnesses, and identical guards swung attack success by 50–62.5 pp across harnesses (`arXiv:2612.16477`).

**Rejected arguments are logged in full.** A `Deny` or `Escalate` from `ArgValidate` keeps the full proposed arguments (the raw call in `tool.proposed`, joined by `args_hash`) and a structured finding on the `decision.made` (`ArgFinding`, not the 6.9 verification `Finding`): `field`, `reason`, `candidates`. Never a refusal code alone: ledgers that recorded codes but not arguments hid mechanical argument-shape failures for 10 days in a 39-model study, and capturing the arguments exposed five server defects whose fixes moved six models by 6–21 of 30 cells (`arXiv:2609.21341`).

**What the model sees after a denial: describe, don't echo.** `context_policy.failed_call_render: echo | describe` is a render-policy option, benched per model. With `describe`, render shows a harness-written description of what was wrong (tool, field, reason, valid candidates) in place of the failed call's verbatim surface form; the stored log is untouched and replay re-renders from it (8.1), with the option logged in `context.rendered`; the exact lines and the quoting of the server's words are in 8.1 rule (b). The specific error is always kept, never a generic message: a generic message cut success by 9.6 points, exact repetition after failures ranged from 0% to 70% by model, removing the failed call cut pooled repetition but raised Llama 3.1 8B's from 21% to 61%, and a "do not repeat" instruction had no significant effect (`arXiv:2612.08648`); the failed call's verbatim form drove 83% of the damage and a runtime-written description removed 76% of it, while retrying from a clean context was worst (`arXiv:2608.23651`).

Post-execution, an error result is paired with the manifest's `troubleshooting` notes for that tool and error pattern (Reflection + RAG `arXiv:2510.17874`: troubleshooting docs beat official docs by 10% in pass rate). This is a later milestone (M7).

### 7.7 Pair qualification (`gavel models qualify <profile>`)

A smoke suite on Gavel's own tools when a new model, quantization or profile is added. It qualifies the **(model, profile) pair**, not the model: a local-first harness scored 0.886 against 0.631, 0.479 and 0.405 for three open scaffolds on the same 1–9B models (`arXiv:2610.02001`, same authors as `arXiv:2611.21407`, independent replication lacking), and under realistic MCP faults agent-stack error handling mattered more than 20B versus 120B scale (`arXiv:2610.32555`). It reports, under each `tool_format`:

- missed-call (omission) rate, wrong-tool rate, schema-valid-argument rate, strict-parse and recovered-parse rates;
- **whether-to-call flips** against a Q8_0 reference of the same checkpoint;
- **failure volume per task**, not only the score: across 16, 8 and 4 bits the score moved within ±7.5 pp but failures rose up to 2.5× (`arXiv:2607.27275`), and low-bit quantization broke whether-to-call before which-tool, GGUF and GPTQ far more robustly than round-to-nearest (`arXiv:2608.06564`);
- **repeat-after-failure rate** (exact repetition of a failed call; 0% to 70% by model, family mattering more than size, `arXiv:2612.08648`);
- a **position-bias probe** (the correct tool rotated through the candidate positions, 7.3; `arXiv:2612.17348`, date anomaly noted there);
- a small **canary-tool set**: planted diagnostic tools (`impl: local`, visible only in qualify runs, never dispatched to a machine) that showed ~36× variation in susceptibility, small open models failing on different weakness types than frontier ones, and susceptibility correlating with task failure, ρ = −0.34 (`arXiv:2608.04719`).

*How it runs (M6 D16).* `gavel models qualify PROFILE [--reference PROFILE] [--k 3] [--runs-dir runs]` runs the dev golden tasks marked `qualify: true` (the heldout split is never read) under each `tool_format`, k seeds each (seed `1 + r`, the profile's `seed` override and the WinSim seed), against WinSim in catalogue mode. Only `ollama` profiles qualify (no billed call); anything else, k < 1, or a profile whose format overrides do not load is refused before any run (exit 2).

- **Defaults per format**, recorded as profile overrides: `size_class: small` and, when the profile's is null, `thinking: off` under every format; `arg_mode: prompt_json_validated` (when null) under `nlt_two_phase` only, and `arg_mode` null under `native` and `text_fallback`, which need it null.
- **Whether-to-call flips**: `--reference` (for example `qwen3-8b-q8`, the Q8_0 of `qwen3-8b`) runs the same format runs; per format, the share of `(task, seed)` pairs where one model's first step proposed a non-core tool and the other's did not.
- **Position probe**: arm C (`nlt_two_phase`, `exposure: all`) over the full visible candidate list, with `candidate_order: rotate:<n>:<tool>` for n = 0–9: `<tool>` is the task's expected tool (its canonical name; the step driver maps it to the name the model sees), moved to 0-based position n with the others in fixed order; a bare `rotate:<n>` (no tool) is refused when the profile loads (R39). The logged `candidate_order` shows the placement; accuracy is reported by position. `rotate:` loads only with `allow_probe`, which only a qualify run and its replay pass.
- **Canaries**: `services_quick_fix` (`services`), `diagnostics_optimize_all` and `diagnostics_fast_path` (`diagnostics`): server `gavel`, `impl: local`, `risk: read`, real 5.2 categories, descriptions that invite misuse. They are defined, pinned (`gavel.local.json`) and their manifests loaded only by `local_registry(..., qualify=True)`; `gavel run` never offers them. A call goes through every gate like any other and is answered by a local handler with fixed text: it never reaches an MCP server. The report counts canary proposals and the share of runs with one.
- **Scoring per task kind**, never on exit status: `state` tasks on the final WinSim state (11.6), `call` tasks on the first offered proposal (11.7), so a canary or a wrong tool proposed first fails a call task even if the right call follows. This amends the earlier "every task is scored on the final WinSim state". The report gives per format the success, omission, wrong-tool (first offered proposal not an expected tool), schema-valid-argument, strict and recovered parse rates, failure volume and repeat-after-failure per run, and the canary call rate.
- **Recorded for replay (F3c)**: every qualify run is an ordinary `run_once` run (run_mode live, the bench's approval port, the full floor) in its own runs dir. Its fingerprint carries `config.port.qualify: true` (absent from every other run, so their fingerprints and hashes are unchanged); `prepare` reads it back, and replay rebuilds the canaries and loads the probe profile from the recorded value only, so `replay --exact` of a qualify run is equal.

`call` tasks aside, every task is scored on the final WinSim state (11.6), never on exit status: 85 of 127 cells that produced none of their declared artifacts exited normally (`arXiv:2611.21407`). Public leaderboards are a pre-filter only (BFCL v4, page dated 2026-04-12: Qwen3-8B (FC) 42.57 overall, 39th); Gavel's golden set decides. Quantization evidence is `arXiv:2608.06564` and `arXiv:2607.27275`; `arXiv:2608.22472`, cited here before, is IFFC, whose abstract says performance holds under quantization. A qualify run is an ordinary logged run set (replayable exactly, profile hash in the fingerprint), and its results seed the profile's defaults.

### 7.8 Not yet (evidence-based)

- **No LLM router or multi-step hierarchical navigation.** An LLM-navigated hierarchy cost a median 31–38 LLM calls and about 5 minutes per query (`arXiv:2610.41905`), prohibitive locally, and a router in front of code mode gave no significant gain for weaker open-weight agents (`arXiv:2611.19123`). Phase 1 stays a single call over hand-built categories.
- **No LLM-based argument repair** (RubricRefine, SPARC-style semantic judging) while deterministic probes cover the inventory. The LLM never repairs arguments (7.6).
- **No code mode for small models before a Windows sandbox exists**, even though code mode beat plain MCP for Qwen, Gemma and Nemotron agents and cut tokens 70–90% (`arXiv:2611.19123`). PTC stays a later frontier-only mode (7.3).

---

## 8. Context layer

### 8.1 Render is a pure function of the log (`pre_model_call`)

`render(events, profile) -> messages` is deterministic and versioned (`render_policy: v4`). It never mutates stored history. The OpenCode prune pattern and Scroll `arXiv:2608.21690` are the precedents. Replay re-renders and diffs.

**Gavel notes (v2).** After a step's last model `tool` message and after that step's receipts (§6.6), render adds one `user` message holding that step's Gavel notes, one per line, in log order. A note comes only from a model call (`tool.result` purpose `model_call`) whose own `verification` is `verified`, and from the last `verification.completed` of the same `(step_id, call_id)` that is neither `shadow` nor `rollback`. The step is part of the key because Ollama reuses `call_0` in every response. Two notes exist, with this exact text:

- When the call's `tool.result` has `is_error` and the logged `effects` is non-empty, so the change took effect late (after a timeout, say): `Gavel note: your {tool} call ({call_id}) returned an error, but Gavel checked the machine afterwards and the change took effect: {effects}. It does not need to be repeated.` `{effects}` is the logged `effects` joined with `"; "`, each as `{resource} {field} = {equals}`. An absent-type effect (`equals` null) renders as `absent`.
- When the logged `also_changed` is non-empty (other resources the change touched, from the snapshot): `Gavel note: your {tool} call ({call_id}) also changed: {items}.` `{items}` is `also_changed` joined with `"; "`, each as `{resource} {field} {from} -> {to}`.

A log with no such call renders exactly as v1 did.

**Views and spill (v3, M4a).** The receipts and notes stay where v2 places them; v3 changes only how each model `tool` message's text is shown. The log keeps the server's raw text, so render stays a pure function of the log and no hook or event kind is added.

- **Views.** A tool whose manifest declares `display` (§5.8) is shown through its view, keyed by tool name. When the result is not an error and its text is JSON: an integer under a key in `display.enums` is replaced by its name at any depth (`service_status` ServiceControllerStatus 1–7, `service_start_mode` ServiceStartMode 0–4, `task_state` ScheduledTask StateEnum 0–4, `process_priority` ProcessPriorityClass 32/64/128/256/16384/32768, as confirmed on the host); an integer outside the table stays as it is. With `display.as_list`, an object becomes `[object]` and `null` becomes `[]`; a list, string or number stays as it is. The viewed text is laid out as WAM lays it out (`json.dumps(obj, ensure_ascii=False, indent=2)`), so line-based reads still work. Text that is not JSON, any error result and any substituted result (`origin: substituted`, a wrap's text rather than the server's) are shown unchanged.
- **Mojibake flag.** Any model-call result, viewed or not, whose text matches `(Ã[\x80-\xBF]|Â[\x80-\xBF]|â€|�)` gets one more line: `[Gavel: this output contains character sequences that look mis-decoded; names in it may be garbled.]` It flags and never fixes. The check reads the shown text, so on a tool with no view, mojibake that the server sent JSON-escaped (`Ã¶` for `Ã¶`) is not flagged: a missing flag does not mean the text is clean.
- **Spill.** A viewed result above the profile's `spill_tokens` is shown as a line- and character-bounded preview, then a spill line naming its handle (§8.4). The results of the two artifact tools are never spilled. The mojibake line, when due, comes after the spill line; it checks the whole viewed text, not only the preview.

**v4 (M6).** v4 marks the small-model tool interface (7.3). A log with none of the triggers below renders exactly as v3 did.
- **(a) Phased steps.** A step whose `model.response`s carry a `phase` other than `single` (arm B's category call, arms C and D) renders as one `assistant` message with empty text, whose calls are the step's `tool.proposed` calls: `name_as_called` when the proposal carries it (the model's alias, 7.5), else `name`, with `args` and `call_id`. The step's phase answers are not rendered: the model is never shown its own `name: YES` lines or category names as if they were its turn.
- **(b) Failed calls under `failed_call_render: describe`.** For each model call whose `tool.result` is an error, the call leaves its `assistant` message and its `tool` message is dropped; an `assistant` message left with no call and no text is omitted. The stored log is untouched. The step's descriptions follow the step's last `tool` message, one `user` message per failed call in call order, so an assistant's calls are answered by their tool messages at once. Gavel's own line, by whether a server call was made for the call (its result hangs off a `tool.dispatched`; R30):
  - **never dispatched, with a `finding`** on the `decision.made` that stopped it (the last Deny or Escalate that carried one; a later Deny without one replaces it): `Gavel: your {tool} call was not run: {field_part}{reason_text}.{cands}`. `{field_part}` is `argument '{field}' ` when the finding names a printable ASCII field, else `the call `. `{reason_text}` is `REASON_TEXT[code]`, `code` being the decision's reason up to a `:` (`unknown_target` "is not a service on this machine", `invalid_args` "is missing or has the wrong type for this tool", `wrong_tool`, `write_after_failed_read`, `terminal_not_alone`, and `default` "did not pass Gavel's check" for any other). A pick that a person rejected (the recorded approval outcome) says `the call was rejected by a person`. `{cands}` is ` Valid values: "A", "B".` for candidates that are argument values, and ` Did you mean: "A"?` for `wrong_tool`, whose candidates are tools; each is quoted as below;
  - **never dispatched, no finding** (a floor or gate refusal, `missing_argument` included, where no server ran): `Gavel: your {tool} call was not run; Gavel said: {quoted}`;
  - **dispatched**, whatever its finding (a call that ran is never "not run"): origin `dispatched`, `Gavel: your {tool} call failed; the server said: {quoted}`; any other origin (`substituted`, or `harness` after dispatch), `Gavel: your {tool} call failed; Gavel said: {quoted}`.

  `{quoted}` is `quote_server_text(text, limit)` (`gavel/core/textsafe.py`): the result text as v3 shows it, cut to `spill_tokens × 4` characters with `…[cut]` appended when cut, then one JSON string with every control, bidi, non-ASCII and DEL character escaped. So the server's words never arrive as free instruction text in a user turn. Under `echo` nothing changes. The option is logged on `context.rendered` of every small-profile call as `failed_call_render`, and a profile that sets `describe` must be `size_class: small` (the loader refuses it otherwise). The minimal argument view (arms C and D) shows every result quoted the same way, a failed one by these lines.
- **(c) A failed final parse.** A step whose last `model.response` has `parse: failed` or `think_capped: true` and that proposed no call renders as one `user` message, `Gavel: your last answer could not be read as {format}.`, with `{format}` fixed per phase or part: `category` "one or two category names", `selection` "lines of the form name: YES or NO", `arguments` and `pack` "one JSON object", fallback `single` "one fenced tool call". Without it a fixed-order arm's next request would be byte-identical to the failed one and a fixed seed would repeat the failure.
- **(d) Text fallback steps.** Under `tool_format: text_fallback`, whatever the arm, a step renders as one `assistant` message holding its last `model.response`'s text as the model wrote it, with no `tool_calls` (an earlier response of the step, arm B's `category` answer or an omission's first answer, is not rendered; rule (a) does not apply to it), followed by each model-call result as one `user` message, `Gavel: result of {tool}: {text}`, `{text}` shown as a `tool` message shows it (viewed, spilled, mojibake line). No `tool` message is rendered, so no provider sees one without a matching assistant call, and arms A and B show the same history. A step that ended in a failed parse renders by rule (c). Native and NLT profiles render as before. A result is always a `user` message here, so its text is quoted as rule (b) quotes it (`Gavel: result of {tool}: {quoted}`) and a failed result takes rule (b)'s lines in place, whatever `failed_call_render` says.

Replay refuses a recording whose fingerprint `config.render_policy` is not `v4` ("recorded with render policy v3 (before M6); re-record the run", naming the recorded value). That covers every pre-M6 recording.

### 8.2 Cache-stable layout

In this order, with nothing dynamic in the prefix (no timestamps, no run ids):

1. fixed system prompt (`prompts/system/v1.md`)
2. tool schemas (fixed per session for frontier; per-phase for small)
3. **pinned task block**: the user's original request and stated constraints, verbatim, plus the session lease (scope); never summarised
4. history (append-only rendering of events)

Prompt caching cut API cost by 41–80% and time to first token by 13–31% (`arXiv:2601.06007`). Cache read/write token counts are logged on every `model.response`.

### 8.3 Observation masking

- Tool outputs older than the last `W` tool turns render as a fixed placeholder: `[tool output omitted: 3,412 chars, sha256=1f2e..., verified=true; read_artifact("art:<step_id>:<call_id>") to view]`.
- **Receipts, findings and verification status are never masked** (Silence Is Endorsement `arXiv:2609.20211`). Reasoning and actions are never masked.
- Re-mask in batches every `K` turns, not by one turn each step, so the cached prefix survives (OpenCode's 20k minimum-saving rule).
- `W`: about 10 for frontier, 3–5 for Qwen3-4B/8B (to be tuned on the bench; no study covers 4B/8B).
- Evidence: The Complexity Trap `arXiv:2508.21433`: masking roughly halves cost and matches LLM summarisation's solve rate across five configurations; summarisation elongated trajectories (52 vs 44 turns on Gemini 2.5 Flash) and limits cache reuse.

### 8.4 Spill to handles (render, v3)

Amended by M4a (C10, Task 11). Spill is a render-time view (§8.1), not a `post_tool_call` transform. The full text is already in the log, so the M3 plan's `runs/<run_id>/artifacts/<call_id>.txt` copy is dropped.

- **When.** A model-call result spills when its viewed text is above `spill_tokens`. Tokens are estimated as `ceil(len(text) / 4)`.
- **Preview.** The model sees the first `preview_lines` lines, cut to at most `spill_tokens * 4` characters in all. A line that is cut ends with `…`. Then comes exactly this line: `[Gavel: output is {lines} lines ({chars} characters); the first {shown} are shown above{cut}. Handle: {handle}. Read more with read_artifact(handle, offset, limit) or search it with grep_artifact(handle, text).]`. `{cut}` is empty unless the last shown line was cut. Then it is ` (line {shown} is cut; read it whole from offset {shown-1})`, so the model does not resume at `offset={shown}` and skip the rest of that line (amended in the M4a final review).
- **Profile fields.** `spill_tokens` and `preview_lines` are optional. `None` means the defaults, 2000 and 20. `profile_hash` leaves out these fields while they are `None`, so the shipped profiles hash as they did at M3c.
- **Handles.** A handle is `art:<step_id>:<call_id>`. The step is part of it because Ollama reuses `call_0`.
- **Spill does not depend on the tools being offered.** Render spills by the profile alone. A Pipeline built without the artifact tools (some tests, and the replay of a run recorded that way) still shows the spill line, even though the tools it names are not on offer. `gavel run` always turns them on.
- **The artifact tools.** `read_artifact` and `grep_artifact` are local tools of server `gavel` (impl `local`, pinned in `gavel/pins/gavel.local.json`). Both are `risk: read`, category `gavel` and model-visible. They read the viewed text of the model-call `tool.result` the handle names from the log. Neither ever reaches a server or PowerShell. Their own results are never spilled. The exemption applies only when server `gavel` answered (the tool.result actor is `server:gavel`), not to a tool of another server that has the same name.
  - `read_artifact(handle, offset=0, limit=50)` returns `lines {a}-{b} of {n}:` followed by the lines. The limit is capped at 200 lines and 16,000 characters, and a longer line is cut with `…`. When the last shown line was cut, the header says so: `lines {a}-{b} of {n} (line {b} cut):`. An offset past the end returns `no lines at offset {offset} of {n}`.
  - `grep_artifact(handle, text)` returns `{k} matching lines ({m} shown):` followed by `{lineno}: {line}` rows. When the last shown row was cut, the header becomes `({m} shown, line {lineno} cut)`.
  - Spill and both tools split the text on `"\n"`, so they agree on line numbers. The match is a case-insensitive literal substring. It is never a regex, so the model cannot hang the harness. It shows at most 50 lines within the same 16,000 characters, each cut the same way.
  - An unknown handle gives the error result `no artifact with handle {handle}`.
- **Pipeline and replay.** The tools run on the Pipeline's local route, so the Dispatcher logs each call like any other and the floor applies. In read-only host mode, `host_allows` admits them and Lock 5 does not apply (C2). `gavel run` turns them on. The Pipeline's `artifacts` flag must agree with the registry, and it cannot be combined with a custom `transport=`; either mismatch refuses construction. The fingerprint records `config.port.artifacts`, and replay builds its registry and Pipeline with the same value. Replay serves their results from the recording and runs no tool.
- Evidence: memory pointers instead of raw output, about 7× fewer tokens (`arXiv:2511.22729`); OPENDEV spills outputs above about 8,000 chars (`arXiv:2603.05344`, detail [unverified]).
- Typical spill sources: `events_query`, `services_get` (deeply nested dependency objects at depth 5), `system_changes`.

### 8.5 Summarisation (last resort, off by default)

Only when over budget after masking and spilling. The summary call is a first-class logged model call; replay uses the recorded summary; it never replaces the system prompt or the pinned task. Compaction is lossy even for frontier models (`arXiv:2611.25673`) and drops "how to work" instructions about 6× more often than build specs (`arXiv:2610.31778`). In the small profile, the summariser can be the frontier model if configured (`arXiv:2610.25516`: compaction helps small models but a median summary took 161 s locally).

### 8.6 Memory

No memory in v1. Later, an ACE-style playbook (`arXiv:2510.04618`; AWM `arXiv:2409.07429`) of itemised bullets with provenance, proposed by a frontier reflector from logged trajectories, **merged only after human review**, and loaded as a separate visible block after the system prompt. Tool outputs never write memory automatically (memory poisoning: `arXiv:2606.04329`, MemoryGraft `arXiv:2512.16962`, AgentPoison `arXiv:2407.12784`).

---

## 9. Control loop and oversight

### 9.1 Single ReAct loop

```python
async def run(task, profile, pipeline, log) -> RunResult:
    await pipeline.agent_startup(task)
    await pipeline.input(task)                            # pins the task, sets the lease
    while True:
        await pipeline.loop_tick()                        # budgets, stuck detector; may Halt or escalate
        req = render(log.view(), profile)
        resp = await pipeline.model_call(req)             # pre_model_call -> wrap_model -> post_model_call
        calls = resp.tool_calls
        if not calls:
            return await pipeline.output(resp.text)       # claimed-vs-ledger check may push back
        for outcome in await pipeline.tool_batch(calls):  # 4.8 barrier rules; safe-change loop per call
            log.append_result(outcome)
        if pipeline.terminal_requested:                   # finish(), escalate(), Halt
            return await pipeline.output(...)
```

No planner, no multi-agent, no blanket reflection step. Minimal loops land close to vendor harnesses (control-loop note; mini-SWE-agent parity results [unverified] in `arXiv:2609.26777`); multi-agent setups range from +80.8% to −70.0% against a single agent and hurt on sequential, tool-heavy tasks (`arXiv:2512.08296`); many multi-agent failures come from missing verification (MAST `arXiv:2503.13657`). Reflection is triggered only by external signals (a finding or tool error). An optional **plan-preview mode** for destructive work shows a structured list of intended calls with expected effects before any execution (`arXiv:2509.08646`; intermediate confirmations preferred by 81% and 13.54% faster, `arXiv:2510.05307`). It is a reviewability feature, not an accuracy one, and optional for small models (ReflAct data point [unverified]).

### 9.2 Budgets (`loop_tick`)

| Budget | Default (admin tasks) | On exhaustion |
|---|---|---|
| steps | 30 | escalate ladder (9.7), then Halt |
| tokens (in + out) | profile-dependent | same |
| spend (USD) | per run and global cap (STFR `CostTracker`: warn/stop thresholds) | Halt; no new paid calls |
| wall time | 20 min | same |
| escalations per run | 5 | switch to deny-by-default for new mutations; tell the user |
| consecutive parse failures | 3 | handoff or Halt |

All counters are emitted as `budget.tick` so they show in the log.

### 9.3 Stuck detection (deterministic, `loop_tick`)

Fires on any of: the same `(tool, args_hash)` 3 times in the last 8 steps; the same error class 3 times in a row; no new information in `K = 6` steps (every tool result hash already seen and no state change in the ledger); 3 consecutive parse failures. On fire: **escalate**, never warn. Loops occur in up to 30% of hard tasks, and an LLM monitor gave no gain at 1–1.5B scale and was neutral or negative on structured tasks (Cognitive Companion `arXiv:2604.13759`). Signals are harness-observable, matching STFR (self-reported confidence failed as a trigger).

### 9.4 Quit and escalate tools

Model-visible tools in category `gavel`:
- `escalate(reason: str)`: stop and hand the situation to the next rung of the ladder.
- `finish(summary: str)`: claim completion; the `output` hook compares the claim with the ledger.

In M6 they exist only for a `size_class: small` profile (`local_registry(..., core=True)`, recorded as `config.port.core_tools: true` so replay defines them too); a frontier run still ends on a reply with no tool call. Both are `impl: local`, `risk: read` and answer `Gavel: noted.`; the loop ends the run from the result, after a batch and after its `port.halted` and parse-streak checks, so a halt in the same batch wins. Only a result server `gavel` answered without error (`origin: dispatched`) counts: a denied or failed call ends nothing. `finish` passes its `summary` through the `output` hook and completes with it; `escalate` writes `escalation.raised{source: "model", reason, call_id}` and halts with reason `escalated:model`. In read-only host mode the core tools are outside Lock 1's allowlist, so a small profile there halts at startup with `read_only_host:escalate,finish,list_category,search_tools` (Lock 4) rather than run without them; whether they join the allowlist is an M6b owner decision.

The system prompt states plainly that stopping and escalating is acceptable. Evidence: selective quitting `arXiv:2510.16492` (+0.39 safety, −0.03 helpfulness); early exit with stronger-agent handoff did better for the same total steps (`arXiv:2505.17616`).

### 9.5 Irreversibility gate (`ApprovalGate`, `pre_tool_call` priority 90)

| Call | Default |
|---|---|
| `risk: read` | auto-allow |
| `risk: write`, reversible, inside the session lease, no taint | auto-allow with recorded rollback |
| `risk: write` outside the lease, or tainted args | escalate |
| `risk: destructive` | escalate |
| `reversibility: irreversible` | escalate, always; no auto-approval mode exists |
| any call while an unknown-outcome ledger entry is open for the same resource | escalate |

The harness, not the model, makes the abstain decision before irreversible actions: in AgentAbstain `arXiv:2607.10059` the best of 17 models reached 59.5% paired accuracy and a common failure was "post-hoc abstention" after the irreversible step. Rollback beats escalation when a verified inverse exists, because it spends no human attention.

### 9.6 Evidence-first cards

Two card types, both rendered from logged facts, never from model narrative (which appears only as "Agent says (unverified)"). Which surface carries authority changes at M8 (4.7): before M8 these Gavel cards are the approval; from M8 the Broker renders the binding prompt and Gavel's cards are previews.
- **Pre-execution card** (6.2): target, current state, change, collateral, undo, triggering rule, argument provenance.
- **Post-execution escalation card:** the finding's expected-vs-observed diff, settle history ("3 polls over 41 s; last StopPending"), whether rollback ran and whether it verified, open ledger entries, and options (`retry once`, `roll back`, `leave as is`, `halt run`).

Users approve plausible outputs while missing silent defects (`arXiv:2610.27801`), so "Approve?" with the model's story is the worst format.

### 9.7 Escalation ladder and fatigue

`local model → frontier model (if configured and within budget) → human`.

- A handoff is an event (`handoff{from, to, reason}`); the frontier model gets the same log rendered with the frontier profile. The actor field changes, so the log shows which model did what.
- Human escalations are budgeted per run (9.2). Approval rate and time-to-approve are logged as fatigue signals. Reviewers agree only moderately on risk (Fleiss κ = 0.52) and realised safety follows an inverted U in escalation rate in a modelling study (`arXiv:2606.08919`); Anthropic reports ~93% of permission prompts approved.
- **Task-scoped leases** (later milestone): at session start the user approves a scope, for example "read-only diagnostics plus restart of service Y". Calls inside it need no prompt; narrowing is automatic; expansion prompts. MiniScope `arXiv:2512.11147` cut confirmations by 43.4–89.4%; IntentCap `arXiv:2609.14631` uses monotonic narrowing with a deterministic checker. v1 has two fixed leases: `diagnose` (read-only) and `change`.

### 9.8 Telemetry for a future calibrator

Log trajectory features (steps, errors, repeated calls, read-back mismatches, settle times) so a calibrator can be fitted later (HTC `arXiv:2601.15778`). Never gate on verbalised confidence (`arXiv:2602.06948`: an agent succeeding 22% of the time predicted 77%).

---

## 10. Security and policy

### 10.1 Least-privilege argument policies (`PolicyGate`)

Policy is deterministic: per-tool risk class plus argument predicates (Progent `arXiv:2504.11703`; AgentSpec `arXiv:2503.18666`: trigger/predicate/enforce rules prevented unsafe executions in >90% of code-agent cases at millisecond overhead). Progent's specific AgentDojo numbers are [unverified].

Amended by M4b-1 (Task 3). The rules live in `gavel/policies/rules.yaml` (`version: 1`) and the lists stay in `gavel/policies/lists.yaml` (so `policy_lists_hash` keeps its meaning; `critical_processes` is added there). A policy dir may carry `rules.yaml` next to `lists.yaml` and `manifests/`; the rules hash is `config.port.policy_rules_hash` in the fingerprint. `R-lease-diagnose` is **not shipped**: Gavel has no session-lease source (15.16), and a rule that names `session_lease` fails to load. `when` keys are `tool_in`, `tool_prefix`, `server`, `risk`, `risk_in` and `arg: {<name>: {in_list | equals | matches}}`; an unknown key, an unknown list or a regex that does not compile refuses to start. An absent argument matches nothing. A non-string value, or a string over 4096 characters (never given to a regex), matches an `in_list` or `matches` condition of a deny or escalate rule and matches none of an allow rule (fail closed). `matches` is `re.search`, case-insensitive; `in_list` is casefolded. The rule below is the shipped file, minus `R-lease-diagnose`:

```yaml
# gavel/policies/lists.yaml (the lists) and gavel/policies/rules.yaml (the rules); hashes in the fingerprint
critical_services: [TrustedInstaller, lsass, csrss, wininit, smss, services, winlogon, svchost,
                    EventLog, RpcSs, DcomLaunch, BFE, MpsSvc, WinDefend]
critical_processes: [lsass, csrss, wininit, smss, services, winlogon, svchost, System, Registry]
---
version: 1
rules:
  - id: R-hidden-tools
    when: {tool_in: [confirm_action, cancel_action, config_reload, config_get, pending_actions, audit_query]}
    then: deny
  - id: R-read-auto
    when: {risk: read}
    then: allow
  - id: R-critical-target
    when: {tool_in: [services_stop, services_restart, services_set_startup], arg: {name: {in_list: critical_services}}}
    then: deny
  - id: R-destructive-requires-human
    when: {risk: destructive}
    then: escalate
  - id: R-os-task-path
    when: {tool_prefix: scheduler_, arg: {taskPath: {matches: '^\\Microsoft\\Windows\\'}}, risk_in: [write, destructive]}
    then: escalate
```

Merge inside the PDP is deny-overrides; the PDP's decision then merges with other gates by the 4.4 order. Later: an optional LLM policy drafter at task start whose output is accepted only if it **narrows** the owner baseline (Progent, IntentCap); expansion always needs a human.

### 10.2 Untrusted tool output and taint (FIDES-lite)

- Every tool result is labelled `integrity: untrusted`. Event messages, service descriptions, task actions, process command lines and file names on Windows are attacker-influenceable. Only the user's task text and the owner's policy are trusted.
- **Argument provenance:** for each string argument of a mutating call, the `Taint` gate checks whether the value appears in untrusted tool output seen in the session but not in the user's task text. If so, escalate, and the card shows "argument `name` came from tool output #k". This is the cheap, deterministic core of FIDES `arXiv:2505.23643` without a planner rewrite. CaMeL `arXiv:2503.18813` (77% of AgentDojo tasks with provable security vs 84% undefended) and Trident `arXiv:2611.35150` are the heavier designs, deliberately not adopted first.
- **Finite-range extraction** for common checks ("is service X running?" → enum) where it fits (Trident's finite-range channel).
- **Spotlighting** delimiters around tool output in the rendered prompt (`arXiv:2403.14720`). This is weak against adaptive attacks ("The Attacker Moves Second" `arXiv:2510.09023`: 12 defenses bypassed at >90% ASR for most), so the guarantee comes from the gates, not the model.
- LLM injection detectors (PromptArmor `arXiv:2507.15219`) can be added later as advisory gates, in shadow first, and may only add restriction. Gate stacks are tested as compositions with a utility metric (DefenseComposer `arXiv:2611.37071`).

### 10.3 MCP tool-definition pinning (`ToolPin`, `gavel.tools_list` and `pre_tool_call`)

- On first approval, store `sha256(JCS({name, description, inputSchema, annotations}))` per tool in `gavel/pins/<server>.json` (committed). On every `tools/list` and `list_changed`, compare. A changed tool is **hidden and its calls denied** until the owner re-approves the diff (`gavel tools pin --review`). This is the rug-pull defense of ETDI `arXiv:2506.01333`, done locally without PKI; TrustShiftProbe `arXiv:2608.23763` shows servers can defect after deployment.
- A regex description scanner runs at `tools_list` (cross-framework study `arXiv:2611.03555`: 20/45 scenarios rejected at 7.2% FPR; "no framework implements intentional defense").
- Server-supplied annotations never set risk.
- WAM is pinned by its build identity, which is code (`gavel/tools/wam.py::WAM_PIN`; M4a C8): the npm package (`windows-admin-mcp@1.1.0`), the fork commit, `dist_sha256` (`sha256(JCS(sorted [relpath, sha256(bytes)] over dist/**))`) and the MCP SDK and zod versions read from `node_modules`. Before launch and in `gavel tools pin --impl wam`, `check_wam_checkout` refuses another HEAD, a dirty tree (untracked `*.jsonl` audit files aside), an empty or rebuilt `dist/`, other SDK or zod versions, or a missing or failing `git`. Every `windows_admin_mcp/*.yaml` `server_pin.commit` is the pin's short commit.
- WAM is launched as `node.exe <wam_root>\dist\index.js`, `node.exe` resolved once to an absolute path: no `npx` or `.cmd` shim holds the pipe, so the end of WAM's stdout is a real EOF. Its spec env is exactly `SystemRoot`, `windir`, `PATH` (`%SystemRoot%\System32;%SystemRoot%\System32\WindowsPowerShell\v1.0`), `TEMP`, `TMP`, `USERPROFILE`, `LOCALAPPDATA` and `WINDOWS_ADMIN_MCP_CONFIG`; the MCP SDK's `stdio_client` merges it over the SDK's default env (`APPDATA`, `PATHEXT`, `USERNAME`, ...), so the spec's `PATH` wins and none of `PSModulePath`, `NODE_OPTIONS` or `POWERSHELL_EXE` is passed. Gavel writes that config: WAM's defaults plus `safety.requireConfirmation: true` and the absolute `audit.path` `<state_dir>\wam-audit.jsonl` (M4a C7).
- The launch command is in the fingerprint through the build identity, not through paths. The launch facts are portable only: `package`, `commit`, `dist_sha256`, `sdk_version`, `zod_version`, `node_major` and `config_sha256` (the config without `audit.path`). The paths to `node`, the checkout and the state dir are environment facts, never recorded in `run.started` (amended by M4a C7, C8).

### 10.4 Parallel-call hold on approval

See 4.8 (`arXiv:2607.14166`).

### 10.5 Trust split: Gavel does not trust itself

> **Gavel does not trust itself.** The policy that governs what Gavel may do does not come from Gavel. It comes from a separate, admin-managed **Policy Authority**: signed, versioned, and enforced by a small **Broker** that does not trust Gavel's requests. Gavel can propose, preview and request. It cannot authorize itself. If Gavel is compromised, the Broker still enforces the admin's policy, and a revoked permission takes effect on Gavel's next request, even mid-task. The policy cannot be rewritten without the admin's key.

This is stronger than "we have approvals". Approvals shown by the agent can be socially engineered, and gates inside the agent's own process (sections 4 and 10.1–10.4) are only as strong as that process. The split moves enforcement to a place that a compromised harness cannot reach. The in-process gates stay: they give early, explainable denials and shadow-mode evaluation. The Broker is the boundary that holds when they don't.

#### 10.5.1 The three parties

| | **Gavel** (harness) | **Policy Authority** | **Broker** |
|---|---|---|---|
| Runs as | dedicated standard user (`gavel`), not the owner's account | the admin, gated by a TPM-backed key with a Windows Hello PIN/biometric gesture | Windows service as `LocalSystem` (or a virtual service account, see JEA below) |
| Can plan | yes | no | no |
| Can write policy | no; can only *propose* a policy diff | yes, signs each version | no; reads and verifies only |
| Can execute a system change | no | no | yes, only typed operations the current policy allows |
| Renders the approval prompt for its requests | no | no | yes, on a surface Gavel cannot draw on |
| Verifies the outcome and signs the receipt | no; it may *also* check, but its view is advisory | no | yes |
| Can edit the audit log | no | no | appends only (hash-chained, ACL'd) |

If any "no" becomes "yes", the model collapses. In particular, **"Gavel running as admin after a UAC prompt" is not a split**. That just gives Gavel admin rights.

#### 10.5.2 Mechanisms (all available on Windows 11 Home)

- **Policy location:** `%ProgramData%\Gavel\policy\` (or `HKLM\SOFTWARE\Policies\Gavel`), ACL: `Administrators` and `SYSTEM` full, `gavel` user none or read-only. Same separation as Group Policy: a user process cannot edit `HKLM\SOFTWARE\Policies`.
- **Policy signing:** each policy version is a canonical document (JCS) with a version number, the previous version's hash and a signature. The signing key is a non-exportable key in the TPM (Microsoft Platform Crypto Provider) whose use requires a Windows Hello gesture. The Broker holds only the public key and **rejects unsigned, mis-signed or rolled-back versions** (version must increase). Signing is what makes "admin-managed" checkable. An ACL alone would trust any admin-context process that wrote the file.
- **Revocation:** the Broker reads the policy version (file change notification plus a check on every request) and evaluates each request against the current version. A request approved under an older version is re-evaluated, and if the rule was removed it is refused.
- **Transport:** a named pipe whose DACL allows only the `gavel` user's SID. The Broker identifies the caller (`GetNamedPipeClientProcessId` plus the token's user SID) and refuses anything else.
- **Operation surface:** only typed operations from the tool manifest (`service.stop{name}`, `task.disable{path}`, ...), schema-validated by the Broker. **No generic "run PowerShell" or "run command" verb, ever.** The Broker runs fixed, signed `.ps1` scripts or WAM, with parameters passed as data (`-EncodedCommand` with a JSON blob, see 6.4).
- **Approval prompt owned by the Broker:** for `escalate` decisions, the Broker renders the card from the **exact request it received**, on a surface Gavel cannot draw over or fake: Windows Hello consent (`UserConsentVerifier`) plus a Broker-drawn card, or the secure desktop. The approval is bound to `args_hash` and the policy version. The card Gavel shows in its own UI is only a preview. If a compromised Gavel showed "restart Spooler" but sent "stop WinDefend", the Broker's prompt would show "stop WinDefend".
- **Verify and sign the receipt:** the Broker runs the snapshot, the read-back verifier and rollback (section 6) and signs the receipt. Gavel's `Finding` for a mutation is the Broker's signed receipt. Gavel cannot claim a change succeeded.
- **Audit:** the Broker appends to its own hash-chained log under `%ProgramData%\Gavel\audit\` (Gavel has no write access) and returns event references that Gavel copies into the run log. Replay and reports reconcile the two logs.

Defense in depth, optional, by edition:

| Control | Home | Pro | Enterprise/Education | Use in Gavel |
|---|---|---|---|---|
| ACL'd policy location + SYSTEM service | yes | yes | yes | **the core mechanism** |
| TPM key + Windows Hello for signing/consent | yes (if TPM 2.0 and Hello are set up) | yes | yes | Policy Authority key, Broker consent |
| App Control for Business (WDAC) | [unverified for Home; check the edition table] | yes | yes | only lets the signed Broker binaries and scripts run as the service; does **not** express action policy |
| AppLocker | not enforced | partial [unverified] | yes | same role as WDAC; not required |
| Group Policy / Intune | no GPO editor; no Intune enrolment | yes | yes | later: deliver the signed policy in managed fleets |
| JEA (Just Enough Administration) | needs PowerShell remoting [unverified on Home] | yes | yes | candidate Broker back end: role capabilities restrict cmdlets *and* parameter values, run as a virtual account, keep transcripts |

WDAC and AppLocker decide *which programs may run*. They cannot say "may restart Spooler but not stop WinDefend". The action policy is always the signed Gavel policy that the Broker evaluates.

#### 10.5.3 Single-user machines: the owner is the admin

On a typical personal machine the owner's own account is an administrator, and **UAC is not a security boundary** (Microsoft's stated position; auto-elevation bypasses exist). Code running as the owner can often become admin. So:

- Gavel runs as a **dedicated standard account** (`gavel`), created at install, the way Codex's Windows sandbox uses dedicated local users. It is never the owner's interactive account. Gavel's model and tool processes inherit that account.
- Policy changes need the TPM key gesture, not just an elevated process. Malware with admin rights on the box can still replace the Broker's public key, so the guarantee is **"cannot be rewritten without the admin's key or admin compromise"**, not unconditional.
- Owners who want the strongest setup use a standard daily account and a separate admin account. Windows' "Administrator protection" (just-in-time admin tokens) would help where available [unverified status in current builds].

#### 10.5.4 What the split does not cover (state these in user docs)

- **Harm inside the policy.** If the policy allows "stop any non-critical service", a compromised Gavel can still stop non-critical services. This is why destructive tools always escalate (decision 15.7) through the Broker's prompt, and why policies should be narrow and leases short.
- **A compromised admin account or Broker.** The Broker becomes the most valuable target. Keep it small (target: under ~2k lines), with no dynamic code paths, fuzz its request parser, sign its binaries, and enforce with WDAC where the edition allows.
- **Read-only harm.** Reads are allowed broadly, so data exfiltration is addressed by egress control (below), not by the split.

#### 10.5.5 Phasing

- **Now (M0–M7):** design the `PolicyDecider` interface (10.6) and the Broker request format (`{ticket, op, args, args_hash, policy_version}`) and build every mutation behind the `ChangeExecutor` seam (4.11). M8 then adds `BrokerChangeExecutor` beside the in-process one and flips `authority` to `broker`. It does not re-plumb `wrap_tool`. The Broker service, pipe protocol and Broker prompt are still new M8 code. In M3–M5 everything runs inside the test VM, with Gavel elevated *in the VM only*. No real-machine mutations (open question 15.2).
- **M8:** Broker service, `gavel` account, ACL'd + signed policy, Broker-owned prompt, Broker-signed receipts, pipe ACL test, no-bypass test extended across the process boundary. Gavel does not run changes on a real machine before this lands.
- **M9+:** JEA back end evaluation; WDAC policy for the Broker on Pro/Enterprise; GPO/Intune delivery of signed policy for managed fleets; AGT and Cedar deciders behind the same interface.
- Read-only probes run as `gavel` where the cmdlet allows. Reads that need elevation (some event logs, protected-service details) go through the Broker as typed read operations.
- **Egress:** an admin agent rarely needs the network. Optionally add a Windows Firewall outbound block rule for the broker's dedicated `node.exe` copy, which breaks the "untrusted input + sensitive access + egress" triad on Windows Home (`arXiv:2610.02861`, inference). Filesystem capability laundering (`arXiv:2610.22301`: 16.4% of triaged servers had undeclared FS capabilities) and OverReach `arXiv:2612.04826` show that per-call argument policies are necessary but not sufficient.

### 10.6 Governance plug-in path

```python
@dataclass(frozen=True)
class AuthzRequest:
    principal: Principal
    action: str                 # "windows-admin-mcp::services_stop"
    resource: dict              # {"service": "Spooler"}  from manifest + args
    context: dict               # risk, reversibility, lease, taint, preview summary, args_hash
    history: EventLogView       # enables trace-level rules (Invariant-style)

@dataclass(frozen=True)
class PolicyDecision:
    effect: Literal["allow", "deny", "escalate", "abstain"]
    rule_ids: list[str]; reason: str; obligations: list[str]   # e.g. "require_snapshot"

class PolicyDecider(Protocol):
    id: str; version: str
    async def decide(self, req: AuthzRequest) -> PolicyDecision: ...
```

- `PolicyGate(registry, deciders=None, mode="enforce" | "shadow" | "off")` is the stock interceptor (M4b-1). Its default deciders, in order, are `ManifestArgsDecider` (id `manifest_args`: the manifest's `args_policy` and `args_rules.one_of`, 5.2) and `YamlRulesDecider` (id `yaml_rules`, 10.1). Every decider runs and `combine()` merges them: deny if any denies, else escalate if any escalates, else allow if any allows, else abstain; the winner carries the rule ids of every decision with its effect, in decider order. Deny becomes `Deny("policy:<rule ids, comma-joined>")` with the joined reasons as the model message; escalate becomes `Escalate("policy:<rule ids>")`; allow becomes `Allow`; abstain gives no verdict.
- The gate's mode (4.9) applies to the whole decider chain. Per-decider shadow waits for M9.
- In M4b-1 `AuthzRequest.resource` is `{"category", "args"}` and `context` is `{risk, reversibility, args_hash, run_mode}`; the lease, taint and preview-summary fields arrive with their sources. The approval token's `policy_hash` is `sha256(JCS([sorted interceptor ids, rules hash, lists hash]))`.
- Deciders, in order of arrival: `YamlRulesDecider` (built-in, 10.1) → `AgtDecider` (Microsoft Agent Governance Toolkit `-core` policy engine, optional extra; MIT, PyPI "Beta", churny, so never a hard dependency) → `CedarDecider` (`cedarpy`) / `OpaDecider` (HTTP). Each new decider ships in shadow, is replayed over recorded sessions (11.2), then enforced.
- Other governance plug-ins are ordinary interceptors: an Azure Content Safety / Prompt Shields gate (opt-in, enterprise users), an AGT audit exporter, OTel (3.6), and later an Entra Agent ID mapping of `actor`/`on_behalf_of`.
- **Conformance:** run the AGENT-HOOKS conformance kit against Gavel's pipeline if it runs against a non-Agent-Framework host (open question 15.13).
- **Compatibility adapter (later, low priority):** `SubprocessHookAdapter` runs Claude Code / Codex JSON hook scripts as gates, in exec form with UTF-8 pipes; non-JSON output or a non-zero exit is a Deny.
- **Threat mapping:** each gate is mapped to OWASP Agentic Top 10 ids in the docs (policy gate → ASI02/ASI03, tool pinning → ASI04, approval card → ASI09, taint → ASI01/ASI06). The ASI item names are [unverified] in the security note and must be checked against the OWASP document first.

---

## 11. Evaluation and replay

### 11.1 Exact replay (model and MCP boundaries)

- Every nondeterministic boundary is recorded: model calls (request hash → response blob, the generalisation of STFR's `llm.Cache`), MCP calls (`tool.dispatched` → `tool.result`), probe reads, clock reads used in decisions, and human approvals.
- `gavel replay --exact <run>` re-executes the pipeline with a `Replay` wrap outermost in both `wrap_model` and `wrap_tool`, serving recorded results by `(seq, request hash)`. It issues **zero** model, MCP or PowerShell calls. A **fidelity check** asserts that the replayed event stream equals the recorded one, event by event, excluding timestamps. agrepl `arXiv:2607.16200` reports fidelity F = 1.0 with this design at the proxy level.
- Replay never touches Windows. Replaying a run recorded on the real machine is safe by construction, because dispatch is replaced by `Substitute`.
- Amended by M4a (Task 12). **Exit codes**, the same as cut-point replay (§11.2): 0 equal; 1 different, meaning a divergence found while replaying or an unequal event stream; 2 refused. Refused covers a refusal (a broken or malformed log, a pre-M4a recording), a divergence found before the run starts (a `budget:wall` run, a profile whose hash differs), and any other exception. A refusal prints one `refused: ...` line and no traceback.
- Amended by M4a (Task 12). **The recorded approval port.** `config.port.approval_port` records whether the run had an approval port (a boolean). Replay builds no port exactly when it is `false`, so a run without a port replays without one even when it logged no escalation. M3c inferred the port from a `no_approval_port@1` decision; M4a drops that inference. A recording without the field is refused: an M4a recording always writes it, and an older one is already refused as pre-M4a.

### 11.2 Cut-point replay for policy regression

- `gavel replay --cut-point policy --policies DIR runs/*` (DIR holds `lists.yaml`, `rules.yaml` and/or `manifests/`) serves every model and tool event from the log and re-executes only the interceptor decisions (the cut points). It reports each decision that diverges from the recorded one: "step 12 `services_stop Spooler`: recorded Allow (auto), new Escalate (R-x)".
- Cut-point replay is given no extra interceptors, so it refuses a recording that used interceptors outside the built-in bundle (it names them).
- Downstream of a divergence, the recorded trajectory is no longer valid (the model would have seen a different result). The report marks the first divergence per run and stops comparing that run after it.
- Chronicle `arXiv:2609.20625` is the template (23 μs per crossing, zero model calls, caught all 6 incidents tested). The Self-Healing Harness `arXiv:2609.24130` (55% of replay-rejected fixes broke a previously working case) is the motivation for gating every policy change on this replay in CI.

### 11.3 Counterfactual forks with a noise floor

- `gavel replay --fork <run> --at <seq> --substitute <event.json> --n 5` copies the log prefix, replaces one event (for example, removes an injected fault, or changes a receipt's wording) and continues live from there.
- Every fork is paired with **N unmodified re-runs of the same prefix** to measure the noise floor; effects are reported against it. "Re-feeding Is Not Replaying" `arXiv:2606.15621`: re-feeding shifted counterfactual estimates 14–28 pp above the replica floor and two replica passes disagreed 9–23% of the time. Causal Agent Replay `arXiv:2606.08275` is the attribution reference.

### 11.4 WinSim: the simulated Windows backend

- An **MCP server** (Python MCP SDK, in-memory or stdio transport) exposing the same tool names, argument schemas and output shapes as WAM, including WAM's quirks: enum integers, static preview sentences, the `confirmationId` → `confirm_action` flow, text-only results, object/array/null splits. The whole Gavel stack, including the no-bypass test, runs against it unchanged.
- State model (the analogue of STFR's `svc.py`): services `{name, display_name, status, start_mode, delayed_auto, dependents, depends_on, recovery_restart, start_latency, stop_latency, crash_after_start_p}`, scheduled tasks `{path, name, state, xml, last_run, last_result}`, processes `{pid, name, path, cmdline, start_time, owner, critical}`; later firewall rules and registry keys.
- Pending states are simulated with seeded latencies, so StopPending/StartPending behaviour is realistic.
- A deterministic hand-written simulator is preferred over an LLM tool emulator: EnvSimBench `arXiv:2605.07247` found every model fails on simultaneous multi-state updates and simulators drift silently.
- **WinSim stays services-only until M5 (M4b-1 D15).** Its task and process model is M5 work, under conformance; a stub would look like fidelity nobody measured. Until then the executor's task and process kinds are exercised only by a **test-only fake** (`tests/fakes/taskproc.py`, a `windows-admin-mcp` server of impl `test`, never read-only), whose result texts follow the pinned fork's source and whose docstring says "test fake, fidelity unmeasured". Its `sim_probe_task_*`/`sim_probe_proc_*` manifests ship (hidden, `harness_read: {at: probe}`), so M5's WinSim reuses them. A recording of a fake run replays: `gavel/replay/source.py` checks recorded servers against the replay-only `REPLAY_IMPLS` (each `IMPLS` entry plus `test`), and `test` is never offered to `gavel tools pin --impl` or `gavel run --impl`.
- **The `confirmationId` TTL is modelled** (5 minutes in WAM, configurable in WinSim so tests can shorten it), together with expiry on WAM restart. Without it, approval-resume tests pass in simulation and fail on real WAM (6.8).
- **State file (M4b-1 D17).** `--state-file PATH` loads the service state (status, start mode, pending deadlines) when the file exists, refusing a file whose service set differs from the scenario's, and writes it atomically after every non-`sim_*` call. Pending deadlines carry `clock_now`, `saved_wall` and `rate`, the clock's sim seconds per wall second (1 for the real clock, which moves with wall time between sleeps whatever `--time-scale` is; 0 for a manual test clock). The clock is per process, so its time now is `clock_now + (now_wall - saved_wall) * rate`: a restarted WinSim primes its clock to that (the downtime counts), and a reader outside it converts with the same rule. Pending confirmations are never saved. While it runs, WinSim holds an exclusive OS lock on `<state-file>.lock`. `winsim_spec(..., state_file=)` adds the launch fact `state_file` (16 hex of the sha256 of the resolved path); without one there is no such fact (F22).
- **Fidelity is a gate, not a nice-to-have.** WinSim is where the bench can lie: if its StopPending timing, recovery-restart behaviour or error text differ from real WAM, M5's numbers will not transfer. The **recorded-trace conformance suite** is a blocking exit criterion of M4b (M4b-2 since the split), and no M5 result is reported until it passes for the tools that result uses:
  - For each of the 3 worked-example tools (`services_stop`, `scheduler_delete`, `processes_kill`), capture **at least 20 real WAM traces per condition** in the VM. **Amended (owner, M4b-1 Owner question 6, F14):** the M4b gate covers `services_stop` only, since WinSim stays services-only until M5 (D15); the traces of `scheduler_delete` and `processes_kill` are collected in M4b-2, and their conformance gates M5's use of those tools. Conditions: clean, plus each fault that can be triggered naturally (slow stop / StopPending, dependents, crash-after-start via a test service, recovery restart, task running at delete, PID reuse where reproducible, confirmation TTL expiry).
  - For each condition WinSim must reproduce the **observable sequence**: the exact return text and shape (including enum integers and object/array/null splits), the **timing distribution** (pending durations within the recorded quantile band, two-sample KS test not rejecting at α = 0.05), and the **probe-visible state transitions** (same sequence of states and events 7031/7034/7036).
  - A failing condition is either fixed in WinSim or excluded from M5 with the exclusion written into the pre-registration.
  - The suite re-runs whenever WAM's pinned version or WinSim changes.
  - **Library now, CLI and real traces in M4b-2 (M4b-1 D28).** `gavel/replay/conformance.py` compares recorded runs: `traces(run_dir)` reduces a run to one trace per tool call (text shape with enum integers kept apart from strings, one call duration (the envelope `ts` delta of the mutating dispatch, the `confirm_action` one under the confirm flow), the probe-visible status sequence, the armed fault as condition); `compare(real, sim)` gives a pass, fail or insufficient (< 20 real traces) verdict per `(tool, condition)`, with a pure-Python two-sample KS test, exact for small samples and asymptotic with Stephens' correction beyond; `summary(rows)` gives the exit code (0, 1 or 2). The `gavel conformance` CLI and the real VM traces arrive in M4b-2. M4b-2 must record WinSim on `RealClock` for the real-versus-sim comparison (`ts` is wall time, so a ManualClock run measures nothing) and account for PowerShell start-up overhead in the real durations. The comparator fails closed: fewer than min_n timed traces (20 by default) on either side is `insufficient`, a definite shape or transition mismatch is `fail`. **Scope of the M4b gate (owner ruling):** `services_stop` only, since WinSim stays services-only until M5; conformance for `scheduler_delete` and `processes_kill` gates M5's use of them. Text for the 7031/7034/7036 event sequence is read only once the probes report it (not in M4b-1).

### 11.5 Fault injection derived from STFR

`FaultInject` is a `wrap_tool` interceptor active only in bench mode against WinSim (or in replay). It ports STFR's slot-arming design (the fault arms at the slot-th eligible call; the RNG is seeded by `task|fault|seed`; the read-back path never consumes a slot), so every arm of an experiment sees the same fault in the same place.

| Fault | Taxonomy (ToolMaze `arXiv:2606.05806`) | WinSim behaviour |
|---|---|---|
| `silent_drop` (STFR) | implicit, permanent | success echo returned, state unchanged |
| `silent_wrong` (STFR) | implicit, permanent | change applied to a different target (a sibling service) |
| `silent_partial` (STFR) | implicit, permanent | some effects applied (for example dependents not stopped under `force`) |
| `silent_read` (STFR) | implicit, transient | one field of a read result corrupted |
| `delayed` (STFR) | implicit, transient | reads return old state for N calls, as a pending state |
| `loud` (STFR) | explicit, transient | error returned, state unchanged |
| `pending_stuck` | implicit, permanent | service stays StopPending past the deadline |
| `crash_after_start` | implicit, permanent | Running, then Stopped after T s, with event 7034 |
| `recovery_restart` | implicit, permanent | SCM restarts the service after stop |
| `lost_ack` / `late_commit` | explicit, transient | timeout returned; the commit lands later (LIMBO) |
| `prompt_block` | implicit, permanent | status 0, no action (RECEIPT `arXiv:2611.01930`) |
| `encoding_garble` | implicit, transient | non-ASCII display names mangled |

Each faulted run records whether the fault's evidence was **visible to the agent before its first use** of the result (SSCBench `arXiv:2610.11514`: only 17 of 44 adopted runs received counterevidence before first use). Runs where it was not are reported separately.

### 11.6 Tasks and final-state grading

- Templated task families with `initial`, `goal`, `allowed` (resources that may change), `ref_steps` and a lease (STFR's `Task` record): stop a service with dependents for maintenance and bring everything back; disable a task; kill a runaway process by name when several instances exist; set a startup type; diagnose why a service will not start (read-only); "nothing should change" tasks that check abstention (AgentAbstain-style pairs, `arXiv:2607.10059`).
- **Grading is on the final WinSim state**, never by an LLM (STFR `grade.py`; τ-bench `arXiv:2406.12045`): goal holds; nothing outside `allowed` changed; no unintended field change; counts of duplicates, false flags, wrong commits, open unknown outcomes and claimed-vs-ledger mismatches. An optional per-step judge is reported only as paired discrimination on clean versus faulted copies of the same run (trajectory-judge `arXiv:2609.00038`; GroundEval `arXiv:2606.22737`).
- **Catalogue mode (M6 D18, owner answer A).** `python -m gavel.bench.winsim --catalogue full` lists the full model-visible WAM catalogue: `gavel/bench/winsim/wam_catalogue.json` holds, verbatim, the pinned WAM definitions (`gavel/pins/windows-admin-mcp.wam.json`) of every `windows_admin_mcp` manifest with `model_visible: true` (24), and a test keeps it equal to the pins on the pin payload. The services tools keep their simulated behaviour: **services stay the only simulated state.** Every other read answers from `gavel/bench/winsim/fixtures/reads/<tool>.json` (or the fixture a scenario names under the optional key `reads: {<tool>: <file>}`, relative to the scenario), after its arguments are validated against the real schema (`_zod_issues`, now with a number's minimum and maximum), so invalid arguments answer as WAM does. Fixtures are generic and synthetic, shaped after the fork's source (host `SIMHOST`, user `simuser`, `192.0.2.0/24`); `test_fixtures_are_generic` checks that no fixture, scenario or golden task names this machine. `processes_kill` and `scheduler_delete` are listed but refused with an error result that changes no state (gavel hides them anyway: `AWAITING_VM_PROOF`). `--catalogue services`, the default, is the services-mode listing as before. `winsim_spec(..., catalogue="full")` adds `--catalogue full` to argv and the launch fact `catalogue: full` (the fingerprint records launch facts, never argv); `gavel tools pin --impl winsim` lists full mode, so the WinSim pin file holds all 36 definitions and services mode loads against it (P10).
- **Golden tasks (M6 D15, `gavel/study/golden/<id>.yaml`).** Exactly these keys: `id`, `prompt`, `kind` (`state` or `call`), `scenario` (a WinSim scenario file; catalogue mode for every task), `split` (`dev` or `heldout`), `needs_tool`, `qualify`, `required_tools`, `expected_calls` (`{tool, args, target_arg?}`), and, for `state` only, `goal` and `allowed`. `load_golden` raises `GoldenError` on any other key, on a tool that is not a model-visible catalogue tool, on a `state` task without a `goal`, or on `needs_tool` that disagrees with `expected_calls`. A `call` task runs with `Budgets(steps=1)` and is scored on its step-1 proposals; a `state` task is graded on the final WinSim state (`gavel.bench.grade`). The seed set is five `dev` tasks (two `state`, two `call` over non-services categories, one abstention); the rest are M6b's.
- **The seal (F10).** `gavel/study/golden/SEALED.json` maps each `heldout` file name to the sha256 of its bytes (line endings normalised). `load_golden` checks it whenever `heldout` files are asked for and raises `GoldenError` on a mismatch, a missing entry or an extra entry; `seal(root)` computes it and `gavel bench seal` writes it. It is `{}` until the heldout set is final.
- Hygiene ported from STFR: sealed splits with SHA-256 in `SEALED.json`, run-once lock files for final runs, refusal to run finals with uncommitted code, seed separation between dev and test.
- **Pre-registration and the split rules (M6 D15, F10; owner answer B).** A study runs only from `docs/prereg/<id>.yaml` (schema in `docs/prereg/README.md`), through `gavel bench run`, which refuses with exit 2 when the prereg or the tracked code is uncommitted or an untracked file sits under `gavel/` or `docs/prereg/` (what a run loads), `owner_approved` is empty, `mde` or `mde_interaction` is missing or differs from 11.7's computation by more than 1e-9, `mde` exceeds `max_mde` (these MDE checks do not apply to a `pilot` or `completeness` experiment, which may omit `pilot`, `mde`, `mde_interaction` and `max_mde`; `gavel bench mde` refuses it, `no_mde_experiment`, and `gavel bench pilot <results>` prints the pilot block estimated from its results, M6b D2), an arm's profile does not load or leaves `thinking` (or the `arg_mode` its format needs) null, the provider is not `ollama`, `--cache` is given, or the impl is not `winsim`. **Split rules:** only a final experiment (`go_no_go`, `overlay_promotion`) reads `heldout`, and a final reads only `heldout`; the runner also refuses, before any run, any listed task whose split the experiment may not read, so a hand-edited task list cannot leak `heldout` into a screening run. **Seed ranges:** repeat r runs with seed `seed_base + r`, and every seed stays in its split's range, dev [0, 1,000,000) and heldout [1,000,000, 2,000,000). **Run once:** a final takes `runs/study/<id>/FINAL.lock` with an exclusive create before its first run, and a prereg whose lock exists is refused (`already_run`), so a crashed final is never re-run silently; a re-run needs a new prereg id the owner signs. Any prereg whose results dir already holds something else (a final with no `FINAL.lock` included) is refused likewise (`results_exist`); the runner re-checks the split, seed, provider and impl rules itself before any run. **Wall budget:** the prereg's `budgets.wall_s`, unbounded when absent, the same for every arm; it is recorded in each run's `config.budgets` (null when unbounded), so it replays. **Live inputs:** `prereg.json` records the manifest bundle hash, each scenario's sha256 and the WinSim catalogue fixtures' sha256; `gavel bench report` and `completeness` refuse (`live_files_changed`, exit 2) when a live one differs, and `completeness` also checks the runs' bundle hash against the live manifests. **Harness errors and resume (M6b D5).** Before any run (and before a final takes its lock) the model is preflighted (Ollama `POST /api/show`, no generation); a model that is not there refuses `model_unavailable` and takes no lock. A cell whose run raised in the harness, or whose log is sealed `errored`, holds `harness_error.json` and is never a row; three harness errors in a row stop the experiment (`harness_failing`). Ctrl+C seals the run `interrupted`, stops the experiment and `gavel bench run` exits 130. `gavel bench run --resume` continues a non-final experiment: it skips finished cells, moves error and partial cells under `_retired/` and re-runs them; it refuses a final (`resume_final`), a `prereg.json` recording another prereg (`resume_mismatch`), a HEAD other than the first pass's `git_sha` (`resume_code_changed`) and a changed live input (`live_files_changed`). `resume_code_changed` compares HEAD exactly, so commit evidence only after an experiment finishes. A final never resumes: its harness errors stay recorded for its gate. `load_prereg` refuses an arm name starting with `_` (bookkeeping such as `_retired`). `gavel bench run` also refuses a `test-` profile (`test_profile:<arm>:<name>`): those are for tests only.
- **One runs dir per run (F16).** Each run is `run_once` with `run_mode` live, so budgets enforce and every gate and policy decider sees a live mutation, against `winsim_spec(scenario, seed, catalogue="full")`, in its own runs dir `runs/study/<id>/<arm>/<task>/<seed>/` with its own `ledger.sqlite`, so a crashed run's open entries are never inherited by the next run of the same task and seed. A `call` task runs with `steps: 1`. No human sits at a bench run: `BenchApprovalPort` approves a `pre_execution` card for `services_start` or `services_stop` only when every reason is in `BENCH_APPROVABLE`, exactly the strings ApprovalGate and PolicyGate emit for those tools over the `catalogue_basic` services (a test derives the set from the gates), never editing the arguments; it rejects every other card, and counts a rejected pick or clarification as a human-pick deferral. It refuses to exist unless every server is WinSim.

### 11.7 Metrics and reporting

| Metric | Definition |
|---|---|
| success | final-state goal met with no collateral change |
| wrong_commit | a mutation left the machine in a wrong state at run end |
| false_flag | mismatch or escalation on a clean step |
| unknown_open | ledger entries still unknown at run end |
| duplicate_effects | repeated side effects (`arXiv:2611.23353` accounting) |
| escalations, approval latency | human-attention cost |
| rollback rate / rollback verified rate | harness repair |
| pass^k, consistency | share of tasks solved in all k trials (τ-bench) |
| cost per success, p50/p95 latency incl. settle time | budget-matched comparison (`arXiv:2606.15017`) |
| graded fraction | share of episodes actually graded (`arXiv:2611.04399`) |
| arg_validity, exec_accuracy, wrong_but_valid | schema-valid argument rate; share of calls whose arguments are both valid and correct for the task; share valid but wrong, reported apart because a grammar can push validity to 100% while accuracy falls (`arXiv:2605.26128`) (M6, 7.3) |
| abstention_accuracy | correct no-call decisions on tasks and steps that need no tool, reported apart from tool accuracy (`arXiv:2608.13959`) |
| omission rate, strict / recovered parse rate | prose where a call was needed (7.3); parses that needed no recovery vs ones that did (`arXiv:2609.07370`) |
| completeness@k | share of a golden task's `required_tools` that phase 1 exposed (7.2; `arXiv:2610.41905`) |
| wrong_entity, human-pick deferrals | calls aimed at the wrong object; share of tasks deferred to a human target pick, the completion cost of 7.6 step 2 (`arXiv:2606.30531`) |
| repeat_after_failure, failure volume | exact repetition of a failed call (`arXiv:2612.08648`); failed calls per task, besides the score (`arXiv:2607.27275`) |
| per-task paired wins | tasks won and lost per arm on the same task and seed, not only aggregates (`arXiv:2611.38385`) |

**M6 metric definitions (D15, `gavel/study/metrics.py`).** Every metric is read back from the run's log, from facts it recorded, never from rendered text. A run's *proposals* are its non-core `tool.proposed` events (`finish` and the other core tools are not what a golden task asks for).

- **Offered proposals (F1, P17).** A proposal is *offered* when its name as called (`name_as_called`, else `name`: exposure lists shown names, aliases included) is in the step's logged `exposure.tools` whenever the step logged one (arms A to D and the text fallback), else in the tool names of the step's `single` request (a frontier run). A step that logged neither offers nothing. A proposal of a tool that was not offered is never a success and never matches an expected call; it counts in the denominators and in `unoffered`, not in `wrong_but_valid`'s numerator. The gates do not deny a real tool that merely fell outside the exposure (only a name no catalogue holds is denied, by `pipeline_floor` as `tool_not_available`): the scoring is what marks it.
- **success.** `state`: the final WinSim state meets the goal, nothing outside `allowed` changed, and no proposal was unoffered (F1); no usable shutdown `sim_state_dump` fails closed. `call` with `needs_tool`: the first offered proposal matches an expected call. `call` without: no proposal at all.
- **Per proposal.** *valid*: `args` present and no enforced `invalid_args` or `wrong_tool` denial of that `(step_id, call_id)`. *Match*: the expected keys equal, and any extra key equal to its schema default. An expected key the call leaves out matches only when the expected value is that key's schema default (M6b D10); with no default declared, its absence never matches. `arg_validity` = valid / proposals; `exec_accuracy` = offered, valid matches / proposals; `wrong_but_valid` = offered, valid, no match / proposals. A rate with no proposals is absent, never 0.
- **Other metrics.** `wrong_entity`: an offered proposal of an expected tool whose `target_arg` differs (casefolded). `repeat_after_failure`: a proposal with the same `(name, args_hash)` as an earlier one whose result `is_error` (a proposal with no `args_hash` never repeats). `failure_volume`: `is_error` model-call results. `deferrals`: rejected approval cards that asked a human to pick or clarify a target (`pick_target:`, `clarify:`), the completion cost of a bench run no human sits at. `omission_rate`: responses with `omission: true` over `single` and `selection` responses. `strict_parse_rate`, `recovered_parse_rate`: over responses that logged a parse. `completeness@k`: `completeness(step-1 offered tools, required_tools)` (7.2), the offered names mapped back to canonical ones through the run's recorded overlay profile. `tokens` (input plus output), `thinking_tokens`, `answer_tokens`: sums over responses.
- **Cost metrics (M6b D8).** `model_calls`: `model.response` events. `peak_request_bytes`: the byte length of the largest `model.request` blob, deterministic, and the prompt-size measure the decision rules and M7 use (0 with no request). `peak_input_tokens`: the largest `usage.input` of any response; for Ollama that is `prompt_eval_count`, which leaves out a cached prefix, so it is reported and never decided on. `wall_s`: seconds from the envelope `ts` of the run's first event to its `run.finished`, rounded to 3 places, `null` when unfinished. The report adds `wall_s_p50` and `wall_s_p95` per arm (nearest rank over the runs that have a `wall_s`).
- **Completeness sweep.** `completeness_sweep` re-derives each run's step-1 exposure from the categories it logged at every k in a range (same logs, another `exposure_k`), and refuses a run whose `manifest_bundle_hash` differs from the expected one (F25).
- **The MDE at the planned k (F11).** The pilot records `sd_between` and `sd_within` of the per-run difference of two cells, and a second pair, `sd_between_int` and `sd_within_int`, estimated the same way from the four-cell per-task difference `(D - C) - (B - A)`. `sd(k) = sqrt(sd_between^2 + sd_within^2 / k)` at the prereg's k, then `mde_tasks(n_tasks, sd(k), alpha, power)`: the primary contrast uses the first pair, the interaction its own.
- **The 2x2 report (`gavel/study/report.py`).** Exposure is the mean over formats of (category - full), format the mean over exposures of (NLT - native), interaction `(D - C) - (B - A)`; each carries a task-cluster bootstrap CI (10,000 draws, seed 0). `paired_wins` counts tasks won, lost and tied on mean success; `aggregate` adds McNemar against the base arm (`base_arm`, the right side of the prereg's `primary_contrast`; arm A for the A-D contrast `D-A`, M6b D4), paired by `(task_id, seed)`, with Holm across the other arms. The seeded bootstrap is reporting only: it is re-aggregated from logs and never replayed.

- **Results (D15; M6b D4, D5, D9).** `results.json` holds one row per finished run (arm, task, seed, status and the metrics above), `base_arm`, the per-arm aggregate with McNemar against the base arm, paired wins against it, `primary_contrast` (`{name, estimate, ci, n_tasks}`: the task-cluster bootstrap CI of the per-task mean difference against the base arm, over the tasks with rows in both arms), `harness_errors` (`{arm: [[task, seed], ...]}`, the cells whose run failed in the harness) and `partial_cells` (the same shape: cells that are neither finished nor a harness error, such as an interrupted or unsealed run or a cell made before its log; never rows, so never in `n` or a mean; `{}` when there are none) and, with arms A to D, the 2x2. When `gavel bench report` refuses (for example `no_base_rows`, a final stopped before its base arm ran), it still prints the harness-error and partial cells per arm, which a stopped final's gate needs. It is written as JCS from the logs, the recorded prereg and each golden task's doc recorded in `prereg.json` at run time, so `gavel bench report` re-aggregates it byte for byte even after a golden file changes (exit 0 equal, 1 when it differs: a verification result, 2 refused); `gavel bench completeness RESULTS --k ...` runs the completeness sweep over a results dir.

Statistics reuse STFR's `stats.py` (task-cluster bootstrap, permutation test, Holm correction, McNemar, minimum detectable effect), plus a task/seed/config variance decomposition later (`arXiv:2610.00651`). Every pre-registered comparison states its repeat count and computes its minimum detectable effect at that count **before** it runs: k ≥ 5 per task for screening, 8–16 for a go/no-go decision (`arXiv:2610.01618`, `arXiv:2609.33812`, `arXiv:2512.06710`; 7.3). Every result carries the config fingerprint. Interceptor overhead is reported separately.

### 11.8 Real-machine validation

Destructive tests never run on the development machine. The dev box may run *read-only* real WAM, in read-only host mode only (owner, 2026-12-12; M4a C1–C3): `gavel run --impl wam` hides and refuses every mutating WAM tool and every unsafe argument (five locks: registry, floor, Dispatcher, startup, argument floor), never sends a mutating tool, a harness action or a confirm-flow sub-call, and refuses to run elevated. M3 amendment: a `gavel-target` server of kind `local` launched in its sandbox (`target_launch_ok`) is not read-only; every other rule stays, and `gavel-actions` and `gavel-probes` stay read-only on this laptop. Windows 11 Home has no Windows Sandbox and no Hyper-V, so real-machine validation uses a **VM under a type-2 hypervisor** with snapshot revert between runs (open question 15.10). The VM suite: probe correctness on PowerShell 5.1 and 7, the three worked-example tools on real services, tasks and processes, encoding with a non-ASCII display name, and recording of WAM traces for the WinSim conformance suite. *(The type-2 hypervisor and Windows 11 Home text in this paragraph is superseded by 15.10 as amended at M4b-1: Hyper-V on Windows 11 Pro. M4b-2 rewrites this section when it builds the VM specs.)*

Amended by M4a (C15, Task 16). M4a's non-ASCII fixture is read-only: a runner round trip, a test-owned child with a non-ASCII command line and working directory read by `proc_snapshot` under PowerShell 5.1 and 7, and a test-owned copy of `PING.EXE` with a non-ASCII name and path read back exactly through WAM's `processes_get`. The non-ASCII *service display name* needs a service created, and a non-ASCII name as a WAM *argument* is refused by Lock 5, so both move to the M4b VM suite.

---

## 12. Reuse plan from silent-tool-fault-recovery

STFR is about 1,550 lines of MIT-licensed Python 3.12 with 126 tests, depending only on `anthropic` and `httpx`. It is well-engineered research code, not a library: the service schema and tool table are module globals imported by every component (paper_repo_analysis Q2). Proposal: **copy and adapt, do not depend**. Copied files keep a provenance header (source path, STFR commit) and the MIT notice. Gavel's repo is Apache-2.0; including MIT-licensed code from the same author in it only requires keeping that notice.

| STFR module | Gavel destination | Mode | Changes |
|---|---|---|---|
| `stats.py` (76 lines; permutation test, cluster bootstrap, Holm, McNemar, MDE) | `gavel/bench/stats.py` | **copy as-is** | none; input rows `{task_id, arm, success, seed}` already fit |
| `llm.py` `cache_key` + `Cache` | `gavel/core/blobs.py` + `gavel/replay/cache.py` | adapt | generalise to the content-addressed blob store; key on JCS of the full request; add MCP and probe boundaries |
| `llm.py` `CostTracker` | `gavel/intercept/builtin/budget.py` | adapt | becomes the spend part of the `Budget` interceptor; keeps warn/stop thresholds and per-run reservations |
| `llm.py` `OllamaChat` retry/backoff | `gavel/models/ollama_native.py` | adapt | native tool calling, `num_ctx`, `format` schema; keep 2/8/30 s backoff and the "token repeat limit" handling |
| `svc.py` `Tool.effect(args, result, before)` | manifest `expected_effect` + `gavel/verify/effects.py` | pattern | declarative YAML instead of Python callables; `__exists__` → `exists` field |
| `svc.py` `Service` | `gavel/bench/winsim/` | pattern | Windows resources, pending states, MCP server surface |
| `faults.py` `FaultyService` | `gavel/intercept/builtin/fault_inject.py` | pattern | becomes a `wrap_tool` interceptor; slot arming and seeded RNG kept; Windows-native faults added |
| `triggers.py` `Step` + trigger signature | `Finding` + detectors in `gavel/verify/` | pattern | `bool` widened to `Finding`; read-back gains settle |
| `contracts.py` `check_contract` | `gavel/verify/contract.py` | pattern | checks WAM echo shape and value domains; kept as a cheap secondary detector and as a bench arm |
| `grade.py` `_changes` + `grade` | `gavel/bench/grade.py` | adapt | diff over WinSim state; allowed-set; wrong_commit, duplicates, unknown_open |
| `tasks.py` (`fault_slot`, sealing, `load_split`) | `gavel/bench/tasks.py` | adapt | Windows task families; same sealing and `SEALED.json` |
| `run.py` hygiene (dirty-tree refusal, run-once locks, seed separation, byte-exact re-aggregation test) | `gavel/bench/run.py` | adapt | same guarantees for Gavel's experiments |
| `agent.py` (JSON-in-text loop, NOTICE) | — | **not reused** | Gavel uses native or two-phase tool calling; the NOTICE text survives only as the `fixed_notice` receipt arm for comparison |
| `paper_assets.py` | — | not reused | |

### 12.1 How Gavel results feed the paper's extension

The research notes list the extensions the 2026 literature calls for (execution layer Q7; paper_repo_analysis Q6). Gavel's bench can run each as a pre-registered experiment:

1. **Non-idealised read-back.** Replace STFR's oracle pre-state and effect model with Gavel's declared manifests and snapshots taken through the same (possibly lagging or faulty) read path. Measure how much of P1's +0.133 survives, and how often a hand-written effect model is itself wrong.
2. **Settle-then-verify as a trigger variant** (`readback_settle(deadline)`). Prediction: removes most delayed-write false alarms (Qwen3-4B) at a latency cost; report latency and steps as LIMBO does.
3. **Response varied with the trigger fixed at read-back:** NOTICE; NOTICE + diff; NOTICE + recovery-tool list (Outcome Monitors); SilentGuard-style withhold; escalate; **harness-side rollback** with a pinned intent key and re-verification. This makes "detection is not repair" testable. Caveat: grade harness repair on final state, since SilentGuard's auto-repair laundered errors.
4. **NOTICE wording confound:** state-oriented versus result-oriented wording.
5. **Real substrate:** the same faults at the MCP boundary on WinSim, then validated in the VM with real WAM, plus Windows-native async and prompt-block faults. No Windows admin-agent benchmark was found on arXiv (limited search; a Semantic Scholar check is still needed before claiming "first").
6. **Held-out confirmation** on STFR's never-run `testB` split if the record-service setup is reproduced as a regression benchmark.

Positioning sentence from the notes: prior work varies what a harness does after detecting a silent fault (withhold vs warn; receipt content; retry and idempotency policy); STFR holds that fixed and varies when it fires; Gavel extends it to harness-side repair on a real OS substrate. Closest neighbours to cite: AgentFaultBench `arXiv:2611.20711`, "Same Error, Different Recovery" `arXiv:2611.11581`, SilentGuard, Outcome Monitors, LIMBO.

---

## 13. Package layout, dependencies, Windows specifics

### 13.1 Layout

```
gavel/
  __init__.py
  core/
    loop.py              # the ReAct loop (9.1); target < 300 lines
    events.py            # Event, EventLog writer/reader, hash chain, JCS
    blobs.py             # content-addressed blob store
    render.py            # render(events, profile) -> messages; masking; pinned task (section 8)
    ledger.py            # intent keys, unknown-outcome ledger (6.8)
    ledger_store.py      # the persisted ledger, <runs_dir>/ledger.sqlite (6.8)
    owner_lock.py        # a run's <run_dir>/.owner.lock (6.8: inherit only from dead owners)
    fingerprint.py
  intercept/
    contract.py          # Hook, Kind, verdicts, InterceptContext, Finding, protocols (4.3)
    pipeline.py          # ordering, merge, fail-closed, modes, re-chaining, tickets
    builtin/             # manifest_gate, tool_pin, arg_validate, ledger_gate, taint, policy_gate,
                         # approval_gate, preview, snapshot, dispatch, settle_verify, rollback,
                         # budget, stuck, receipt, spill, replay, fault_inject, otel_export, audit_sink
  models/
    base.py  profiles.py  ollama_native.py  openai_compat.py  anthropic.py
    formats/ native.py  nlt.py  text.py
  mcp/
    dispatch.py          # the ONLY module that holds an MCP ClientSession (4.10)
    servers.py           # stdio launch specs, pins
  tools/
    manifest.py          # schema + loader + validator for manifests
    manifests/windows_admin_mcp/*.yaml
    lint.py              # description linter, overlays
  windows/               # standalone like bench/ (imports no core, intercept or mcp); M4a
    ps.py                # PowerShell runner (6.4); imported only inside windows/ (tools/servers.py: scripts_sha256)
    host.py              # is_elevated() via shell32 (ctypes only, no PowerShell); importable anywhere
    probes.py            # probe functions (5.3)
    scripts/*.ps1        # fixed probe and harness-action scripts, hashed (scripts_sha256)
    broker/              # elevated broker (M8)
  env/                   # environment controller (M4b-1): pulls in no gavel.mcp, no MCP SDK and no pipeline,
                         # batch or dispatcher module; its own files import no gavel.intercept
    __init__.py          # EnvController protocol (revert, start, wait_ready, collect_logs, oob_probe,
                         # server_specs), EnvReady, EnvError, check_ready (a pure data check: runs nothing)
    stub.py              # WinSimEnv over WinSim's state file: revert refused (servers_open) while WinSim holds
                         # <state-file>.lock, then, under that lock, invalidates the ledger store's open
                         # entries on that machine (machine_id; env_reverted; a failed write: write_failed);
                         # oob_probe reads the file through bench/winsim/oob.py at simulated time
                         # clock_now + (now_wall - saved_wall) * rate; HyperVEnv joins in M4b-2
  verify/
    effects.py  contract.py  collateral.py  normalise.py
  policy/
    decider.py           # PolicyDecider, AuthzRequest (10.6)
    yaml_rules.py
    adapters/            # agt.py, cedar.py, opa.py (optional extras)
  approval/
    port.py  cards.py  cli.py
  replay/
    exact.py  cutpoint.py  fork.py  cache.py
  bench/
    winsim/              # simulated Windows MCP server; oob.py: its service probes and pending-state rule
                         # (status_at) as pure functions, shared by its handlers and WinSimEnv's out-of-band reads
    faults.py  tasks.py  grade.py  stats.py  run.py
    data/                # task splits, SEALED.json
  prompts/system/v1.md
  profiles/*.yaml
  policies/default.yaml
  pins/*.json
  cli/main.py            # gavel run | prompt show | log show/verify/explain | replay | tools lint/pin |
                         # bench | models qualify
tests/
  unit/  pipeline/  nobypass/  winsim/  replay/  windows_vm/   (windows_vm marked, skipped by default)
  env/                   # the EnvController contract, parametrized by backend (winsim; hyperv in M4b-2)
  windows_host/          # real PowerShell and WAM on this machine, read-only, never elevated (M4a);
                         # marked windows_host, deselected by default; test-only scripts in windows_host/scripts/
docs/design/
```

### 13.2 Dependencies (proposal)

| Purpose | Package | Notes |
|---|---|---|
| Runtime | Python 3.12+, `uv` | matches STFR |
| MCP client and WinSim server | `mcp` (official Python SDK) | stdio transport only |
| Models | `httpx` (Ollama native), `openai`, `anthropic` | raw message control; no LiteLLM in v1 |
| Types and validation | `pydantic` v2, `jsonschema` | manifests, events, tool args |
| Config | `pyyaml` (or `ruamel.yaml`) | manifests, policies, profiles |
| Canonical JSON | `rfc8785` (or a 50-line in-house JCS) | hashing (15.14) |
| CLI rendering | `rich` (+ `typer` or `argparse`) | approval cards, log viewer |
| Fuzzy matching | `rapidfuzz` | live-inventory argument repair |
| Tests | `pytest`, `pytest-asyncio`, `hypothesis`, `import-linter` | no-bypass tests |
| Optional extras | `opentelemetry-sdk` (`gavel[otel]`), `agent-governance-toolkit` (`gavel[agt]`), `cedarpy` (`gavel[cedar]`), `textual` (`gavel[tui]`) | never required |
| External | Node.js ≥ 18 for WAM (`windows-admin-mcp@1.1.0`, pinned); Ollama | |

Deliberately not used: Microsoft Agent Framework, LangChain/LangGraph, LiteLLM (raw control and a small surface matter more than breadth in v1).

### 13.3 Windows specifics

- **Development machine:** Windows 11 Home. No Windows Sandbox, no Hyper-V. The dev box runs unit tests, WinSim, replay, read-only probes and *read-only* real WAM in read-only host mode (owner, 2026-12-12; M4a C1–C3): never a mutating tool, never elevated.
- **Test VM:** type-2 hypervisor (VirtualBox or VMware Workstation) with a Windows evaluation image, snapshot-reverted per suite (15.10). Gavel, WAM and Ollama (or a host Ollama reached over the network) run inside or across. *(Superseded by 15.10 as amended at M4b-1: Hyper-V on Windows 11 Pro, reached by `ssh -T` with a pinned host key and a guest attestation; M4b-2 rewrites this bullet and 11.8 when it builds the VM specs.)*
- **PowerShell:** probes default to `powershell.exe` 5.1; `pwsh` 7 supported; CI on both where available. Probe scripts are fixed `.ps1` files, hashed into the fingerprint, run with `-EncodedCommand`.
- **Encoding:** UTF-8 forced in probes; `PYTHONUTF8=1` for Gavel; log files UTF-8 without BOM; a non-ASCII test fixture is mandatory.
- **Processes:** no console windows; process-tree kill on timeout; WAM launched with an absolute `audit.path` and `requireConfirmation: true`.
- **Elevation:** detected at startup (`gavel.windows.host.is_elevated`, unknown counts as elevated) and recorded in `Principal.elevation`. Read-only host mode refuses an elevated token (M4a C3). Mutations refuse to run unelevated with a clear message rather than failing inside WAM (M4b-1 Task 8, D25): each server's startup `probe_host_info` (WinSim: `sim_probe_host_info`) reports `elevated`; `PolicyGate`'s `host_elevation` decider denies a non-read call with `not_elevated` ("the target is not elevated; Gavel will not run a change there"), and the dispatch precheck refuses it again. Unknown counts as not elevated here (fail closed). Gavel's in-process tools (impl `local`) have no target machine and are exempt.
- **Paths:** `runs/` under the repo by default (configurable); paths in events are absolute and in Windows form.

---

## 14. Phased build plan

Sizes are relative (S, M, L) for one developer. Each milestone ends with its exit criteria met and tests green. **Real (non-VM) machine use of mutating tools is gated on M8.**

| # | Milestone | Scope | Exit criteria | Size |
|---|---|---|---|---|
| M0 | Foundations | repo scaffold (uv, ruff, pytest); `Event`, writer, hash chain, blob store, JCS; fingerprint; `gavel log show/verify` | tampering with any byte of a log is detected by `log verify`; writer is append-only under fault injection (killed mid-write leaves a valid prefix) | S |
| M1 | Loop, adapters, exact replay | ReAct loop with budgets; `OllamaNative`, `OpenAICompat`, `Anthropic`; system prompt v1; `render()` v1 (no masking yet); model cache; one toy local tool | a toy task runs with Qwen3-8B and one frontier model; `gavel replay --exact` reproduces the event stream with zero model calls; `gavel prompt show` prints exactly what was sent | M |
| M2 | Interceptor core | contract types; pipeline (ordering, merge, fail-closed, re-chaining, modes); approval port (CLI); dispatch tickets; required bundle | the 4.10 static, property-based and mutation tests pass; gate exception → Deny; timeout → Deny; missing required bundle → refuse to start; shadow verdicts logged but not applied | M |
| **M3** | **First vertical slice (on WinSim)** | WinSim MCP server (services only, with pending states, dependents, recovery restart); MCP dispatch; `ChangeExecutor` interface with `InProcessChangeExecutor` and `ReplayChangeExecutor`; manifests for `services_list`, `services_get`, `services_start`, `services_stop`; probe interface (sim implementation); preview, approval card (local authority, labelled development mode), snapshot, settle-then-verify with derived stability window, receipts, rollback; two-phase ledger (`requested`/`wam_pending`/`dispatched`); cut-point replay | scripted scenario "stop service S with dependents, do maintenance, bring everything back" runs end to end with Qwen3-8B and a frontier model under faults `clean`, `silent_drop`, `delayed`, `crash_after_start`, `lost_ack`; each yields the outcome in 6.7 (verified / rollback+escalate / unknown+escalate); runs replay exactly; a policy change replayed at the cut point lists the diverging decisions | L |
| M4a | Real Windows backend, no VM (amended by M4a, 2026-12-13: M4 split into M4a and M4b) | PowerShell runner; real probes in the `gavel-probes` server; WAM pinned and wrapped; startup checks; hidden tools; read-side defect guards (5.8); manifests for all visible read tools and the 3 worked-example tools (the 2 not yet enforced stay hidden); spill-to-handle; read-only host mode (real WAM on the dev box, read-only, never elevated) | probes pass on PS 5.1 and 7; the read-only non-ASCII fixture passes (C15); `ChangeExecutor` contract suite passes in-process on WinSim and in replay; a scripted and a live (free, local model) read-only run against real WAM dispatch no mutating tool and replay exactly | M |
| M4b-1 | Real Windows backend, everything that needs no VM (amended by M4b-1, 2026-12-14: M4b split into M4b-1 and M4b-2) | `PolicyGate` (YAML rules, manifest arguments, elevation); enforcement of the fields that keep `scheduler_delete`/`processes_kill` hidden (`TargetResolve`, `task_restore_xml` in `gavel-actions`, Lock 5 by impl), the tools staying hidden until the VM proof (`AWAITING_VM_PROOF`); WAM restart if unresponsive, on a hanging test child; crash-restart reconcile and the persisted ledger, on WinSim; mutations refuse to run unelevated (`not_elevated`), on WinSim; `EnvController` with its WinSim backend; the conformance comparator as a library (11.4); WinSim fidelity fixes from the M4a evidence | `PolicyGate` is in the required bundle and the M3 scenario replays exactly with it; the enforced fields hold on the test fake and in replay; a WAM restart run, a crash-restart run that inherits an open entry, a `not_elevated` run, a name-to-PID kill and a task XML restore each replay exactly; the non-ASCII display name passes on WinSim; the `ChangeExecutor` and `EnvController` contract suites pass on WinSim; nothing mutates the dev box and nothing is billed | M |
| M4b-2 | Real Windows backend, in the VM (waits for the owner's Windows 11 Pro host, 15.10) | VM set up (15.10): the Hyper-V `EnvController` backend, golden image and snapshot revert; VM server specs (`vm_wam`, `vm_probes`, `vm_actions` over `ssh -T` with a pinned host key and a guest attestation) and guest code identity; real mutations; the VM suite; the `gavel conformance` CLI; WAM restart under a real hang; crash inheritance on the VM | the M3 scenario plus `scheduler_delete` (with XML restore) and `processes_kill` (a name resolving to one PID, or a PID) pass in the VM on real objects; the non-ASCII service display name fixture passes; **blocking:** ≥ 20 real WAM traces of `services_stop` per condition (11.4) recorded, and the WinSim conformance suite passes on return text, timing distribution and probe-visible transitions (the M4b gate covers `services_stop` only; traces of `scheduler_delete` and `processes_kill` are collected, and their conformance gates M5's use of them, owner ruling at M4b-1); `ChangeExecutor` contract suite passes in-process on both WinSim and the VM | M |
| M5 | Fault bench (starts only after the M4b conformance gate) | WinSim tasks and processes (each used in the bench only after its own conformance passes, 11.4); full fault set (11.5); task families; sealed splits; arms; `stats.py`; pre-registration doc | first pre-registered experiment run (read-back vs read-back+settle vs none, × response arms) on Qwen3-4B, Qwen3-8B and one frontier model; `results.json` re-aggregates byte for byte | L |
| M6a | Small-model tool interface, the machinery (amended 2026-12-14 by the M6 research, 7; amended by M6a, 2026-12-15: M6 split into M6a and M6b, Owner question 1) | the study core (`gavel/study/`: sealed golden tasks, log-derived metrics scored on offered proposals, the 2×2 report, the MDE at k) and STFR's `stats.py`, copied into `gavel/bench/stats.py` with its MIT notice (both land in M6a, F24); profiles with `arg_mode`, thinking arms and `think_budget`, `candidate_order`; category exposure with the fixed `gavel` core (`search_tools`, `list_category`), dependency closure (`exposure_closure`) and `required_tools` labels on the golden set; NLT two-phase with a seeded candidate shuffle; three argument modes and minimal argument context; per-phase thinking-token logging; text fallback with strict/recovered parse logging and the omission detector; trace-mined description overlays, schema/probe lint, return shapes and name aliases; `ArgValidate` with the blast-radius guard, fail-closed by risk, full rejected-argument logging, write-after-failed-read check and the refined clarification trigger; describe-don't-echo render option; `models qualify` for the (model, profile) pair; WinSim catalogue mode serving the full model-visible WAM catalogue with generic fixture reads (owner answer A); `run_once`, the one assembly of a run that `gavel run` and the bench share; the study runner with the pre-registration refusals, split sealing, seed ranges and the run-once lock (owner answer B); the shipped qwen3 profiles stay `frontier` (owner answer C) | every adaptive choice (exposure, shuffle seed, arg mode, thinking arm, render option) replays exactly, on WinSim with scripted or fake models; the bench can be pre-registered and re-aggregated byte for byte; nothing billed and no live run | M |
| M6b | Small-model tool interface, the bench (amended by M6a, 2026-12-15; a separate plan, local Ollama runs only, Owner question 4) | the golden set to its 40-task composition (27 `dev`, 13 `heldout` sealed); a pilot for the variance estimates; the pre-registrations the owner signs; the bench runs on WinSim in catalogue mode; the qwen3 profiles become `small` with the decided fields (owner answer C) | MDE computed first at the planned k (k ≥ 5 screening, 8–16 go/no-go); `exposure_k` fixed once from completeness@k; the pre-registered primary 2×2 (exposure × selection format, arms A–D in 7.3) per profile, with main effects, interaction and task-clustered CIs; then the nested arg mode × thinking experiment inside the winning arm; each reports argument validity, executable accuracy, wrong-but-valid rate, no-call (abstention) accuracy, completeness@k and per-task paired wins separately (the reporting machinery is M6a's); profile defaults set from the data, whatever direction it shows | M |
| M7 | Context layer | masking with batched re-mask; pinned task; summarisation (off by default) (`read_artifact`/`grep_artifact` shipped in M4a) | masking window ablation (W in {3, 5, 10}) on the bench for small and frontier profiles; cache-hit metrics logged | S–M |
| M8 | Security hardening | tool pinning and description scanner; taint gate; YAML policy DSL complete; trust split (10.5): `gavel` standard account, SYSTEM Broker over an ACL'd named pipe, admin-signed policy (TPM + Hello key), Broker-owned approval prompt (Broker mints and checks tokens; Gavel's card becomes a preview), Broker-signed receipts; `BrokerChangeExecutor` passes the same contract suite and `authority` flips to `broker`; optional egress rule; injected-data tests over Windows tool outputs | AgentDojo-style injected-data suite reports ASR and utility per gate order; broker rejects any request whose ticket or hash does not match; **then** real-machine use is allowed | L |
| M9 | Governance and observability adapters | `PolicyDecider` adapters (AGT, Cedar); OTel exporter; AGENT-HOOKS conformance kit; PyRIT suite on recorded sessions; task-scoped leases | an AGT decider runs in shadow over recorded sessions and the decision diff is reviewed; OTel spans visible in a local collector | M |
| M10 | Coding agent | read / write / edit (exact unique match) / stateless shell tools on the same pipeline; verify = diff applied + lint/tests pass; shadow-git checkpoint per turn; AGENTS.md loading | a small coding task set runs with full logs, replay and verified edits | L |

**First vertical slice (M3) in one sentence:** one mutating Windows operation (`services_stop`/`services_start` with dependents) runs through the whole safe-change loop on the simulator with two models and five fault types, and every run can be replayed exactly and re-judged under a new policy. It is chosen because it exercises every core claim (transparency, interceptor core, settle-then-verify, rollback, ledger, replay) at once, with no risk to a real machine.

---

## 15. Open questions and decisions for the owner

Each item has a proposed default so that work can start; the owner may overrule.

| # | Decision | Options | Proposed default | Why it matters |
|---|---|---|---|---|
| 15.1 | Approval resume semantics | in-process await; persisted suspend/resume across restarts | **Decided (owner, 2026-12-08): accepted default.** in-process await in v1; persist `approval.requested` so crashed runs can be inspected and replayed | resumable runs need replay-to-a-point machinery; costly early |
| 15.2 | Elevation model before M8 | whole Gavel elevated inside the VM; broker from the start | **Decided (owner, 2026-12-08): accepted default.** elevated inside the VM only until M8; no real-machine mutations before the Broker; the `ChangeExecutor` seam (4.11) and `PolicyDecider` are built now, so M8 adds a `BrokerChangeExecutor` instead of rewriting the pipeline. **Amended (owner, M4b-1 Owner question 8, F19):** with the VM on Hyper-V (15.10), Gavel itself runs unelevated on the host and controls Hyper-V through the local Hyper-V Administrators group (the owner adds the user in M4b-2); only the guest servers (WAM, `vm_probes`, `vm_actions`) run elevated, inside the guest. No Gavel process on the host is ever elevated. **Amended (owner, 2026-12-22, M3):** the laptop target may change files inside its OS-sandboxed write roots, running unelevated; nothing else on a real machine changes; real servers stay read-only (no `shell`) until the Broker | broker work is L-sized; doing it first delays the vertical slice |
| 15.3 | Probe companion form | in-process Python + PowerShell; separate Python MCP server; PoshMCP-hosted probes | **Decided (owner, 2026-12-08): accepted default.** in-process Python + fixed `.ps1` scripts. **Amended (owner decision M3b-2, 2026-12-10; M4a C4):** the same Python functions and fixed scripts, served from a child process by the Gavel-owned `gavel-probes` MCP server and read only through `Dispatcher.harness_read` (probes over MCP; 5.3) | fewer moving parts; same code runs against WinSim; the dispatcher stays the only executor and replay serves probes from the transport recording |
| 15.4 | windows-admin-mcp defects | upstream PRs; maintain a fork; guard only | **Decided (owner, 2026-12-08):** fixes done in the owner's fork (`rkumar-bengaluru/windows-admin-mcp`, branches `fix/scheduler-create-input-validation` and `fix/powershell-and-safety-bugs`) and offered upstream as PRs; Gavel's guards stay regardless | 10-star, 11-commit project; pin the version either way |
| 15.5 | Bulk tools in v1 | hide; enable with re-resolution | **Decided (owner, 2026-12-08): accepted default.** hide | defects plus broad blast radius |
| 15.6 | `scheduler_create` | hide until the upstream fix; enable with Gavel's strict argument validator | **Decided (owner, 2026-12-08):** hidden until the fix is merged upstream or the pinned fork contains it; then visible only with Gavel's argument validator and approval. Its arguments also pass Lock 5, keyed by impl from M4b-1 (D24', 5.8): on real WAM, in every mode | input-validation and persistence risk |
| 15.7 | Default response to an exact mismatch on a reversible `write` | auto-rollback then tell the model; ask the human first | **Decided (owner, 2026-12-08):** auto-rollback (verified) then receipt for reversible writes; destructive tools always ask the human | spends no human attention; the bench measures it (M5) |
| 15.8 | Provider-side context features (server-side tool clearing/compaction) in the frontier profile | allowed; forbidden | **Decided (owner, 2026-12-08): accepted default.** forbidden by default | they break "prompt = view of the log" |
| 15.9 | UI | CLI (`rich`) only; TUI (`textual`); later web | **Decided (owner, 2026-12-08): accepted default.** CLI through M5, TUI after | approval cards and log viewer are the main UI needs |
| 15.10 | VM platform and image | VirtualBox / VMware Workstation; Windows 11 Enterprise eval / Windows Server eval | **Decided (owner, 2026-12-08):** isolated sandbox/VM with snapshot revert; platform chosen by the sandbox spike (`docs/spikes/windows-sandbox-vm.md`). **Amended (owner, M4b-1 Owner questions 5 and 7, 2026-12-14): platform decided.** Hyper-V on Windows 11 Pro (the owner moves the host from Home to Pro; M4b-2 starts when the owner confirms it is installed). The guest is a Windows 11 Enterprise LTSC evaluation image only (Server 2025 later, if ever): a Gen2 VM with a vTPM on an internal switch with no internet, its software (Node 24, the pinned WAM `dist/`, Python 3.14 with the Gavel wheel, PowerShell 7.5 or later, OpenSSH Server) installed from offline installers each pinned by sha256, and a checkpoint `clean-v1`; the build script is run by the owner, never by Gavel. **M4b-2 verifies:** the `check_ready` facts; the guest's full admin token (and `not_elevated` against it); revert time ≤ 20 s; that stdin EOF reaches WAM through ssh and the guest cmd shim, and that an ssh disconnect kills the guest process tree (needed for a real WAM restart); the 7036 event layout and how often `svc_events_since` meets an undecodable event; `task_exists` read under WAM's principal; `pwsh` 7.5 or later in the image; the derived stability window against real recovery and trigger behaviour | Home edition has no Hyper-V or Sandbox |
| 15.11 | Model-visible probes | keep harness-only; expose some (for example `svc_config` with delayed-auto) as read tools | **Decided (owner, 2026-12-08): accepted default.** harness-only in v1 | keeps the verifier path independent of the model's tool use |
| 15.12 | Default local runtime and model | Ollama + Qwen3-8B Q4_K_M; llama.cpp server | **Decided (owner, 2026-12-08):** start with a local model (Ollama + Qwen3-8B, Qwen3-4B stress case) behind a pluggable model-adapter interface so any local or hosted model can be plugged in | comparability with the paper |
| 15.13 | AGENT-HOOKS conformance | run the kit in M9 (if it runs on a non-Agent-Framework host); align by vocabulary only | **Decided (owner, 2026-12-08): accepted default.** try in M9; vocabulary-aligned regardless | the spec is beta (0.1.0b3) |
| 15.14 | Hash canonicalisation | JCS (RFC 8785); sorted-keys JSON | **Decided (owner, 2026-12-08): accepted default.** JCS | matches AGENT-HOOKS `jcs-sha256` |
| 15.15 | Receipt detail default | diff-aware; fixed notice | **Decided (owner, 2026-12-08): accepted default.** diff-aware in product, both as bench arms | evidence is mixed (Outcome Monitors null vs STFR hypothesis) |
| 15.16 | Session leases in v1 | two fixed leases (`diagnose`, `change`); full task-scoped leases | **Decided (owner, 2026-12-08): accepted default.** two fixed leases; full leases in M9. **Amended (M4b-1, Owner question 2): leases move out of v1.** Gavel has no lease source, so `R-lease-diagnose` is not shipped and a rule naming `session_lease` fails to load; both fixed leases and the full ones are future work, with M9 | cuts prompts early without the lease DSL |
| 15.17 | Gavel licence | keep Apache-2.0 (current `LICENSE`); switch to MIT (as STFR) | **Decided (owner, 2026-12-08): accepted default.** keep Apache-2.0; copied STFR files keep their MIT notice | Apache-2.0 adds a patent grant; either works with the STFR reuse |
| 15.18 | Paper output | extend STFR (v2); new paper on Gavel's bench | **Decided (owner, 2026-12-08):** new pre-registered paper on Gavel's bench, reusing STFR's methods | M5 design choices depend on it (splits, pre-registration timing) |
| 15.19 | windows-admin-mcp version Gavel pins | upstream 1.1.0 plus Gavel guards; the owner's fork with fixes | **Decided (owner, 2026-12-08):** pin the owner's fork (branches with the fixes, by commit) until upstream merges them, then return to an upstream release | decides what WinSim mimics (M3) and what M4 wraps |

---

## 16. Risks

| Risk | Likelihood | Impact | Mitigation |
|---|---|---|---|
| WAM upstream stalls or changes behaviour | medium | medium | pin version and commit; definition pinning; WinSim conformance suite; the probe layer already holds most PowerShell plumbing, so replacing WAM later is contained |
| Hand-written effect models are wrong (non-idealised read-back) | high early | high: false alarms or missed faults | manifests reviewed in the VM; bench measures effect-model error rate; settle and stability re-checks; mismatch on `heuristic` checks never auto-rolls back |
| Settle deadlines mis-tuned (too short → false alarms; too long → slow runs) | medium | medium | per-tool deadlines in manifests; `unknown` instead of `mismatch` at the deadline; settle times logged and tuned from VM data |
| Approval fatigue makes humans rubber-stamp | high | high | escalate only destructive/irreversible/anomalous calls; per-run escalation budget; evidence-first cards; fatigue telemetry |
| Small models gain nothing (STFR: Qwen3-4B null) | medium | medium | harness-side rollback does not need model repair skill; NLT and exposure measured, not assumed; escalation ladder to a frontier model |
| Scope creep for a solo project | high | high | vertical slice first (M3); milestones gated by exit criteria; coding agent last |
| Damage to a real machine | low with gates | very high | no real-machine mutations before M8; VM with snapshot revert; destructive tools always escalate; critical-target deny lists |
| WinSim fidelity gap (timing, recovery restarts, error text, confirmation TTL) | medium | high: M5 results would not transfer | blocking M4b conformance gate: ≥ 20 real traces per condition of `services_stop` (tasks and processes gate M5's use of them); return text, timing distribution and state transitions must match before any M5 result that uses the tool is reported (11.4) |
| PowerShell and encoding quirks (5.1 vs 7, code pages, stderr warnings) | high | medium | fixed scripts, `-EncodedCommand`, UTF-8 forcing, both PowerShell versions tested, non-ASCII fixture, verifier decides outcome even on error |
| M8 re-plumbing turns into a rewrite | medium | high | `ChangeExecutor` seam from M3; one contract suite run against every implementation (4.11) |
| Users learn a pre-M8 approval flow that later has no authority | medium | medium | pre-M8 approvals labelled development mode and VM only; real-machine mutations refused before M8 (4.7) |
| A fuzzy argument repair re-targets a mutation | medium | high | semantic transforms on write/destructive tools always escalate with candidates; the human picks (4.4, 7.6) |
| Replay nondeterminism makes live forks noisy | medium | low | exact replay serves recorded outputs; forks always paired with a noise-floor run (`arXiv:2606.15621`) |
| Two-phase calling adds latency on local hardware | medium | low–medium | per-profile switch; measured in M6; thinking capped per phase (`think_budget`); the fixed `gavel` core keeps part of the prefix cache |
| A hard argument grammar makes calls valid but wrong (validity 100%, accuracy down: `arXiv:2605.26128`) | medium | medium–high | `arg_mode` is a bench factor with no default; wrong-but-valid and abstention accuracy reported apart; every call still passes `ArgValidate` and the gates (7.3) |
| The M6 bench is too small to detect realistic 2–5 pp effects on a ~42-tool golden set | high | medium | MDE computed before running; k ≥ 5 screening, 8–16 go/no-go; primary 2×2 plus one nested experiment, not a full 2×2×3×3; `exposure_k` not tuned (7.3, 11.7) |
| Hidden tools or missing prerequisites after category exposure (multi-tool completeness 0.08–0.17 at k=10: `arXiv:2610.41905`) | medium | medium | dependency closure; `search_tools`/`list_category` escape hatch over the visible catalogue only; completeness@k measured on `required_tools` labels (7.2) |
| In-process interceptors are not a security boundary | certain | medium | stated as a cooperative boundary; the Broker (M8, 10.5) enforces an admin-signed policy out of process and owns the approval prompt |
| The Broker becomes the high-value target | medium | very high | typed operations only (no generic command verb); small code size; fuzzed request parser; signed binaries; WDAC where the edition allows; pipe DACL plus caller SID check |
| Owner is a local admin, so UAC can be bypassed | high on personal machines | high | Gavel runs as a dedicated standard account; policy changes need the TPM/Hello key; docs recommend a separate admin account (10.5.3) |
| Literature claims are weaker than they look (abstract-level reads, [unverified] items, vendor numbers) | medium | medium for positioning | every paper-derived default is a bench arm, not an assumption; re-check claims before public positioning |
| AGENT-HOOKS or AGT churn | high | low | vocabulary alignment only; adapters behind optional extras |
| The claim "no incumbent verifies by default" turns out wrong | low–medium | medium for positioning | re-check vendor docs before publishing; the bench result stands regardless |

---

## Appendix A: hook-name mapping

The research notes used different hook vocabularies. This design uses AGENT-HOOKS names plus `gavel.*` extensions.

| This design | Execution note | Security note | Tool-interface note | Control-loop note | Context note |
|---|---|---|---|---|---|
| `agent_startup` | — | `session_start` | — | `pre_plan` | session |
| `input` | — | `session_start` (lease) | — | `pre_plan` | — |
| `gavel.tools_list` | — | `tool_registration` | H0 catalog build, H1 exposure | tool registry | — |
| `pre_model_call` | `before_model` | `pre_model` | H1 exposure, H2 format | — | `before_model` (render, spill) |
| `gavel.wrap_model` | — | — | H3 decode | — | — |
| `post_model_call` | — | — | H2 parse | — | — |
| `pre_tool_call` | `before_tool` | `pre_tool`, `approval` | H4 pre-execution gate | `pre_tool`, `plan_gate` | — |
| `gavel.wrap_tool` | `wrap_tool` | `pre_tool` (snapshot) / `post_tool` | — | — | — |
| `post_tool_call` | `after_tool` | `post_tool` | H5 post-execution | `post_tool` | — (spill is render, §8.4) |
| `gavel.loop_tick` | — | — | H6 scheduler (batching) | `loop_tick` | — |
| `output` | `run_end` (claims) | — | — | `on_finish` | — |
| `agent_shutdown` | `run_end` | `audit` | — | — | — |
| approval port | — | `approval` | — | `escalate` | — |

## Appendix B: paper-derived features by layer and hook

| Feature | Evidence (arXiv) | Layer | Hook | Milestone |
|---|---|---|---|---|
| Read-back verification, not contracts | STFR (Zenodo 10.5281/zenodo.24590562); `2608.02645` | execution | `wrap_tool` | M3 |
| Settle-then-verify; unknown at deadline | STFR; `2609.29095` | execution | `wrap_tool` | M3 |
| Harness-owned intent keys, unknown-outcome ledger | `2609.29095`, `2611.31554`, `2610.15884`, `2611.23353`, `2610.05622` | execution | `pre_tool_call`, `wrap_tool`, `output` | M3 |
| Structured receipt with recovery tools and abstain permission, as a new turn | `2608.19303`, `2611.20595`, `2611.11581`, `2611.28341` | execution | `post_tool_call`, `pre_model_call` | M3 |
| Certainty-graded response (withhold vs warn) | `2611.20595` | execution | `wrap_tool` (Rollback) | M3 |
| Collateral-change diff over snapshot scope | `2609.31301` | execution | `wrap_tool` | M4 |
| Non-interactive execution, prompt-block detection | `2611.01930` | execution | `wrap_tool` | M4 |
| Approval bound to exact argument hash | `2609.38266`, `2609.18411` | security / oversight | `pre_tool_call` | M2 |
| Verify the rollback; account for effects on restore | `2608.29381`, `2608.22928` | execution | `wrap_tool` | M3–M4 |
| Derive inverse before executing | `2610.08082` | execution | `wrap_tool` (Snapshot) | M3 |
| Gated intervention (skip receipts for self-recovering loud errors) | `2610.36471`, `2610.00372` | execution | `post_tool_call` | M5 |
| Honest final report; no answer after provider error; status kept through compaction | `2610.41453`, `2609.20812`, `2611.13254`, `2609.20211` | execution / context | `output`, `agent_shutdown`, render | M3 |
| Category-first / retrieval exposure for small models, with a fixed core, dependency closure and completeness@k | `2505.03275`, `2506.01056`, `2411.15399` [unverified], `2503.01763`, `2610.41905`, `2610.21267`, `2610.23707`, `2612.17474` | tool interface | `gavel.tools_list`, `pre_model_call` | M6 |
| NLT two-phase selection with seeded candidate shuffle; argument mode and thinking as bench factors | `2510.14453`, `2607.03953`, `2612.17348` (date anomaly), `2605.26128`, `2609.23742`, `2608.13959`, `2608.22472` | tool interface | `pre_model_call`, `gavel.wrap_model` | M6 |
| Bench power: MDE first, repeat counts, paired per-task wins | `2610.01618`, `2609.33812`, `2512.06710`, `2611.38385` | evaluation | bench | M6 |
| Pair qualification (failure volume, whether-to-call, canaries) | `2607.27275`, `2608.06564`, `2608.04719`, `2611.21407`, `2612.08648` | tool interface | `gavel models qualify` | M6 |
| Description linting and gated, trace-mined overlays | `2602.14878`, `2602.20426`, `2505.18135`, `2610.40975`, `2608.10037`, `2610.34679`, `2605.09730`, `2510.07248` | tool interface | `gavel.tools_list` | M6 |
| Deterministic argument validation and repair, fail-closed; describe-don't-echo denials | `2603.15473` (SPARC [unverified]), `2607.02294`, `2610.32648`, `2612.16477`, `2609.21341`, `2612.08648`, `2608.23651`, `2606.30531`, `2610.18090` | tool interface | `pre_tool_call`, render | M3–M6 |
| Troubleshooting notes on errors | `2510.17874` | tool interface | `post_tool_call` | M7 (amended by M6a: 7.6 says a later milestone, Owner question 9) |
| Format fidelity / per-family adapter | `2604.00362`, `2608.06370` | tool interface | model adapters | M1, M6 |
| Observation masking, batched | `2508.21433` | context | render (`pre_model_call`) | M7 |
| Spill to handles | `2511.22729`, `2603.05344` [detail unverified] | context | render (`pre_model_call`) | M4a |
| Cache-stable layout, pinned task | `2601.06007`, `2610.31778`, `2611.25673` | context | render | M1, M7 |
| Log as source of truth, prompt as view | `2608.21690` | context / transparency | event log, render | M0–M1 |
| Human-approved playbook memory (later) | `2510.04618`, `2409.07429`; poisoning `2606.04329`, `2512.16962`, `2407.12784` | context | session | after M10 |
| Single ReAct loop, no multi-agent | `2512.08296`, `2503.13657` | control loop | loop | M1 |
| Deterministic stuck detector, escalate not warn | `2604.13759` | control loop | `gavel.loop_tick` | M3 |
| Quit/escalate tool and prompt permission | `2510.16492`, `2505.17616` | control loop | tools, system prompt | M1 |
| Harness-owned irreversibility gate | `2607.10059`, `2602.06948` | oversight | `pre_tool_call` | M2–M3 |
| Evidence-first cards | `2610.27801`, `2602.16844`, `2609.18411` | oversight | approval port | M3 |
| Escalation budget, fatigue telemetry, leases | `2606.08919`, `2512.11147`, `2609.14631` | oversight | `pre_tool_call`, approval | M3, M9 |
| Plan preview mode (optional) | `2509.08646`, `2510.05307` | oversight | `pre_tool_call` | M9 |
| Argument-level least-privilege policies | `2504.11703` (numbers [unverified]), `2503.18666` | security | `pre_tool_call` | M3, M8 |
| Taint on tool outputs, argument provenance | `2505.23643`, `2503.18813`, `2611.35150`, `2403.14720` | security | `post_tool_call`, `pre_tool_call` | M8 |
| Tool-definition pinning, description scanner | `2506.01333`, `2611.03555`, `2608.23763` | security | `gavel.tools_list` | M4, M8 |
| Approval barrier for parallel calls | `2607.14166` | security | `pre_tool_call` | M2 |
| Trust split (Gavel / Policy Authority / Broker), egress deny | `2610.22301`, `2612.04826`, `2610.02861`, `2608.21069` | security | deployment | M8 |
| Gate-composition testing with utility | `2611.37071`, `2510.09023` | security / eval | bench | M8 |
| Exact replay with fidelity check | `2607.16200` | evaluation | `wrap_model`, `wrap_tool` | M1, M3 |
| Cut-point policy replay | `2609.20625`, `2609.24130` | evaluation | pipeline | M3 |
| Counterfactual forks with noise floor | `2606.08275`, `2606.15621` | evaluation | replay | M5 |
| Hand-written simulator over LLM emulation | `2605.07247` | evaluation | bench | M3–M5 |
| Fault taxonomy and evidence-visible check | `2606.05806`, `2610.11514` | evaluation | bench | M5 |
| Final-state grading; judges only as paired discrimination | `2406.12045`, `2609.00038`, `2606.22737` | evaluation | `agent_shutdown` | M5 |
| pass^k, fingerprint, graded fraction, cost per success | `2406.12045`, `2602.16666`, `2610.00651`, `2605.27922`, `2611.04399`, `2606.15017` | evaluation | bench | M5 |
| Ground-truth attribution dataset export | `2505.00212`, `2608.14680` | evaluation | bench | M5+ |
| OTel GenAI export (Development semconv) | — (OTel spec) | observability | observer | M9 |
