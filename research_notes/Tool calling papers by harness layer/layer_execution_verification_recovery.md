# Tool execution, fault detection, verification and recovery layer: 2025-2026 arXiv literature for Gavel (as of 8 Dec 2026)

Scope: the harness layer between "model proposed a tool call" and "model sees the result": execution, timeouts/retries, effect verification, rollback/compensation, checkpointing, recovery messaging. Gavel's loop is preview -> snapshot -> execute -> read back and verify expected effect -> rollback/escalate. Gavel hook names used below: `before_tool`, `wrap_tool`, `after_tool`, `before_model`, `run_end`.

Verification legend:
- **[full text]**: arXiv HTML full text read this session through WebFetch. WebFetch answers come from a summarising model, so spot-check exact numbers before quoting them in a paper.
- **[abstract]**: title, date, authors and abstract pulled from the arXiv export API this session (export.arxiv.org/api/query). Numbers come from the abstract.
- **[unverified]**: seen only in search snippets, secondary blogs, or prior knowledge.
- "In user's refs.bib": the arXiv id appears in `C:\2026\rkumar\silent-tool-fault-recovery\paper\refs.bib`. It may or may not be cited in the text.

User's paper, for reference (from `README.md`, `paper/sections/*.tex` and `paper/generated/numbers.tex`). Seven triggers (never, always, on_error, on_uncertainty, on_contract, on_readback, readback_contract) with one fixed NOTICE, run under recover and abstain. Mock in-memory record service with silent drop/wrong/partial writes, wrong reads and delayed visibility. Graded on final state. Results on Qwen3-8B (pre-registered):
- P1: read-back beats contract on silent writes, +0.133 (Holm p<0.001).
- P3: readback_contract beats never, +0.044 (Holm p=0.001).
- P2: contract on wrong reads is inconclusive (Holm p=0.064).

Exploratory results:
- Detection is not repair. Read-back with abstain flags 92-100% of dropped writes, but success on dropped writes under recover is 0.933 for Haiku, 0.300 for Qwen3-8B and 0.008 for Qwen3-4B. On partial writes it is 0.000 for both Qwen models.
- False alarms on delayed writes hurt. Qwen3-4B falls from 0.792 to 0.308.
- Adding the contract to read-back hurts Haiku on wrong and partial writes (0.850 -> 0.567 and 0.450 -> 0.050).
- Stated limits: the read-back is idealised (true pre-state plus hand-written effect model), and the NOTICE never says *what* differed.

---

## Q1. SilentGuard and Outcome Monitors, full text: read-back vs contract, recovery mechanism, what Gavel can copy, relation to the user's paper

### Takeaway
Neither paper compares independent state read-back with return-value/contract checks. Outcome Monitors never invokes tools at all. SilentGuard re-queries the *same read API* to test metamorphic invariants, and lists a "write-then-read" check that it did not test. Both work on read faults. Neither handles side-effecting writes, rollback or compensation. They are complements to the user's paper, not overlaps: they vary the *response* (SilentGuard: withhold vs warn) and the *notice content* (Outcome Monitors: recovery-tool list vs none), while the user varies the *trigger* on *write* faults.

### Cited Findings

