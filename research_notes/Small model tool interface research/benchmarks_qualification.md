# Benchmarks and evaluation methods for tool use by small open-weight models (14B or smaller): state at 2026-12-14, and how a harness should qualify a new model

Scope note: research run on 2026-12-14 with about 15 search and fetch calls. Most arXiv papers were read at abstract level only. Numbers that came only from search-engine snippets, without reading the page, are marked [unverified]. The dates given are arXiv v1 submission dates unless stated otherwise.

## Q1. Which benchmarks and papers (Oct–Dec 2026 first, then key 2026 work) matter for qualifying a small local model for agentic Windows admin or coding tool use?

### Takeaway
The standing single-call and multi-turn yardstick is still BFCL v4. Its leaderboard was last updated 2026-04-12, and I found no Oct–Dec 2026 refresh. The most relevant late-2026 work is not a new leaderboard. It is a cluster of papers on harnesses, faults and variance:
- Mingbird (2610.02001)
- Harness Leverage Across Model Size (2611.21407)
- Compact MoE coding harnesses (2611.38385)
- MCP faults (2610.32555)
- Agents Are Systems (2610.01618)

All of them say to qualify the (model, harness) pair, not the model alone.

### Cited Findings

**Leaderboards and benchmarks**
- **BFCL v4 (Gorilla, Berkeley).**
  - Shows "Last Updated: 2026-04-12".
  - Models were evaluated at commit f7cf735 with the PyPI package bfcl-eval==2025.12.17.
  - Overall accuracy is the unweighted mean of the sub-categories.
  - FC means native tool calling. "Prompt" means text-generation workaround.
  - Format-sensitivity tests apply only to Prompt-mode models.
  - v4 adds "holistic agentic evaluation", which covers the web search and memory categories.
  - Sources: [BFCL leaderboard](https://gorilla.cs.berkeley.edu/leaderboard.html), [data_overall.csv](https://gorilla.cs.berkeley.edu/data_overall.csv)
- **MCPMark (arXiv 2509.24002, Sep 2025; ICLR 2026).** Best was gpt-5-medium at about 52.6% pass@1. The best open-weight model was qwen3-coder-plus at about 24.8%. The same paper reports qwen3-coder-plus at about 26% on LiveMCPBench [figures from search snippets; unverified]. Sources: [arXiv](https://arxiv.org/pdf/2509.24002), [ICLR 2026](https://proceedings.iclr.cc/paper_files/paper/2026/file/8138d211ce8790fdfbeeeb9781838a37-Paper-Conference.pdf)
- **MCP-Bench (arXiv 2508.20453, Aug 2025).**
  - Llama-3.1-8B-Instruct scored 0.428 overall.
  - It had near-perfect valid tool names and schema compliance, but dependency awareness was only 0.221 and parallelism 0.141.
  - The top entries were gpt-5, o3 and gpt-oss-120b.
  - Qwen3-8B was not evaluated.
  - [Figures from search snippet; unverified.] [arXiv](https://arxiv.org/pdf/2508.20453)
- **LiveMCP-101 (arXiv 2508.15760, Aug 2025).** The best open model was Qwen3-235B-A22B at a 22.77% task success rate, far behind GPT-5 [snippet; unverified]. [arXiv](https://arxiv.org/pdf/2508.15760)
- **Other 2026 MCP benchmarks found, results not read:**
  - MCP-Atlas (arXiv 2602.00933, Feb 2026): real MCP servers plus distractor tools. [arXiv](https://arxiv.org/pdf/2602.00933)
  - DynamicMCPBench (arXiv 2607.20531, Jul 2026): trace-grounded and effect-scored, over live MCP servers. [arXiv](https://arxiv.org/pdf/2607.20531)
- **AgentFloor (arXiv 2605.00334, 1 May 2026).**
  - Deterministic 30-task benchmark arranged as a 6-tier ladder: instruction following, then tool use, multi-step coordination and long-horizon planning under persistent constraints.
  - Tested 16 open-weight models from 0.27B to 32B, plus GPT-5, over 16,542 scored runs.
  - The best open-weight model matches GPT-5 in aggregate.
  - Small and mid-sized models are "sufficient for much of the short-horizon, structured tool use".
  - The gap shows up in long-horizon planning, where neither side is reliable.
  - Interventions that help are model-specific.
  - [arXiv](https://arxiv.org/abs/2605.00334)
- **Sub-2B CPU benchmark for MCP-style calling (arXiv 2609.07370, 7 Sep 2026).**
  - 100 prompts covering weather, search, calculation, email and task creation, with greedy and sampled decoding.
  - Results (greedy / sampled): Qwen2.5-1.5B 75% / 79%; Qwen2.5-0.5B 72% / 32%. Phi-1.5 scored 0%. Pythia-1.4B and TinyLlama were at most 7%.
  - Only 5 of 1,000 raw responses parsed directly as JSON. The scores depend on a recovery parser that strips fences and extracts braces.
  - [arXiv](https://arxiv.org/abs/2609.07370)
- **ToolRobustBench (arXiv 2608.23635, 23 Aug 2026).**
  - Stage-wise perturbation over 7 models (not named in the abstract).
  - Failures are attributed to tool selection, schema grounding, argument binding, tool-output/runtime handling, or end-to-end success.
  - Perturbing tool outputs or observations is "the dominant bottleneck".
  - [arXiv](https://arxiv.org/abs/2608.23635)

**Late-2026 work most relevant to a Windows-admin or coding harness**
- **Tool-Calling LLM Agents Under Realistic MCP Faults (arXiv 2610.32555, 23 Oct 2026).**
  - The fault model is mined from 57,240 issue and PR threads across 1,774 open-source MCP repos.
  - Tested gpt-oss-20B and gpt-oss-120B on three stacks: a custom plan-and-execute stack, the OpenAI Agents SDK, and LangChain.
  - Under the permanent-heavy fault profile, task score fell 60%, from 8.08 to 3.23 out of 10.
  - 120B kept no larger share of its score than 20B (p = 0.96). Its completion rate went from 95.6% to 91.1% (diff 4.4 pts, 95% CI [-0.2, 9.3]).
  - The agent stacks differed in fault absorption, so framework error handling matters more than scale.
  - [arXiv](https://arxiv.org/abs/2610.32555)
- **Mingbird (arXiv 2610.02001, 1 Oct 2026, v2 17 Nov 2026), Wang and Huang.** Local-first harness for 1–9B models on a consumer GPU. Details under Q3 and Q5. [arXiv](https://arxiv.org/abs/2610.02001)
- **Harness Leverage Across Model Size (arXiv 2611.21407, 16 Nov 2026).** Five harnesses across 0.75B–4.7B. Details under Q3 and Q5. [arXiv](https://arxiv.org/abs/2611.21407)
- **What Compact MoE Models Reveal About Coding Harnesses (arXiv 2611.38385, 28 Nov 2026).** Details under Q5. [arXiv](https://arxiv.org/abs/2611.38385)
- **Agents Are Systems, Not Models (arXiv 2610.01618, 1 Oct 2026, v2 1 Dec 2026).** Details under Q4. [arXiv](https://arxiv.org/abs/2610.01618)
- **Identical Runs, Different Results (arXiv 2609.33812, 27 Sep 2026).** Details under Q4. [arXiv](https://arxiv.org/abs/2609.33812)

**Not found in this pass**
- I did not find 2026 results for tau2-bench updates, ToolSandbox, NESTFUL or ACEBench.

### Inferences
- No benchmark directly targets Windows admin (PowerShell, registry, services) for small models. The closest proxies are:
  - BFCL multi-turn, for stateful API calls;
  - the MCP benchmarks (MCPMark, MCP-Atlas, DynamicMCPBench), for real-server tool use;
  - the MCP-faults paper, for robustness to tool errors.
- Qualifying a model for Gavel therefore probably needs an in-house golden set, with public benchmarks only as a coarse pre-filter.
- The trend in late 2026 is away from "which model wins on a leaderboard" and toward measuring a model inside its harness, under faults, with repeated runs.

### Gaps
- I could not confirm whether BFCL was updated after 2026-04-12. The newer Qwen3.5/3.6 small models and Gemma 4 dense small models do not appear in the CSV I fetched.
- I found no 2026 papers with results for tau2-bench, ToolSandbox, NESTFUL or ACEBench on small models.
- The MCPMark and LiveMCPBench figures I found are for large models only. Small-model rows were not retrieved.

## Q2. Where do qwen3:8b and similar models of 14B or smaller stand on tool calling, and what dominates their failures?

### Takeaway
- On BFCL v4, Qwen3-8B (FC) scores 42.57% overall and ranks 39th. That is about 35 points below the leader, Claude-Opus-4.5 at 77.47%.
- Specialised 8B tool models (xLAM-2-8b-fc-r) beat it on multi-turn: 70.0% vs 41.75%. They collapse on web search and memory.
- Small models rarely fail on tool names or schema when they use native FC. They fail on argument binding, multi-step dependencies or planning, recovering from tool output, and (in prompt mode) raw output format.

### Cited Findings

**BFCL v4 snapshot (CSV fetched 2026-12-14, page dated 2026-04-12)**

Source: [BFCL data_overall.csv](https://gorilla.cs.berkeley.edu/data_overall.csv). "Fmt" is the format-sensitivity max delta, which BFCL reports only for Prompt-mode models.

| # | Model | Overall | Multi-turn | Web search | Memory | Fmt |
|---|---|---|---|---|---|---|
| 1 | Claude-Opus-4-5 (FC) | 77.47 | 68.38 | 84.50 | 73.76 | n/a |
| 3 | Gemini-3-Pro-Preview (Prompt) | 72.51 | 60.75 | — | — | 8.5 |
| 25 | Nanbeige4-3B-Thinking-2511 (FC) | 51.40 | 51.12 | 21.50 | 36.77 | n/a |
| 34 | xLAM-2-8b-fc-r (FC) | 46.68 | 70.00 | 6.50 | 13.98 | n/a |
| 36 | BitAgent-Bounty-8B | 46.23 | 62.38 | 0.00 | 1.51 | n/a |
| 39 | Qwen3-8B (FC) | 42.57 | 41.75 | 12.00 | 14.62 | n/a |
| 40 | ToolACE-2-8B (FC) | 42.44 | 38.38 | — | — | 81.5 |
| 42 | xLAM-2-3b-fc-r (FC) | 41.22 | 58.38 | — | — | n/a |
| 43 | Qwen3-14B (FC) | 41.03 | 34.75 | — | — | n/a |
| 44 | Qwen3-8B (Prompt) | 40.43 | 33.38 | — | — | 16.5 |
| 47 | Qwen3-14B (Prompt) | 37.77 | 26.13 | — | — | 14.0 |
| 54 | Qwen3-4B-Instruct-2507 (FC) | 35.68 | 22.12 | — | — | n/a |
| — | Qwen3-4B-Instruct-2507 (Prompt) | 35.52 | — | — | — | 18.0 |
| 64 | Hammer2.1-7b (FC) | 31.67 | — | — | — | n/a |
| 66 | Gemma-3-12b-it (Prompt) | 30.43 | 5.75 | — | — | 67.5 |
| 70 | Phi-4 (Prompt) | 28.79 | 3.88 | — | — | 81.5 |
| 71 | Qwen3-1.7B (FC) | 28.41 | — | — | — | n/a |
| 81 | Granite-3.1-8B-Instruct (FC) | 27.10 | 7.50 | — | — | n/a |
| 83 | Granite-3.2-8B-Instruct (FC) | 26.87 | — | — | — | n/a |
| 85 | Llama-3.1-8B-Instruct (Prompt) | 25.83 | 11.12 | — | — | 74.5 |
| 101 | Gemma-3-4b-it (Prompt) | 19.62 | — | — | — | 69.5 |
| 103 | Granite-4.0-350m (FC) | 18.98 | — | — | — | n/a |
| 105 | Ministral-8B-Instruct-2410 (FC) | 11.10 | 0.00 | — | — | n/a |

- In this snapshot Qwen3-14B (FC) ranks below Qwen3-8B (FC), driven by multi-turn: 34.75 vs 41.75. [BFCL CSV](https://gorilla.cs.berkeley.edu/data_overall.csv)

**Qwen3-8B on other benchmarks** [all from search snippets; unverified]
- **ToolMind report (arXiv 2511.15718, Nov 2025):** BFCL-v4 overall 42.21; tau2-bench average 34.64 (telecom 28.07). [arXiv](https://arxiv.org/html/2511.15718v2)
- **Enterprise agentic benchmark (arXiv 2511.08042):** tau2 telecom 25% (Qwen3 8B) vs 28% (thinking variant). [arXiv](https://arxiv.org/pdf/2511.08042)
- **Klear-AgentForge (arXiv 2511.05951):** tau-bench retail 45.2 and airline 25.0 in thinking mode, vs 35.7 and 12.0 in non-thinking mode. Thinking mode matters for Qwen3-8B. [arXiv](https://arxiv.org/pdf/2511.05951)
- **Fission-GRPO (arXiv 2601.15625, Jan 2026):** a post-trained Qwen3-8B reaches 46.75% on BFCL multi-turn. [arXiv](https://arxiv.org/pdf/2601.15625)

**Failure-mode evidence**
- **Native FC is reliable on names and schema; planning is not.** In MCP-Bench, Llama-3.1-8B had near-perfect valid tool names and schema compliance but weak dependency awareness (0.221) and parallelism (0.141) [snippet; unverified]. [arXiv 2508.20453](https://arxiv.org/pdf/2508.20453)
- **Arguments and names dominate in synthesis work.** A survey of 27 papers (arXiv 2607.05775, Jul 2026) reports that tool-calling errors are "disproportionately concentrated in parameter specification and function naming" [snippet; unverified]. [arXiv](https://arxiv.org/pdf/2607.05775v1)
- **ToolRobustBench (2608.23635).**
  - A search snippet said wrong arguments were the most common primary error, followed by tool misselection and runtime failure, with no-calls and schema-format violations rare [unverified].
  - The abstract itself only says that tool-output perturbation is the dominant bottleneck, with no percentages.
  - [arXiv](https://arxiv.org/abs/2608.23635)
- **Hallucinated tool names.** PA-Tool (arXiv 2510.07248, Oct 2025, v3 Apr 2026, ACL 2026 Main) says SLMs hallucinate plausible tool names that are not in the schema ("schema misalignment"). Renaming tools to names familiar from pretraining gives up to +17% accuracy and -80% schema-misalignment errors on MetaTool and RoTBench. [arXiv](https://arxiv.org/abs/2510.07248)
- **Parse failure dominates without native FC at sub-2B.** Only 5 of 1,000 raw outputs were valid JSON. [arXiv 2609.07370](https://arxiv.org/abs/2609.07370)
- **Agentic failure modes at 1–9B (Mingbird abstract).** Small models stop with files missing, repeat one action until the budget runs out, and claim success without checking. [arXiv 2610.02001](https://arxiv.org/abs/2610.02001)
- **Ladder results (2611.21407).**
  - 127 of 357 usable cells produced none of their declared artifacts, and 85 of those exited normally. A scorer that reads exit status would wrongly credit them.
  - Removing a single repeat-blocking rule cost 0.411 at 0.75B and left 8 of 18 tasks with no artifact.
  - [arXiv](https://arxiv.org/abs/2611.21407)

### Inferences
- **qwen3:8b in Ollama (a quantized Qwen3-8B) is a mid-pack small model.**
  - It is the best general-purpose Qwen3 dense model of 14B or smaller on BFCL v4.
  - It trails fine-tuned 3–8B tool specialists on multi-turn.
  - It trails Nanbeige4-3B-Thinking overall.
- **Expected failure mix in a harness using native FC (from the evidence above):**
  - most common: bad or missing arguments, plus loops and premature success claims in multi-step work;
  - less common: wrong tool choice;
  - rare: parse failure.
- **Expected failure mix in prompt mode:** parse and format failures rise, and the format-sensitivity deltas are large.
- The effect of Ollama quantization on these numbers is unmeasured here, and BFCL used full-precision weights.

### Gaps
- I found no published breakdown with exact percentages (wrong tool / bad args / missed call / parse) for Qwen3-8B specifically. The full papers for ToolRobustBench and AgentFloor may contain it.
- There are no MCPMark or MCP-Bench numbers for Qwen3-8B.
- I found no data on quantization (Q4_K_M) versus BF16 effects on tool-calling accuracy.

## Q3. Do harness or interface changes give bigger gains for small models than for frontier models?

### Takeaway
- The evidence is suggestive but not settled.
- Small models are far more sensitive to prompt or format variation. On BFCL the format-sensitivity max delta is 67.5–81.5 points for Gemma-3-12B, Phi-4, Llama-3.1-8B and ToolACE-2-8B, against 8.5 for Gemini-3-Pro.
- Harness-level mechanisms produce large absolute gains for 1–9B models: up to about 0.48 on artifact score.
- The only study that tests the size trend directly (2611.21407) says it is unresolved.
- Frontier models also show large scaffold gaps (reported 34–48 points [unverified]). Harness sensitivity is therefore not unique to small models.

### Cited Findings
- **BFCL format sensitivity (max accuracy delta across prompt formats, Prompt mode):**

  | Model | Max delta (pts) |
  |---|---|
  | Phi-4 | 81.5 |
  | ToolACE-2-8B | 81.5 |
  | CoALM-8B | 79.0 |
  | Llama-3.1-8B | 74.5 |
  | Gemma-3-4b | 69.5 |
  | MiniCPM3-4B | 68.0 |
  | Gemma-3-12b | 67.5 |
  | Qwen3-0.6B | 60.5 |
  | Qwen3-4B-2507 | 18.0 |
  | Qwen3-8B | 16.5 |
  | Qwen3-14B | 14.0 |
  | Gemini-3-Pro-Preview | 8.5 |

  The metric's exact definition was not read on the page; "max delta" presumably means the best-minus-worst format. [BFCL CSV](https://gorilla.cs.berkeley.edu/data_overall.csv)
- **Native FC vs prompt mode, same model (BFCL overall):**
  - Qwen3-8B: 42.57 vs 40.43 (+2.1). Multi-turn: 41.75 vs 33.38 (+8.4).
  - Qwen3-14B: 41.03 vs 37.77 (+3.3). Multi-turn: 34.75 vs 26.13 (+8.6).
  - Qwen3-4B-2507: 35.68 vs 35.52 (+0.2).
  - Qwen3-0.6B: 23.93 vs 22.38 (+1.6).
  - Source: [BFCL CSV](https://gorilla.cs.berkeley.edu/data_overall.csv)
- **Mingbird (2610.02001), 1–9B tier:**
  - On a 288-cell matrix: Mingbird 0.886 vs three open scaffolds at 0.631, 0.479 and 0.405, a spread of up to 0.48 for the same models.
  - Ranks first or tied first on all three tau2-bench domains.
  - Disabling five of six completion checks costs 0.152 (95% CI [+0.064, +0.246], Holm p = 0.014).
  - The abstract cites Starace: within-model scaffold effects of up to 28 points on GAIA (3 scaffolds × 5 models) [from search snippet; unverified].
  - [arXiv](https://arxiv.org/abs/2610.02001)
- **Harness Leverage Across Model Size (2611.21407), 0.75B, 1.9B, 4.7B plus a 35.5B anchor; 18 tasks; 5 harnesses (Mingbird, pi, OpenCode, goose, mini-swe-agent):**
  - Mingbird has the highest mean at every size.
  - Its leads range from 0.075 over the strongest rival to 0.819 over the weakest. 13 of 16 paired intervals exclude zero.
  - 2 of 4 pre-registered contrasts survive Holm correction (at 0.75B and 4.7B).
  - Removing a single repeat-blocking rule costs 0.411 at 0.75B.
  - Whether harness leverage grows or shrinks with size is "unresolved". Of the arms, one rises with size, one declines and one peaks.
  - [arXiv](https://arxiv.org/abs/2611.21407)
- **Programmatic tool calling (arXiv 2608.06370, 6 Aug 2026, "The Bitter Lesson of Tool Calling").**
  - Exposes tools as typed Python stubs instead of JSON calls.
  - Over 14 models on BFCL v4, it matches or beats JSON calling in 11 of 14, and in 13 of 14 under parallel fan-out.
  - GPT-5.6 family gains +10.6%.
  - Under context rot the JSON baseline drops 2.3% while PTC stays stable.
  - Gains "track model capability". This suggests stronger models benefit more from code-as-interface.
  - [arXiv](https://arxiv.org/abs/2608.06370)
- **IFFC (arXiv 2608.22472, 23 Aug 2026).** Moving function calling into a small model that works in instruction-following format beats both native and prompt-based FC. The largest gains are on reasoning LLMs, and performance holds under aggressive quantization. No numbers in the abstract. [arXiv](https://arxiv.org/abs/2608.22472)
- **PA-Tool (2510.07248).** Renaming tool schemas alone (no training) gives up to +17% accuracy for SLMs. [arXiv](https://arxiv.org/abs/2510.07248)
- **Information vs model size (2610.01618).** In a factorial design, task information had a larger effect than time budget or model size. A dedicated verification tool changed behaviour where prompting did not. [arXiv](https://arxiv.org/abs/2610.01618)
- **Frontier scaffold gaps (2605.23950, 7 May 2026, position paper).**
  - Cross-scaffold gaps on SWE-bench Verified Mini: 34 points for Claude Sonnet 4.5 and GPT-5 Medium, nearly 48 points for o4-mini. These figures are from a search snippet only and do not appear in the abstract [unverified].
  - The paper argues harness variance can exceed model variance and even reverse rankings.
  - [arXiv](https://arxiv.org/abs/2605.23950)
- **The harness ranking held across two models (arXiv 2607.22585, Jul 2026).** Qwen 3.6 Plus and MiniMax M2.5 gave the same ranking across Goose, OpenCode and OpenHands-SDK on a 50-task Terminal-Bench subset [snippet; unverified]. [arXiv](https://arxiv.org/pdf/2607.22585)
- **Error handling vs scale (2610.32555).** Agent-stack error handling mattered more than scale (20B vs 120B) for fault tolerance. [arXiv](https://arxiv.org/abs/2610.32555)

### Inferences
- **The clearest small-vs-frontier contrast is format sensitivity.** Prompt-format choice can swing small non-Qwen models by 60–80 points against about 8 for a frontier model. A harness should use native FC templates and pin the chat template.
- **Qwen3 is unusually format-robust for its size,** with deltas of 14–18. That argues for it as the default small family.
- **Mechanisms with the largest measured gains for small models target agentic failure modes, not call syntax:**
  - completion gates, meaning executable checks before accepting "done";
  - repeat or loop blockers;
  - verification tools.
- **Programmatic (code) tool calling may help large models more than small ones.** The evidence is indirect.

### Gaps
- I found no single controlled study that applies the same interface change to both a 14B-or-smaller model and a frontier model and reports both deltas. The PTC paper may have per-model tables, but they were not read.
- The per-model numbers in PTC (2608.06370) and IFFC (2608.22472) were not retrieved.

## Q4. What does recent work recommend on run-to-run variance and sample sizes for agent evals?

### Takeaway
- A single run is not a valid measurement.
- About 5 repeats is the floor for comparing configurations. Use 8–16 for structured tasks to stabilise consistency estimates, and 32 or more for complex reasoning.
- Detecting 1–2 point differences needs tens of runs.
- CIs must account for task-level clustering: bootstrap over tasks, not just attempts. Report compliance and consistency alongside accuracy.

### Cited Findings
- **Agents Are Systems, Not Models (2610.01618).**
  - Rerunning the same configuration flipped completion in 42% of configurations. "A single run is not a reliable measure."
  - Recommends about 5 repeated runs to compare configurations.
  - Released more than 18,000 trajectories.
  - [arXiv](https://arxiv.org/abs/2610.01618)
  - A search snippet attributed "approximately 54% of the outcome variance from repetition" to a related paper [unverified; not in the abstract read].
- **Identical Runs, Different Results (2609.33812).**
  - 584 runs; 6 agent-model pairings × 52 runs each; open-weight endpoints.
  - Variance between identical runs exceeded the differences between pairings. Resolving those differences needs "tens to more than a hundred runs of each".
  - The larger model's gain was less than one run-to-run SD.
  - Fewer than 5% of runs broke the task's data rules, and those had the highest scores. Report compliance.
  - Cost differed more than 20× between agents on the same model, mostly due to prompt caching.
  - [arXiv](https://arxiv.org/abs/2609.33812)
- **Stochasticity in Agentic Evaluations (arXiv 2512.06710, 7 Dec 2025).**
  - Proposes the intraclass correlation coefficient (ICC) to separate between-task variance from within-task variance.
  - ICC was 0.50–0.71 on FRAMES and 0.30–0.77 on GAIA.
  - ICC converges at n = 8–16 trials for structured tasks and n ≥ 32 for complex reasoning.
  - Recommends reporting ICC and within-query variance alongside accuracy, via Evaluation Cards.
  - [arXiv](https://arxiv.org/abs/2512.06710)
- **Secondary compilation (elixir-swe-bench note, 2026-10-26)** [secondhand; unverified]:
  - SWE-bench Verified power analysis: about 9 runs to detect a 2-point pass@1 gain, about 36 for 1 point.
  - Published practice: Anthropic 5/10/50 trials, METR about 8.
  - GPT-5 system card: bootstrapping over attempts alone gives too-tight CIs because it ignores problem-level variance.
  - [GitHub note](https://github.com/Cinderella-Man/elixir-swe-bench/blob/main/docs/research/run-to-run-variance-2026-10-26.md)
- **Pre-registration in practice.**
  - 2611.21407: pre-registered paired contrasts, Holm correction, paired CIs, 3 replications per cell in the Mingbird ablation, and a single deterministic checker over 360 cells. [arXiv 2611.21407](https://arxiv.org/abs/2611.21407), [arXiv 2610.02001](https://arxiv.org/abs/2610.02001)
  - 2610.32555: reports a 95% CI on the paired completion difference ([-0.2, 9.3]). [arXiv](https://arxiv.org/abs/2610.32555)
- **Never score by exit status.** 85 of 127 runs that produced no artifact still exited normally. Verify effects directly. [arXiv 2611.21407](https://arxiv.org/abs/2611.21407)
- **Aggregate scores hide which tasks were solved.**
  - On 411 jointly eligible issues, Qwen3-Coder-30B-A3B solved 100 in one harness and 101 in another, with only 63 shared.
  - Every model and harness had exclusive successes.
  - A golden set should be compared per task, not only in aggregate.
  - [arXiv 2611.38385](https://arxiv.org/abs/2611.38385)

### Inferences
**Practical protocol for Gavel model qualification** (synthesis, not from a single source):
1. Build a deterministic, effect-checked golden set, stratified by tier: single call, multi-step, fault injection.
2. Run k ≥ 5 repeats per task at a fixed temperature, and 8–16 for the go/no-go suite.
3. Report pass@1 mean, pass^k (all-k consistency), per-task ICC, and a task-clustered bootstrap CI.
4. Compare candidate vs incumbent with a paired, per-task test.
5. Pre-register the threshold.

### Gaps
- The primary sources for the 9-runs/2-point and 36-runs/1-point power figures and for the 54% variance share were not verified.
- I found no tool-calling-specific variance study at 14B or smaller. The variance evidence comes from coding, science and GAIA tasks.

## Q5. Are there recent "harness engineering" or "agent scaffold" papers that compare scaffolds for small models?

### Takeaway
Yes. Four late-2026 papers compare scaffolds directly with small or compact models:
- Mingbird (2610.02001), 1–9B;
- Harness Leverage ladder (2611.21407), 0.75–4.7B;
- Compact MoE coding harnesses (2611.38385), 3–4B active;
- MCP faults (2610.32555), gpt-oss-20B across three stacks.

Plus earlier 2026 position and survey work (2605.23950, 2607.22585, 2609.00006).

### Cited Findings
- **Mingbird (2610.02001, Oct 2026, v2 17 Nov 2026).**
  - 18 mechanisms covering context economy, completion, time budget and the host boundary, plus a crawl guard.
  - About 12k lines of Python with 628 tests.
  - Scores 0.886 vs 0.631, 0.479 and 0.405 for three open scaffolds.
  - A configuration audit found 4 defects that the earlier 625-test suite missed, and one mechanism hurt the signal it was meant to protect.
  - [arXiv](https://arxiv.org/abs/2610.02001)
- **Harness Leverage ladder (2611.21407, 16 Nov 2026), same authors as Mingbird.**
  - Compares Mingbird, pi, OpenCode, goose and mini-swe-agent.
  - At the smallest size, some zero scores came from a host mismatch: the model emitted an unquoted path and the shell mishandled it.
  - 40 of mini-swe-agent's 50 artifact-free cells carried an error line, usually a named format-contract error.
  - Both points come from a search snippet [unverified detail].
  - Same-author caveat: Mingbird is the authors' own harness.
  - [arXiv](https://arxiv.org/abs/2611.21407)
- **Compact MoE Coding Harnesses (2611.38385, 28 Nov 2026).**
  - Models: Qwen3-Coder-30B-A3B, Gemma-4-26B-A4B, Nemotron-Nano-3-30B, gpt-oss-20b.
  - Harnesses: Codex CLI, OpenCode, mini-SWE-agent, SWE-agent and the DeepSeek harness.
  - Benchmark: SWE-bench-Live MultiLang (413 issues).
  - 8,260 results were released.
  - The planning share varies most across harnesses. Gemma does better under mini-SWE-agent.
  - Harnesses differ in how agents continue after tool refusals or failed edits.
  - [arXiv](https://arxiv.org/abs/2611.38385)
- **Scaffold Effect in Coding Agents (2607.22585, Jul 2026).** Argues that the harness–model pair is the unit of comparison [snippet; unverified]. [arXiv](https://arxiv.org/pdf/2607.22585)
- **Harness Engineering source-code study (arXiv 2609.00006, Sep 2026).**
  - Studies 11 coding-agent systems.
  - Notes mini-SWE-agent's self-reported 74%+ on SWE-bench Verified with minimal scaffolding, for frontier models [snippet; unverified].
  - [arXiv](https://arxiv.org/html/2609.00006v1)
- **Stop Comparing LLM Agents Without Disclosing the Harness (2605.23950, May 2026).** Proposes a harness disclosure standard and a variance-decomposition protocol. [arXiv](https://arxiv.org/abs/2605.23950)
- **Training-side counterpart.** "SFT or RL for Tool-Calling Agents? A Controlled Study Across Data, Method, and Scale" (arXiv 2609.17848, Sep 2026), and "Teacher-Guided Tool Learning for SLMs via Bidirectional KL" (arXiv 2610.18459, Oct 2026). Titles only; not read. [2609.17848](https://arxiv.org/pdf/2609.17848), [2610.18459](https://arxiv.org/pdf/2610.18459)

### Inferences
- **Recurring harness levers for small models (Mingbird and the ladder study):**
  - executable completion gates;
  - loop and repeat detection;
  - host-boundary sanitisation, such as quoting paths;
  - context economy;
  - explicit, named format-contract errors fed back to the model.

  These map directly onto a Windows-admin harness. PowerShell quoting and path handling is exactly the kind of "host mismatch" the ladder study observed.
- **The scaffold literature is dominated by two authors (Wang and Huang) for the sub-10B tier.** Independent replication is lacking.

### Gaps
- Most numbers come from abstracts only. Per-harness tables, model names in 2610.02001 and 2611.21407, and trial counts were not retrieved.
- I found no scaffold comparison on Windows or PowerShell tasks.
- I found no scaffold study that includes qwen3:8b specifically.
