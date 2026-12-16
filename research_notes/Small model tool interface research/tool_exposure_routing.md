# Tool exposure, retrieval and routing for LLM agents, with a focus on small open-weight models (<=14B)

Research date: 2026-12-14. About 22 tool calls in total: 5 web searches and 17 abstract-page fetches.

Verification conventions:
- "Verified" means I read the claim on the paper's arXiv abstract page (arxiv.org/abs/ID). Most of those pages give only abstract-level numbers; I did not read the full-paper tables.
- [unverified] means the claim came only from a search-engine snippet, which summarised the paper's text, and I did not confirm it on the abstract page.
- Dates are the v1 submission dates shown on the abstract page.
- Two date anomalies are flagged where they occur: an arXiv ID prefix (YYMM) that does not match the listed submission date. Treat those papers with extra care.

## Q1. Which Oct–Dec 2026 papers, and other key 2026 work, go beyond RAG-MCP (2505.03275), MCP-Zero (2506.01056) and ToolRet (2503.01763)?

### Takeaway
The field has moved past "embed the query, take the top-k tools" in four directions:
1. **Set-level retrieval.** Instead of scoring one tool at a time, papers now measure completeness@k, meaning the whole required tool set is retrieved.
2. **Trajectory- and history-aware retrieval.** TRACER and ACE-Router predict the next tool from the calls made so far.
3. **Gateway-level exposure design.** GatewayBench compares flattened gateways (all tools shown) with hierarchical ones (discovery meta-tools). The MCP Gateway paper and Tool Recommendation are production systems.
4. **Exposure alternatives to retrieval.** These include code mode, schema compression and taxonomy-based presentation.

Only one paper in the Oct–Dec window targets small, frozen, open-weight models under MCP directly: Selective Tool-Context Calibration (2612.17474). A second, on position bias in small Qwen3 models (2612.17348), is relevant but carries a date anomaly.

### Cited Findings

**Oct–Dec 2026 (most recent first)**

