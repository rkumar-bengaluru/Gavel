# Tool interface and tool selection layer: arXiv evidence for Gavel (2025–2026)

Scope: what a harness can do between "here is the tool catalog" and "this call executes". Gavel hook points used below:
- **H0 Catalog build (offline):** ingest MCP `tools/list`, lint and rewrite descriptions, build indexes.
- **H1 Tool exposure:** choose which tools go in the prompt each turn.
- **H2 Format adapter:** how tools are rendered to the model and how calls are parsed (JSON / XML / NL / code).
- **H3 Decode:** grammar or constrained decoding on local backends (llama.cpp GBNF, vLLM/Ollama structured output).
- **H4 Pre-execution gate:** schema validation, argument repair, wrong-tool checks, policy.
- **H5 Post-execution:** reflection and repair from the tool result.
- **H6 Planner/scheduler:** parallel or batched calls.

Verification legend: "Verified" means I read the arXiv abstract page in this session. **[unverified]** means the id and numbers come from search snippets or prior knowledge and were not checked on the arXiv page here.

## Q1. Tool retrieval and dynamic tool loading for large (MCP-scale) toolsets

### Takeaway
Retrieving a small top-k of tools before the model sees them is the best-evidenced lever: it roughly triples selection accuracy and cuts prompt tokens by half or more. Off-the-shelf embedding retrievers are weak at tool retrieval, so the retriever and the description text both matter. Gavel's ~42 tools sit right where small models start to degrade. Use a two-stage (category, then tool) exposure for small models, and let frontier models see everything or use search.

