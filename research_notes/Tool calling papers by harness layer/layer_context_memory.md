# Context Management and Memory Layer of LLM Agent Harnesses (focus: tool outputs in context), for Gavel

Verification note: every arXiv id, title, first author and date below was checked against the arXiv API (export.arxiv.org) on 2026-12-08, unless it is marked [unverified]. Numbers come from the abstract, or from the arXiv HTML full text where noted. Anything I took from secondary sources or from memory is marked [unverified].

## Q1. How should tool outputs be handled in context (truncation, masking vs summarization, offloading, structure)?

### Takeaway
Simple, deterministic observation masking (replacing old tool outputs with a placeholder after a rolling window) roughly halves cost and matches LLM summarization's solve rate. Summarization adds cost of its own, breaks cache reuse, and can make trajectories longer. Large single outputs should be spilled to a file or handle with a preview, not truncated blindly. All of these suit a transparent harness better than opaque compaction.

### Cited Findings
- **The Complexity Trap: Simple Observation Masking Is as Efficient as LLM Summarization for Agent Context Management**. arXiv 2508.21433, Lindenbauer et al. (JetBrains), 2025-08-29. Across five model configurations on SWE-bench Verified with SWE-agent, observation masking roughly halves cost relative to the raw agent and matches or slightly beats LLM summarization in solve rate. A hybrid cuts cost by a further 7% (vs masking) and 11% (vs summarization). — [arXiv abs](https://arxiv.org/abs/2508.21433)
  - Method details (HTML): masking keeps all reasoning and actions but replaces environment observations older than the last M=10 turns with a placeholder. OpenHands needed M re-tuned to 58. LLM-Summary: N=21 turns summarized, M=10 kept, triggered at 31 turns. The hybrid masks first and summarizes only as a last resort (N=43, M=W=10). Turn limit is 250. — [arXiv HTML](https://arxiv.org/html/2508.21433)
  - Table 1, as solve rate and cost per instance, in the order raw / masking / summary:
    - Qwen3-32B: 17.0% $1.12 / 15.0% $0.55 / 16.0% $0.50
    - Qwen3-32B thinking: 23.0% $0.51 / 24.6% $0.46 / 24.8% $0.51
    - Qwen3-Coder-480B: 53.4% $1.29 / 54.8% $0.61 / 53.8% $0.64
    - Gemini 2.5 Flash: 32.8% $0.41 / 35.6% $0.18 / 36.0% $0.24
    - Gemini 2.5 Flash thinking: 40.4% $0.56 / 36.4% $0.24 / 31.4% $0.25. This is the one significant solve-rate drop. — [arXiv HTML](https://arxiv.org/html/2508.21433)
  - Trajectory elongation: with LLM-Summary, Gemini 2.5 Flash averaged 52 turns vs 44 with masking. Qwen3-Coder trajectories were about 15% longer than the raw agent's. The authors suggest summaries act as a "reinforcing signal" to keep going. — [arXiv HTML](https://arxiv.org/html/2508.21433)
  - Summary calls cost 0.65–7.2% of instance cost. Each summary call processes a unique turn sequence, so cache reuse is limited to the summary system prompt. — [arXiv HTML](https://arxiv.org/html/2508.21433)
  - Gavel: hook `before_model`. It is a pure function `render_context(history, policy)` that replaces observations older than the last W turns with a fixed placeholder such as `[tool output #k omitted: 3,412 chars, sha256=..., see log]`. Deterministic, logged and replayable.
- **SWE-agent: Agent-Computer Interfaces Enable Automated Software Engineering**. arXiv 2405.15793, Yang et al., 2024-05-06. Introduced ACI design, with 12.5% pass@1 on SWE-bench. — [arXiv](https://arxiv.org/abs/2405.15793). [unverified detail: its history processor collapses all but the last 5 observations into a one-line summary. This is the ancestor of masking.]
- **Solving Context Window Overflow in AI Agents**. arXiv 2511.22729, Bulle Labate et al., 2025-11-27. Replaces raw tool output with memory pointers so that large outputs are never serialized into context. The authors argue truncation and summarization lose data needed downstream. Reports about 7x fewer tokens than the traditional workflow in a materials-science case. — [arXiv](https://arxiv.org/abs/2511.22729)
  - Gavel: hook `after_tool`. If an output exceeds a threshold (for example 2–4k tokens for Qwen3-4B), write it to `artifacts/<call_id>.txt` and return a preview plus a handle. Expose `read_artifact(handle, offset, limit)` and `grep_artifact(handle, pattern)` tools. The full output still goes to the replay log.
- **Building Effective AI Coding Agents for the Terminal (OPENDEV)**. arXiv 2603.05344, Bui, 2026-03-05. A Rust CLI coding agent with lazy tool discovery and adaptive context compaction; no numeric claims in the abstract. — [arXiv](https://arxiv.org/abs/2603.05344). [unverified, from search snippet: spills outputs above about 8,000 chars to a scratch file with a preview and a retrieval hint, extending sessions from about 15–20 turns to 30–40 turns.]
- Framework practice (not arXiv) — [unverified: from search snippets only]:
  - Pydantic AI ToolOutputLimits spills outputs of 10k chars or more to a store and leaves a handle plus preview. — [Pydantic docs](https://pydantic.dev/docs/ai/harness/tool-output-limits/)
  - Strands ContextOffloader offloads outputs over 2,500 tokens. — [Strands](https://strandsagents.com/docs/user-guide/concepts/plugins/context-offloader/)
  - Vectara exposes read and grep tools over offloaded output. — [Vectara](https://docs.vectara.com/docs/agents/tool-offloading)
- **Less Context, Better Agents: Efficient Context Engineering for Long-Horizon Tool-Using LLM Agents**. arXiv 2606.10209, Lodha et al., 2026-06-08. GPT-5 on a 50-task Dynamics 365 hotel-expense benchmark. Full history: 71.0% completion at 1,480,996 tokens. Pruning plus summarization: 91.6% at 553,374 tokens. — [arXiv](https://arxiv.org/abs/2606.10209). A search snippet also reports that pruning alone (keeping the last 5 tool calls) gives 79.0% with about 64% fewer tokens. [unverified: not confirmed in the abstract]. The authors frame it as one enterprise workflow class.
- Production: OpenCode prunes before it summarizes. The prune step uses no LLM. It walks back through tool results, keeps the most recent ~40k tokens of tool output, and replaces older outputs with a "compacted" placeholder only if that saves at least 20k tokens. Stored session history is never modified; the placeholder is applied only when the request is built. It can be disabled with `compaction.prune=false` / `OPENCODE_DISABLE_PRUNE`. — [community write-up](https://lin-guanguo.github.io/llm-memory-research/opencode.research/), [deepwiki](https://deepwiki.com/vbgate/learn-opencode/7.3-context-compaction-system) [unverified against source code]
- Production: Anthropic API context editing (`clear_tool_uses_20250919`) clears the oldest tool results once input passes a trigger (default 100k tokens). It keeps the N most recent tool-use pairs, and tool inputs can optionally be cleared too. Beta header `context-management-2025-06-27`. — [Anthropic docs](https://platform.claude.com/docs/en/build-with-claude/context-editing). Anthropic reports context editing alone gave +29% on an internal agentic eval, and +39% with the memory tool. — [Anthropic news](https://www.anthropic.com/news/context-management) (vendor claim, internal eval)

### Inferences
- Masking is the best default for Gavel. It needs no extra model call, so it suits 4B/8B models whose summaries are weak. It is a deterministic function of the log, so replay reproduces it exactly. It is what OpenCode's prune step and Anthropic's clear_tool_uses already do.
- Masking and spill-to-file are complementary. Masking handles accumulation over many turns; spill-to-file handles one huge output, such as `Get-EventLog` or `Get-Process | Format-List *` dumps on Windows admin tasks.
- Structured vs raw output: I found no 2025–2026 arXiv paper that cleanly isolates the effect of JSON vs raw text tool output on accuracy. It is a Gap. A reasonable practice is to have MCP tools return compact, selected fields (for example PowerShell `Select-Object` with explicit properties) plus a count, rather than full objects.

### Gaps
- There is no controlled study of the best masking window W for 4B/8B models. The Complexity Trap tuned W only for SWE-agent and OpenHands at Qwen3-32B scale and up.
- No arXiv paper isolating structured (JSON) vs raw tool-output formats on agent accuracy was found within my search budget.

## Q2. Context engineering for long-horizon agents (context rot, compaction, ACE, sub-agent isolation, KV-cache-friendly layout)?

### Takeaway
Length alone degrades performance even with perfect retrieval. Compaction is lossy, and it especially drops process instructions and constraints. Append-only, cache-stable layouts cut API cost by 41–80%. Evolving playbooks (ACE) beat rewrite-style summaries because they use itemized delta updates instead of full rewrites.

### Cited Findings
- **Context Length Alone Hurts LLM Performance Despite Perfect Retrieval**. arXiv 2510.05381, Du et al., 2025-10-06. Across 5 LLMs, performance degrades by 13.9%–85% as input length grows, even when the relevant evidence is retrieved perfectly. A "recite then answer" mitigation improves GPT-4o by up to 4% on RULER. — [arXiv](https://arxiv.org/abs/2510.05381)
- **LOCA-bench: Benchmarking Language Agents Under Controllable and Extreme Context Growth**. arXiv 2602.07962, Zeng et al., 2026-02-08. Varies context length while holding task semantics fixed; no headline numbers in the abstract. — [arXiv](https://arxiv.org/abs/2602.07962)
- **CompAct-Bench**. arXiv 2611.25673, Chen et al., 2026-11-19. Inserts compaction points into successful trajectories at controlled retention ratios (BrowseComp, SWE-bench, CompanyBench). Finds compaction "remains highly lossy even for frontier models." — [arXiv](https://arxiv.org/abs/2611.25673)
- **Benchmarks Are Surprisingly Compaction-Friendly**. arXiv 2610.31778, Salle et al., 2026-10-22. Tested five compaction strategies in a fixed OpenCode scaffold, and none beat default self-summarization. The first summary drops about one third of ProgramBench's anti-cheating rules. On SWE-chat, instructions about how to work are dropped about 6x more often than build specs. — [arXiv](https://arxiv.org/abs/2610.31778)
- **Slipstream: Trajectory-Grounded Compaction Validation**. arXiv 2605.08580, Chen et al., 2026-05-09. Compacts asynchronously while the agent runs and uses a judge to validate the summary. Up to +8.8 pp accuracy and up to 39.7% lower end-to-end latency (SWE-bench Verified, BrowseComp). — [arXiv](https://arxiv.org/abs/2605.08580)
- **ACON: Optimizing Context Compression for Long-horizon LLM Agents**. arXiv 2510.00615, Kang et al., 2025-10-01. Optimizes compression guidelines by analysing failures where compressed context caused a task to fail, then distills the compressor into smaller models. Peak tokens fall 26–54%, with up to 46% performance improvement for smaller LMs. — [arXiv](https://arxiv.org/abs/2510.00615)
- **ReSum**. arXiv 2509.13313, Wu et al., 2025-09-16. Periodic summarization for web-search agents: +4.5% over ReAct without training, and a further +8.2% with ReSum-GRPO using only 1K training samples. — [arXiv](https://arxiv.org/abs/2509.13313)
- **AgentFold**. arXiv 2510.24699, Ye et al., 2025-10-28. The agent proactively "folds" its own history at multiple granularities; 36.2% on BrowseComp and 47.3% on BrowseComp-ZH. Requires a trained model. — [arXiv](https://arxiv.org/abs/2510.24699)
- **MEM1**. arXiv 2506.15841, Zhou et al., 2025-06-18. RL-trained constant-memory internal state: 3.5x performance and 3.7x lower memory vs Qwen2.5-14B-Instruct on a 16-objective multi-hop QA task. Requires training. — [arXiv](https://arxiv.org/abs/2506.15841)
- **ACM: Agentic Context Management for Long Horizon Tasks**. arXiv 2607.23809, Li et al., 2026-07-26. Gives the agent context-editing tools (compress, offload to external memory, retrieve on demand) plus a post-training pipeline. — [arXiv](https://arxiv.org/abs/2607.23809). [unverified, from search snippet: in an appendix, Qwen3-4B-thinking ends after about 2 turns with about 1 tool call, so the context tools are never exercised, and the authors moved to a 9B model.]
- **Context as an Environment (Scroll)**. arXiv 2608.21690, Lin et al., 2026-08-21. Pairs an append-only Event Log with a persistent Python kernel the agent uses to manage its context programmatically. 94.8% on LongMemEval_S, 73.1% on BEAM_10M (+5.1 over the best published system), and 86.7% on LOCA_256K (+37.4). — [arXiv](https://arxiv.org/abs/2608.21690)
- **Agentic Context Engineering (ACE)**. arXiv 2510.04618, Zhang et al., 2025-10-06.
  - Abstract: +10.6% on agents and +8.6% on finance. It names "brevity bias" and "context collapse" as failure modes of rewrite-style context optimization. — [arXiv abs](https://arxiv.org/abs/2510.04618)
  - From the HTML:
    - Design: Generator, Reflector and Curator roles. Context is stored as itemized bullets with IDs and helpful/harmful counters, merged by non-LLM logic through delta updates. A grow-and-refine step deduplicates by embedding.
    - Context collapse example: a Dynamic Cheatsheet context shrank from 18,282 to 122 tokens and accuracy fell from 66.7% to 57.1%, below the 63.7% no-adaptation baseline.
    - Model: DeepSeek-V3.1.
    - AppWorld: 59.4% vs IBM CUGA's 60.3%. ACE beat CUGA on test-challenge by 8.4% TGC.
    - Cost: 82.3% lower adaptation latency vs GEPA, and 91.5% lower latency with 83.6% lower token cost vs Dynamic Cheatsheet.
    - Limitations: it needs a strong Reflector and reliable feedback, and degrades without them. — [arXiv HTML](https://arxiv.org/html/2510.04618v3)
- **Don't Break the Cache: An Evaluation of Prompt Caching for Long-Horizon Agentic Tasks**. arXiv 2601.06007, Lumer et al. (PwC), 2026-01-09. Three caching strategies across OpenAI, Anthropic and Google on DeepResearch Bench. Caching cuts API cost by 41–80% and improves time to first token by 13–31%. Full-context caching can paradoxically increase latency. — [arXiv](https://arxiv.org/abs/2601.06007). [unverified: the exact recommended strategy, likely caching the stable system prompt and tool prefix while avoiding cache breaks from dynamic content.]
- **Small models and context-management tools**. Trained Agentic Context Management, arXiv 2610.02404, Sandlund et al., 2026-10-01, fine-tunes Qwen3.6-35B-A3B with self-call and token-read tools. An 8,000-token-context model matches GPT-5.4 with a 1M context on OOLONG-synth for documents over 40K tokens. — [arXiv](https://arxiv.org/abs/2610.02404)
- Sub-agent context isolation: Claude Code subagents run in separate context windows and return only a summary to the parent [unverified; from product knowledge, not fetched this session]. The OPENDEV paper (2603.05344) uses dual planning and execution agents. — [arXiv](https://arxiv.org/abs/2603.05344). I found no arXiv paper within my budget that quantifies sub-agent isolation gains specifically.
- Production compaction:
  - Codex CLI auto-compacts at `model_auto_compact_token_limit`, which is unset by default and falls back to the model limit. Reportedly it cannot be set above 90% of the window. — [Codex issue #4106](https://github.com/openai/codex/issues/4106), [third-party write-up](https://codex.danielvaughan.com/2026/03/31/codex-cli-context-compaction-architecture/) [unverified against official docs]
  - Claude Code has a token-threshold auto-compact plus manual `/compact`. — [comparison article](https://codex.danielvaughan.com/2026/04/14/context-compaction-deep-dive-codex-cli-claude-code-opencode/) [unverified]
  - Anthropic also offers server-side compaction as an API feature. — [Anthropic cookbook](https://platform.claude.com/cookbook/tool-use-context-engineering-context-engineering-tools)

### Inferences
- **Cache-friendly layout.** For Gavel, a fixed system prompt plus a fixed tool list plus append-only history is already cache-friendly.
  - Masking rewrites old turns, which breaks prefix caching from the masked point onward.
  - To keep the cache intact, mask in coarse batches (for example, re-mask only every K turns, or when a token threshold is crossed), as OpenCode's 20k minimum-saving rule does. Do not shift the window by one every turn.
  - With llama.cpp or vLLM local prefix caching this matters for latency, not dollars.
- **Compaction must protect instructions.** Given 2610.31778, any summary must never replace the system prompt or the original user task. Gavel should pin "task + constraints" verbatim and summarize only the tool-interaction middle. This also suits transparency: the visible system prompt is never rewritten.
- **ACE-style playbooks** are the transparent alternative to opaque summaries. Each bullet is an auditable, diffable line with an ID and counters, so the playbook can be versioned and replayed.

### Gaps
- Claude Code's exact auto-compact threshold and prompt, and its subagent isolation mechanics, were not verified from primary docs in this session.
- The exact cache-strategy recommendations of 2601.06007 beyond the abstract were not read.

## Q3. Agent memory for tool use (episodic/procedural, workflows, skills, ReasoningBank) and memory poisoning

### Takeaway
Procedural memory works. Workflows, reasoning strategies and playbooks distilled from past trajectories give double-digit relative gains. But experience memory is a high-value attack surface: poisoned "successful experiences" persist and get imitated. For Gavel's Windows-admin domain, any memory must be human-reviewed, provenance-tagged and off by default.

### Cited Findings
- **Agent Workflow Memory (AWM)**. arXiv 2409.07429, Wang et al., 2024-09-11. Induces reusable workflows from trajectories: 24.6% and 51.1% relative success gains on Mind2Web and WebArena. — [arXiv](https://arxiv.org/abs/2409.07429)
- **ReasoningBank**. arXiv 2509.25140, Ouyang et al. (Google), 2025-09-29. Distills reasoning strategies from both judged successes and failures, and adds memory-aware test-time scaling (MaTTS). It beats raw-trajectory and success-only memory on web and SWE benchmarks. The abstract has no numbers; I did not read them from the full text. — [arXiv](https://arxiv.org/abs/2509.25140)
- **Memp: Exploring Agent Procedural Memory**. arXiv 2508.06433, Fang et al., 2025-08-08. Build, retrieve and update procedural memory, with steadily higher success on TravelPlanner and ALFWorld. The abstract has no numbers. — [arXiv](https://arxiv.org/abs/2508.06433)
- **Dynamic Cheatsheet**. arXiv 2504.07952, Suzgun et al., 2025-04-10. Test-time adaptive memory: GPT-4o on Game of 24 went from 10% to 99%. — [arXiv](https://arxiv.org/abs/2504.07952). ACE shows it can suffer context collapse (see Q2).
- **Mem0**. arXiv 2504.19413, Chhikara et al., 2025-04-28. Production long-term memory: 26% relative LLM-judge gain over OpenAI memory, 91% lower p95 latency, and more than 90% token savings. This is conversational memory, not tool-procedural memory. — [arXiv](https://arxiv.org/abs/2504.19413)
- **AgentPoison**. arXiv 2407.12784, Chen et al., 2024-07-17. Poisoning memory or the RAG knowledge base gives more than 80% average attack success with less than 1% benign impact and a poison rate under 0.1%. — [arXiv](https://arxiv.org/abs/2407.12784)
- **MINJA**. arXiv 2503.03704, Dong et al., 2025-03-05. Injects memory through query-only interaction. — [arXiv](https://arxiv.org/abs/2503.03704). It is cited as achieving over 95% injection success, with 70% attack success under idealized conditions. — [2601.05504](https://arxiv.org/abs/2601.05504)
- **Memory Poisoning Attack and Defense on Memory Based LLM-Agents**. arXiv 2601.05504, Sunil et al., 2026-01-09. Uses EHR agents. Realistic pre-existing memories reduce MINJA's effectiveness. Proposes moderation with composite trust scoring and memory sanitization; thresholds need careful tuning. — [arXiv](https://arxiv.org/abs/2601.05504)
- **MemoryGraft**. arXiv 2512.16962, Srivastava et al., 2025-12-18. Implants malicious "successful experiences" that the agent later imitates (MetaGPT DataInterpreter, GPT-4o). — [arXiv](https://arxiv.org/abs/2512.16962)
- **From Untrusted Input to Trusted Memory**. arXiv 2606.04329, Dash et al., 2026-06-03. Identifies four memory write channels and nine structural vulnerabilities, gives a six-class attack taxonomy, and introduces the MPBench benchmark. The search snippet says existing prompt-injection defenses do not cover memory poisoning. — [arXiv](https://arxiv.org/abs/2606.04329)
- **MemAudit**. arXiv 2605.23723, Tan et al., 2026-05-22. Post-hoc auditing using a counterfactual influence score and a consistency graph. QA attack success drops from 70% to 0%, and RAP from 83.3% to 0%. — [arXiv](https://arxiv.org/abs/2605.23723)
- Production memory:
  - Anthropic's memory tool is client-side, file-based and developer-controlled. — [Anthropic docs](https://platform.claude.com/docs/en/build-with-claude/context-editing), [news](https://www.anthropic.com/news/context-management)
  - [unverified: Claude Code CLAUDE.md, Codex AGENTS.md and OpenCode AGENTS.md are human-authored procedural memory files loaded into context, not auto-learned.]

### Inferences
- For Gavel, the safest procedural memory is an ACE- or AWM-style playbook file.
  - It is written by a reflector from logged trajectories but merged only after human approval (a diff review).
  - Each bullet carries provenance: source session id, tool calls, and outcome.
  - At session start it is loaded into a dedicated, visible block that comes after the fixed system prompt.
  - This keeps the "fixed visible system prompt" promise: the playbook is a separate, versioned, logged input.
- Tool outputs are untrusted input. Event logs, file contents and web pages can carry injected text, and in a Windows-admin context, auto-writing memory from them is exactly the 2606.04329 or MemoryGraft channel. Default: no automatic memory writes from tool outputs.

### Gaps
- ReasoningBank's and Memp's quantitative results were not read from the full text.
- I found no paper on procedural memory evaluated specifically with 4B/8B local models for tool use.

## Q4. What fits small local models (Qwen3-4B/8B, limited context, quantized)?

### Takeaway
Small models gain most from context management, but they cannot be trusted to manage context themselves or to write good summaries. Use deterministic, harness-side policies (masking, spill-to-file, tight output budgets) and keep LLM summarization, if it is used at all, as a last resort, possibly done by a larger model.

### Cited Findings
- ACON: distilled compressors give up to 46% performance improvement for smaller LMs. — [arXiv](https://arxiv.org/abs/2510.00615)
- **Bud ContextCompact 2.0**. arXiv 2610.25516, VG et al., 2026-10-18. Compaction for small models in constrained windows. A 1.2B model scores 0.335 with compaction vs 0.247 with truncation. SWE-bench long-session resolve rate rises from 41% to 53%. But a 45-minute budget erased the gain, and the median summary takes 161 s, which is a real latency cost locally. — [arXiv](https://arxiv.org/abs/2610.25516)
- ACM appendix [unverified snippet]: Qwen3-4B-thinking stops after about 2 turns, so self-managed context tools go unused. — [arXiv](https://arxiv.org/abs/2607.23809)
- Complexity Trap: masking was neutral or helpful for Qwen3-32B thinking (+1.6 pp, -9.8% cost). In non-thinking mode, solve rate dropped 2 pp, which was not significant. — [arXiv HTML](https://arxiv.org/html/2508.21433)
- Context Length Alone Hurts (13.9–85% degradation with length) applies more strongly to small models' short effective windows. — [arXiv](https://arxiv.org/abs/2510.05381). Bud ContextCompact notes that effective context is often far shorter than the advertised window. — [arXiv](https://arxiv.org/abs/2610.25516) [snippet-level]
- [unverified, search snippet] Customer-Agent (arXiv 2606.07995, not checked via API): Qwen3-4B with tools scored 0.86 at 32k and 0.77 at 64k context. — [arXiv PDF](https://arxiv.org/pdf/2606.07995)

### Inferences
- Suggested Gavel budget for Qwen3-4B/8B at a 32k native window, with a working target of about 16–24k:
  - fixed system prompt plus tool schemas: 3k or less
  - pinned task: 1k or less
  - masking window: W=3–5 tool turns, smaller than the paper's 10 because the window is smaller
  - spill threshold: about 1.5–2k tokens per tool output, with a 20–40 line preview
  - hard cap per observation as a final guard
- Make the policy profile-based (`small` vs `frontier`), selected by model id and logged in the session header.
- Self-managed context tools (ACM, AgentFold, DCP-style "prune" tools) are a poor fit for 4B models. They belong in the frontier profile only.

### Gaps
- No direct measurement of Qwen3-4B/8B (quantized Q4/Q8) degradation curves on agentic tool trajectories was found.
- The effect of quantization on long-context tool use was not covered in sources found.

## Q5. Interaction with transparency/replay, and ranked shortlist of adoptable ideas

### Takeaway
Deterministic, pure-function context policies (masking, spill-to-handle, pinning) are fully replayable from the log. LLM summarization and auto-memory introduce a second, stochastic model call whose output becomes input. This is acceptable only if that call is itself logged as a first-class model call and replay uses the recorded output.

### Cited Findings
- OpenCode never modifies stored history; pruning is applied only when the request is built. This is the replay-friendly pattern. — [write-up](https://lin-guanguo.github.io/llm-memory-research/opencode.research/) [unverified vs source]
- Scroll uses an append-only Event Log as the source of truth, and context is a computed view over it. — [arXiv 2608.21690](https://arxiv.org/abs/2608.21690)
- Summaries are lossy for instructions (2610.31778) and lossy overall even for frontier models (2611.25673). Slipstream adds a judge to validate them (2605.08580). — [2610.31778](https://arxiv.org/abs/2610.31778), [2611.25673](https://arxiv.org/abs/2611.25673), [2605.08580](https://arxiv.org/abs/2605.08580)
- ACE delta updates are itemized and merged by non-LLM logic, so they are diffable. — [arXiv HTML](https://arxiv.org/html/2510.04618v3)
- Users have complained that Codex auto-compaction happens silently, and a GitHub issue asks for compaction only on explicit request. — [Codex issue](https://github.com/openai/codex/issues/4106), [OpenAI forum](https://community.openai.com/t/why-does-codex-trigger-context-automatically-compacted-so-frequently/1383513) [community sources]

### Inferences: ranked shortlist for Gavel
1. **Event log as source of truth; context as a pure rendered view.** Hook: `before_model`, `render(log, policy) -> messages`. Never mutate history. Log the policy version and the exact rendered messages for every call. Replay re-renders and diffs. Production precedent: OpenCode and Scroll.
2. **Observation masking with a rolling window.** Paper: 2508.21433. Hook: `before_model`. Use a fixed placeholder with call id, size and hash. W=10 for frontier, about 3–5 for Qwen3-4B/8B. Re-mask in batches to preserve the prefix cache. Production precedent: OpenCode prune, Anthropic `clear_tool_uses`.
3. **Spill large tool outputs to handles, with preview plus `read_artifact`/`grep_artifact` tools.** Papers: 2511.22729, 2603.05344. Hook: `after_tool`. The threshold comes from the profile. The full output stays in the log and artifact store. Production precedent: Pydantic AI, Strands, Vectara, OPENDEV.
4. **Append-only, cache-stable prompt layout.** Paper: 2601.06007, 41–80% cost reduction. Hook: session-level layout invariant, in this order: fixed system prompt, fixed tool schemas, pinned task, history. No timestamps or dynamic content in the prefix. Emit cache-hit metrics in the log.
5. **Pin task and constraints verbatim; summarization only as a logged last resort.** Papers: 2610.31778, 2508.21433 hybrid, 2611.25673. Hook: `before_model` when over budget. The summary call is a first-class logged model call, replay uses the recorded summary, and it is never applied to the system prompt or the user task. Production precedent: Claude Code and Codex auto-compact, which are opaque; Gavel's version would be visible.
6. **Server-side tool-output shaping in MCP tools.** Return selected fields and counts, not raw object dumps. Hook: tool design and `after_tool` formatter. The basis is inference only (no direct paper found), but it is consistent with SWE-agent ACI 2405.15793.
7. **Human-approved procedural playbook (ACE/AWM-style) with provenance.** Papers: 2510.04618, 2409.07429, 2509.25140. Hook: `session` end runs the reflector, which proposes delta bullets; a human approves; the playbook is loaded at session start as a separate visible block. Do it later, after the coding agent exists, and frontier-reflector only.
8. **Memory-poisoning guardrails: no auto-write from tool outputs, provenance per item, audit.** Papers: 2606.04329, 2512.16962, 2407.12784, 2605.23723. Hook: `session` and memory-write path. Prerequisite for item 7.

### Gaps
- No paper directly evaluates the "replayability" of context policies. The transparency trade-off is my inference from the mechanics above.
- Ideas 2–4 lack a small-model (4B/8B) validation. Gavel should run its own ablation (raw vs masking W in {3,5,10} vs spill thresholds) on its Windows-admin task set.