- **Selective Tool-Context Calibration for MCP Agents (arXiv:2612.17474).** Submitted 28 Oct 2026 per the abstract page.
  - Targets small, frozen, open-weight LLMs in MCP deployments, where exposing the full tool pool "distracts" them.
  - Proposes a training-free, accuracy-only calibration gate. It replaces a fixed default configuration only when the advantage is statistically supported out-of-fold.
  - Setup: an extended MCPToolBench++ with 685 tools, tool pools of 32–256, and eight local small LLMs. The search snippet gave these as 4–8.8B [unverified sizes].
  - The gate **passes for retriever configurations**: dense, lexical, hybrid fusion, and local-LLM query expansion.
  - The gate **fails for generation-side context-assembly knobs**: retrieval depth K and the tool-description variant. It fails even with a re-authored description corpus.
  - Model names and accuracies are not on the abstract page.
  - [Source](https://arxiv.org/abs/2612.17474)
- **"The Answer Is Always First, and That Is Where Small Models Are Weakest": Position Bias in LLM Tool Selection on MetaTool Task2 (arXiv:2612.17348).** The abstract page lists v1 as 25 Aug 2026, which conflicts with the 2612 ID, so the date is uncertain.
  - Every released MetaTool Task2 row puts the correct tool first of 10 candidates.
  - The study rotated the correct tool through all 10 positions for 4 Qwen3 models (0.6B to 4B) on 200 English requests, under free and restricted decoding.
  - Moving the correct tool off the first slot raised accuracy in 7 of 8 model/decoding combinations. The largest gain was +23.3 points (95% CI [17.9, 28.6]) for Qwen3-0.6B.
  - When the correct tool was last, models named the first-listed tool at most 7.5% of the time.
  - Conclusion: for these small models, the first position is the worst.
  - [Source](https://arxiv.org/abs/2612.17348)
- **Beyond Plain MCP: Do Decision Models and Code Mode Make Tool Use Cheaper and Faster? (arXiv:2611.19123).** Submitted 14 Nov 2026.
  - Setup: 12 servers, up to 1,958 distractor tools, and three open-weight agents (Qwen, Gemma, Nemotron), evaluated with a preregistered protocol on a sealed test split.
  - **Code mode beat plain MCP, cutting tokens by 70–90%** while improving utility.
  - Return-shape hints in the code stubs changed success by up to **39.5 points** for weaker agents, which is larger than the effect of adding a router.
  - The **hypothesis that a decision layer (router) in front of code mode beats code mode alone was NOT confirmed.** Gains for weaker agents were minor and non-significant, and the strongest agent paid a slight cost.
  - The author releases a fine-tuned **4B tool-selection model**.
  - [Source](https://arxiv.org/abs/2611.19123)
- **Completeness and Cost of Retrieval Structures for Multi-Tool Requests in LLM Agents (arXiv:2610.41905).** Submitted 30 Oct 2026.
  - Compares six retrieval structures: flat lexical, flat dense, LLM query decomposition, LLM-navigated hierarchy, server-then-tool matching, and dependency graphs, plus a trained set-level retriever.
  - Testbeds: AppWorld (345 queries) and MCP-Bench (103 tasks over 257 MCP tools).
  - Main metric: completeness@k (the full required tool set appears in the top k). Numbers are in Q2 and Q4.
  - [Source](https://arxiv.org/abs/2610.41905)
- **Tool Recommendation for Multi-Step Agents: Finding Every Tool a Task Needs (arXiv:2610.23707).** Submitted 16 Oct 2026.
  - A deployed gateway exposes about 8,200 tools through a **fixed interface of 3 tools**.
  - On ToolRet it puts every needed tool in the top 10 **57% more often than BM25**, and it "compares favorably with systems up to nine times its size".
  - The first recommendation covered every required tool in 93% of Codex sessions.
  - Against a fixed list of 100 tools: input tokens fell 17% (Codex) and 40% (Claude Code), the total bill fell in all 14 runs (by up to 40%), and task completion was unchanged.
  - [Source](https://arxiv.org/abs/2610.23707)
- **GatewayBench: Unified Capability and Security Evaluation Platform for MCP Gateways (arXiv:2610.23449).** Submitted 16 Oct 2026.
  - Classifies gateways as **flattened** or **hierarchical**.
  - Scale: 524 tasks across 6 domains, and a pool of 11,118 real tools from 251 MCP servers. Irrelevant tools are injected to grow the visible tool surface.
  - Evaluates 7 gateways.
  - Gateway designs differ substantially in completion, efficiency and attack resilience, and the differences depend strongly on the model and harness.
  - The search snippet adds that hierarchical gateways are "markedly more robust to indirect tool-injection attacks" [unverified: not on the abstract page].
  - [Source](https://arxiv.org/abs/2610.23449)
- **TRACER: Trajectory-Aware Tool Retrieval for LLM Agents (arXiv:2610.21267).** Submitted 15 Oct 2026.
  - Stores observed tool-call sequences in a trie and ranks the next likely calls.
  - On τ² (retail plus telecom), GPT-5.4 tool-selection accuracy rose 4.7 points and input tokens per step fell 80%, exposing **5 of 128 tools**.
  - In full-turn autonomous execution it matched full-registry task success with 61% fewer tokens per step.
  - It beat full-registry selection in **21 of 24 model–environment pairs**, by 6–10 points on average. Its worst shortfall was 2.2 points.
  - [Source](https://arxiv.org/abs/2610.21267)
- **Understanding the Hierarchical Structure and Functional Landscape of the MCP Ecosystem (MCPacific, arXiv:2610.05319).** Submitted 4 Oct 2026.
  - Scale: 1,328,233 tool specs from 124,267 unique servers across 17 marketplaces, organised into a hierarchical taxonomy of 58,915 capabilities.
  - 98.5% of tools have at least one functional alternative.
  - Presenting candidates through the taxonomy improved Pass@0.75 by **up to 12 points for crowded candidate sets, across all 4 models tested**. The models are not named on the abstract page.
  - [Source](https://arxiv.org/abs/2610.05319)

**Other key 2026 work**

- **Toollery: Scaling LLM Agents to Thousands of Skills and Tools (arXiv:2609.22218).** v1 2 Sep 2026; v2 18 Oct 2026; EMNLP 2026.
  - A training-free method that generates user-intent queries from each tool spec and indexes them, so requests map to a compact top-K set.
  - Evaluated on SkillRouter (about 79K capabilities), BFCL-V4 (440+ tools) and 3,396 cockpit requests over 220 tools.
  - Recall improves over plain spec retrieval. At top-10, end-to-end selection improves on the cockpit set, and BFCL-V4 AST accuracy is comparable to baseline.
  - Caveat: the gains "depend on workload coverage and provider caching".
  - [Source](https://arxiv.org/abs/2609.22218)
- **Risk-Aware Reranking for Agentic Tool Retrieval (arXiv:2608.22751).** Submitted 24 Aug 2026; CIKM 2026.
  - A reranker on a frozen first-stage retriever that scores relevance and exposure risk separately.
  - 6,108 tools from UltraTool and Seal-Tools are annotated with 5 risk levels.
  - Frames retrieval as a safety boundary.
  - [Source](https://arxiv.org/abs/2608.22751)
- **Tools Are Not Islands: Set-Level Tool Retrieval via Query-Conditioned Hyperedge Prediction (HYSET, arXiv:2607.25718).** Submitted 28 Jul 2026.
  - Scores whole tool sets on a co-invocation hypergraph and reports gains on ToolBench. No numbers on the abstract page.
  - [Source](https://arxiv.org/abs/2607.25718)
- **Scaling LLM Agent Tool Access: The MCP Gateway (arXiv:2607.15593).** v1 17 Jul 2026; v2 2 Nov 2026; ACM SIGOPS ATC 2026.
  - Its production hybrid retrieval engine sustains **about 98% Top-15 recall** over 3,000+ tools and converts 315 OpenAPI services.
  - [Source](https://arxiv.org/abs/2607.15593)
- **Tool-Schema Compression Enables Agentic RAG Under Constrained Context Budgets (arXiv:2605.26165).** Submitted 24 May 2026.
  - Tests 14 local models (1.5B–32B) with 28 tools.
  - JSON schemas overflow an 8K context, where exact match averages 2.6%. TSCG compression saves 44–50% of schema tokens and adds +20.5 pp on average (+24.7 pp for the 6 fully enabled models).
  - At 32K, 4 of 5 models change by 1 pp or less.
  - [Source](https://arxiv.org/abs/2605.26165)
- **Semantic Tool Discovery for LLMs: A Vector-Based Approach to MCP Tool Selection (arXiv:2603.20313).** Submitted 19 Mar 2026.
  - Benchmark: 140 queries over 121 tools from 5 MCP servers.
  - Results: Hit@3 of 97.1%, MRR 0.91, retrieval under 100 ms, and a 99.6% cut in tool-related tokens.
  - [Source](https://arxiv.org/abs/2603.20313)
- **Tool-DC, Try-Check-Retry (arXiv:2603.11495).** Submitted 12 Mar 2026.
  - Uses divide-and-conquer over long noisy candidate lists.
  - The training-free variant gains up to +25.10% on average on BFCL and ACEBench.
  - The trained variant lets **Qwen2.5-7B** match or beat o3 and Claude-Haiku-4.5.
  - [Source](https://arxiv.org/abs/2603.11495)
- **ACE-Router (arXiv:2601.08276).** v1 13 Jan 2026.
  - Trains history-aware "Light Routing Agent" routers on synthesised multi-turn trajectories, evaluated on MCP-Universe and MCP-Mark.
  - No numbers on the abstract page. The search snippet says it was trained on Qwen3-8B [unverified].
  - [Source](https://arxiv.org/abs/2601.08276)
- **HumanMCP (arXiv:2602.23367).** The abstract page lists v1 as 18 Dec 2025, which conflicts with the 2602 ID.
  - A dataset of human-like queries for 2,800 tools across 308 MCP servers, built on the MCP-Zero data.
  - [Source](https://arxiv.org/abs/2602.23367)
- **Seen only as search titles, not checked** [unverified]:
  - ToolQP, multi-step tool retrieval via query planning (2601.07782)
  - PCTD (2607.15696)
  - SING, active tool discovery (2606.16591)
  - Tool Retrieval Bridge (2604.07816)
  - MCPEvol-Bench (2607.14642)
  - What a random draw from the MCP registry contains (2609.10962)
  - Task-aware MCP server recommendation (2604.17234)
  - Source-style collapse in skill retrieval (2608.16502)
  - Search results [1](https://arxiv.org/pdf/2601.07782), [2](https://arxiv.org/pdf/2607.15696), [3](https://arxiv.org/pdf/2606.16591), [4](https://arxiv.org/pdf/2604.07816), [5](https://arxiv.org/pdf/2607.14642)
- **2025 background** [unverified this session]:
  - Dynamic ReAct (2509.20386, 22 Sep 2025), checked on its abstract page: five architectures ending in search-and-load, which "reduces tool loading by up to 50%" while keeping accuracy. [Source](https://arxiv.org/abs/2509.20386)
  - ScaleMCP (2505.06416): the agent can re-query the tool store. [Search result](https://arxiv.org/pdf/2505.06416)
  - LiveMCPBench (2508.01780): across 12 frontier models, retrieval is the main bottleneck. [Search result](https://arxiv.org/pdf/2508.01780)
  - NetMCP/SONAR (2510.13467): coarse-to-fine retrieval, servers first, then tools. [Search result](https://arxiv.org/pdf/2510.13467)

### Inferences
- The newest work (Oct–Nov 2026) measures **set completeness for multi-tool tasks**, not single-tool hit rate. A single-tool Hit@k such as 97.1% at K=3 overstates real coverage for agent tasks.
- Two Oct–Nov 2026 papers (2611.19123 and 2612.17474) separately warn that routing or retrieval knobs (router presence, depth K) often show no statistically significant benefit once you control properly. This argues for modest expectations and for A/B testing on your own harness.

### Gaps
- I did not read the full-paper tables, so I have no exact per-model numbers for GatewayBench, MCPacific, Calibration (2612.17474) or HYSET.
- I did not check leaderboards for MCP-Bench, MCPToolBench++ or LiveMCPBench.
- I found no papers from 1–14 Dec 2026 beyond the two 2612.* IDs, and both list earlier submission dates.

## Q2. What retrieval quality do tool retrievers achieve? Do tool-specific retrievers or embedders beat generic ones?

### Takeaway
On single-tool queries over small catalogs, retrievers are good: Hit@3 of about 97% over 121 tools, and Top-15 recall of about 98% over 3,000+ tools in production. Multi-tool completeness collapses: completeness@10 is 0.08–0.17 for queries needing four or more tools. Tool-specific training clearly helps:
- ToolRet-trained NV-Embed rose from 33.83 to 42.71 NDCG@10 [unverified snippet].
- A trained set-level retriever reached 0.58 completeness on MCP-Bench, against 0.40 for an LLM-navigated hierarchy.
- A deployed system beat BM25 on full-set top-10 coverage by 57%.

### Cited Findings
- **ToolRet completeness (2610.41905).** completeness@10 is 0.58–0.67 for single-target queries and 0.08–0.17 for queries with four or more targets, over all 7,961 ToolRet queries. No untrained structure making at most 1 LLM call per query completes more than 10% of AppWorld queries at k=16. [Source](https://arxiv.org/abs/2610.41905)
- **Trained set-level retriever (2610.41905).** Trained on 75–90 in-domain queries, with 0 LLM calls, it reaches completeness 0.33 (AppWorld) and 0.58 (MCP-Bench).
- **Downstream effect of completeness (2610.41905).** With the official AppWorld agent, tasks with a complete retrieved set succeeded 21/21, against 2/39 for incomplete sets. [Source](https://arxiv.org/abs/2610.41905)
- **Tool Recommendation vs. BM25 (2610.23707).** It puts every needed tool in the top 10 57% more often than BM25 on ToolRet. [Source](https://arxiv.org/abs/2610.23707)
- **Production hybrid retrieval (2607.15593).** About 98% Top-15 recall over 3,000+ tools. The method is not specified beyond "hybrid". [Source](https://arxiv.org/abs/2607.15593)
- **Dense retrieval over 121 MCP tools (2603.20313).** Hit@3 97.1%, MRR 0.91, latency under 100 ms. The embedder is not named on the abstract page. [Source](https://arxiv.org/abs/2603.20313)
- **ToolRet baselines (2503.01763), from the original paper as summarised in a search snippet** [unverified this session]:
  - Best off-the-shelf model, NV-Embed-v1: 33.83 average NDCG@10 and under 45% Completeness@10 in the query-only setting.
  - Training on ToolRet-train raises it to 42.71.
  - [alphaxiv page](https://www.alphaxiv.org/abs/2503.01763)
- **Fine-tuned ToolRet encoder vs. general retrievers** [unverified snippet]. A fine-tuned ToolRet encoder "outperforms general-purpose retrievers by a large margin". Frozen ToolRet-BGE scores NDCG@5 0.658 in the risk-aware reranking paper. [Search result](https://arxiv.org/html/2608.22751v1)
- **Query planning (ToolQP, 2601.07782)** [unverified snippet]. Reports 5–7% out-of-domain nDCG@10 gains over the base retrievers. [Search result](https://arxiv.org/html/2601.07782)
- **Query-side indexing (Toollery).** Indexing generated user-intent queries, rather than raw specs, improves recall over plain spec retrieval. [Source](https://arxiv.org/abs/2609.22218)
- **Calibration gate (2612.17474).** On MCPToolBench++ (685 tools), retriever choices (dense, lexical, hybrid fusion, local-LLM query expansion) produce statistically supported accuracy differences for small models. [Source](https://arxiv.org/abs/2612.17474)

### Inferences
- For a local qwen3:8b stack, the evidence favours three moves:
  1. Use hybrid retrieval (BM25 plus dense).
  2. Index synthetic intent queries per tool (Toollery-style), or fine-tune a small embedder on in-domain queries. Even 75–90 queries helped in 2610.41905.
  3. Expose a k large enough to cover multi-tool tasks.
- The jump from single-tool to multi-tool completeness is the main risk.

### Gaps
- I found no verified head-to-head table of generic embedders (bge, e5, nomic, Qwen3-Embedding) against tool-specific embedders on ToolRet in 2026.
- I found no verified evidence on whether a cross-encoder reranker beats a bi-encoder for tool retrieval specifically.

## Q3. How much does selection accuracy drop as the visible tool count grows, for small models specifically?

### Takeaway
The drop is consistent and largest for small models, but its size depends on the setup:
- Context overflow is catastrophic: 2.6% exact match with 28 JSON tools at 8K context.
- Moderate growth costs a few points, for example Qwen3-8B going from 43.48 to 40.31 as tools grow from 5 to 21 [unverified].
- Ordering and position effects can be as large as count effects for sub-4B models, up to 23.3 points.

### Cited Findings
- **Context overflow (2605.26165).** 14 local models (1.5B–32B) with 28 tool definitions:
  - At 8K, JSON schemas overflow and exact match averages 2.6%.
  - Compression restores +20.5 pp.
  - At 32K, where both formats fit, there is almost no difference (4 of 5 models within 1 pp).
  - So for small models the first-order effect is **budget overflow**, not the count alone.
  - [Source](https://arxiv.org/abs/2605.26165)
- **Distractor dilution (2605.26165)** [unverified snippet]. Models of 8B and under got worse as more chunks were added. A frontier JSON overflow was quoted at about 82 tools, which conflicts with the "about 494 tools" on the abstract page; the abstract-page figure is preferred. [Search result](https://arxiv.org/html/2605.26165)
- **Small-model pool range (2612.17474).** Eight local small LLMs are tested with pools of 32–256 tools, which the paper frames as the distracting regime. [Source](https://arxiv.org/abs/2612.17474)
- **Position bias in Qwen3 0.6B–4B (2612.17348).** With 10 candidates, moving the correct tool off position 1 raised accuracy by up to 23.3 pp (Qwen3-0.6B), in 7 of 8 conditions. [Source](https://arxiv.org/abs/2612.17348)
- **Candidate-count growth (Tool-DC, 2603.11495)** [unverified snippet]. Going from fewer than 10 to 20 candidates degraded all LLMs, with smaller models suffering most. Extending the BFCL pool from 10 to 50 caused further drops. [Search result](https://arxiv.org/html/2603.11495)
- **TimeART (2601.13653)** [unverified snippet]. Untrained Qwen3-8B dropped from 43.48 to 40.31 as tools grew from 5 to 21; a fine-tuned model improved with more tools. [Search result](https://arxiv.org/pdf/2601.13653)
- **HumanMCP (2602.23367)** [unverified snippet]. Accuracy fell about 10 points from 10 to 100 tools. Gemini 2.0 Flash started at 98.4% at 10 tools. These are not small models. [Search result](https://arxiv.org/pdf/2602.23367)
- **LongFuncEval (2505.10570)** [unverified snippet]. Accuracy degrades as catalogs grow to 65K–120K tokens, with lost-in-the-middle effects for some 8B models. [Search result](https://arxiv.org/pdf/2505.10570)
- **TRACER (2610.21267).** Even for frontier models, exposing 5 of 128 tools beat the full registry in 21 of 24 pairs, by 6–10 points on average. [Source](https://arxiv.org/abs/2610.21267)

### Inferences
- For qwen3:8b on Ollama, the default context (often 2K–8K unless num_ctx is raised) makes overflow the dominant risk. That means truncation, not just distraction.
- A practical target is about 5–20 visible tools. Put the likely tool away from the very first slot only if your own tests reproduce the Qwen3 position effect; it was shown for 0.6B–4B, not for 8B.

### Gaps
- I found no verified curve of accuracy against tool count for qwen3:8b specifically (for example at 10, 25, 50 and 100 tools) on an MCP benchmark.

## Q4. Does a model-driven category step beat retrieval or a hybrid?

### Takeaway
The evidence is mixed and leans against pure LLM-navigated hierarchies on cost and completeness. Hierarchical presentation does help when the candidate set is crowded. A cheap trained retriever (0.58 on MCP-Bench, zero LLM calls) beat an LLM-navigated hierarchy (0.40, 31–38 LLM calls). A router in front of code mode was not significantly better.

### Cited Findings
- **Trained set-level retriever vs. LLM-navigated hierarchy (2610.41905).**
  - The trained retriever scores 0.33 (AppWorld) and 0.58 (MCP-Bench) with 0 LLM calls.
  - The hierarchy scores 0.30 and 0.40, with a median of 31–38 LLM calls and about 5 minutes per query.
  - Failure modes differ: the retriever ranks missing tools just below the cutoff, while the hierarchy "finds the target API but stops before collecting its prerequisites".
  - Server-then-tool matching was among the untrained structures, none of which exceeded 10% on AppWorld at k=16.
  - [Source](https://arxiv.org/abs/2610.41905)
- **Taxonomy presentation (MCPacific, 2610.05319).** Presenting candidates through a hierarchy gave up to +12 pp Pass@0.75 for crowded candidate sets across 4 models. [Source](https://arxiv.org/abs/2610.05319)
- **Hierarchical gateways (GatewayBench, 2610.23449).** These use discovery meta-tools. Their results vary strongly by model and harness, and no single paradigm dominates in the abstract. [Source](https://arxiv.org/abs/2610.23449)
- **Router in front of code mode (2611.19123).** It was not significantly better than code mode alone for open-weight agents. [Source](https://arxiv.org/abs/2611.19123)
- **Coarse-to-fine retrieval** [unverified snippet]. NetMCP/SONAR filters servers before tools, which is a retrieval rather than model-driven hierarchy. [Search result](https://arxiv.org/pdf/2510.13467)

### Inferences
- For a small model, consider letting the model name a category only when there are few, crisp categories, which is cheap at one call. Back it with retrieval within and across categories, so a wrong category does not hide the right tool.
- Multi-step LLM navigation (dozens of calls) is too expensive for a local 8B model.

### Gaps
- I found no verified head-to-head study of "small model names the category" against embedding top-k against a hybrid, at ≤14B.

## Q5. What are the costs: prompt-cache invalidation, latency, extra calls?

### Takeaway
Retrieval itself is cheap: under 100 ms, with zero LLM calls for embedding retrievers. LLM-navigated hierarchies are expensive: a median of 31–38 calls and about 5 minutes per query. Dynamic per-turn tool sets save 17–90% of tokens, but they interact with provider prompt caching, a caveat Toollery raises. I found no paper that quantifies cache invalidation directly.

### Cited Findings
- **Retrieval cost:** about 100 ms or less, with a 99.6% cut in tool tokens. [Source](https://arxiv.org/abs/2603.20313)
- **LLM-navigated hierarchy cost:** a median of 31–38 LLM calls and about 5 minutes per query. [Source](https://arxiv.org/abs/2610.41905)
- **TRACER token savings:** input tokens per step fall 80% for selection and 61% for full-turn execution. [Source](https://arxiv.org/abs/2610.21267)
- **Tool Recommendation savings against a 100-tool fixed list:** input tokens fall 17% (Codex) and 40% (Claude Code), the bill falls by up to 40%, and completion is unchanged. [Source](https://arxiv.org/abs/2610.23707)
- **Code mode savings:** 70–90% fewer tokens than plain MCP. [Source](https://arxiv.org/abs/2611.19123)
- **Toollery caveat:** quality and cost gains "depend on workload coverage and provider caching". This implies that swapping the tool list per request can erode cache savings. [Source](https://arxiv.org/abs/2609.22218)
- **Schema compression:** saves 44–50% of schema tokens. [Source](https://arxiv.org/abs/2605.26165)
- **MCP Gateway paper:** large tool sets raise token usage and latency and can lower success. [Source](https://arxiv.org/abs/2607.15593)

### Inferences
- With Ollama, the KV-cache prefix is reused only while the system prompt and tool block are unchanged. Changing the tool set every turn forces re-prefill of everything after the change.
- Mitigation: put a stable core of tools and meta-tools first, and dynamic ones after; or keep the tool list fixed and use a "load_tool" or "search_tools" meta-tool, as in Tool Recommendation's 3-tool interface.

### Gaps
- I found no verified measurement of prefix-cache hit loss or of time-to-first-token impact from dynamic tool sets, for either local or API models.

## Q6. Are there failure modes where hiding tools hurts?

### Takeaway
Yes. These are the main failure modes:
- **Incomplete sets for multi-tool tasks.** Success drops from 21/21 to 2/39.
- **Prerequisite or dependency tools missing** under hierarchical navigation.
- **Near-miss tools ranked just below k.**
- **Small gains that may be overfitting.** Calibration of K is not statistically robust.
- **Occasional regressions against the full registry.**
- **Context-assembly decisions that do not generalise.**

### Cited Findings
- **Incomplete retrieved sets (2610.41905):**
  - AppWorld success was 21/21 with complete retrieved sets against 2/39 with incomplete ones.
  - The hierarchy stops before collecting prerequisites, and the trained retriever ranks missing tools just below the cutoff.
  - [Source](https://arxiv.org/abs/2610.41905)
- **TRACER regressions:** TRACER underperformed full registry in 3 of 24 pairs, by up to 2.2 points. [Source](https://arxiv.org/abs/2610.21267)
- **A router can cost the strongest agent:** in 2611.19123 a router gave the strongest agent a slight cost. [Source](https://arxiv.org/abs/2611.19123)
- **Tuning K and descriptions does not generalise (2612.17474):** for small models, tuning retrieval depth K and the description variant failed the out-of-fold significance gate. [Source](https://arxiv.org/abs/2612.17474)
- **Safety benefit of hiding:** retrieval-stage filtering reduces exposure to risky tools (2608.22751), and hierarchical gateways may resist injection better (GatewayBench) [unverified detail]. [Source](https://arxiv.org/abs/2608.22751); [Source](https://arxiv.org/abs/2610.23449)

### Inferences
- Always give the model an escape hatch, such as a search_tools or list_category meta-tool, so it can recover hidden tools.
- Over-retrieve (k of about 10–16) rather than under-retrieve for multi-step tasks.
- Include dependency-linked tools, for example login or list-before-get.

### Gaps
- I found no verified small-model-specific study quantifying recovery when a meta-tool search is available versus when it is not.