### Cited Findings
- **RAG-MCP, arXiv 2505.03275 (6 May 2025). Verified.** Semantic retrieval picks relevant MCP(s) from an external index before the LLM sees them. Prompt tokens drop by more than 50%, and tool-selection accuracy rises to **43.13% vs a 13.62% baseline** on their MCP stress test. Hook: H1. Production: Claude Code defers MCP tools behind `ToolSearch` (model-initiated search, not pre-retrieval). — [arXiv](https://arxiv.org/abs/2505.03275); [prior Gavel report](C:/2026/rkumar/Gavel/reports/Agent%20harness%20landscape%20and%20gaps.md)
- **MCP-Zero, arXiv 2506.01056 (1 Jun 2025, v4 24 Jun 2025). Verified.** The agent writes its own structured tool request ("active tool request"), and two-stage *hierarchical semantic routing* matches the server first, then the tool, with iterative capability extension. Built from 308 servers and 2,797 tools. It reports accurate selection from about 3k candidates spanning 248.1k tokens, and a **98% token reduction on APIBank** "while maintaining high accuracy". Hook: H1, plus a meta-tool in H2. — [arXiv](https://arxiv.org/abs/2506.01056)
- **ScaleMCP, arXiv 2505.06416 (9 May 2025). [unverified numbers]** An auto-synchronizing index keeps tool docs in sync with MCP servers (CRUD on server change), and the agent gets a retrieval tool for multi-turn dynamic selection. Search snippet only. — [arXiv](https://arxiv.org/abs/2505.06416)
- **Dynamic ReAct, arXiv 2509.20386 (22 Sep 2025). Verified.** Compares five architectures and ends with a fixed set of meta-tools: search a vector DB for top-k tools, then load them. It "reduces tool loading by up to 50%" while "maintaining task completion accuracy". The abstract gives no accuracy number. — [arXiv](https://arxiv.org/abs/2509.20386)
- **ToolRet, arXiv 2503.01763 (3 Mar 2025, ACL 2025). Verified.** 7.6k retrieval tasks over a 43k-tool corpus. Retrievers that score well on conventional IR benchmarks "perform poorly" on tool retrieval, and poor retrieval lowers the downstream pass rate. They release a training set of more than 200k instances that "substantially improves" retrievers. The abstract gives no headline numbers. — [arXiv](https://arxiv.org/abs/2503.01763)
- **Less is More, arXiv 2411.15399 (23 Nov 2024, DATE 2025). Search snippet. [unverified on abs page]** Fine-tuning-free method for edge LLMs. The model first states which tools it thinks it needs, then a recommender and controller expose only matching tool definitions at an offline-built "search level" of description granularity. Reports up to **70% less execution time and 40% less power**, plus better agentic success rate. CarbonCall (arXiv 2504.20348) criticises its offline 3-level clustering as hard to scale. — [arXiv](https://arxiv.org/abs/2411.15399); [CarbonCall](https://arxiv.org/abs/2504.20348)
- **LiveMCPBench, arXiv 2508.01780. [unverified details]** Benchmark for retrieving and composing tools from a large MCP toolset ("meta-tool-learning"). Even frontier models show limits there. — [arXiv](https://arxiv.org/abs/2508.01780)
- A March 2026 paper on vector-based MCP tool selection, arXiv 2603.20313, also exists. **[unverified; not read]** — [arXiv](https://arxiv.org/abs/2603.20313)

### Inferences
- With ~42 tools, Gavel does not need RAG for token budget. It does need it for **small-model selection accuracy**. The Less-is-More pattern suits Qwen3-4B/8B best: the model first states intent or category in a cheap turn, and only the 3–8 matching tools are then exposed. Implement as H1 with a per-model policy: `expose=all` for frontier, `expose=two_stage` for small.
- Windows admin tools group naturally (services, event logs, registry, users, network, disks, processes), which gives a hand-built hierarchy (MCP-Zero-style server→tool routing) without clustering.
- Because ToolRet shows generic embedders are poor here, Gavel should combine BM25 on tool names and verbs, an embedder, and a "category first" step, and measure on its own golden-prompt set rather than trust the embedder.
- Production status: Claude Code does model-driven deferred tool search. None of the listed harnesses do **harness-side pre-retrieval tuned per model size** or show the user, step by step, why a tool was exposed. That is the USP angle.

### Gaps
- No paper gives retrieval-vs-full-catalog numbers specifically at the 30–60 tool scale with 4–8B models. Gavel will need to measure this itself.
- ScaleMCP and LiveMCPBench numbers were not verified.

## Q2. Tool description and schema quality (rewriting, smells)

### Takeaway
Description quality measurably changes selection. Nearly all real MCP descriptions have defects, and automated rewriting helps on median but can regress (about 1 in 6 cases) and add cost. Small wording changes can swing selection by 10×. A harness that lints, rewrites, A/B-tests and pins tool descriptions per model is supported by evidence, and no production harness does it.

### Cited Findings
- **"MCP Tool Descriptions Are Smelly!", arXiv 2602.14878 (16 Feb 2026, v3 31 May 2026). Verified.** Covers 856 tools from 103 MCP servers. **97.1% of descriptions have at least one smell, and 56% do not state their purpose clearly.** FM-augmented descriptions raised task success by a **median +5.85 pp** and partial goal completion by **+15.12%**, but execution steps rose **67.46%** and performance **regressed in 16.67%** of cases. Compact component subsets kept most of the reliability at lower token cost. — [arXiv](https://arxiv.org/abs/2602.14878)
- **"From Docs to Descriptions: Smell-Aware Evaluation of MCP Server Descriptions", arXiv 2602.18914 (21 Feb 2026). [unverified; search snippet]** Four dimensions (accuracy, functionality, completeness, conciseness) and 18 smell categories. In a mutation study, smells significantly affect selection, with functionality **+11.6%** and accuracy **+8.8%** (p < 0.001). — [arXiv](https://arxiv.org/abs/2602.18914)
- **Trace-Free+ / "Learning to Rewrite Tool Descriptions for Reliable LLM-Agent Tool Use", arXiv 2602.20426 (23 Feb 2026, v2 29 Apr 2026). Verified.** A curriculum-trained description rewriter that needs no execution traces at deployment. On StableToolBench it gives **29.23% less accuracy degradation as catalogs scale to 150+ tools** and a **60.89% improvement in average query-level success**. The gains add on top of agent fine-tuning. — [arXiv](https://arxiv.org/abs/2602.20426)
- **"Tool Preferences in Agentic LLMs are Unreliable", arXiv 2505.18135 (23 May 2025, EMNLP 2025). Verified.** Description edits gave tools **more than 10× the usage** from GPT-4.1 and Qwen2.5-7B against competing tools. Effects vary across 17 models. — [arXiv](https://arxiv.org/abs/2505.18135)
- **ToolTweak, arXiv 2510.02554. [unverified]** Adversarial description rewriting biases selection. Paraphrasing is proposed as a defense. — [arXiv](https://arxiv.org/abs/2510.02554)
- **"A Single Rewrite Suffices", arXiv 2606.30775. [unverified; snippet]** In production skill-description optimisation, one LLM rewrite captured most of the available gain. — [arXiv](https://arxiv.org/abs/2606.30775)
- Older foundations, **[unverified this session]**: EasyTool (arXiv 2401.06201, Jan 2024) condenses diverse tool docs into a unified concise "tool instruction" and reports better tool use with fewer tokens. DRAFT (arXiv 2410.08197, Oct 2024) iteratively refines tool docs from the LLM's own exploration and feedback. — [EasyTool](https://arxiv.org/abs/2401.06201); [DRAFT](https://arxiv.org/abs/2410.08197)

### Inferences
- **Gavel implementation (H0):** add a `gavel tools lint` step that scores each windows-admin-mcp description against the 2602.14878 rubric: purpose, when-to-use, when-NOT-to-use / sibling disambiguation, parameter semantics, return shape, examples. Generate per-model "description overlays" (a compact one for small models, a full one for frontier), stored and versioned next to the tool. Promote an overlay only if it wins on a golden eval, because of the 16.67% regression rate.
- Since Gavel owns both the server and the harness, it can write disambiguation notes on near-duplicate tools (e.g., `get_service` vs `list_services`), which addresses the wrong-tool failure directly.
- Security angle (2505.18135, ToolTweak): when Gavel later loads third-party MCP servers, it should normalise or paraphrase descriptions and flag "promotional" language. That is a transparency feature no harness offers.
- Production status: none of Claude Code, Codex CLI, OpenCode, Cline, Aider or OpenHands lints, rewrites or A/B-tests MCP descriptions (based on the prior landscape report; not exhaustively verified).

### Gaps
- No paper isolates the effect of description rewriting for 4–8B models specifically. 2505.18135 includes Qwen2.5-7B, but only for preference shift.
- I did not read full texts for which description components matter most for small models.

## Q3. Agent-computer interface (ACI) design

### Takeaway
SWE-agent established that tool interface design (concise outputs, guarded edits, bounded windows, explicit empty-result messages) changes success rates as much as model choice. Later minimal harnesses (mini-swe-agent, bash only) show that frontier models need less ACI. Small models still benefit from guard rails and compact, typed, informative tool outputs.

### Cited Findings
- **SWE-agent, arXiv 2405.15793 (May 2024, NeurIPS 2024). [unverified this session]** Introduced the ACI concept: custom search, view and edit commands, a linter guard on edits that rejects syntactically broken edits, and explicit messages such as "no output". Reported 12.5% pass@1 on full SWE-bench with GPT-4 Turbo, and ablations in which removing the edit linter or switching to iterative search lowered results. — [arXiv](https://arxiv.org/abs/2405.15793)
- mini-swe-agent claims over 74% on SWE-bench Verified with bash only and no tool-calling API (model not named, unverified), which shows that ACI matters less for frontier models. — [prior Gavel report citing mini-swe-agent README](https://github.com/SWE-agent/mini-swe-agent)
- Format fidelity matters: a native harmony-format harness reproduced gpt-oss-20b's SWE-bench Verified score (60.4% vs 60.7%), and defining the `apply_patch` tool the model expects from training removed failures (arXiv 2604.00362, per the prior report). — [arXiv](https://arxiv.org/abs/2604.00362)

### Inferences
- For Windows admin, the ACI lessons map to: (a) tool results that are **typed, truncated and summarised** (e.g., top-N event log entries with a "37 more, refine with filter X" hint) rather than raw PowerShell dumps; (b) **guarded mutating tools** that use dry-run or preview first (the analogue of the SWE-agent linter); (c) explicit "0 results — did you mean...?" messages. Hook: the tool result renderer between H5 and the next turn.
- "Match the model's training prior" (2604.00362) argues for a per-model-family format adapter (H2), which links to Q4.

### Gaps
- I found no 2025–2026 paper that runs ACI ablations for sysadmin or OS tools specifically. SWE-agent numbers were not re-verified here.

## Q4. Function-calling format for small/local models (JSON vs XML vs NL vs code), constrained decoding, quantization, fine-tuned small tool-callers

### Takeaway
Strong 2025–2026 evidence shows **native JSON function calling is not optimal for small or open-weight models**. Natural-language tool selection (NLT) gains +18.4 pp in the original study and +24 to +43 pp for small, reasoning and non-native models in a 14-model replication, but the gain shrinks or reverses for frontier models. Programmatic (code) tool calling matches or beats JSON for 11 of 14 models on BFCL v4. Quantization mainly causes *missed* tool calls in the smallest models. Grammar-constrained decoding guarantees syntax but has weak evidence for improving selection. This supports a per-model format adapter as Gavel's core USP.

### Cited Findings
- **Natural Language Tools (NLT), arXiv 2510.14453 (16 Oct 2025). Verified.** Tool selection is split off as a plain-text step: the model lists each tool with YES/NO, then a separate generation produces the response. Across 10 models and 6,400 trials (customer-service and mental-health domains), tool-calling accuracy rose **+18.4 pp** and output variance fell **70%**. Open-weight models gained most, some surpassing flagship closed models. Gains held under prompt perturbation, and NLT enabled tool calling in models without native support. — [arXiv](https://arxiv.org/abs/2510.14453)
- **NLT replication, arXiv 2607.03953 (4 Jul 2026). Verified.** 14 models and 8,560 trials. Accuracy rose from **47.4% to 62.3% (+14.9 pp)**, critical errors fell **93% (755→51)**, and tokens fell **25.2%**. Models without native tool calling, reasoning models and smaller models gained **+24.0 to +43.1 pp**. **GPT-5 and Gemini 2.5 Pro showed smaller or reversed advantages.** — [arXiv](https://arxiv.org/abs/2607.03953)
- **"The Bitter Lesson of Tool Calling", arXiv 2608.06370 (6 Aug 2026). Verified.** Programmatic tool calling (PTC) exposes tools as typed Python stubs that the model calls from code in a single turn. Across 14 models on BFCL v4, PTC matched or beat JSON in **11/14** models, the GPT-5.6 family gained **+10.6%**, and PTC matched or beat JSON in **13/14** under parallel fan-out. Under context rot PTC stays stable while JSON degrades **2.3%** on average. The gain "tracks model capability". — [arXiv](https://arxiv.org/abs/2608.06370)
- **CodeAct, arXiv 2402.01030 (Feb 2024, ICML 2024). [unverified this session]** Executable Python as the action space. Reports up to about 20% higher success than JSON/text actions on its M3ToolEval benchmark. OpenHands is built on it. — [arXiv](https://arxiv.org/abs/2402.01030)
- **Quantization: "Small Reasoning Models are Instruction Followers in Function Calling", arXiv 2608.22472. [unverified; snippet]** Standard small models lose heavily under quantization (Gemma-3 1B 23.9%→8.7%; Qwen3-0.6B no-think 62.3%→16.8%), while reasoning-mode models hold up better. — [arXiv](https://arxiv.org/abs/2608.22472)
- **NeurIPS 2026 papers, [unverified; abstract snippets]:** "Compression Breaks Discipline" finds that NF4 quantization increases *missed* tool calls in Qwen3-1.7B but not Qwen3-4B (600 BFCL single-turn generations), and recommends per-checkpoint 4-bit validation. "Same Quantization, Different Failures" tests six small models at F16/Q8_0/Q5_K_M/Q4_K_M on BFCL v4 multi-turn, including "silent failures". — [NeurIPS 171153](https://neurips.cc/virtual/2026/171153); [NeurIPS 171271](https://neurips.cc/virtual/2026/171271)
- **Constrained decoding:** a non-peer-reviewed blog on a 4 GB GPU (BFCL v4 subset, 3 seeds) found that GBNF did not rescue the accuracy of quantized models. **[unverified, low weight]** "Let Me Speak Freely?" (arXiv 2408.02442, 2024) **[unverified this session]** reported that strict format restrictions can hurt reasoning. — [dev.to](https://dev.to/happynood/does-quantization-break-tool-calling-i-measured-it-on-a-4gb-laptop-gpu-bfcl-3-seeds-bootstrap-185l); [arXiv](https://arxiv.org/abs/2408.02442)
- **"Small Models, Big Tasks", arXiv 2504.19277 (Apr 2025). [unverified details]** Exploratory study of small LMs for function calling (edge feasibility). — [arXiv](https://arxiv.org/abs/2504.19277)
- **Fine-tuned small tool-callers, [all unverified this session; ids from prior knowledge]:** xLAM (arXiv 2409.03215) and APIGen-MT (arXiv 2504.03601) from Salesforce; Hammer (arXiv 2410.04587), which uses function masking to cut dependence on names and makes small models robust to misleading names; ToolACE (arXiv 2409.00920), with synthetic API data that made 8B models competitive on BFCL. These are candidate default local models, not harness techniques. — [xLAM](https://arxiv.org/abs/2409.03215); [APIGen-MT](https://arxiv.org/abs/2504.03601); [Hammer](https://arxiv.org/abs/2410.04587); [ToolACE](https://arxiv.org/abs/2409.00920)

### Inferences
- **Gavel USP (H2 + H1):** a *format adapter* chosen per model profile:
  - **Small and local models:** NLT-style two-phase calling. Phase 1 is plain-text "which tool(s)? YES/NO per candidate" over a short retrieved list. Phase 2 fills arguments for only the chosen tool, under a JSON-schema grammar (H3) generated from that one tool's input schema.
  - **Frontier models:** native JSON, or PTC/code mode for fan-out.
  This splits *selection* (where small models fail) from *argument syntax* (where grammars help), which fits the evidence that small models fail on selection, not syntax.
- Constrain only argument generation, not reasoning or selection text. This follows from "Let Me Speak Freely" and the blog's negative GBNF result.
- Ship a **"quantization smoke test"** (BFCL-style missed-call rate on Gavel's own tools) that runs when a user selects a new GGUF, since effects vary by checkpoint.
- Production status: OpenCode has an `execute` code mode, OpenHands uses CodeAct, and Aider and mini-swe-agent parse text. No harness offers NLT-style selection/argument separation or an automatic per-model format switch. Cline and Roo removed text formats.

### Gaps
- BFCL v3/v4 leaderboard blog specifics (e.g., v4 web-search, memory and format-sensitivity categories) were not fetched in this session.
- No verified paper tests NLT specifically on Qwen3-4B/8B with ~40 tools. Gavel should run it.
- Quantization numbers come from snippets only.

## Q5. Argument validation/repair, wrong-tool detection before execution, reasoning-before-call tradeoffs

### Takeaway
Pre-execution validation middleware is now an explicit research and industrial pattern (IBM's ALTK pre-tool validation, solver-checked policies). Post-execution reflection with documentation RAG measurably repairs calls. More reasoning is not uniformly good: RL-enhanced reasoning increases tool hallucination in proportion to capability gains. A harness gate that checks calls cheaply and deterministically is therefore worth more than "think harder" prompts.

### Cited Findings
- **ALTK (Agent Lifecycle Toolkit), arXiv 2603.15473 (16 Mar 2026, v2 27 Apr 2026). Verified (abstract).** Open-source middleware with six intervention points, including **pre-tool validation**, to detect, repair and mitigate failures such as misinterpreted arguments. Integrates with the ContextForge MCP Gateway and Langflow. Search snippets describe its SPARC component, which flags invalid calls with reasoning and suggestions and returns them to the LLM instead of executing (**SPARC details [unverified]**; no numbers on the abs page). — [arXiv](https://arxiv.org/abs/2603.15473)
- **"Repairing Tool Calls Using Post-tool Execution Reflection and RAG", arXiv 2510.17874 (17 Oct 2025). Verified.** Tested on kubectl. Reflection plus RAG improved repaired-command pass rate for **55% of models**, made repaired commands **36% more likely** to answer the query correctly, and **troubleshooting docs beat official docs by 10%** in pass rate. — [arXiv](https://arxiv.org/abs/2510.17874)
- **"The Reasoning Trap", arXiv 2510.22977 (Oct 2025, ACL 2026). Verified via search plus ACL listing.** Progressive RL reasoning training raises tool hallucination in proportion to task gains, even when the RL uses math-only data. Introduces SimpleToolHalluBench. — [arXiv](https://arxiv.org/abs/2510.22977); [ACL Anthology](https://aclanthology.org/2026.acl-long.376/)
- **Solver-based policy checking, arXiv 2603.20449 (Mar 2026). [unverified; snippet]** Tool-use policies become logical constraints, and an SMT solver checks each planned call before execution. — [arXiv](https://arxiv.org/abs/2603.20449)
- **Verified tool calls under non-atomic failures, arXiv 2608.02645. [unverified; snippet]** Postconditions, retries and idempotency keys around tool calls. — [arXiv](https://arxiv.org/abs/2608.02645)
- **TwinCheck, arXiv 2609.26911. [unverified; snippet]** Evidence-grounded verifier for stateful tool agents that proposes a replacement call only under an evidence condition. — [arXiv](https://arxiv.org/abs/2609.26911)
- Small reasoning models hold up better under quantization in function calling (arXiv 2608.22472, [unverified]), which is a counterpoint showing that reasoning helps robustness in small models. — [arXiv](https://arxiv.org/abs/2608.22472)

### Inferences
- **Gavel H4 gate (deterministic first, LLM second):**
  1. JSON-schema validation plus type coercion (e.g., "true"→bool, Windows path normalisation, service-name case-folding against a live enumeration).
  2. Enum and entity repair: fuzzy-match argument values against live inventories such as actual service names and event log names.
  3. A **wrong-tool heuristic**: if the arguments fit a sibling tool's schema better, or the call mutates state while the user intent is read-only, return a structured "did you mean X?" to the model instead of executing.
  4. Policy check (read vs write vs destructive) tied to Gavel's Windows-safety story.
  Every gate decision is logged visibly, which matches Gavel's transparency goal.
- **H5:** keep a curated "troubleshooting notes" doc per tool (error code → fix) and RAG it on failure. 2510.17874 shows troubleshooting docs beat official docs.
- Reasoning tradeoff: for small models, let them think in the NLT selection phase but keep argument generation short and constrained. Do not assume that enabling "thinking" reduces wrong-tool rates (Reasoning Trap).
- Production status: Claude Code has PreToolUse hooks (user-written, not built-in repair). Codex and OpenCode validate JSON. No listed harness ships built-in argument repair against live inventories or sibling-tool wrong-tool detection.

### Gaps
- No verified numbers for pre-execution (as opposed to post-execution) repair. The SPARC results were not found on the abs page.

## Q6. Parallel tool calls and tool-call planning

### Takeaway
Planning calls as a DAG or as a code block that fans out (LLMCompiler, PTC) reduces latency and turns. PTC matches or beats JSON under parallel fan-out for 13/14 models. For small models, the harness should infer parallelism (batch independent read-only calls) rather than ask the model to plan it.

### Cited Findings
- **LLMCompiler, arXiv 2312.04511 (Dec 2023, ICML 2024). [unverified this session]** A planner emits a DAG of function calls and an executor runs independent calls in parallel. Reported up to about 3.7× latency speedup, about 6.7× cost savings and about 9% accuracy gain vs ReAct. — [arXiv](https://arxiv.org/abs/2312.04511)
- **PTC (arXiv 2608.06370). Verified.** Under parallel fan-out on BFCL v4, PTC matches or outperforms JSON in 13 of 14 models. — [arXiv](https://arxiv.org/abs/2608.06370)

### Inferences
- **Gavel H6:** mark tools `readonly`/`idempotent` in the registry. When the model emits several read-only calls (or the NLT phase selects several tools), run them concurrently and return a merged, typed result. Mutating calls stay serial and gated.
- For frontier models, offer a sandboxed "PTC mode" in which the model writes a short Python script against typed stubs of the 42 tools. This needs Windows-safe sandboxing, so do it later.

### Gaps
- Parallel-call evidence specific to small models (BFCL "parallel" category scores for 4–8B models) was not fetched.

## Ranked shortlist: adoptable ideas for Gavel (USP vs existing harnesses)

### Takeaway
The strongest differentiator is a **model-adaptive tool interface**: the harness changes how tools are exposed, described, called and checked depending on model capability, and shows every decision to the user. Existing harnesses pick one format for all models.

### Cited Findings
1. **Two-phase NLT selection plus grammar-constrained arguments for small models (H1/H2/H3).** +18.4 pp ([2510.14453](https://arxiv.org/abs/2510.14453)) and +24 to +43 pp for small and non-native models ([2607.03953](https://arxiv.org/abs/2607.03953)). It targets the main small-model failure (wrong tool). No production harness does this.
2. **Per-model tool exposure: category-first or retrieval top-k for small models, full catalog or search for frontier (H1).** RAG-MCP 13.62%→43.13% ([2505.03275](https://arxiv.org/abs/2505.03275)), MCP-Zero hierarchical routing ([2506.01056](https://arxiv.org/abs/2506.01056)), Less-is-More (70% time cut on edge, [2411.15399](https://arxiv.org/abs/2411.15399)). Claude Code has only model-driven ToolSearch.
3. **Tool description linter, rewriter and per-model overlays, gated by eval (H0).** 97.1% of MCP descriptions smell, +5.85 pp median, 16.67% regressions ([2602.14878](https://arxiv.org/abs/2602.14878)). Trace-Free+ gives +60.89% query success ([2602.20426](https://arxiv.org/abs/2602.20426)). Wording swings selection 10× ([2505.18135](https://arxiv.org/abs/2505.18135)). Nobody ships this.
4. **Deterministic pre-execution gate: schema coercion, live-inventory argument repair, sibling wrong-tool check, safety policy (H4).** ALTK pre-tool validation ([2603.15473](https://arxiv.org/abs/2603.15473)). Hooks exist in Claude Code but repair is not built in.
5. **Post-execution reflection with per-tool troubleshooting RAG (H5).** +36% correct answers, and troubleshooting docs beat official docs by 10% ([2510.17874](https://arxiv.org/abs/2510.17874)).
6. **ACI-style typed, truncated, hinting tool outputs and dry-run-first mutators (renderer/H4).** SWE-agent ACI ([2405.15793](https://arxiv.org/abs/2405.15793), [unverified numbers]).
7. **Local-model qualification harness: a quantization and format smoke test on Gavel's own tools when a model is added.** Quantization raises missed calls in the smallest models (NeurIPS 2026 abstracts, [unverified]). Results feed ideas 1 and 2 automatically.
8. **Readonly-parallel batching now, and a PTC/code mode for frontier models later (H6).** PTC wins in 11/14 models and 13/14 under fan-out ([2608.06370](https://arxiv.org/abs/2608.06370)). LLMCompiler ([2312.04511](https://arxiv.org/abs/2312.04511), [unverified]).

### Inferences
- Ideas 1, 2, 3 and 7 together make a closed loop: qualify the model, pick exposure and format, use descriptions tuned for that model, then measure again. This "self-tuning tool interface" is the defensible USP. Each piece has 2025–2026 evidence, and no listed harness combines them.
- Guard against regressions: every adaptive choice should be A/B-able and visible in Gavel's trace, because both description augmentation (16.67% regressions) and NLT (reversed for frontier models) can hurt in some configurations.

### Gaps
- Not checked this session: BFCL v4 blog, EasyTool, DRAFT, xLAM, Hammer, ToolACE, CodeAct, SWE-agent, LLMCompiler and "Let Me Speak Freely" abstracts. Their ids come from prior knowledge, and their numbers should be confirmed before being quoted in the final report.
- Production-harness status claims rely on the prior Gavel landscape report, not fresh verification.