**SilentGuard: "Invariant-Aware Harness Enforcement to Protect LLM Agents from Silent API Failures"** (Dip, Ouyang, Motlhabi; arXiv 2611.20595, 16 Nov 2026) [full text, first ~100k of 159k chars read; in user's refs.bib]
- Detection, part 1, **exact checks**: metamorphic relations derived from query structure. The main one is a count identity, N(F) + N(F<k AND NOT Ck) = N(F<k), applied at every filter position. Others are list checks (each record meets the filter, no repeats, size matches the total), a spec check (the parameter must exist in the published API spec), and a value-swap check (changing a filter value must change the count). The harness issues the extra queries itself. — [arXiv 2611.20595](https://arxiv.org/html/2611.20595)
- Detection, part 2, **learned checks**: mined from clean responses following Panthi & Abdelfattah (Outcome Monitors). They cover field presence and type, echoed arguments, ranges, categorical values, linear relations and date order. Each check gets an estimated false-alarm rate α̂ = 1/(n+2). — [arXiv 2611.20595](https://arxiv.org/html/2611.20595)
- **No state read-back comparison.** Table 1 lists a "write-then-read" check for writes, but its "Tested" column is unchecked and the appendix excludes writes. AgentOrchBench is a read-only count service. — [arXiv 2611.20595](https://arxiv.org/html/2611.20595)
- **Response rule (Eq. 2)**, after one re-check with cutoff τ = 1%:
  - release if all checks pass;
  - **withhold** the value if a failed check has α̂ ≤ τ (exact checks);
  - otherwise **warn**.
  
  Any τ below 1.85% gives the same decisions. The 1% cutoff was chosen after seeing earlier results. — [arXiv 2611.20595](https://arxiv.org/html/2611.20595)
- Results on 7 open models, AgentOrchBench, as % wrong / correct / unknown. — [arXiv 2611.20595](https://arxiv.org/html/2611.20595)
  - No guard: 74.0 / 16.4 / 9.6.
  - Warning alone: 70.1 wrong. **Warning plus permission to abstain: 18.2 wrong.** A caution prompt without evidence: 73.3.
  - LLM judge, advice only: 71.2. Judge plus blocking: 6.1 / 3.5 / 90.4.
  - Self-verification: 56.2 / 14.2 / 29.6.
  - Re-query: 74.9. Blind retry: 74.4.
  - **SilentGuard: 1.7 / 2.4 / 95.8**, with clean-task correctness unchanged at 84.9.
  - "Enforce" (only checked counts shown) leaves 8.8% wrong, because agents re-query around it.
- Frontier models (3 GPT-5.6 tiers): 70.2% -> 0.5% wrong. Novel faults written after freezing: 61.1% -> 24.5% wrong, but correct also falls from 38.9% to 19.0%. — [arXiv 2611.20595](https://arxiv.org/html/2611.20595)
- Auto-repair (recount by another route) on the six new faults returned 102 wrong answers, 49 of them marked verified. Automatic harness repair can launder errors. — [arXiv 2611.20595](https://arxiv.org/html/2611.20595)
- On ToolMaze, blind retry repeated bookings, payments or messages 2.36 times per run, against 0.24 for SilentGuard. — [arXiv 2611.20595](https://arxiv.org/html/2611.20595)
- Stated limits:
  - blind spots for self-consistent faults, a consistently lying API, and filters the agent never sends;
  - "unknown" answers give the user no number;
  - blind retry beats SilentGuard on faults that clear within 1-2 calls (transient faults);
  - learned checks cost some clean success on ToolMaze.
  
  — [arXiv 2611.20595](https://arxiv.org/html/2611.20595)
- Related work cited there that Gavel should read: ToolGate (Liu et al. 2026, hand-written postconditions) [unverified, no id found]; Reddy et al. 2026, deterministic gates on writes [unverified, no id found]; Daikon-style invariant mining; metamorphic testing. — [arXiv 2611.20595](https://arxiv.org/html/2611.20595)

**Outcome Monitors: Recovery Affordances for Silent Tool Failures** (Panthi, Abdelfattah; arXiv 2608.19303, 19 Aug 2026) [full text, ~100k of 108k chars; in user's refs.bib]
- **Contracts** are "expected relationships between tool calls and their results". On ToolMaze they are mined with five-fold cross-fitting over 400 nominal workflows, giving 15,041 invariants. Acceptance rules are conservative:
  - Echo: a result field equals a call argument in at least 2 pairs.
  - Positivity: a numeric field is >0 across at least 3 samples.
  - Domain: a categorical field has at most 8 values, with at least 4 samples.
  - Affine: two fields fit y = αx + β across at least 4 samples.
  - Order: a date pair satisfies f ≤ g.
  
  τ-bench contracts come from the public `orders.json`. AppWorld contracts come from response schemas. — [arXiv 2608.19303](https://arxiv.org/html/2608.19303)
- **No read-back.** Algorithm 1 "never invokes tools". The closest control is "always-verify", a deterministic extra read after each advertised read. That is not a contract-vs-state comparison. — [arXiv 2608.19303](https://arxiv.org/html/2608.19303)
- **Receipt**: the raw result is always kept, and a structured block is attached. It holds a status (e.g. "inconsistent"), violations (code, tool, property, path, expected, observed) and `admissible_recovery_tools`. Example code: `nonpositive_value`, with the detail "nominally positive field price_usd is not positive". Recovery list for that case: `get_stock_yahoo_finance`, `get_stock_alpha_vantage`. — [arXiv 2608.19303](https://arxiv.org/html/2608.19303)
- **How the recovery-tool list is built**: keyed on the *called tool*, not on the violated property. It takes per-tool substitute tools and sibling entry tools from the benchmark's alternatives file, intersects them with the workflow's advertised tools, and includes the tool itself. In AppWorld and τ-bench it is only a generic advisory ("verify or recover using the available documented tools"). — [arXiv 2608.19303](https://arxiv.org/html/2608.19303)
- **Ablations** — [arXiv 2608.19303](https://arxiv.org/html/2608.19303)
  - Stripped receipt (no list): +0.9 pp, CI [-6.1, 7.9]. Restoring the list: +11.4 pp (p=.028).
  - Localised diagnosis vs generic caution: -2.6 pp (40/114 vs 43/114).
  - On-time vs deferred attachment: +0.9 pp. True trigger vs matched placebo trigger: +0.88 pp (p=1.0).
  - Minimum detectable effect is about 18 pp, so these nulls are underpowered.
- **Headline numbers** — [arXiv 2608.19303](https://arxiv.org/html/2608.19303)
  - ToolMaze: 35/320 (10.9%) -> 90/320 (28.1%), +17.2 pp.
  - τ-bench retail, DeepSeek V4 Flash: +14.0 (41 -> 55/100). V4 Pro: +12.0.
  - Incident-derived suite: same-tool detection about 46%. Recall is 22% for corruption inside plausible strings.
  - Clean traffic: 16 false receipts with 5 rescues and 5 harms. Receipt cost is +7% ($0.13), against +498% for a reviewer agent.
  - Net benefit needs fault prevalence π ≳ 0.32 at the unfavourable CI endpoints.
- **Side effects:** none handled. τ-bench faults are read faults, and the action set is unchanged. The paper explicitly does not claim safety for irreversible actions. — [arXiv 2608.19303](https://arxiv.org/html/2608.19303)

### Inferences
- **Overlap with the user's paper.** Both these papers and the user's paper deliver a non-binding notice to the model and grade outcomes. Outcome Monitors' timing and placebo nulls match the user's finding that the trigger matters less than detection plus repair capacity, but their setting is read faults.
- **Conflict or tension.** Outcome Monitors finds the *recovery-tool list* is the active ingredient and *diagnostic detail* is not. The user hypothesises that telling the model *what* differed would help small models. These can be reconciled:
  - Outcome Monitors' faults are read faults, where the fix is "call an alternative source". The user's faults are writes, where the fix is "find and undo the change". A *localised state diff* is a different kind of detail from a violated-property code.
  - SilentGuard's "warning still 70.1% wrong vs withholding 1.7%" suggests the user's NOTICE-only design understates what a harness can do. The user should state this explicitly as scope.
- **Complement.** Neither paper puts a trigger on writes. SilentGuard's untested "write-then-read" row is exactly the user's `on_readback`. The user can claim the first controlled test of that row.
- **Gavel can copy:**
  1. A per-tool `recovery_tools` manifest field emitted in a structured receipt in `after_tool`, keyed by tool *and* violation class. For Windows admin: the read-back cmdlet (`Get-Service`), a revert tool (`Set-Service -StartupType <prev>`), and `restore_snapshot`.
  2. Graded responses by check certainty, following SilentGuard's Eq. 2: withhold or block on exact checks (read-back mismatch on a deterministic property), and warn on learned or heuristic checks.
  3. Always tell the model it *may abstain or escalate*. SilentGuard measured 70.1% -> 18.2% wrong from that alone.
  4. Keep the raw result, and append the receipt rather than replacing it (Outcome Monitors).
  5. Never let harness auto-repair mark results "verified" (SilentGuard: 49 of 102 auto-repaired wrong answers were marked verified).

### Gaps
- The last ~59k characters of SilentGuard and ~8.6k of Outcome Monitors were not read (mostly appendices). A verbatim example receipt was not extracted; it is in Outcome Monitors Appendix N.
- ToolGate and Reddy et al. (cited by SilentGuard) were not located on arXiv. No ids are given for them.

---

## Q2. Post-condition / effect verification for side-effecting tools, idempotency, retries, async effects

### Takeaway
2026 has a cluster of harness-level "verify-before-retry plus idempotency key" papers. LIMBO (2609.29095) is the most important for Gavel and the user's paper. When read-back can see the effect, models mostly handle it. When the read path is eventually consistent or the request is in flight, no verification-only policy is exactly-once, and a read path that cannot see lagging effects is *worse than no read path*. That is direct empirical support for "settle-then-verify" and for idempotency keys pinned by the harness.

### Cited Findings
- **Where Does Exactly-Once Live? (LIMBO)** (Jiapeng Li; arXiv 2609.29095, 24 Sep 2026) [full text, partial; in user's refs.bib]
  - Setup: 6 services with optional idempotency keys and eventually consistent or missing read paths; 12 fault modes (timeout_pre, timeout_post, timeout_late, timeout_late_tail, http500_pre/post, partial_timeout, duplicate_delivery, http503_transient, rate_limit, outage, schema_drift); 25,930 episodes; 9 models; 3 production harnesses (GitHub Copilot CLI 1.0.86, Hermes Agent 0.20.6, OpenAI Codex CLI 0.139).
  - When immediate read-back reveals the outcome, frontier models duplicate a lost-ack write 0.5% of the time. For in-flight or redelivered requests the rate is 56% and 74%.
  - Proposition: no verification-only policy is exactly-once under late commits without a bound on in-flight time.
  - Offering keys on every write: duplicates 28% -> 4%. "The harness barely matters."
  - Agents reported success in 90% of the episodes in which they had duplicated an effect.
  - **Read-back that cannot see lag:** in lost-ack episodes where the agent read back before re-issuing, duplicates were 13.4% on eventually consistent read paths vs 0.8% on strongly consistent ones (n=947, p=0.005). Writes with no read path had 13% duplicates, because agents escalated (87%) instead of trusting a stale read.
  - Waiting: with a fixed 90 s delay, wait 120 s gives 99% exactly-once. With heavy-tailed delays, wait 1 h gives only 84%, while keys plus the guard give 94% at 1.5 min.
  - The guard's annotation promising verification shifted gpt-6-sol from escalating to retrying, and late-commit duplicates rose from 50% to 71%.
  - Recommendations:
    - no transparent client retries on non-idempotent writes;
    - the harness attaches keys, one per intent, replacing model-made keys;
    - track unknown-outcome writes and refuse unverifiable repeats;
    - defer verification past a documented in-flight bound;
    - don't promise verification;
    - surface uncertainty to model and user.
  
  — [arXiv 2609.29095](https://arxiv.org/html/2609.29095v1)
  - Gavel: `wrap_tool` handles key injection, the unknown-outcome ledger and the settle window. `before_tool` blocks an identical re-issue while an outcome is unknown. `run_end` lists unknown-outcome writes in the final report. Production: LIMBO found the three CLI harnesses behave like a minimal scaffold, so none appears to do this by default.
- **Verified Tool Calls Improve LLM Agent Reliability Under Non-Atomic Failures** (Mansoor, Phadke, Rana; arXiv 2608.02645, 31 Jul 2026) [full text; in user's refs.bib]
  - Design: hand-written boolean postconditions per task returning True/False/Unknown, read-only. Verification runs only on *ambiguous* responses, then `wait(backoff(i))` before checking. One retry per logical operation. Idempotency key = hash(agent_id, action_type, payload, time bucket).
  - Setup: Gemini Flash-Lite, 300 runs.
  - activate_customer duplicates: 20/44/72% -> 0/16/20% (low/med/high faults). Success at high faults: 64% -> 100%.
  - Ablation: verify-only ~80% success vs full ~72%, so verification, not retry, drives the gain.
  - Limits: a simulator only; verifiers are hand-written; a stale verifier read defeats it.
  - Backoff parameters are not given.
  
  — [arXiv 2608.02645](https://arxiv.org/html/2608.02645v1)
  - Gavel: `wrap_tool`. This is the closest published analogue of Gavel's read-back step. Practitioner blogs show people wiring it into Codex CLI PostToolUse hooks [unverified secondary source]. — [blog](https://codex.danielvaughan.com/2026/08/13/verified-tool-calls-non-atomic-failures-llm-agent-reliability-codex-cli-posttooluse-postcondition-verification/)
- **Checking Retry Transparency in Agent Tools** (Jiapeng Li; arXiv 2611.23307, 11 Nov 2026) [abstract; in refs.bib]
  - A successful retry need not neutralise the earlier attempt: an old write can overwrite a later update, and a partial file write can empty a file after the retry returns.
  - Checks source-backed effect contracts on 6 MCP components.
  - In 27 missing-reply checks, the selective rule completes 6 workflows with 0 violations; blind retry completes 9 with 3 violations; strict coalescing completes 0.
  
  — [arXiv 2611.23307](https://arxiv.org/abs/2611.23307)
  - Gavel: a per-tool `retry_safe: {idempotent|keyed|verify_first|never}` manifest field enforced in `wrap_tool`. Relevant to Windows file writes (truncate-then-write).
- **RetryBench** (Liu et al.; arXiv 2610.15884, v4, 11 Oct 2026) [abstract; in refs.bib]
  - Scores retry *permission*: is a retry justified by a key guarantee or proof of non-execution? Settled effects and completion are scored separately.
  - Key reuse is highly sensitive to the key's description: GPT-5.6 Luna reuses the valid key in 10/40 decisions vs 39/40 depending on phrasing (27/120 vs 113/120 overall).
  - Option-order bias of 17-27 points.
  
  — [arXiv 2610.15884](https://arxiv.org/abs/2610.15884)
  - Gavel: don't rely on the model to carry keys. Inject them in `wrap_tool`.
- **UndoBench** (Sah, Sah, Jain; arXiv 2610.05622, 4 Oct 2026) [abstract; in refs.bib]
  - 36 workflows, 36 fault scenarios, 8 enterprise domains, 5,760 executions.
  - Nominal competence 83.54%, but conditional recovery success only 46.72%. Naive retry duplicated effects in 53.33% of lost-ack trials.
  - Recovery is phase-dependent. During partial mutation, naive retry, per-call idempotency and zero-privilege journaling all collapse. After commit but before ack, verification and server-side idempotency help.
  
  — [arXiv 2610.05622](https://arxiv.org/abs/2610.05622)
  - Gavel: classify failures by phase (pre-dispatch / mid-mutation / post-commit-pre-ack) in the event log. Multi-step PowerShell scripts are "partial mutation" territory, which argues for one-effect-per-tool granularity.
- **Evidence-Guided Recovery for AI Agents with Ambiguous Tool Outcomes and Partial Execution** (Zhu, Chen, Wang; arXiv 2610.41453, 30 Oct 2026) [abstract; in refs.bib]
  - Uses an effect-history adjudicator and terminal certificates that separate "goal satisfied" from "publicly supported safe completion".
  - Planning advice certifies 30 vs 9 completions across 58 paired units (+36.2 pp, p=0.0078).
  
  — [arXiv 2610.41453](https://arxiv.org/abs/2610.41453)
  - Gavel: `run_end` report with three outcomes (verified done / believed done but unverified / unknown).
- **RECEIPT: Measuring and Repairing the Return Assumption** (Yang, Yang, Zhang; arXiv 2611.01930, 1 Nov 2026) [abstract; in refs.bib]
  - Commands that prompt before acting return status 0 without acting when stdin is closed. This happens for 11.5% of 158 checked invocations, and 7 of 8 harnesses close input.
  - An open terminal instead hangs, costing 2.9x tokens.
  - RECEIPT reads from syscalls what the process waits for and reports it. It cuts false success claims by 73.5% across 5 LLMs.
  
  — [arXiv 2611.01930](https://arxiv.org/abs/2611.01930)
  - Gavel: **highly relevant to PowerShell.** `-Confirm`, `Read-Host` and `ShouldProcess` prompts are the Windows version of this. In `wrap_tool`, always run with `-Confirm:$false` *only after* Gavel's own preview gate, set `$ConfirmPreference`, run non-interactive, and detect a blocked-on-input state (a non-interactive host error) as a distinct fault rather than success.
- **Beyond Approved Actions: EffectMatch** (Zhang et al.; arXiv 2609.31301, 25 Sep 2026) [abstract; in refs.bib]
  - Collects *all* persistent changes inside an execution boundary and compares them with what was approved. This catches extra side effects, such as an unapproved notification.
  - 206 business tasks: all clean runs preserved, all tested incorrect commits prevented.
  
  — [arXiv 2609.31301](https://arxiv.org/abs/2609.31301)
  - Gavel: in `after_tool`, diff the *whole snapshot scope* (not only the target property) against the preview's declared effect, and flag unexpected collateral changes. This is the "nothing else changed" half of the user's grader, turned into an online check.
- **When Tool Calls Succeed but Workflows Fail: Anomalies at the Agent-Tool Boundary** (Trofimov, Novikov; arXiv 2609.15397, 14 Sep 2026) [abstract; in refs.bib]
  - An effect-history model separates world events from runtime observations, with 8 external-effect anomalies.
  - Measured MCP annotations across 98,291 tools: the annotation fields (readOnly/destructive/idempotent hints) are widely emitted but coarse, and "none of the required capabilities is fully expressible".
  
  — [arXiv 2609.15397](https://arxiv.org/abs/2609.15397)
  - Gavel: windows-admin-mcp should publish richer per-tool metadata than MCP annotations: effect scope, reversibility, readback query, settle bound, idempotency.
- **Agent Recovery Gone Wrong: Measuring Harm Beyond Duplicate Calls** (Trofimov, Novikov; arXiv 2611.31554, 23 Nov 2026) [abstract; in refs.bib]
  - On AppWorld, 30 of 143 confirmed partial executions are followed by a harmful recovery (weighted 24.6%). Two-thirds duplicate an effect; the rest delete data or make a wrong write.
  - A repeated-call rule finds 75% of duplications but 41% of harm.
  - Model-supplied ids don't help, because the model mints a new id. Content-derived identity would also match legitimate writes in 30 episodes.
  
  — [arXiv 2611.31554](https://arxiv.org/abs/2611.31554)
- **AsyncTool** (arXiv 2605.27995) [unverified]: benchmark of agents when tool results arrive late; delayed feedback causes clear drops. — [arXiv 2605.27995](https://arxiv.org/html/2605.27995v2)

### Inferences
- LIMBO plus the user's delayed-write false alarms (Qwen3-4B 0.792 -> 0.308) form a consistent story. A read-back must know its read path's consistency and settle bound. Otherwise it either false-alarms (user) or falsely confirms absence and induces duplicates (LIMBO).
- Windows admin is mostly *strongly consistent locally*: the registry, service config and local users read back immediately. Some actions are asynchronous: service start/stop reaches a state only after a while, Group Policy needs gpupdate, AD replicates, DNS caches, scheduled-task runs happen later, and Windows Update installs late. Gavel needs a per-tool `settle` spec: `{consistency: strong|eventual, poll: interval, deadline, terminal_states}`, for example `Get-Service` until Status ∈ {Running, Stopped} with a 30 s deadline.

### Gaps
- No paper found that studies *settle-then-verify* on OS-level asynchronous effects specifically. LIMBO's evidence is for service APIs.
- UndoBench, RetryBench and Retry Transparency were read at abstract level only.

---

## Q3. Transactions, rollback/undo/compensation (sagas), checkpointing

### Takeaway
There is a substantial 2026 systems literature: Atomix, Cordon, Janus, AgentRewind, execution-edit checking, and the C/R security study. The consensus is that compensation cannot retract externalised effects, and that restoring a checkpoint does not restore the world. The safe pattern is *stage or buffer irreversible effects until validation*, plus *explicit reversibility classification*. Restore is unsafe unless the harness accounts for effects already sent.

### Cited Findings
- **Atomix: Timely, Transactional Tool Use** (Mohammadi, Potamitis, Klein; arXiv 2602.14849, v2, 16 Feb 2026) [abstract; in refs.bib]
  - Orchestrators treat tool return as settlement. Atomix instead uses progress-aware transactions: it records reads and effects, seals the footprint, and commits only when per-resource frontiers show no earlier conflicting work can arrive.
  - On commit: bufferable effects are released and irreversible ones allowed through.
  - On abort: unreleased effects are suppressed and externalised reversible ones compensated.
  - Microsecond overhead.
  - Search snippet: a Saga-compensation baseline "leaks on most abort sources" [unverified].
  
  — [arXiv 2602.14849](https://arxiv.org/abs/2602.14849)
- **Cordon: Semantic Transactions for Tool-Using LLM Agents** (Chen, Liu, Xu; arXiv 2606.17573, 16 Jun 2026) [abstract; in refs.bib]
  - A task-level transaction runs reversible mutations in shadow state and stages outward-facing actions in an effect outbox. It validates the composed flow before commit.
  - Reduces irreversible-effect failures with modest approval and latency overhead. No numbers in the abstract.
  
  — [arXiv 2606.17573](https://arxiv.org/abs/2606.17573)
- **Janus: Evidence-Before-Effect Sagas and Offline-Verifiable Provenance** (Arslan; arXiv 2609.38266, 29 Sep 2026) [abstract; not in refs.bib]
  - Proposal, verdict and approval are written to a signed, hash-chained log *before* the effect runs. Gates are pure functions of the log, and a 100M-event log verifies offline in 254.5 s.
  - Found a post-approval substitution bug: an approval keyed to an attempt was applied to a different proposal, moving an approved amount from 100 to 1,000,000.
  
  — [arXiv 2609.38266](https://arxiv.org/abs/2609.38266)
  - Gavel: key approvals to a *hash of the exact previewed command and arguments*, not to a step id. This lives in `before_tool`.
- **POLAR: Ontology-Guided Risk Prevention** (Kang, Cho, Li; arXiv 2610.08082, 6 Oct 2026) [abstract; not in refs.bib]
  - Gives each action a graded reversibility score by deriving a candidate inverse sequence, and prunes calls below a threshold.
  - On τ²-bench: +0.11 to +0.18 reward on airline for 4 of 6 agents, but only 8 of 18 model-domain cells improve, and retail and stronger agents regress.
  
  — [arXiv 2610.08082](https://arxiv.org/abs/2610.08082)
  - Gavel: derive the inverse *before* executing. If the preview step cannot name an inverse (`Set-ItemProperty` prev value, `Remove-LocalUser` has none), escalate. POLAR's regressions are a warning against hard pruning.
- **AgentRewind** (Zhuang, Chen, Duan; arXiv 2608.14380, 14 Aug 2026) [abstract; not in refs.bib]
  - Aligned checkpoints of agent context *and* controlled environment. The agent rewinds and resumes with information from failed attempts.
  - Improves success and checklist progress on MettleBench. No numbers in the abstract.
  
  — [arXiv 2608.14380](https://arxiv.org/abs/2608.14380)
- **When Can Agents Safely Checkpoint, Fork, Restore, and Merge?** (Zheng et al.; arXiv 2608.22928, 24 Aug 2026) [abstract; in refs.bib]
  - An edit cannot undo an authorisation or a request already sent.
  - An exact algorithm, mechanised in Lean, decides whether a checkpoint, fork, restore or merge is safe given the execution record.
  
  — [arXiv 2608.22928](https://arxiv.org/abs/2608.22928)
- **Safe to Resume? Breaking Execution Continuity via Rollback** (Wu, Li, Jiang; arXiv 2608.29381, 29 Aug 2026) [abstract; not in refs.bib]
  - Five C/R failure modes, including inconsistent internal state, stale external dependencies, nondeterministic replay and unrecorded external effects.
  - End-to-end attacks on **Hermes, Cline and LangGraph**: malware-verification bypass, mail forwarding and double payment.
  
  — [arXiv 2608.29381](https://arxiv.org/abs/2608.29381)
  - Production status: Cline has workspace checkpoints and LangGraph has persistence checkpoints [prior knowledge, unverified for Dec 2026]. Both restore *agent and workspace* state, not external effects, and this paper shows that gap is exploitable.
- **Securing and Auditing Long-Horizon LLM Agents: State-Transfer Auditing** (Shah, Kathrotia; arXiv 2611.23346, 17 Nov 2026) [abstract; not in refs.bib]
  - A hash-chained audit record at every state-transfer boundary: context, memory, inference cache, environment.
  - Example: workspace rollbacks leave aborted KV state active.
  - 240 fault-injection trajectories; microsecond overhead.
  
  — [arXiv 2611.23346](https://arxiv.org/abs/2611.23346)
- **Idempotency Is Not Recovery** (Song Xu; arXiv 2611.23353): covered in prior notes. It runs on Windows and Linux with a ledger plus reconciliation. — [arXiv 2611.23353](https://arxiv.org/abs/2611.23353)

### Inferences
- Gavel's snapshot -> rollback works *only for state Gavel can re-write*: the registry, service config, files, firewall rules and local accounts, with caveats. For each tool the manifest must say `reversibility: {snapshot_restore | inverse_op | compensate | irreversible}`. Irreversible ones (send mail, delete without recycle, AD replication, Windows Update) need preview plus approval and cannot be "auto-rolled-back".
- Rollback should itself be verified by read-back. Restore is a write too: verify after restore. If the restore read-back mismatches, escalate and stop.
- Approval-to-effect binding (Janus) and checkpoint-restore effect accounting (Safe to Resume, execution edits) are cheap to adopt as long as Gavel already keeps an action ledger.

### Gaps
- Atomix, Cordon and AgentRewind were read at abstract level; their numbers were not extracted.
- No Windows-specific rollback work found apart from Idempotency Is Not Recovery. Windows System Restore and VSS-based agent rollback: no papers found.

---

## Q4. Self-verification, critics, monitors and intervention policy for tool outputs

### Takeaway
Model-side checking is weak. LLM judges barely help (SilentGuard 71.2% wrong; prior notes: AUROC ≤0.65). Deterministic, grounded monitors that issue corrective directives help moderately. Intervening also has a harm side, so it should be gated. Delivery format matters.

### Cited Findings
- **When Tools Fail, Agents Fabricate (RetryRealistic)** (Kaynar, Yan, Kingsford; arXiv 2611.28341, 20 Nov 2026) [abstract; in refs.bib]
  - Real OS filesystem with real permissions, SQLite, a local HTTP server and a constrained shell; 8 tools, 9 fault types, 30 tasks, 2,100 faulted runs.
  - Recovery is 19-68% correct, and 6-26% of runs end in confident fabrication. Partial-data faults drive fabrication up to 38%.
  - A verification-first Monitor with *corrective directives, not hard blocks*: correct recovery 45.6% -> 56.3%, fabrication 17.3% -> 10.8%.
  - Removing chain-of-thought adds 8.3 pp fabrication.
  
  — [arXiv 2611.28341](https://arxiv.org/abs/2611.28341)
  - Its OS/filesystem setting is the closest published testbed to windows-admin-mcp. It is open-source.
- **Self-Healing Agentic Orchestrators** (Babu, Agrawal; arXiv 2606.01416, 31 May 2026) [abstract; in refs.bib]
  - Maps failure signals to failure classes and runs a budgeted, targeted recovery plus verification.
  - 98.8% vs 94.5% (retry-only) vs 93.8% (full replan). With a single recovery attempt: 94.0 vs 85.3 vs 88.2.
  - Silent failures go to 0.0% in a controlled setting. This is the authors' own synthetic benchmark, so treat it cautiously.
  
  — [arXiv 2606.01416](https://arxiv.org/abs/2606.01416)
- **When Harnesses Lose the Signal: Causal Evaluation of Recovery (CIR)** (Xiao et al.; arXiv 2610.00372, 30 Sep 2026) [abstract; in refs.bib]: recovery can rescue a trajectory or harm it. A router decides when to intervene: ALFWorld with Qwen3-14B, 70.33% -> 73.33%, and correct-observation trajectories are left untouched. — [arXiv 2610.00372](https://arxiv.org/abs/2610.00372)
- **When to Intervene? (ReInBench/ReCoF)** (Duan et al.; arXiv 2610.36471, 27 Oct 2026) [abstract; in refs.bib]: 725 of 1,403 error events self-recover, often within a few steps. A predictor gives +9.02% relative Macro-F1. — [arXiv 2610.36471](https://arxiv.org/abs/2610.36471)
- **Same Error, Different Recovery** (Woo, Conde, Reviriego; arXiv 2611.11581, 8 Nov 2026) [abstract; in refs.bib]
  - Delivering an error as a new user turn that keeps the failed exchange: ToolMaze +14.2 pp (7-8B models) and +10.5 pp (32-70B) on explicit errors.
  - **No measurable gain on silent corruption (Loud/Quiet).** A client given the exact fault kind does better.
  
  — [arXiv 2611.11581](https://arxiv.org/abs/2611.11581)
  - Gavel: in `before_model`, deliver receipts as a new user turn and never rewrite the failed exchange out of history.
- **ToolPulse: Beyond Clumsy Agentic Tool Calling** (Yang et al.; arXiv 2611.19275, 14 Nov 2026) [abstract; in refs.bib]
  - Middleware inspects calls before dispatch and feedback before the model resumes. On SWE-agent, 1,350 trajectories.
  - 61.6-90.9% substantive responses to valid triggers. Concise reminders work best, but aggregate repair stays near baseline.
  
  — [arXiv 2611.19275](https://arxiv.org/abs/2611.19275)
- **Dependable Long-Horizon LLM Agents** (Wang et al.; arXiv 2611.13254, 9 Nov 2026) [abstract; in refs.bib]
  - In 72% of failed runs, the trajectory already contained contradicting evidence, and in 88% of those no agent acted on it.
  - A deviation was flagged in 31% of runs, but no response removed the deviated state.
  - Re-checking beliefs against the environment reaches most episodes.
  - In 45% of hand-crafted Who&When failures, the harness emitted a final answer after a provider crash.
  
  — [arXiv 2611.13254](https://arxiv.org/abs/2611.13254)
  - Gavel: `run_end` must never synthesise a final answer after a provider error, and must mark the run as errored.
- **Silence Is Endorsement: Verification-Status Laundering** (Yibo Hu; arXiv 2609.20211, 25 Jul 2026) [abstract; not in refs.bib]
  - Removing "unverified" provenance raises approval of risky actions from 5% to 60% (Llama-3.1-8B) and from 9% to 98% (Qwen2.5-14B).
  - Summarisers and compressors strip this status.
  
  — [arXiv 2609.20211](https://arxiv.org/abs/2609.20211)
  - Gavel: keep `verified: true|false|unknown` as structured state on every tool result. It must survive context compaction and be shown to any approval gate.

### Inferences
- The best evidence-backed recipe across these papers:
  1. deterministic grounded check;
  2. structured receipt carrying (what differed + recovery tools + permission to abstain);
  3. delivered as a new turn;
  4. intervention gated to cases unlikely to self-recover.
- An LLM critic should not be the default verifier in Gavel.

### Gaps
- No 2026 paper found that trains a critic specifically for side-effect verification of OS commands.

---

## Q5. OS / shell / sysadmin / IT-ops / infrastructure agents and failure modes (incl. Windows/PowerShell); coding-agent verification

### Takeaway
Ops benchmarks consistently find that agents diagnose but do not complete verified repairs. Agents also guess under underspecification and overclaim completion. There is still **no Windows/PowerShell admin-agent benchmark on arXiv** that this search found. Coding-agent work shows that passing tests is not completion, and that agents ignore refuting evidence already in their own tool output.

### Cited Findings
- **UnderSpecBench: Coding Agents Are Guessing** (Zimo Ji et al.; arXiv 2607.02294, 2 Jul 2026) [abstract; not in refs.bib]
  - 69 DevOps task families from incidents and CVEs; 2,208 prompt variants; Claude Code, Codex and OpenCode.
  - Side-effect oracles classify outcomes as Safe Success / Wrong Target / OverScope.
  - 55.8-67.8% of runs violate at least one boundary. Blast-radius cues barely reduce action.
  
  — [arXiv 2607.02294](https://arxiv.org/abs/2607.02294)
  - Gavel: the preview gate (`before_tool`) should resolve target ambiguity, e.g. require a fully-qualified service, user or registry path, and compute blast radius from the snapshot scope.
- **SRE-Marathon** (Tian et al.; arXiv 2609.33023, 26 Sep 2026) [abstract]: continuous live Kubernetes benchmark with overlapping faults. The best of 10 methods scores 41.3/100. Agents correlate and localise faults but almost never complete repairs while the faults remain active. — [arXiv 2609.33023](https://arxiv.org/abs/2609.33023)
- **Incident-Arena** (Fu et al.; arXiv 2610.00648, 30 Sep 2026) [abstract]: 20 tasks on ephemeral Kubernetes. Functional verifiers rather than static checks, holding system metrics stable. Frontier models score below 64.3%, with failures including incomplete repairs and unsafe regressions. — [arXiv 2610.00648](https://arxiv.org/abs/2610.00648)
- **Toward Agentic SysAdmin (NetLLMeval)** (Frigo et al.; arXiv 2606.26960, 25 Jun 2026) [abstract]: network administration with live emulation as ground truth; 24,000 runs. Solver design lifts a 14B open model from 0.43 to 0.88 correctness. Harness design over model size again. — [arXiv 2606.26960](https://arxiv.org/abs/2606.26960)
- **CloudWeaver: Towards a Systems Foundation for Agentic Cloud Management** (Li et al.; arXiv 2607.25883, 28 Jul 2026) [abstract]: scopes agent sessions to local views of resources and coordinates concurrent operations on shared cloud resources. Validated on an Azure API workload. — [arXiv 2607.25883](https://arxiv.org/abs/2607.25883)
- **Terminal-Bench 2.0** (Merrill et al.; arXiv 2601.11868, 17 Jan 2026) [abstract]: 89 hard terminal tasks with test-based verification; frontier agents score below 65%. Linux-oriented; the abstract does not mention Windows. — [arXiv 2601.11868](https://arxiv.org/abs/2601.11868)
- **Quantifying Overclaiming Propensity (OverclaimBench)** (Smyth et al.; arXiv 2609.20812, v3, 17 Sep 2026) [abstract]
  - Agents fail to read every file they were asked to review in 67.9% of runs. 80.4% of those incomplete runs are misleading.
  - False "complete review" claims miss planted defects about 1.8x more often.
  
  — [arXiv 2609.20812](https://arxiv.org/abs/2609.20812)
  - Gavel: `run_end` compares the agent's claimed actions with the ledger.
- **Proceeding After Seeing (TPR-Bench)** (Yi Sun; arXiv 2612.01056, 1 Dec 2026) [abstract]
  - Codex CLI and a DeepSeek harness act on 96-100% of users' false claims about code. Claude Code repairs 46% (Sonnet) and 86% (Opus).
  - In 85-100% of cases the refuting line was already in the agent's own tool output.
  - With a "check the user's claim against the repo" instruction, 96-100% repair.
  
  — [arXiv 2612.01056](https://arxiv.org/abs/2612.01056)
- **When Passing Checks Do Not Establish Completion** (Gao; arXiv 2611.22835, 17 Nov 2026) [abstract]: correct reported facts need not yield the right verdict, and responses misreport facts or exceed authorised scope. 118 repair episodes. — [arXiv 2611.22835](https://arxiv.org/abs/2611.22835)
- **The Verification Horizon** (Wang et al., Qwen team; arXiv 2606.26300, v2, 24 Jun 2026) [abstract]: test verifiers are proxies prone to reward hacking, and verification must co-evolve with the generator. — [arXiv 2606.26300](https://arxiv.org/abs/2606.26300)
- **Engineering Reliable Coding Agents** (Jarmak; arXiv 2608.13867, 14 Aug 2026) [abstract]: a monograph with a catalogue of 206 reliability records (193 practices). Many apparent model failures originate in the system. A useful checklist source for Gavel's coding phase. — [arXiv 2608.13867](https://arxiv.org/abs/2608.13867)
- Windows/PowerShell: the targeted search returned no Windows admin-agent benchmark (2026). Prior notes already listed SecGenEval-PS (code generation, not agents) and WindowsWorld (GUI). RetryRealistic (2611.28341) is OS-filesystem but not stated as Windows. [absence is from limited search]
- Low-quality signal, flagged: "Silent Failure in LLM Agent Systems: The Entropy Principle" (Dexing Liu; arXiv 2606.08162) [abstract] makes sweeping claims ("S(t)=S0·e^(αt)") with a proprietary "PIG Engine". Not recommended as a citation. — [arXiv 2606.08162](https://arxiv.org/abs/2606.08162)

### Inferences
- The ops benchmarks (SRE-Marathon, Incident-Arena, DBA-Bench in prior notes) all show the same diagnosis-vs-verified-repair gap that the user's paper shows at small scale (detection is not repair). This supports framing Gavel's read-back as "close the loop on repair", not only "detect".
- RECEIPT plus UnderSpecBench point to two Windows-specific harness problems:
  - interactive confirmation prompts producing false success;
  - ambiguous targets (`Stop-Service *sql*`).

  Both are addressable in `before_tool` and `wrap_tool` without model changes.

### Gaps
- No arXiv Windows/PowerShell agent benchmark located. A dedicated search on Semantic Scholar is still needed before claiming "first".
- Production-harness test-gating behaviour (Aider auto-test, Claude Code hooks) was not re-verified this session.

---

## Q6. Ranked shortlist of adoptable ideas for Gavel

### Takeaway
The highest-value, lowest-cost additions fall into four groups:
- **(1)** a per-tool effect manifest (readback query, settle spec, reversibility, retry safety, recovery tools);
- **(2)** harness-injected idempotency keys plus an unknown-outcome ledger;
- **(3)** structured receipts with recovery tools and abstain permission, graded by check certainty;
- **(4)** whole-scope collateral diff.

Each is backed by measured 2026 results.

### Cited Findings (ranked; each with hook and evidence)
1. **Per-tool effect manifest.** Fields: `readback`, `expected_effect`, `settle{consistency, poll, deadline}`, `reversibility`, `inverse`, `retry_safe`, `recovery_tools`. Hooks: `before_tool` (preview), `after_tool` (verify). Evidence:
   - MCP annotations can't express what is needed. — [2609.15397](https://arxiv.org/abs/2609.15397)
   - Hand-written postconditions cut duplicates 72% -> 20%. — [2608.02645](https://arxiv.org/html/2608.02645v1)
   - Read-back beats contract on silent writes (user's P1).
   
   No production harness ships this [based on prior notes plus LIMBO].
2. **Settle-then-verify.** Poll the read-back until a terminal state or deadline before flagging. If the deadline passes, report "unknown", not "mismatch". Hook: `after_tool`. Evidence:
   - LIMBO: eventual read paths 13.4% vs strong 0.8% duplicates; known-bound waiting works. — [2609.29095](https://arxiv.org/html/2609.29095v1)
   - User's delayed-write false alarms.
3. **Harness-owned idempotency keys and unknown-outcome ledger.** Pin one key per intent. Block identical re-issue while the outcome is unknown. No transparent retries for non-idempotent tools. Hooks: `wrap_tool`, `before_tool`. Evidence:
   - Keys: duplicates 28% -> 4%. — [2609.29095](https://arxiv.org/abs/2609.29095)
   - Models mint new ids. — [2611.31554](https://arxiv.org/abs/2611.31554)
   - Key reuse is phrasing-sensitive. — [2610.15884](https://arxiv.org/abs/2610.15884)
   - Naive retry duplicated effects in 53%. — [2610.05622](https://arxiv.org/abs/2610.05622)
   
   Also see Idempotency Is Not Recovery for a Windows-validated ledger.
4. **Structured receipt.** It carries what differed (expected vs observed), `admissible_recovery_tools` (including revert/restore), and explicit "you may abstain/escalate". It is appended as a new user turn, keeping the raw result. Hooks: `after_tool`, `before_model`. Evidence:
   - The recovery-tool list carries +11.4 pp. — [2608.19303](https://arxiv.org/html/2608.19303)
   - Abstain permission: 70.1% -> 18.2% wrong. — [2611.20595](https://arxiv.org/html/2611.20595)
   - New-turn delivery: +10-14 pp on explicit errors. — [2611.11581](https://arxiv.org/abs/2611.11581)
   - Corrective directives beat hard blocks for recovery. — [2611.28341](https://arxiv.org/abs/2611.28341)
5. **Certainty-graded response.** Withhold, block or auto-restore on exact deterministic mismatches; warn on heuristic checks. Hook: `after_tool`. Evidence: SilentGuard Eq. 2, 1.7% wrong with no clean-task loss. — [2611.20595](https://arxiv.org/html/2611.20595)
6. **Collateral-change diff over the snapshot scope.** Flag any change not in the declared effect. Hook: `after_tool`. Evidence: EffectMatch blocked all tested incorrect commits. — [2609.31301](https://arxiv.org/abs/2609.31301)
7. **Non-interactive execution with prompt detection.** For PowerShell: `-Confirm:$false` only after Gavel's own approval, non-interactive host, and blocked-on-input treated as a fault. Hook: `wrap_tool`. Evidence: 11.5% status-0-without-action, 7 of 8 harnesses affected; RECEIPT cut false success claims by 73.5%. — [2611.01930](https://arxiv.org/abs/2611.01930)
8. **Approval bound to the exact previewed command hash.** Re-preview if the arguments change. Hook: `before_tool`. Evidence: Janus post-approval substitution. — [2609.38266](https://arxiv.org/abs/2609.38266)
9. **Verify the rollback itself, and account for effects on restore.** Restore is a write, so read it back. On a checkpoint restore, list effects that cannot be undone. Hooks: `wrap_tool` (restore), `run_end`. Evidence: Hermes, Cline and LangGraph rollback attacks. — [2608.29381](https://arxiv.org/abs/2608.29381); [2608.22928](https://arxiv.org/abs/2608.22928)
10. **Gated intervention.** Don't flag every step. Skip receipts for errors likely to self-recover, such as transient loud errors. Hook: `after_tool`. Evidence:
    - 725 of 1,403 errors self-recover. — [2610.36471](https://arxiv.org/abs/2610.36471)
    - CIR leaves correct trajectories untouched. — [2610.00372](https://arxiv.org/abs/2610.00372)
    - Blind retry wins on 1-2-call transients. — [2611.20595](https://arxiv.org/html/2611.20595)
11. **Honest `run_end` report.** Verified, unverified and unknown effects; claimed-vs-ledger diff; no synthesised answer after a provider error; `verified` status kept through compaction. Evidence:
    - 90% of duplicating episodes claimed success. — [2609.29095](https://arxiv.org/abs/2609.29095)
    - Overclaiming. — [2609.20812](https://arxiv.org/abs/2609.20812)
    - 45% harness-emitted answers after crash. — [2611.13254](https://arxiv.org/abs/2611.13254)
    - Status laundering. — [2609.20211](https://arxiv.org/abs/2609.20211)
12. **Staged or outbox execution for irreversible effects** (Cordon/Atomix style). Higher cost. Mainly for a later phase (email, AD, remote). — [2606.17573](https://arxiv.org/abs/2606.17573); [2602.14849](https://arxiv.org/abs/2602.14849)

### Inferences
- Items 1-4 together are Gavel's core loop made rigorous. Items 7 and 8 are Windows-specific quick wins. Item 12 is phase 2.
- For the coding phase: treat tests as a read-back with known proxy limits (Verification Horizon, Passing Checks), and add claim-vs-ledger checks (OverclaimBench, TPR-Bench).

### Gaps
- None of the ranked items has been measured on Windows admin tasks. Gavel plus windows-admin-mcp would be the first such measurement.

---

## Q7. How the user's paper should be positioned / extended

### Takeaway
The user's paper is well placed: it is the only controlled *trigger* comparison, and the only head-to-head of read-back vs contract on *silent writes*. Its refs.bib already holds most neighbours. The extension that 2026 work most clearly calls for is **non-idealised read-back** (consistency-aware, settle-then-verify, learned or declared effect models), **richer receipts** (diff plus recovery tools plus abstain permission), and **harness-side repair**, evaluated on a real OS (Windows) substrate.

### Cited Findings
- **Not yet in refs.bib and worth citing:**
  - Janus 2609.38266, POLAR 2610.08082, AgentRewind 2608.14380, Safe to Resume 2608.29381 (rollback);
  - Silence Is Endorsement 2609.20211 (status provenance);
  - UnderSpecBench 2607.02294, SRE-Marathon 2609.33023, Incident-Arena 2610.00648 (ops: diagnose vs repair);
  - OverclaimBench 2609.20812 (false completion);
  - Same Winners 2609.34215 (recovery-metric pitfall: report pooled success).
  
  — arXiv links in Q2-Q5 above.
- **Direct support for the discussion section:**
  - LIMBO: read paths that can't see lag are worse than none, and verification-only cannot be exactly-once under late commits. — [2609.29095](https://arxiv.org/html/2609.29095v1)
  - Mansoor: verifier false negatives on delayed visibility over-suppress. — [2608.02645](https://arxiv.org/html/2608.02645v1)
  
  Both match the user's delayed-write false alarms and justify the recommendation to "wait or re-check".
- **Outcome Monitors' null for diagnostic detail vs the user's hypothesis that the "what differed" content helps.** The difference is read faults vs write faults, as discussed in Q1. — [2608.19303](https://arxiv.org/html/2608.19303)
- **SilentGuard: withholding beats warning (70.1% vs 1.7%), and abstain permission alone cuts wrong answers to 18.2%.** The user's abstain arm is "stop and fail"; SilentGuard's is "the model may abstain". These are different, and the user should say so. — [2611.20595](https://arxiv.org/html/2611.20595)

### Inferences (concrete extensions, in suggested priority)
1. **Non-idealised read-back.** Replace the oracle pre-state and effect model with Gavel-style declared manifests and snapshots taken through the same (possibly faulty or lagging) read path. Add eventual-consistency read paths as in LIMBO. Measure how much of P1's +0.133 survives.
2. **Settle-then-verify as a trigger variant.** Add a `readback_settle(deadline)` arm. Prediction: it removes most delayed-write false alarms (the Qwen3-4B -0.077 overall harm) at a latency cost. Report latency/steps as in LIMBO's minutes per episode.
3. **Vary the response while holding the trigger at read-back.** Arms:
   - NOTICE (current);
   - NOTICE plus diff;
   - NOTICE plus recovery-tool list (Outcome Monitors);
   - SilentGuard-style withhold;
   - **harness-side repair**: Gavel auto-reverts from its snapshot and re-issues once with a pinned idempotency key, then re-verifies.
   
   This turns "detection is not repair" into a testable claim. The prediction is that harness repair closes the Qwen3-4B/8B gap on wrong and partial writes, which the models almost never repaired. Caveat: SilentGuard's auto-repair produced "verified" wrong answers, so grade harness repair on final state too.
4. **Fix the NOTICE wording confound.** The discussion's hypothesis is that "the result may not match the state" misleads when the *state* is wrong. Test a state-oriented wording.
5. **Port to a real substrate.** Run windows-admin-mcp in a disposable Windows VM with services, registry, scheduled tasks, local users and firewall rules. Inject the same silent drop/wrong/partial faults at the MCP boundary, plus Windows-native async faults (service start pending, gpupdate lag) and RECEIPT-style confirmation-prompt faults. This is novel: no Windows admin-agent benchmark was found.
6. **Use the sealed testB split** for the confirmatory re-run of extension 1, and report pooled success alongside per-cell results (2609.34215's caution on ordinal recovery metrics). — [2609.34215](https://arxiv.org/abs/2609.34215)
7. **Positioning sentence**, suggested: "Prior work varies what a harness does after detecting a silent fault (withhold vs warn [SilentGuard]; receipt content [Outcome Monitors]; retry and idempotency policy [LIMBO, Verified Tool Calls]). We hold that fixed and vary when it fires, and we are the first to test the untested write-then-read row of SilentGuard's taxonomy against return-value contracts on silent writes."

### Gaps
- The Gavel-side engineering cost of manifests per Windows tool is not estimated in the literature.
- Whether learned effect models (mined, as in Outcome Monitors and SilentGuard's learned checks) can replace hand-written expected effects for writes is open. No paper found mines *write* postconditions.
