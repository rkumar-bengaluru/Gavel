# Call format, decoding and reasoning for small open-weight LLM tool calls (research notes, 2026-12-14)

Scope: natural-language vs JSON vs code tool calls; select-then-fill; constrained or grammar decoding and its effect on accuracy; thinking tokens; text-fallback parsing; quantization. The baseline papers (NLT arXiv:2510.14453, its replication arXiv:2607.03953, "Let Me Speak Freely?" arXiv:2408.02442, PTC/"Bitter Lesson of Tool Calling" arXiv:2608.06370) are only referenced, not re-summarised.

Verification legend: **[abs-verified]** means the numbers were read from the arXiv abstract page (or, where stated, the HTML full text). **[unverified]** means the numbers come only from a search-engine snippet and the abstract page was not opened. Dates are v1 submission dates from the arXiv page unless flagged. Note: two pages returned a v1 date that does not match their arXiv ID month (flagged below). The fetch tool summarises pages, so recheck those two.

## Q1. What is new in Oct–Dec 2026 (plus key 2026 work) beyond NLT, its replication, "Let Me Speak Freely?" and PTC?

### Takeaway
The few papers from late 2026 are small-model (0.36B–8B) empirical studies. They show four things. Enum or grammar constraints mostly repair the output form rather than improve decisions. Constraints interact with position bias. How the harness presents a failed call matters as much as model size. Code mode cuts tokens by 70–90% in MCP gateways. I found no new late-2026 paper that directly compares natural-language tool calls with JSON tool calls on small models. The best 2026 evidence for "plain-text or instruction-style beats native tool mode" is IFFC (Aug 2026).

