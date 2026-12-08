# Control loop, planning and human-oversight layer of LLM agent harnesses (arXiv 2025-2026)

Scope note: Items marked "verified" had their arXiv abstract page fetched (title, dates, abstract numbers) on 2026-12-08. Items marked [unverified] come only from search-result snippets or from training knowledge; their ids appeared in search results but the abstract page was not opened, so numbers may be wrong. No arXiv ids were invented. Fields per paper: id, date, claim, key numbers, Gavel implementation, hook point, production status. A paper already covered in `Gavel fault recovery and governance/tool_fault_literature.md` (e.g. 2310.01798, 2503.13657) is repeated here only where it bears on this layer.

Gavel hook-point vocabulary used below: `pre_plan` (before the first model call), `plan_gate` (after a plan exists, before any tool runs), `pre_tool` (before each tool call: policy/approval), `post_tool` (after each tool result: contract/readback check), `loop_tick` (once per loop iteration: budgets, stuck detection), `on_finish` (when the model claims it is done), `escalate` (hand-off to human / rollback).

## 1. Loop design: ReAct vs plan-and-execute vs plan-then-verify; minimal vs elaborate scaffolds; scaffold effects on scores

### Takeaway
No 2025-26 paper shows that an elaborate scaffold reliably beats a minimal ReAct loop with the same model. Minimal bash-only loops (mini-SWE-agent) land close to, and sometimes above, vendor harnesses. The biggest reported "scaffold" gaps often turn out to be grading/instrumentation artifacts. Plan-then-execute is argued for on security and reviewability grounds (control-flow integrity, a plan that can be approved), not on accuracy. For a small local model it may even cost accuracy.

