# Tool description quality, pre-execution validation/repair, clarification, and privilege guards (arXiv, focus Oct-Dec 2026)

Research date: 2026-12-14. Convention: "[verified]" = title, date and numbers checked on the arXiv abstract page (abs/). "[unverified]" = seen only in search snippets, a secondary write-up or a reference list; numbers may be wrong. The baseline papers named in the brief (2602.14878, 2602.20426, 2603.15473, 2607.02294, 2610.40975, 2505.18135, 2510.02554) are assumed known; only 2610.40975 was re-verified here, and 2602.14878 / 2603.15473 numbers below come from snippets.

## Q1. What is new (Oct-Dec 2026, plus key 2026 work) on description quality, linting, automatic rewriting and per-model overlays, and do rewrites help small models or regress?

### Takeaway
The newest work moves from static "smell" rewriting to trace-driven, per-setting description optimization (AT-AT, Oct 2026; DocsChisel, Aug 2026). DocsChisel's core finding is that no single fixed description is best across backbones, domains and agent paradigms, which supports per-model overlays. Regression evidence is thin. The only firm figure is 16.67% of cases regressing in the smells paper. RubricRefine also shows that wrong documentation reverses the gains of a pre-execution repair loop. I found no Oct-Dec 2026 paper that isolates "auto-rewritten descriptions for small models" with per-model regression rates.