### Cited Findings
**Dec 2026**
- **arXiv:2612.08648, "Retry, Repeat or Quit: What Small Local Agents Do After a Tool Call Fails"** (v1 5 Dec 2026) [abs-verified]
  - Setup: 15 locally served open-weight models from 5 families, 0.36B–8B. 96 agent tasks with injected failures, 6 harness conditions, more than 8,593 graded episodes.
  - Exact repetition after failures where a resend is wrong ranged from 0% to 70% by model. Family mattered more than size: SmolLM2 (about 1.7B) repeated 38%, a Qwen model of about 1.7B repeated 0%.
  - Invalid-argument calls made up 87% of repeats. Only 22.4% of outages were retried.
  - Teacher-forced replay showed that the error record raised the failed call's probability for models up to 1.5B and lowered it from 3B up.
  - Removing the failed call from context cut pooled repetition by 5.0 points (95% CI 1.2–8.6) and loops from 22.6% to 14.9%. It raised Llama 3.1 8B's repetition from 21% to 61%.
  - Replacing the error text with a generic message cut success by 9.6 points (Holm p<0.001). A no-repeat instruction and a loop guard had no significant effect.
  - [arXiv:2612.08648](https://arxiv.org/abs/2612.08648)
- **arXiv:2612.17348, "The Answer Is Always First, and That Is Where Small Models Are Weakest: Position Bias in LLM Tool Selection on MetaTool Task2"** (Janghoon Lee) [abs-verified content; date discrepancy: the fetched page reported v1 25 Aug 2026, but ID 2612 implies Dec 2026, so recheck]
  - Setup: 4 Qwen3 models, 0.6B–4B, under free decoding and decoding restricted to the listed answers (an enum).
  - In the released MetaTool Task2 data the correct tool is always first of 10. Moving it off the top raised accuracy in 7 of 8 model × decoding cells, by up to +23.3 points (95% CI 17.9–28.6) for Qwen3-0.6B.
  - With the correct tool first, models named no tool more often in 6 of 8 cells.
  - A search snippet says the first-position penalty is "largely driven by the constraint" and that under the enum constraint the smallest Qwen reaches chance level (9.1%) at some positions [snippet only, unverified].
  - [arXiv:2612.17348](https://arxiv.org/abs/2612.17348)

**Nov 2026**
- **arXiv:2611.19123, "Beyond Plain MCP: Do Decision Models and Code Mode Make Tool Use Cheaper and Faster?"** (v1 14 Nov 2026, preregistered) [abs-verified]
  - Setup: Qwen, Gemma and Nemotron agents (sizes not given in the abstract), 12 servers, up to 1,958 distractor tools, plus a fine-tuned 4B tool-selection "decision layer".
  - Code mode cut tokens by 70–90%.
  - Return-shape hints in code-mode stubs swung success by up to 39.5 points for weaker agents. No exact accuracy or latency figures are in the abstract.
  - [arXiv:2611.19123](https://arxiv.org/abs/2611.19123)
- **arXiv:2611.18622, "RGFC: Registry Grounded Function Calling with stage-decomposed evaluation"** (Garimella, Khandelwal, Kohli, Sheth) [abs-verified content; date discrepancy: the fetched page reported v1 17 Sep 2026 against an ID of 2611]
  - Setup: 6 local models, all under 4B. The RFCD benchmark draws on BFCL, Glaive FC v2 and Tool-Call-Data, with registries of 5 to 3,000 functions. The TAAG evaluator scores registry conformance, structural completeness and argument grounding.
  - Registry scale is the main cause of degradation.
  - Repeated feedback improves some grounding metrics at substantial token cost, without consistent gains in end-to-end F1. No exact numbers are in the abstract.
  - A snippet says it compares "Qwen 3:4B-Thinking" with non-thinking models [unverified].
  - [arXiv:2611.18622](https://arxiv.org/abs/2611.18622)
- Other Nov 2026 papers from snippets only [unverified]:
  - arXiv:2611.02368, "Beyond Accuracy: How Quantization Affects Coding Agents": AWQ/GPTQ models often emitted tool calls that did not match the schema. [link](https://arxiv.org/pdf/2611.02368)
  - arXiv:2611.20771, Nemotron 3.5 Bolt E4B: BFCL-v3 results with Q4_K_M GGUF. [link](https://arxiv.org/html/2611.20771)
  - arXiv:2611.30624, "Tool-Call Smuggling": a security attack on tool-call parsers. [link](https://arxiv.org/pdf/2611.30624)

**Oct 2026**
- **arXiv:2610.31483, "Training Small Language Models for Transferable Tool Selection"** [unverified; snippet only]
  - Untrained Qwen3 was run with thinking disabled because "the base model's native thinking block routinely exhausted the generation budget before producing an action".
  - The trained 1.7B–8B Qwen3 models use short, task-specific reasoning and reportedly beat Llama-4-Maverick (402B) on ToolBench.
  - [arXiv:2610.31483](https://arxiv.org/html/2610.31483)

**Key earlier 2026 work**
- **arXiv:2608.22472, "Small Reasoning Models are Instruction Followers in Function Calling" (IFFC)** (v1 23 Aug 2026) [abs + HTML verified]
  - Claim: LLMs are more accurate at function calling when it is framed as instruction following than in native tool-call mode.
  - Method (IFFC): a small reasoning model does tool selection and argument generation as prompt-based text. The main LLM keeps a separate context.
  - Models: Qwen-3 0.6B/1.7B/4B/8B, Gemma-3 1B/4B/12B, Phi-4 Mini and Granite 4. Benchmark: BFCL V3.
  - [arXiv:2608.22472](https://arxiv.org/abs/2608.22472)
- **arXiv:2609.23742, "Constrained Decoding Eliminates Structural Failures in Small LLMs but Reveals a Scale-Dependent Semantic Gap"** (v1 20 Sep 2026) [abs-verified]
  - Setup: 5 models from 3 families, 0.6B–4B; 14 tasks covering JSON, function calling and extraction; Outlines and XGrammar compared with native decoding.
  - Schema validity rose from 78.6–92.9% to 100%. Content accuracy still lags, and multi-step function calling is "resistant" to constrained decoding.
  - [arXiv:2609.23742](https://arxiv.org/abs/2609.23742)
- **arXiv:2609.07370, "Beyond Fluent Generation: A CPU Reliability Benchmark for MCP-Style Tool Calling in Sub-2B SLMs"** (v1 7 Sep 2026) [abs-verified]; details under Q4. [arXiv:2609.07370](https://arxiv.org/abs/2609.07370)
- **arXiv:2608.13959, "Repair, Not Improvement"** (v1 14 Aug 2026, v2 5 Sep 2026) [abs-verified]; details under Q2. [arXiv:2608.13959](https://arxiv.org/abs/2608.13959)
- **arXiv:2605.26128, "The Constraint Tax"** (v1 20 May 2026) [abs-verified]; details under Q2. [arXiv:2605.26128](https://arxiv.org/abs/2605.26128)
- **arXiv:2608.06564, "Which Decisions Low-Bit Quantization Breaks"** and **arXiv:2607.27275, "Flat Score, Amplified Failures"**; details under Q5.
- **Code-based calling** besides PTC:
  - CodeAct (arXiv:2402.01030, 2024) found code actions comparable to or better than JSON for most LLMs, with a larger advantage for open-source models. [arXiv:2402.01030](https://arxiv.org/pdf/2402.01030) [unverified in this pass; snippet]
  - The PTC paper reports that code matches or beats JSON in 11 of 14 models on BFCL v4, but about −14% on parallel categories and about +10% on live multi-tool. Its 14 models are mostly large. [arXiv:2608.06370](https://arxiv.org/abs/2608.06370v1) [snippet; numbers differ between versions]
- **Two-phase select-then-fill:**
  - No 2026 paper was found under that exact framing.
  - The nearest designs are IFFC (a separate small model selects tool and arguments in text mode), the 4B "decision layer" in arXiv:2611.19123, and the "stop at first line + grammar over tool names" selection stage in arXiv:2608.13959.
  - NLT (2510.14453) remains the main source for separating selection from generation: +18.4 pp accuracy and −70% variance over 10 models and 6,400 trials. [arXiv:2510.14453](https://arxiv.org/abs/2510.14453)

### Inferences
- The late-2026 literature has moved from "which format" to "which decision": whether to call at all (abstention), position bias, and retry behaviour. Gains from constraints show up on "is a call needed" items, not on abstention.
- For a harness serving ≤8B models, the error-feedback design (keep the specific error text, avoid generic messages) is backed by a well-powered Dec 2026 study.

### Gaps
- I found no Oct–Dec 2026 paper that directly compares natural-language tool output with JSON tool output on ≤14B models. The NLT replication (2607.03953) was out of scope and was not re-fetched.
- The v1 dates for 2612.17348 and 2611.18622 conflict with their IDs. Verify them on arXiv.
- Searches covered about 3 weeks before 2026-12-14 only through general queries. Semantic Scholar was not queried directly.

## Q2. Does constrained decoding hurt reasoning or accuracy for ≤14B models in 2026 studies, and what mitigations work?

### Takeaway
Yes. Constrained decoding reliably gives 100% validity, but on sub-4B models it can cut task accuracy sharply when the constraint covers the whole output or the full tool-call schema. The tool-call example is Qwen2.5-1.5B: executable accuracy fell from 91.5% to 48.0%. Constraining only a small decision (an enum of tool names) mostly repairs unreadable output rather than improving judgment, and it can hurt abstention by up to 29.5 points. The mitigation with evidence behind it is "reason free, constrain late" (delayed packaging), but its abstract gives no number.

### Cited Findings
- **"The Constraint Tax"** (arXiv:2605.26128, 20 May 2026) [abs-verified]
  - Setup: Qwen2.5-0.5B, Qwen2.5-1.5B and SmolLM2-1.7B; 15,000 generations.
  - Hard answer-only schema decoding raised validity from 61.5% to 100.0%. It lowered answer accuracy from 19.7% to 11.0% and raised wrong-but-schema-valid outputs from 49.5% to 88.9%.
  - Calendar tool-call task, Qwen2.5-1.5B: executable accuracy was 91.5% with prompt-only JSON and 48.0% with the hard tool-call schema, both 100% valid.
  - Mitigation: "delayed packaging" (reason free, constrain late). There is still a tax at about 3B with direct-schema decoding.
  - Recommendation: report validity, answer accuracy, executable accuracy and wrong-valid rate separately.
  - [arXiv:2605.26128](https://arxiv.org/abs/2605.26128)
- **"Repair, Not Improvement"** (arXiv:2608.13959, Aug 2026) [abs-verified]
  - Setup: models 0.6B–4B, English and Korean, MetaTool Task2. Conditions: a stop at the first line, a grammar over tool names, and both together.
  - Against free generation, the combined condition lowered abstention accuracy in 4 of 6 cells (worst −29.5 pp) and raised it in none. It was positive on every item that needs a tool.
  - Smallest model in Korean: the stop cost −20.0, the grammar gave back +19.5, net −0.5.
  - Of 698 abstentions the grammar "repaired", 545 had no readable answer before, and 0 were correct decisions that scoring had rejected.
  - Conclusion: the constraint repairs format, not judgment.
  - [arXiv:2608.13959](https://arxiv.org/abs/2608.13959)
- **arXiv:2609.23742** (Sep 2026) [abs-verified]
  - Setup: Outlines and XGrammar, 0.6B–4B models.
  - Validity went from 78.6–92.9% to 100%. There is a "scale-dependent semantic gap", and multi-step function calling is not fixed by constraints.
  - [arXiv:2609.23742](https://arxiv.org/abs/2609.23742)
- **arXiv:2612.17348** (Dec 2026 by ID): an enum constraint interacts with position bias. Snippet: "first-position penalty largely driven by the constraint" [snippet, unverified]. Verified part: accuracy is lowest when the correct tool is first. [arXiv:2612.17348](https://arxiv.org/abs/2612.17348)
- **arXiv:2605.02363, "When Correct Isn't Usable"** [unverified; snippet]
  - Constrained decoding on GSM8K cost 3.6–8.2× baseline latency and was less accurate than the paper's prompt-level method.
  - [arXiv:2605.02363](https://arxiv.org/pdf/2605.02363)
- **Ollama `format` documentation** (fact source)
  - `format` accepts `"json"` or a JSON schema.
  - The docs advise: "It is ideal to also pass the JSON schema as a string in the prompt to ground the model's response", and temperature 0.
  - They say nothing about combining `format` with thinking or tools.
  - [Ollama structured outputs](https://docs.ollama.com/capabilities/structured-outputs)

### Inferences
- For a ≤14B harness:
  - Constrain only the narrowest decision (a tool-name enum), or apply the schema after free reasoning.
  - Avoid hard full-schema decoding for argument values: the 91.5% to 48.0% drop shows the constraint can push the model into valid but wrong arguments.
  - Also measure abstention or no-call accuracy separately.
- Randomise or shuffle tool-list order, or at least don't rely on a fixed order, when using enum constraints.

### Gaps
- The abstracts give no numbers for delayed packaging or "think then constrain". I found no 2026 study that tests 7B–14B models specifically; most work is 0.5B–4B.
- No 2026 paper isolating llama.cpp GBNF or Ollama `format` against XGrammar on accuracy was found. vLLM and llama.cpp docs were not fetched.

## Q3. Do thinking or reasoning modes help tool selection or argument accuracy for small models, and at what cost? Is there evidence for reasoning in selection only?

### Takeaway
For Qwen3 0.6B–8B on BFCL V3, thinking mode substantially improves overall function-calling accuracy, most of all on Live and for the smallest model (0.6B: 22.9% to 57.7% Live). In tool-search or selection-at-scale settings, native thinking has lowered F1 for 14B–32B models and exhausted generation budgets. No 2026 paper found separates the effect of thinking on selection from its effect on argument filling, or reports token or latency cost.

### Cited Findings
- **IFFC (arXiv:2608.22472, Aug 2026), Table 5, BFCL V3** [HTML-verified]

  | Model | Live, no think | Live, think | Non-Live, no think | Non-Live, think |
  |---|---|---|---|---|
  | Qwen-3 0.6B | 22.9% | 57.7% | 62.3% | 76.5% |
  | Qwen-3 1.7B | 65.0% | 72.8% | 81.1% | 84.0% |
  | Qwen-3 4B | 74.6% | 86.7% | 91.9% | 94.1% |
  | Qwen-3 8B | 74.5% | 83.3% | 93.8% | 94.9% |

  - The paper says the reasoning trace aids argument parsing and schema adherence.
  - It reports overall BFCL category scores only, with no selection/argument split and no token counts.
  - [arXiv:2608.22472](https://arxiv.org/html/2608.22472)
- **IFFC vs prompt-based (PFC) vs native (NFC)**, Live and Non-Live averages [HTML-verified]

  | Model | Live IFFC / PFC / NFC | Non-Live IFFC / PFC / NFC |
  |---|---|---|
  | Qwen-3 4B, thinking | 86.7 / 82.8 / 81.5 | 94.1 / 88.7 / 88.6 |
  | Qwen-3 8B, thinking | 83.3 / 78.3 / 75.5 | 94.9 / 89.7 / 88.8 |
  | Phi-4 Mini | 44.3 / 62.5 / 30.0 | 77.4 / 41.9 / 9.5 |

  - Native FC is weakest in most rows. The Phi-4 Mini Non-Live NFC score of 9.5 suggests its native tool format is badly broken.
  - Exceptions: IFFC trails PFC and NFC for Qwen-3 1.7B on Live, contrary to the abstract's claim that it "consistently outperforms" both.
  - [arXiv:2608.22472](https://arxiv.org/html/2608.22472)
- **ToolSearcher (arXiv:2609.30906)** [unverified; snippet]
  - Native thinking lowered overall F1: Qwen3-14B 0.443 to 0.392, Qwen3.6-27B 0.461 to 0.268, Qwen3-32B 0.423 to 0.388.
  - The setting is a tool search engine.
  - [arXiv:2609.30906](https://arxiv.org/html/2609.30906)
- **arXiv:2610.31483** [unverified]: the native Qwen3 thinking block routinely used up the generation budget before an action. Short trained reasoning worked for 1.7B–8B. [arXiv:2610.31483](https://arxiv.org/html/2610.31483)
- **arXiv:2605.07990, "Tool Calling is Linearly Readable and Steerable"** [unverified]: the authors raised generation limits so thinking models could name a tool after reasoning. Qwen3 4B steered at 28/30. [arXiv:2605.07990](https://arxiv.org/html/2605.07990v1)
- **"The Constraint Tax"** (2605.26128): "reason free, constrain late" is the recommended order, which supports putting thinking before the constrained argument stage. [arXiv:2605.26128](https://arxiv.org/abs/2605.26128)

### Inferences
- For ≤8B Qwen3 with simple BFCL-style schemas, thinking on is a net win, and the gain shrinks with size (+34.8 pp at 0.6B vs +8.8 pp at 8B on Live).
- With large registries or open-ended generation budgets, unbounded thinking can hurt or time out. A capped budget, or thinking only in the selection stage, is plausible but untested.

### Gaps
- No 2026 study isolates selection-only reasoning or budget forcing (s1-style) for tool calling.
- No token or latency cost of Qwen3 thinking in tool calling was found.

## Q4. Text-fallback parsing failure rates for small models, and how harnesses handle them

### Takeaway
Raw small-model output is rarely strictly parseable: only 5 of 1,000 sub-2B outputs were strict JSON, so reported scores depend on a recovery parser. Most small-model failures are omissions (the model answers in prose instead of calling a tool) or invalid arguments rather than broken syntax. Harness design for failure feedback changes outcomes by 5–10 pp.

### Cited Findings
- **arXiv:2609.07370** (7 Sep 2026) [abs-verified]
  - Setup: 100 MCP-style prompts on CPU, greedy and nucleus sampling.

  | Model | Greedy | Sampling |
  |---|---|---|
  | Qwen2.5-1.5B | 75% | 79% |
  | Qwen2.5-0.5B | 72% | 32% |
  | Phi-1.5 | 0% | 0% |
  | Pythia-1.4B, TinyLlama-1.1B | at most 7% | at most 7% |

  - Strict audit: only 5 of 1,000 (0.5%) raw responses were directly parseable JSON, so results "depend almost entirely on the recovery parser".
  - Qwen2.5-1.5B needed 7,960 MiB and 30.8 s mean latency on CPU.
  - [arXiv:2609.07370](https://arxiv.org/abs/2609.07370)
- **arXiv:2601.16280, "When Agents Fail to Act"** [unverified; snippet]
  - For qwen2.5:3b, qwen2.5:7b and Functionary-Small, about 68% of sampled failures were omissions (a natural-language answer instead of a call). The rest were malformed calls (wrong name, invalid JSON).
  - [arXiv:2601.16280](https://arxiv.org/pdf/2601.16280)
- **arXiv:2612.08648** (Dec 2026) [abs-verified]
  - 87% of repeated failed calls were invalid-argument calls.
  - Keep the specific error, because a generic message cost −9.6 pp.
  - Dropping the failed call cut loops from 22.6% to 14.9% but backfired on Llama 3.1 8B.
  - [arXiv:2612.08648](https://arxiv.org/abs/2612.08648)
- **arXiv:2608.13959**: 545 of 698 grammar-"repaired" abstentions were previously unreadable output, so unconstrained small models often emit nothing parseable. [arXiv:2608.13959](https://arxiv.org/abs/2608.13959)
- **IFFC**: models often produce semantically correct but syntactically mismatched argument formats. [arXiv:2608.22472](https://arxiv.org/abs/2608.22472) [snippet-level]
- **AIRTBench (arXiv:2506.14682, 2025)**: XML tool-call parse errors vary by family, and one Qwen-32B variant failed almost universally. [arXiv:2506.14682](https://arxiv.org/pdf/2506.14682) [unverified]

### Inferences
- A Gavel-style harness needs:
  - a tolerant recovery parser, plus logging of strict-parse rate as a metric;
  - a "no call emitted" detector, since omission is the dominant failure;
  - specific error text fed back, with failed-call pruning as an option for ≤1.5B models only.

### Gaps
- No 2026 paper reports Ollama-specific tool-template parse failure rates.

## Q5. Does quantization (Q4, Q8) change tool-calling accuracy, and by how much?

### Takeaway
At 4-bit, headline tool-use scores barely move (within ±7.5 pp, and often reported as near lossless). Failure volume rises, though: up to 2.5× more failures, and tool-name hallucinations roughly doubled for one model. The first decision to break is *whether* to call a tool, before *which* tool. GGUF and GPTQ are far more robust than plain round-to-nearest. No clean same-model Q4_K_M vs Q8_0 BFCL comparison was found.

### Cited Findings
- **arXiv:2608.06564, "Which Decisions Low-Bit Quantization Breaks, and How to Predict Them"** (v1 6 Aug 2026, v5 5 Oct 2026) [abs-verified]
  - Setup: 16 models from 8 families; 4, 3 and 2 bits; 400 BFCL tasks.
  - At 3-bit RTN, 3 of 5 models lost more completed calls than correct selections, so whether-to-call is more fragile than which-tool. GGUF and GPTQ flipped far fewer whether-to-call decisions than RTN.
  - Predicted vs observed flip rate: median error 1.0 pp over 1,082 combinations.
  - The abstract gives no Q4 vs Q8 figure. A snippet says the tables use q8_0 as reference with q4_k_m tested [unverified].
  - [arXiv:2608.06564](https://arxiv.org/abs/2608.06564)
- **arXiv:2607.27275, "Flat Score, Amplified Failures"** (v1 29 Jul 2026) [abs-verified]
  - Setup: 2 open-weight families, dense and MoE, at 16, 8 and 4 bits on τ²-bench telecom and retail; 8 cells × 456 episodes.
  - The score change is bounded within ±7.5 pp, but failure volume rose up to 2.5× (+17.6 failures per task).
  - Failure sets are correlated across precisions (rank correlation ≥0.94).
  - With an error budget of 2 instead of 10, a 17-pt score gap appeared.
  - Snippet: 4-bit roughly doubled tool-name hallucinations for one dense model [unverified].
  - [arXiv:2607.27275](https://arxiv.org/abs/2607.27275)
- **Nemotron 3.5 Bolt E4B (arXiv:2611.20771)** [unverified; snippet]: Q4_K_M with imatrix calibration beat vanilla Q4_K_M, IQ4_XS and IQ4_NL on average accuracy, including BFCL-v3. [arXiv:2611.20771](https://arxiv.org/html/2611.20771)
- **arXiv:2611.02368** [unverified]: AWQ/GPTQ coding agents often produced tool calls that did not match the schema. [arXiv:2611.02368](https://arxiv.org/pdf/2611.02368)

### Inferences
- Q8_0 is very likely safe. Q4_K_M probably keeps aggregate BFCL-style scores but raises the rate of no-call, hallucinated-name and schema errors, so retry and repair logic matters more.
- Prefer imatrix-calibrated Q4 GGUFs.

### Gaps
- No paper found gives Q4_K_M vs Q8_0 tool-calling deltas for the same ≤14B model with numbers.
- The IFFC paper lists Q4_K_M memory sizes (for example Qwen-3 8B at 5.2 GB vs 16.4 GB FP16), but no accuracy at Q4 was extracted.