### Cited Findings
- **HAL: Holistic Agent Leaderboard, arXiv 2510.11977** (Oct 2025; ICLR 2026) [unverified: abstract not fetched, numbers from search snippet]. A unified harness evaluating models x scaffolds x benchmarks. It reports 21,730 rollouts across 9 benchmarks and 9 models. — [arXiv](https://arxiv.org/abs/2510.11977)
  - A follow-up notes that each HAL benchmark has only two scaffolds, which limits scaffold-diversity conclusions [unverified, arXiv 2603.23749] — [arXiv](https://arxiv.org/pdf/2603.23749). Another reports 29,923 rollouts over 54 models and 13 scaffolds, "not fully crossed nor evenly replicated" [unverified, arXiv 2610.00651] — [arXiv](https://arxiv.org/pdf/2610.00651)
  - Gavel: borrow HAL's practice of logging cost and outcome per (model, scaffold) pair. Hook: the run-log/telemetry layer. Production: no production harness publishes this; it is an evaluation practice.
- **Silent Instrument Errors Reorder Agent Leaderboards, arXiv 2611.04399** (verified, 3 Nov 2026, Y. Liu). On tau2-bench airline, a general-purpose agent trails a purpose-built scaffold by 13 points. The gap comes from the grader: only about half the general agent's episodes were ever graded, and the rest were stored as failures. Re-grading closes the pooled gap. Other errors: cost double-counting of nested calls, grader-written actions recorded as agent actions, and a mode check that collapsed four files' scores by 59-82 points with no error printed. The HAL maintainers confirmed its three HAL findings within five weeks. — [arXiv](https://arxiv.org/abs/2611.04399)
  - Gavel: before believing that "scaffold A beats scaffold B," report the graded fraction and record provenance on every action (agent vs harness vs human). Hook: the trace schema (each event tagged with `actor`). Production: not done.
- **Same model, different harness on SWE-bench.** [unverified, all from a search snippet]
  - arXiv 2604.00362 reports vendor-harness gpt-oss-120b at 62.4% vs 26% on the open leaderboard, and says the harness "alone can shift scores by tens of percentage points." — [arXiv](https://arxiv.org/pdf/2604.00362)
  - SWE-Serve, arXiv 2609.26777: on 53 tasks, mini-SWE-agent scored 75.5% vs 73.6% (GPT-5.6 + Codex) and 69.8% (Opus 5 + Claude Code). — [arXiv](https://arxiv.org/pdf/2609.26777)
  - DeepSWE, arXiv 2607.07946: on 10 SWE-Bench Pro tasks, mini-SWE-agent was equal or higher for all three models. The authors say this rules out only a large handicap. — [arXiv](https://arxiv.org/pdf/2607.07946)
  - The SWE-bench "Bash Only" leaderboard uses mini-SWE-agent, "a simple ReAct agent loop" with no special tools. — [swebench.com](https://www.swebench.com/bash-only.html)
- **Plan-then-Execute security guide, arXiv 2509.08646** (verified, 10 Sep 2025, Del Rosario, Krawiecka, Schroeder de Witt). Separating a Planner from an Executor gives predictability, cost efficiency and control-flow integrity, which makes the pattern "inherently resistant" to indirect prompt injection. The paper says this is insufficient alone and must be paired with least privilege, task-scoped tool access and sandboxing. It covers re-planning loops, DAG-parallel execution, and treats HITL verification as critical. No benchmark numbers. — [arXiv](https://arxiv.org/abs/2509.08646)
  - Gavel: in a plan-then-execute mode, freeze the allowed tool set per plan step, so that tool output cannot add new tool calls without a re-plan, and gate re-plans at `plan_gate`. Production: LangGraph, CrewAI and AutoGen patterns per the paper. Claude Code has a "plan mode" (read-only until the user approves the plan) [unverified, training knowledge].
- **ReAct vs Plan-and-Act with small models.** In ReflAct (arXiv 2505.15182), Llama-3.1-8B averaged ReAct 22.5 vs Plan-and-Act 18.0, while for GPT-4o Plan-and-Act was comparable or slightly better [unverified, snippet only]. — [arXiv](https://arxiv.org/pdf/2505.15182)

### Inferences
- Gavel should keep a minimal ReAct core: model -> tool call -> observation, with a step and cost cap, as mini-SWE-agent does. Put its distinctive value in the hooks around the loop (pre_tool policy, post_tool readback, escalate), not in a heavy planner. The evidence says scaffold complexity buys little accuracy, and the user's own paper says checks at `post_tool` matter.
- Plan-then-execute is still worth offering as a mode for destructive Windows admin tasks, but for reviewability and injection resistance, not accuracy. With small local models, make it optional, since the one data point (ReflAct, 8B) favours ReAct.
- Any internal Gavel comparison of loop variants must report the graded fraction and log harness-injected actions separately (2611.04399), or Gavel will repeat the leaderboard errors.

### Gaps
- I did not find a controlled 2025-26 study that varies only the loop (ReAct vs plan-execute vs plan-verify) on tool or OS-admin tasks with small local models.
- HAL's per-scaffold accuracy tables were not retrieved.

## 2. Stopping and termination: step budgets, loop/stuck detection, overthinking/overacting, early exit

### Takeaway
Agents commonly loop or get stuck (up to about 30% on hard tasks per one study). Two cheap mechanisms help: an explicit exit/quit action that the model is told it may use, and an external monitor that detects repetition. Monitors help on loop-prone, open-ended tasks, but are neutral or harmful on structured tasks and did nothing for 1-1.5B models. Hard step caps remain the universal fallback.

### Cited Findings
- **Early exit for agents ("Runaway is Ashamed, But Helpful"), arXiv 2505.17616** (verified, v1 23 May 2025, v2 22 Sep 2025, Lu et al.). Agents are "frequently trapped in repetitive loops or issuing ineffective commands." The paper tests an intrinsic method (exit instructions injected at generation time) and an extrinsic one (a verifier checks task completion and decides when to stop). It defines two metrics, redundant-step reduction and progress degradation. Across 4 LLMs and 5 embodied environments it reports efficiency gains with minor performance drops. Handing off to a stronger agent after an early exit did better for the same total steps. The abstract gives no percentages. — [arXiv](https://arxiv.org/abs/2505.17616)
  - Gavel: (a) expose a `give_up(reason)` / `escalate(reason)` tool to the model; (b) when a small local model exits or gets stuck, hand off to the frontier model or the human. Hooks: tool registry and `loop_tick`. Production: mini-SWE-agent has step and cost limits; OpenHands has a "stuck detector" for repeated action/observation pairs [unverified, training knowledge].
- **Cognitive Companion, arXiv 2604.13759** (verified, 15 Apr 2026, Khan & Khan). Looping, drift and stuck states occur "at rates up to 30% on hard tasks." Hard step limits are abrupt, and LLM-judge monitors cost 10-15% overhead per step. The LLM-based companion (on Gemma 4 E4B) cut repetition 52-62% at about 11% overhead. The hidden-state probe companion reached AUROC 0.840 (small proxy-labelled set) with no inference overhead. Effects were neutral or negative on structured tasks, and there was no gain on 1B-1.5B models. The authors call it a feasibility study. — [arXiv](https://arxiv.org/abs/2604.13759)
  - Gavel: start with a cheap deterministic stuck detector at `loop_tick`: the same (tool, args-hash) repeated N times, the same error repeated, or no world-state change across K steps. On a fire, escalate instead of warning, which matches the user's "abstain > warn" finding. Hold any LLM monitor back for frontier-model runs only, given the small-model null result.
- **Overthinking in reasoning models** (Reasoning Completion Point, arXiv 2508.17627; path-deviation monitoring, arXiv 2603.14251) [unverified]. These are token-level and reasoning-model specific, so of low relevance to a tool-loop harness. — [arXiv](https://arxiv.org/abs/2508.17627), [arXiv](https://arxiv.org/pdf/2603.14251)

### Inferences
- The stuck-detector signal should be harness-observable (repeated calls, unchanged readback state), not model-reported. This mirrors the user's paper, where readback and contract triggers worked and self-reported confidence did not.
- A per-task step budget plus "escalate to the stronger model, then to the human" is the best-supported termination policy (2505.17616 handoff result).

### Gaps
- I found no 2025-26 study that quantifies the best step budget for tool agents. The overthinking/overacting literature on agents specifically (as opposed to reasoning tokens) was not found within the search budget.

## 3. Uncertainty, abstention and asking: calibrated confidence, knowing when to ask, quality of human approval

### Takeaway
Agents are badly overconfident: one agent that succeeds 22% of the time predicted 77%. Their abstention ability is largely independent of task skill (the best model scored 59.5% on paired act/abstain). They often abstain only after doing the irreversible thing. Telling agents they may quit improves safety at almost no helpfulness cost. On the human side, approvals are weak: users miss silent defects while feeling confident, better traces speed error-finding without raising accuracy, and more escalation can make a system less safe through fatigue. Intermediate confirmation points beat confirm-at-end.

### Cited Findings
- **Agentic Uncertainty Reveals Agentic Overconfidence, arXiv 2602.06948** (verified, 6 Feb 2026, Kaddour et al.). Every result showed overconfidence; "some agents that succeed only 22% of the time predict 77% success." Estimates made before execution often discriminate better than estimates made after, though not always significantly. Adversarial "bug-finding" framing of the self-assessment gave the best calibration. — [arXiv](https://arxiv.org/abs/2602.06948)
  - Gavel: never gate actions on verbalized confidence, which independently confirms the user's paper. If a self-check is used, phrase it as "find the bug in this plan/result." Hook: `plan_gate` / `on_finish`.
- **Agentic Confidence Calibration (HTC), arXiv 2601.15778** (verified, 22 Jan 2026, Zhang, Xiong, Wu, Salesforce; ICML 2026 per search). A small interpretable calibrator trained on process-level trajectory features beats baselines on calibration and discrimination across 8 benchmarks. A General Agent Calibrator has the lowest ECE on out-of-domain GAIA. The abstract gives no numbers. — [arXiv](https://arxiv.org/abs/2601.15778)
  - Gavel: log trajectory features (step count, error count, repeated calls, readback mismatches) now so that a calibrator can be fitted later. Hook: `loop_tick` telemetry plus a calibrator at `on_finish`. Production: not done.
- **Related, unverified:** "Last Step Matters," arXiv 2608.29685: early uncertainty fails to predict failure in long-horizon agents, and final-step confidence beats averaged confidence. "Do Agents Know When They Succeed?," arXiv 2609.09448: calibration from internal representations. — [arXiv](https://arxiv.org/pdf/2608.29685), [arXiv](https://arxiv.org/pdf/2609.09448)
- **AgentAbstain, arXiv 2607.10059** (verified, v1 11 Jul 2026, v2 18 Nov 2026, Liu et al.). 263 paired act/abstain tasks in 42 sandboxes and 8 scenarios. Across 17 frontier LLMs in 4 harnesses, the best (Gemini 3.1 Pro) reached 59.5% paired accuracy. Abstention is "largely independent of general task-solving ability." A common failure is "post-hoc abstention": irreversible actions executed before the agent recognises the abstention trigger. — [arXiv](https://arxiv.org/abs/2607.10059)
  - Gavel: the harness, not the model, must make the abstain decision for irreversible actions. Classify tools as reversible or irreversible and require a pre-execution check or human approval for irreversible ones at `pre_tool`. Use AgentAbstain-style paired tasks in the Gavel test suite.
- **Selective quitting, arXiv 2510.16492** (verified, v1 18 Oct 2025, v4 26 Jun 2026, Bonagiri et al.). In ToolEmu across 12 LLMs, an explicit quit instruction raised safety by +0.39 on average (on a 0-3 scale) and by +0.64 for proprietary models, with helpfulness down only 0.03. — [arXiv](https://arxiv.org/abs/2510.16492)
  - Gavel: add a quit/escalate instruction to the system prompt plus a `quit(reason)` tool. Near-zero cost. Hook: system prompt and tool registry.
- **Learning to ask with tools.** These were not opened and are unverified:
  - Ask-when-Needed (AwN, EMNLP 2025): prompting agents to ask users when instructions are unclear, plus Noisy ToolBench — [ACL Anthology](https://aclanthology.org/anthology-files/pdf/emnlp/2025.emnlp-main.1104.pdf)
  - Structured-uncertainty clarification grounded in tool parameter schemas (ACL 2026 Findings) — [ACL Anthology](https://aclanthology.org/2026.findings-acl.2028.pdf)
  - MASH, arXiv 2510.01152: RL-trained help-seeking reused for abstention — [arXiv](https://arxiv.org/abs/2510.01152)
  - Support-state triage, arXiv 2604.16752: binary abstention is insufficient — [arXiv](https://arxiv.org/pdf/2604.16752)
  - Gavel: trigger clarification when a required tool parameter is missing or ambiguous against the JSON schema (deterministic), not when the model "feels unsure." Hook: `pre_tool` schema validation.
- **When Should Users Check? Confirmation frequency, arXiv 2510.05307** (verified, v1 6 Oct 2025, v4 15 Sep 2026; CHI '26, Zhou et al.). Agents usually confirm only at the end, so a single error forces a full redo. The paper models confirmation placement as minimum-time scheduling and observes a Confirmation-Diagnosis-Correction-Redo pattern (N=8). In a within-subjects study (N=48), 81% preferred intermediate confirmations, and task time fell 13.54%. — [arXiv](https://arxiv.org/abs/2510.05307)
  - Gavel: place checkpoints at step boundaries before irreversible or expensive steps, not just at the end. Hook: `plan_gate` per plan step. Production: Claude Code and Codex use per-action permission prompts and approval modes [unverified, training knowledge]. Neither schedules confirmations by expected redo cost.
- **Looks Fine to Me, arXiv 2610.27801** (verified, 20 Oct 2026, Dissanayake ... Maes, Nanayakkara). In a formative study (N=12), users accepted plausible outputs without thorough checking. In a controlled study (N=36) on programming tasks with correct outputs, silent defects or visible failures, participants "were often highly confident while missing silent defects." They ran generic checks or misread the evidence. — [arXiv](https://arxiv.org/abs/2610.27801)
  - Gavel: a human approval is not a verifier for silent faults. Show the human the harness's own readback diff (expected vs observed state), not just the model's summary. Hook: the `escalate` UI payload.
- **Overseeing Agents Without Constant Oversight, arXiv 2602.16844** (verified, 18 Feb 2026, Microsoft Research, Magentic-UI team). Basic action traces are "cumbersome." A redesigned trace interface reduced error-finding time and raised user confidence, but final accuracy was not meaningfully improved. Users' correctness criteria are subjective and shift. — [arXiv](https://arxiv.org/abs/2602.16844)
- **Oversight Has a Capacity, arXiv 2606.08919** (verified, 8 Jun 2026, E. Turan; single author, modelling paper). Reviewers labelling 125 agent actions as risky agreed only moderately (Fleiss' kappa 0.52). With a fatiguing reviewer, realized safety follows an inverted U in the escalation rate, so "more human oversight can make a system less safe." A load-aware policy resists flooding attacks. The author notes the inverted U is a modelling result that still needs a human study. — [arXiv](https://arxiv.org/abs/2606.08919)
  - Gavel: budget escalations per session. Auto-allow reversible, read-only actions. Escalate only irreversible or anomalous ones, and track the approval rate and time-to-approve as fatigue signals. Hook: the `pre_tool` policy engine plus `escalate`.
- The 2026 Singapore Consensus, arXiv 2608.14611, says Perplexity and Anthropic flagged approval fatigue as a core vulnerability in NIST/CAISI responses [unverified, snippet only]. — [arXiv](https://arxiv.org/pdf/2608.14611)

### Inferences
- Taken together (2602.06948, 2607.10059, the user's own paper): model self-knowledge is not a usable trigger. Gavel's escalation triggers should be harness-observable: irreversibility class, readback mismatch, contract violation, a stuck pattern, or a missing schema parameter.
- Taken together (2610.27801, 2602.16844, 2606.08919): the human is also a weak, fatiguing verifier. Escalation must be rare, targeted and evidence-rich. "Approve?" with the model's narrative is the worst format; show "the harness observed X, expected Y" instead.
- Rollback beats escalation when a safe inverse operation exists, because it spends no human attention.

### Gaps
- I found no controlled study comparing explanation formats in approval prompts (e.g. diff vs narrative vs risk score) for agent tool calls on approval accuracy. 2602.16844 is the closest, and it found no accuracy gain.
- There is no human-subject validation yet of the fatigue inverted U (2606.08919 is modelling only).

## 4. Reflection / self-correction: when it helps vs hurts for agents

### Takeaway
The evidence pattern holds: reflection helps when it is grounded in an external signal (a tool error, a failed check) or trained in. Intrinsic, prompt-only self-correction without feedback does not reliably help and can hurt. I found no 2025-26 agent-specific paper showing reflection hurting tool use, but the positive results are all feedback-grounded.

### Cited Findings
- "Large Language Models Cannot Self-Correct Reasoning Yet," arXiv 2310.01798 (2023, background) [unverified here; summarized from a snippet]: without oracle labels, self-correction decreases reasoning performance. — [arXiv](https://arxiv.org/pdf/2310.01798)
- "Understanding the Dark Side of LLMs' Intrinsic Self-Correction" (ACL 2025) [unverified, snippet]: "LLMs' intrinsic self-correction fails without oracle labels as feedback." — [ACL Anthology](https://aclanthology.org/2025.acl-long.1314/)
- "Self-correction is Not An Innate Capability," arXiv 2410.20513 (2024) [unverified]: LLMs fail to use even informative external feedback effectively. — [arXiv](https://arxiv.org/pdf/2410.20513)
- "Failure Makes the Agent Stronger," arXiv 2509.18847 (Sep 2025; Findings of ACL 2026) [unverified, snippet]. A structured reflection step that diagnoses a failed tool call and issues a corrected one, trained, reports large gains in multi-turn tool-call success and fewer redundant calls on BFCL v3 and Tool-Reflection-Bench. It criticises prompt-only reflection as "heuristic." — [arXiv](https://arxiv.org/abs/2509.18847)
- Cognitive Companion (2604.13759, verified above): the monitor/reflection intervention was neutral or negative on structured tasks and gave no gain at 1-1.5B scale. — [arXiv](https://arxiv.org/abs/2604.13759)
- Agentic Overconfidence (2602.06948, verified above): post-execution self-review discriminated worse than pre-execution assessment, and bug-finding framing worked best. — [arXiv](https://arxiv.org/abs/2602.06948)

### Inferences
- For Gavel: trigger reflection only on an external signal (tool error, contract or readback failure). Feed the model the concrete evidence (a diff), not "are you sure?". On silent faults, prefer abstain/rollback over reflection, as in the user's paper. Never add a generic "reflect after each step" stage, especially for small local models.

### Gaps
- I found no 2025-26 controlled agent study showing prompt-only reflection degrading tool-use accuracy. This is inferred from the reasoning literature.

## 5. Multi-agent vs single-agent; subagent delegation tradeoffs

### Takeaway
Multi-agent setups are not a default win. Across 260 controlled configurations, the change relative to a single agent ranged from +80.8% (decomposable financial reasoning) to -70.0% (sequential planning). Tool-heavy tasks show coordination overhead, architectures without centralized verification propagate errors, and gains saturate as the single agent gets stronger. MAST attributes many MAS failures to system design and missing task verification.

### Cited Findings
- **Towards a Science of Scaling Agent Systems, arXiv 2512.08296** (verified, v1 9 Dec 2025, v3 8 Apr 2026, Kim et al., Google/MIT). 260 configurations, 6 benchmarks, 5 architectures (single plus Independent, Centralized, Decentralized, Hybrid), 3 LLM families. Relative change vs single agent runs from +80.8% to -70.0%. Tool-heavy tasks "appear to incur multi-agent overhead." Architectures without centralized verification "tend to propagate errors more." There is capability saturation. The fitted model picks the best architecture for 87% of held-out configurations. Note: the search snippets also cited "17.2x error amplification" and a "~45% saturation threshold" (from v1 and the Google blog); these numbers are NOT on the current v3 abstract [unverified]. — [arXiv](https://arxiv.org/abs/2512.08296), [Google Research blog](https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/)
- **Why Do Multi-Agent LLM Systems Fail? (MAST), arXiv 2503.13657** (verified, v1 17 Mar 2025, v3 26 Oct 2025; NeurIPS 2025 D&B). 1,600+ annotated traces from 7 MAS frameworks; a taxonomy built from 150 traces with kappa 0.88. 14 failure modes in three groups: system design, inter-agent misalignment, task verification. MAS often show "minimal performance gains" on benchmarks. — [arXiv](https://arxiv.org/abs/2503.13657)

### Inferences
- Windows admin work is mostly sequential and tool-heavy, the regime where 2512.08296 finds multi-agent hurts. Gavel should stay single-agent. Use subagents only for (a) read-only, parallelizable investigation with context isolation, and (b) a separate verifier/escalation path. The verifier should be the harness (readback/contract), not a peer LLM.
- If Gavel adds subagents later (coding agent), keep orchestration centralized with one verifier, the configuration that limits error propagation.

### Gaps
- There is no study of delegation specifically for small-local-model + frontier-model mixes. The 2505.17616 handoff result (stronger agent takes over after early exit) is the closest.

## 6. Plan preview: showing a plan for approval before execution (dry-run plans)

### Takeaway
I found no controlled study isolating "approve a plan before execution" against per-action approval or no approval for agents. The closest evidence: intermediate confirmations beat end-only confirmation (81% preference, 13.54% faster), but humans approving plausible-looking outputs miss silent defects, and nicer traces do not raise accuracy. So a plan preview is useful for catching intent errors early, but cannot replace post-execution verification.

### Cited Findings
- Intermediate confirmation > confirm-at-end: 81% preference, 13.54% faster (N=48) — [arXiv 2510.05307](https://arxiv.org/abs/2510.05307)
- Plan-then-execute enables HITL plan verification and control-flow integrity, but the paper presents this as a design argument without a user study — [arXiv 2509.08646](https://arxiv.org/abs/2509.08646)
- Users approve plausible outputs while missing silent defects — [arXiv 2610.27801](https://arxiv.org/abs/2610.27801); better traces help speed, not accuracy — [arXiv 2602.16844](https://arxiv.org/abs/2602.16844)
- "Post-hoc abstention" (irreversible action first, recognition later) argues for a pre-execution gate on irreversible steps — [arXiv 2607.10059](https://arxiv.org/abs/2607.10059)
- Production: Claude Code "plan mode" (the model proposes a plan read-only; the user approves before edits) and Codex CLI approval modes exist [unverified, training knowledge; not checked in this session].

### Inferences
- Gavel plan preview design: the plan should be a structured list of tool calls with (tool, args, reversible?, expected effect, rollback op), not prose. Where Windows supports it, add a real dry-run: PowerShell `-WhatIf` on cmdlets that support ShouldProcess. The human then approves concrete effects, and the same "expected effect" field becomes the post_tool readback check, which ties plan preview to the user's readback trigger.

### Gaps
- No arXiv study of dry-run/WhatIf-style previews for agents was found. Whether plan approval suffers the same rubber-stamping as action approval is unmeasured.

## 7. Ranked shortlist of adoptable ideas for Gavel

### Takeaway
The ideas with the best evidence-to-cost ratio all move the stop/escalate decision from the model to harness-observable signals, and spend scarce human attention only on irreversible or anomalous steps.

### Cited Findings
1. **Harness-owned irreversibility gate at `pre_tool`.** Tag tools reversible or irreversible. Irreversible calls need a pre-execution check (schema plus policy) and, if anomalous, human approval. Reversible calls auto-run with a recorded rollback. Evidence: post-hoc abstention and abstention independent of task skill ([2607.10059](https://arxiv.org/abs/2607.10059)); verbalized confidence overconfident ([2602.06948](https://arxiv.org/abs/2602.06948)).
2. **Explicit `quit`/`escalate` tool plus a system-prompt instruction.** Near-zero cost: +0.39 safety, -0.03 helpfulness ([2510.16492](https://arxiv.org/abs/2510.16492)); early exit plus stronger-agent handoff ([2505.17616](https://arxiv.org/abs/2505.17616)).
3. **Deterministic stuck detector at `loop_tick`** (repeated tool+args hash, repeated error, no state change over K steps), plus step and cost budgets. On a fire: escalate local -> frontier model -> human, never just warn. Evidence: loops in up to 30% of hard tasks, and LLM monitors do not help small models ([2604.13759](https://arxiv.org/abs/2604.13759)).
4. **Escalation budget and fatigue telemetry.** Cap escalations per session, auto-allow read-only actions, log approval latency and approve rate ([2606.08919](https://arxiv.org/abs/2606.08919)).
5. **Evidence-first approval payload.** Show the harness's expected-vs-observed readback diff and the rollback option, not the model's narrative ([2610.27801](https://arxiv.org/abs/2610.27801), [2602.16844](https://arxiv.org/abs/2602.16844)).
6. **Structured plan preview with intermediate checkpoints** before irreversible steps, using PowerShell `-WhatIf` where available. The plan's "expected effect" field doubles as the readback contract ([2510.05307](https://arxiv.org/abs/2510.05307), [2509.08646](https://arxiv.org/abs/2509.08646)).
7. **Minimal single-agent ReAct core.** No multi-agent and no blanket reflection step. Reflection only on external failure signals ([2512.08296](https://arxiv.org/abs/2512.08296), [2503.13657](https://arxiv.org/abs/2503.13657); mini-SWE-agent parity is [unverified] via [2609.26777](https://arxiv.org/pdf/2609.26777)).
8. **Trajectory-feature logging for a future calibrator**, with every event tagged by actor (agent/harness/human) and graded fraction reported in evals ([2601.15778](https://arxiv.org/abs/2601.15778), [2611.04399](https://arxiv.org/abs/2611.04399)).

### Inferences
- Items 1-3 are cheap and fit the user's paper's main finding (abstain > warn; harness signals > self-report). Do them first. Items 4-6 make the human-in-the-loop path real. Items 7-8 are design discipline.

### Gaps
- Production-harness behaviour (Claude Code plan mode, Codex approval modes, OpenHands stuck detector, mini-SWE-agent limits) is stated from training knowledge and was not verified in this session.