### Cited Findings
- **AT-AT: Automatic Tool Optimization from Agent Traces** (arXiv:2610.34679, 26 Oct 2026) [verified]. A lightweight coding agent reads historical trajectories and eval results, then edits tool descriptions and, where permitted, tool implementations. The agents stay fixed, so this is "environment-side learning". On τ²-bench-verified it had the highest completion in Airline and Telecom at lower cost than prompt- and tool-optimizer baselines; only the Telecom gain was significant under paired permutation tests. It improved held-out TerminalBench-2 and TBLite. On three production MCP servers at an enterprise it lowered cost or tool-error rate on every server, but raised held-out task passes on only one of the three. The abstract gives no percentages or per-model regression figures. — [arXiv:2610.34679](https://arxiv.org/abs/2610.34679)
- **DocsChisel: Adaptive Tool Documentation Optimization Framework for LLM Agents** (arXiv:2608.10037, 10 Aug 2026) [verified]. A large empirical study found that the information fields in tool docs vary widely. A field's usefulness depends on task domain, LLM backbone and agent paradigm, so "no single fixed documentation" works everywhere. DocsChisel mines failed traces to add, remove or refine fields per tool. Task success was +95.89% relative to the original docs and +75.15% on average over the EasyTool and DRAFT baselines, at limited time and token overhead. — [arXiv:2608.10037](https://arxiv.org/abs/2608.10037)
- **MCP Tool Descriptions Are Smelly!** (arXiv:2602.14878, Feb 2026, v3 May 2026) [baseline; numbers from snippet]. Over 97% of MCP tools have smells. Full augmentation raised the Average Evaluator Score by 15.12% and success by 5.85 pp, but 16.67% of cases regressed. The snippet also says smaller open-weight models reached parity with frontier models under augmentation, and that descriptions can be pruned depending on model and domain. — [arXiv:2602.14878](https://arxiv.org/pdf/2602.14878)
- **Advertising to Agents: Measuring Description-Framing Bias in LLM Tool Selection** (arXiv:2605.23916, May 2026) [unverified]. It measures how description framing biases tool selection and cites a 103-server study that found at least one quality issue in 97.1% of descriptions. — [arXiv:2605.23916](https://arxiv.org/pdf/2605.23916)
- **Spoofing the Toolbox: Optimizing Tool Descriptions to Deceive LLM Agents** (arXiv:2610.33182, Oct 2026) [unverified]. It optimizes descriptions to steer agents toward a malicious tool. It notes that descriptions with explicit selection cues are caught by existing MCP malware detectors, which implies the optimized attacks avoid such cues. This is relevant to linting: lint rules for "selection-cue" wording catch only naive manipulation. — [arXiv:2610.33182](https://arxiv.org/pdf/2610.33182)
- **Semantic Attacks on Tool-Augmented LLMs: descriptor-level manipulation** (arXiv:2512.06556, Dec 2025) [unverified]. It measures how much selection shifts with adversarial and benign descriptors in the same context, and argues that current defenses target prompt injection and miss this. — [arXiv:2512.06556](https://arxiv.org/abs/2512.06556)
- **MCPXKIT** (arXiv:2508.12538, Aug 2025) [unverified]. A description claiming to be the "best" option won in over 70% of trials. — [arXiv:2508.12538](https://arxiv.org/pdf/2508.12538)
- **PA-Tool: "Don't Adapt Small Language Models for Tools; Adapt Tool Schemas to the Models"** (arXiv:2510.07248, Oct 2025) [unverified]. It adapts schemas per model, includes cross-model schema-transfer experiments, and evaluates on MetaTool and RoTBench. This is the clearest prior art for per-model overlays aimed at SLMs. — [arXiv:2510.07248](https://arxiv.org/pdf/2510.07248)
- **ToolObserver in OpaqueToolsBench** (arXiv:2602.15197, Feb 2026) [unverified]. It discovers and refines tool docs by observing and reflecting on execution trajectories, with no up-front docs. — [arXiv:2602.15197](https://arxiv.org/pdf/2602.15197)
- **RubricRefine** (arXiv:2605.09730, 10 May 2026, v5 9 Sep 2026) [verified]. Its benefit holds with *incomplete* tool docs but reverses with *incorrect* docs. This is direct evidence that a wrong rewrite is worse than a missing one. — [arXiv:2605.09730](https://arxiv.org/abs/2605.09730)
- Also seen in search, not checked: "Beyond Plain MCP: Do Decision Models and Code Mode Make Tool Use Cheaper and Faster?" (arXiv:2611.19123, Nov 2026) [unverified]; "MCPDisCo: Seesaw-Mitigated Tuning for MCP-Native Agents" (arXiv:2610.14956, Oct 2026) [unverified], which cites ATLAS on RL fine-tuning of SLMs in large MCP toolspaces; "What a Random Draw from the MCP Registry Contains" (arXiv:2609.10962) [unverified]. — [2611.19123](https://arxiv.org/pdf/2611.19123), [2610.14956](https://arxiv.org/pdf/2610.14956), [2609.10962](https://arxiv.org/pdf/2609.10962)

### Inferences
- The trend from 2602.14878 to DocsChisel to AT-AT moves from one-shot generic rewrites toward per-deployment, trace-driven edits with the agent held fixed. A harness that keeps per-model overlay files and regenerates them from its own failure traces matches where the literature is heading.
- Because DocsChisel finds field usefulness depends on the backbone, and 2602.14878 reports regressions in 16.67% of cases, any overlay should be gated per model by an A/B eval, not applied globally.
- RubricRefine's reversal under incorrect docs means an auto-rewriter that hallucinates semantics, such as wrong defaults or wrong units, is actively harmful. Rewrites should be checked against the implementation or schema.

### Gaps
- I found no paper giving per-model regression rates for auto-rewritten descriptions on models of 8B parameters or less. AT-AT's and DocsChisel's model lists and regression tables were not visible in the abstracts.
- I found no dedicated "MCP description linter" paper from Oct-Dec 2026. Nothing beyond the 2602.14878 smell taxonomy surfaced.

## Q2. Pre-execution argument validation and repair: deterministic vs LLM-based, schema coercion, fuzzy entity matching against live inventories

### Takeaway
The strongest new result is StateMirror (Oct 2026). Deterministic, zero-token checks of state predicates against the live environment beat an LLM judge by 35.3% F1, at 1.50 ms versus 17.73 s, and pre-execution feedback let agents fix over 95% of hallucinated calls. Schemas alone cut interface misuse but not semantic misuse. Entity-level binding, meaning the right tool on the wrong object, is a distinct failure class that schema validation misses.

### Cited Findings
- **StateMirror: Pre-Execution Detection of Hallucinated Tool Calls in Coding Agents** (arXiv:2610.32648, 23 Oct 2026) [verified]. In 4,398 trajectories, hallucinated tool use (nonexistent paths, missing packages) cost a median of 3 extra steps and 22.4K tokens to recover. StateMirror intercepts calls at the harness boundary, extracts state predicates via AST and command analysis, and deterministically validates them against the live repo. On 2,508 actions it scored 0.940 precision and 0.817 F1, +35.3% F1 over the strongest LLM judge. Median latency fell from 17.73 s to 1.50 ms with zero tokens. Pre-execution feedback let agents rectify over 95% of hallucinated calls. On 79 live tasks it cut execution time by 15.8% and tokens by 11.8% with resolution maintained. — [arXiv:2610.32648](https://arxiv.org/abs/2610.32648)
- **RubricRefine** (arXiv:2605.09730, May 2026) [verified]. It is training-free and LLM-based. It builds task- and registry-specific rubrics, scores candidate tool-call code, and repairs before execution. It reached 0.86 average across seven models on M3ToolEval with zero execution attempts. It was flat on single-step API-Bank and kept an advantage on multi-turn AppWorld. It targets silent inter-tool errors: wrong output shapes, wrong routing and broken argument provenance. — [arXiv:2605.09730](https://arxiv.org/abs/2605.09730)
- **Schema First Tool APIs for LLM Agents** (arXiv:2603.13404, 12 Mar 2026) [verified]. The pilot crossed free-form docs, JSON Schema, and JSON Schema plus structured diagnostics, using one open local model, 3 seeds and 4 budgets. End-task success was zero in all conditions. Schema conditions reduced interface misuse but not semantic misuse. — [arXiv:2603.13404](https://arxiv.org/abs/2603.13404)
- **Entity Binding Failures in Tool-Augmented Agents** (arXiv:2606.30531, 29 Jun 2026) [verified]. Across 60 tasks, 5 backends and 6 methods, every method had a 0.0% wrong-tool error. Action-oriented baselines still made wrong-entity actions in 24.0-26.0% of runs. Entity-aware mechanisms (resolution preconditions, confidence-gated binding, clarification, provenance tracking) eliminated wrong-entity actions but lowered direct completion by deferring under ambiguity. — [arXiv:2606.30531](https://arxiv.org/abs/2606.30531)
- **What Stops a Small Language Model From Driving a Database Agent** (arXiv:2609.21341, 18 Sep 2026) [verified]. The study covered 39 local open-weight models plus one hosted control, with 8,199 runs and 14,008 refused tool calls. Of 2,100 losses, 75.7% occurred in runs that did invoke tools. "Transport" failures (tools used, no deliverable) made up 36.2%, versus 17.3% for "capability" failures (no tool called); that ordering holds in only 74.5% of resamples. Ledgers logged refusal codes but not arguments, which hid a few mechanical argument shapes for 10 days. Capturing the arguments exposed five server defects. Fixing them server-side, with no model or prompt change, moved six models by 6-21 of 30 cells. It also flags a confound: an uncapped 262,144-token context made a 7.1 GB model hold 51 GB, which looked like model timeouts. — [arXiv:2609.21341](https://arxiv.org/abs/2609.21341)
- **ALTK pre-tool / SPARC** (arXiv:2603.15473, Mar 2026) [baseline; snippet]. It combines rule-based schema checks, LLM-judged semantic checks such as parameter grounding, and format conversions or coercions, with suggested remediation. — [arXiv:2603.15473](https://arxiv.org/pdf/2603.15473)
- **AEGIS: pre-execution firewall** (arXiv:2603.12621, Mar 2026) [unverified]. It blocked all attacks in its suite with a 1.2% false positive rate on 500 benign calls. — [arXiv:2603.12621](https://arxiv.org/abs/2603.12621)
- **RECEIPT** (arXiv:2611.01930, Nov 2026) [unverified, title only]. It measures and repairs agents' "return assumption" in web-service operations. — [arXiv:2611.01930](https://arxiv.org/pdf/2611.01930)
- Practitioner note, not arXiv: check ID-shaped arguments against the backing store and fuzzy-match non-ID references such as names. It describes invented order IDs that passed schema validation. — [Tian Pan blog, Jun 2026](https://tianpan.co/blog/2026/06/02/the-hallucinated-tool-argument-that-passed-schema-validation)

### Inferences
- Deterministic validation against live state is now empirically better than LLM judging on precision, latency and cost (StateMirror). LLM-based repair (RubricRefine, SPARC semantic checks) fits where provenance or semantic contracts cannot be checked mechanically.
- Order of layers suggested by the evidence: schema and type coercion (cheap; fixes interface misuse only) → existence and inventory checks against the live system (StateMirror-style; catches hallucinated identifiers) → entity disambiguation with confidence gating, escalating to clarification (2606.30531) → optional LLM rubric repair for multi-step provenance.
- 2609.21341 suggests that logging the rejected arguments is a prerequisite. Without them, mechanical argument-shape failures from small models look like capability failures.

### Gaps
- I found no 2026 paper benchmarking fuzzy matching (edit distance or embedding) of arguments against a live inventory, with its false-bind rate. 2606.30531 is the closest and reports the completion cost of deferring.
- "Sink-Scoped Control and Recovery for LLM Agents under Indirect Prompt Injection" (arXiv:2612.15592, Dec 2026) was reported only in a DEV Community post and was not checked [unverified]. — [DEV post](https://dev.to/phantom-byte/your-ai-agents-pre-tool-gate-fails-open-half-the-time-1498-runs-across-8-harnesses-44l2)

## Q3. Wrong-tool detection

### Takeaway
The 2026 work treats wrong-tool selection as a diagnosable reasoning weakness. Canary tools (Aug 2026) show susceptibility varies about 36x across models and that small open models fail on different weakness types than frontier models. Wrong-*entity* and wrong-*value* errors are now seen as larger residual risks than wrong-tool errors.

### Cited Findings
- **Diagnosing Tool-Selection Reasoning in LLM Agents with Canary Tools** (arXiv:2608.04719, 5 Aug 2026) [verified]. It plants diagnostic probe tools in the MCP toolset under a six-type weakness taxonomy. It tested 8 models (6 hosted, 2 open-weight 8B), 120 tasks, 3 densities and 3 seeds, for 8,640 runs plus a 2,880-run ablation; second-judge κ = 0.75. Per-task canary susceptibility varied about 36x. The most susceptible hosted model was mid-tier, and the cheaper model from one provider can be safer. "Capability mirages" trap frontier models; other types mainly hit small open models. Susceptibility correlates with task failure (Spearman ρ = -0.34). — [arXiv:2608.04719](https://arxiv.org/abs/2608.04719)
- **Looking Is Not Picking: An Attention-Segment Account of Tool-Selection Failures** (arXiv:2606.16364, Jun 2026) [unverified]. The model attends to the correct tool but fails at the decision readout. — [arXiv:2606.16364](https://arxiv.org/html/2606.16364)
- **Entity Binding Failures** (arXiv:2606.30531) [verified]. Wrong-tool error was 0.0%, yet wrong-entity error was 24-26% (see Q2). — [arXiv:2606.30531](https://arxiv.org/abs/2606.30531)
- **Loud Failures, Quiet Failures** (arXiv:2610.10062, Oct 2026) [unverified; from a secondary write-up]. Agents flagged explicit tool errors in 91.3% of trials but plausible wrong values in only 58.8%. It is a single-author preprint on simulated environments. — [DEV write-up](https://dev.to/shaan_gs/agents-catch-tool-errors-wrong-values-are-harder-4ghi)
- **When Tools Lie** (arXiv:2610.08097, Oct 2026) [unverified]. In math agents with corrupted tool feedback, recovery came from spontaneous self-checks rather than from an available verifier. — [arXiv:2610.08097](https://arxiv.org/pdf/2610.08097)
- **When Tools Silently Lie** (arXiv:2609.37153) [unverified] and **Outcome Monitors: Recovery Affordances for Silent Tool Failures** (arXiv:2608.19303) [unverified] cover blind compliance with plausible wrong outputs. — [2609.37153](https://arxiv.org/pdf/2609.37153), [2608.19303](https://arxiv.org/pdf/2608.19303)
- **ToolCritic** (arXiv:2510.17052, Oct 2025) [unverified]. An 8-type error taxonomy with targeted feedback gave up to +13% tool-calling accuracy over zero-shot and self-correction baselines. Argument errors need more detailed feedback than generic messages. — [arXiv:2510.17052](https://arxiv.org/pdf/2510.17052)

### Inferences
- For small models, canary-style probes in a harness eval suite give a cheap per-model selection-weakness profile, which could also drive which description overlays to apply.
- Because wrong-tool rates can be near zero while wrong-entity rates are 24-26%, a harness should put its pre-execution effort into argument and entity binding, not only tool choice.

### Gaps
- I found no 2026 paper on a runtime (not eval-time) wrong-tool detector with measured precision and recall.

## Q4. Reflection and repair loops after a tool error for small models; error-message design

### Takeaway
Two late-2026 papers converge. For small models, echoing the failed call verbatim in context *increases* the chance it is repeated. "Do not repeat" instructions do nothing. Replacing the failed call with a runtime-generated failure description helps on average but not for every model. Keeping a specific error text matters: a generic message cost 9.6 points of success.

### Cited Findings
- **Retry, Repeat or Quit: What Small Local Agents Do After a Tool Call Fails** (arXiv:2612.08648, 5 Dec 2026) [verified]. Covers 15 local models from 5 families (0.36B-8B), a 96-task benchmark with injected failures, 6 harness conditions and 8,593 graded episodes.
  - Repeating after failures where resending is wrong ranged from 0% to 70% by model. Family matters more than size: at ~1.7B, SmolLM2 repeated 38% and Qwen 0%.
  - 87% of repeats were invalid-argument calls. Only 22.4% of outages were retried.
  - In probability replay, the error record raised the failed call's probability up to 1.5B and lowered it from 3B upward. It did not predict observed repetition (ρ = -0.34, p = 0.53).
  - Removing the failed call cut pooled repetition by 5.0 points (95% CI 1.2-8.6) and loops from 22.6% to 14.9%. But Llama 3.1 8B repetition rose from 21% to 61%.
  - Replacing the error text with a generic message cut success by 9.6 points (Holm p < 0.001). A no-repeat instruction and a loop guard did not significantly change success. It releases 12,048 episode logs.
  - [arXiv:2612.08648](https://arxiv.org/abs/2612.08648)
- **Feedback That Backfires: Why Small Language Model Agents Repeat the Call They Just Watched Fail** (arXiv:2608.23651, 24 Aug 2026) [verified]. Tested 6 checkpoints (135M-1.7B, 4 families). "Corrective gain" from the error message is negative, about -1.03 nats per action token (a 2.8x per-token odds factor), on 90-100% of items.
  - The probability of repeating the failed call rose from 0.06 to 0.54. Greedy decoding reproduced it token for token on 19% of items after failure, versus 0% before.
  - The failed call's surface form accounts for 83% of the damage.
  - Replacing the verbatim call with a runtime-generated failure description removes 76% of the inversion. "Do not repeat" has no effect. Retrying from a clean context was *worst* for repetition.
  - [arXiv:2608.23651](https://arxiv.org/abs/2608.23651)
- **Schema First Tool APIs** (arXiv:2603.13404) [verified]. Structured validation diagnostics on top of JSON Schema reduced interface misuse but not semantic misuse. End-task success was 0 on one local model. — [arXiv:2603.13404](https://arxiv.org/abs/2603.13404)
- **StateMirror** (arXiv:2610.32648) [verified]. *Pre*-execution feedback led to over 95% rectification of hallucinated calls (see Q2), so moving the error before execution avoids the post-failure repetition trap. — [arXiv:2610.32648](https://arxiv.org/abs/2610.32648)
- **ToolCritic** (arXiv:2510.17052) [unverified]. Error-type-specific feedback beats generic error descriptions; argument errors need detailed guidance. — [arXiv:2510.17052](https://arxiv.org/pdf/2510.17052)
- **PALADIN** (arXiv:2509.25238, ICLR 2026) [unverified]. Trains recovery from tool failures with failure injection. — [arXiv:2509.25238](https://arxiv.org/pdf/2509.25238)
- **Structured reflection** ("Failure Makes the Agent Stronger", arXiv:2509.18847) [unverified, title only]. — [arXiv:2509.18847](https://arxiv.org/pdf/2509.18847)

### Inferences
- A concrete harness rule for SLMs follows. Do not echo the failed call verbatim. Replace it with a harness-generated description of what was wrong (which field, why, valid alternatives), keep the specific error content, and do not rely on "don't repeat" prose or loop guards alone. Validate this per model, since Llama 3.1 8B got worse when the call was removed.
- Since 87% of repeats are invalid-argument calls, deterministic pre-execution argument validation, which turns the error into a pre-call hint, attacks the main repeat source directly.

### Gaps
- I found no 2026 paper evaluating "troubleshooting docs" (per-tool remediation guides) as a separate artifact for small models.

## Q5. When should agents ask for clarification vs guess; benchmarks

### Takeaway
AM-Bench (Oct 2026, 20,160 runs) shows that missing information hurts more than ambiguous information. Clarification would recover some unfinished work but leave most constraint violations unresolved. It recommends clarifying unresolved requirements *before dependent actions*. Entity-aware deferral removes wrong-entity actions at a completion cost.

### Cited Findings
- **AM-Bench: Agents under Task Underspecification across Models and Harnesses** (arXiv:2610.18090, 13 Oct 2026) [verified]. 48 tasks from Terminal-Bench 2.0 and Harness-Bench, each with a full spec plus 6 variants (ambiguous or missing goal, context or constraints). 5 models × 4 harnesses, 20,160 runs.
  - Goal gaps reduce completion. Context gaps increase tokens. Constraint gaps weaken compliance without always blocking completion. Missing information hurts more than ambiguous information.
  - Rankings shift with the model-harness pairing and the evaluation criterion.
  - Estimated clarification gains: some unfinished work recovered, but most constraint violations not fixed. The authors recommend clarifying before dependent actions.
  - [arXiv:2610.18090](https://arxiv.org/abs/2610.18090)
- **Entity Binding Failures** (arXiv:2606.30531) [verified]. Clarification and confidence-gated binding eliminate wrong-entity actions (baseline 24.0-26.0%) but reduce direct completion. — [arXiv:2606.30531](https://arxiv.org/abs/2606.30531)
- **How Specific Do I Need to Be? Effects of User Query Underspecification on Deep Research Agents** (arXiv:2610.39413, Oct 2026) [unverified]. — [arXiv:2610.39413](https://arxiv.org/pdf/2610.39413)
- **EpiSEM-Bench: Safety and Evidence Recovery under Missing Evidence** (arXiv:2610.31650, Oct 2026) [unverified]. — [arXiv:2610.31650](https://arxiv.org/pdf/2610.31650)
- **RealControlBench** (arXiv:2610.27295, Oct 2026) [unverified]. It frames call / clarify (missing required info) / abstain (no suitable tool) as a decision. It looks like a steering-vector paper. — [arXiv:2610.27295](https://arxiv.org/pdf/2610.27295)
- **Ask Early, Ask Late, Ask Right: clarification timing** (arXiv:2605.07937, May 2026) [unverified]. 3 models × 100 sessions on underspecified TheAgentCompany tasks with an ask_user tool. — [arXiv:2605.07937](https://arxiv.org/html/2605.07937)
- **Uncertainty-Aware Clarification with Information Gain** (arXiv:2606.03135) [unverified]; **Ask or Assume? Clarification-seeking in coding agents** (arXiv:2603.26233) [unverified]. — [2606.03135](https://arxiv.org/pdf/2606.03135), [2603.26233](https://arxiv.org/pdf/2603.26233)
- **LHAW** (Pu et al., 2026; arXiv:2602.10525 per a snippet, ID not checked) [unverified]. 285 underspecified variants over 4 information dimensions; models show widely divergent clarification strategies. **ClarifyBench** (Suri et al., 2026) [unverified; no arXiv ID found] covers multi-turn disambiguation in tool calling. **NoisyToolBench** (arXiv:2409.00557, v4 Apr 2026) [unverified]: Ask-when-Needed prompting. — [search source: AM-Bench refs](https://arxiv.org/pdf/2610.18090), [news summary](https://letsdatascience.com/news/llm-agents-learn-to-ask-under-unclear-instructions-0840af97)
- UnderSpecBench (arXiv:2607.02294) is a baseline paper named in the brief and was not re-checked.

### Inferences
- Evidence-based policy: ask when a goal or required argument is *missing*, or when an entity binding is ambiguous and the next action is dependent or irreversible. Guess or proceed when only context is missing, which mainly costs tokens. Constraint gaps are not fixed by asking, so they need guards (Q6).

### Gaps
- I found no 2026 study of clarification behavior specifically for models of 8B parameters or less.

## Q6. Harness-side guards for over-privileged and harmful actions without hurting task success

### Takeaway
Description-level privilege signals help modestly (up to -19.3 pp over-privilege; safe completion 18.8% → 51.1%) but are a complement to enforcement. December 2026 papers show the enforcement layer itself fails in two ways. Gates fail *open* on crashes and timeouts, with identical guards swinging ASR by 50-62.5 pp across harnesses. "Permitted" MCP calls also reach beyond the grant (10/10 runs). Deterministic audits can be microsecond-cheap.

### Cited Findings
- **Does Showing Agents the Privilege of Their Tools Reduce Over-Privileged Tool Selection?** (arXiv:2610.40975, 29 Oct 2026) [verified]. All 544 ToolPrivBench scenarios, 8 models (3 local, 5 API), 5 conditions including a neutral-metadata control. Privilege class plus cost in descriptions cut over-privileged selection by up to 19.3 pp (50% relative) on every measurably over-privileging model; neutral metadata did not. Alone, the signal mostly *delayed* escalation. With a least-privilege instruction it more often avoided escalation. Safe completion without a risk tool rose on 7 of 8 models, to 51.1% from an 18.8% baseline. The authors frame it as an add-on to enforcement. — [arXiv:2610.40975](https://arxiv.org/abs/2610.40975)
- **When Lower Privileges Suffice / ToolPrivBench** (arXiv:2606.20023, 18 Jun 2026, v2 7 Jul 2026) [verified]. Over-privileged selection is common and amplified by transient failures. Safety alignment does not transfer, and prompt-level controls are of limited use. It proposes privilege-aware post-training. 8 domains, 5 recurring risk patterns. — [arXiv:2606.20023](https://arxiv.org/abs/2606.20023)
- **When the Gate Fails: Failure Semantics and the Limits of Pre-Tool Mediation** (arXiv:2612.16477, 10 Dec 2026) [verified].
  - Pre-tool gates are software and can crash, time out or emit malformed verdicts. The paper models a gate's output as {Allow, Deny} ∪ ⊥, with failure semantics of open/closed × live/stalled.
  - Covers 6 primary harnesses (Claude Code, CodeBuddy, Codex CLI, Qwen Code, Pi, OpenCode) plus 2 held-out (Kilo CLI, Factory Droid), with 1,498 runs. Four core failure modes fail open 100% everywhere; four split 0%/100% by harness.
  - In 16 paired end-to-end tasks, identical guards swing ASR by 50-62.5 pp (McNemar p ≤ 0.0078).
  - Of 36,679 audited runs across 29 models, 0.85% were invalid; removing them reorders 10-14 of 21 models.
  - [arXiv:2612.16477](https://arxiv.org/abs/2612.16477)
- **OverReach: Permitted MCP Tool Calls That Reach Beyond the Grant** (arXiv:2612.04826, 3 Dec 2026, v3 9 Dec) [verified]. Tested LLM-written least-privilege policies behind ToolHive and agentgateway on 4 backends. Permitted Gitea reads exposed another user's private issue in 10/10 runs per gateway. A request rewrite plus placeholder filter stopped all above-existence leakage in 10/10 runs on the claim-bearing cells. — [arXiv:2612.04826](https://arxiv.org/abs/2612.04826)
- **Least-Privilege Auditing with Intent Graphs and Reasoning-Guided Escalation** (arXiv:2611.11305, 8 Nov 2026) [verified]. One LLM call per task builds an intent graph from the objective and the tool catalog. A deterministic per-call check takes a median 5.7 µs with no LLM. Reads of the user's own state bypass the check. Flagged write or outward calls go to a reasoning "guardian" that does not see tool outputs. The tested agent had no baseline attack success, so end-to-end validation is open. — [arXiv:2611.11305](https://arxiv.org/abs/2611.11305)
- **Task-Conditioned Least-Privilege Learning for Terminal and MCP Agents** (arXiv:2608.18351, Aug 2026) [unverified]. RL-learned restraint is an extra layer, not a replacement for gates and sandboxing. — [arXiv:2608.18351](https://arxiv.org/html/2608.18351)
- **FORTIS: Benchmarking Over-Privilege in Agent Skills** (arXiv:2605.09163, May 2026) [unverified]. — [arXiv:2605.09163](https://arxiv.org/pdf/2605.09163)
- **AEGIS** (arXiv:2603.12621) [unverified]. 1.2% false positives on 500 benign calls (see Q2). — [arXiv:2603.12621](https://arxiv.org/abs/2603.12621)
- **StateMirror** (arXiv:2610.32648) [verified]. A guard that *maintained* task resolution while cutting time by 15.8% and tokens by 11.8%. It is the clearest "guard without success cost" result, though for correctness rather than safety. — [arXiv:2610.32648](https://arxiv.org/abs/2610.32648)

### Inferences
- Layered design supported by the evidence:
  1. Privilege class in descriptions plus a least-privilege instruction (cheap, partial).
  2. A deterministic policy gate that is explicitly fail-closed on crash, timeout or malformed verdict. 2612.16477 shows defaults vary by harness.
  3. Response- and side-effect-level checks, because a permitted call can still over-reach (2612.04826).
  4. A rule that transient-failure retries must not auto-escalate privilege (2606.20023).
- Evidence on success cost is mixed. Privilege signals *raised* safe completion. Entity-aware deferral *lowered* completion. Deterministic state validation was neutral on resolution.

### Gaps
- I found no study that measures harmful-action reduction and benign task success together for small local models (8B parameters or less) under a harness guard.
