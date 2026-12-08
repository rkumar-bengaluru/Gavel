# Silent tool-call faults and recovery in LLM agents: literature and harness map (as of Dec 2026)

Scope note: the user's paper (Kumar 2026, "When Should a Tool Agent Recover? Comparing Triggers for Silent Tool Faults with Recovery Held Fixed", Zenodo 10.5281/zenodo.24590562) holds the recovery message fixed and compares *triggers* (never/always/on_error/on_uncertainty/on_contract/on_readback/readback_contract) on an in-memory record service with injected faults (silent_drop, silent_wrong, silent_partial, silent_read, delayed, loud), graded on final world state; models qwen3:8b, qwen3:4b, claude-haiku-5-5 (source: local repo README, C:\2026\rkumar\silent-tool-fault-recovery\README.md). Positioning below is relative to that design.

Verification legend: items marked **[fetched]** had their arXiv abstract page read in this session. Items marked **[search-snippet]** were seen only in search results. Items marked **[prior knowledge, not re-fetched]** are well-known 2023-2025 papers/docs cited from memory; their numbers should be spot-checked before use in a paper.

---

## Q1. Papers and benchmarks on tool-call errors, silent failures, recovery, self-correction, reliability

### Takeaway
2026 saw an explosion of work naming "silent" tool failures explicitly (ToolMaze, RITE, Outcome Monitors, SilentGuard, ToolUniverse audit, false-success characterisation). The consistent finding: silent/implicit faults are far harder than loud ones (roughly halve success, ~37% drop in recovery rate), agents over-trust plausible outputs, and *warnings* to the model barely help while *harness-side enforcement* or *concrete recovery affordances* do. None of the fetched papers isolates the *trigger* (when to flag) with recovery held fixed, nor compares state read-back against contract checks head-to-head; that is the user's paper's distinct contribution.

### Cited Findings

**2026 silent-fault papers (closest neighbours to the user's paper)**
- **SilentGuard / "Invariant-Aware Harness Enforcement to Protect LLM Agents from Silent API Failures"** (Dip, Ouyang, Motlhabi; arXiv 2611.20595, 16 Nov 2026) [fetched]: silent failures (HTTP 200, plausible-but-wrong, e.g. ignored filter) found in 11 of 15 public research APIs, counts inflated up to 691x. Existing fixes (checklists, reviewer models, LLM judges) leave >70% of answers wrong. Harness checks invariants and *withholds* violating values: wrong answers on target faults 74.0% -> 1.7% (7 open models) and 70.2% -> 0.5% (3 frontier models), no loss on fault-free tasks. A *warning* from the same check still leaves 70.1% wrong. On novel fault types, 61.1% -> 24.5%. Abstract does not mention state read-back or confidence triggers. — [arXiv 2611.20595](https://arxiv.org/abs/2611.20595)
- **Outcome Monitors: Recovery Affordances for Silent Tool Failures** (Panthi, Abdelfattah; arXiv 2608.19303, 19 Aug 2026) [fetched]: checks results against outcome contracts mined from task-disjoint traces or public schemas; on violation, keeps the result and attaches a non-binding "receipt" naming the violated property and suggesting recovery tools. ToolMaze completion 10.9% -> 28.1% across four models/two providers (replicated on a third); tau-bench retail +14.0 and +12.0 points. Ablation: removing the recovery-tool list eliminates the gain; diagnostic detail and *timing* showed no detectable difference. Detection outside the mined contract vocabulary fell to 46% on an incident-taxonomy suite. No state read-back. — [arXiv 2608.19303](https://arxiv.org/abs/2608.19303)
- **ToolMaze / "When Tools Fail: Benchmarking Dynamic Replanning and Anomaly Recovery in LLM Agents"** (Zhu et al., Baidu-affiliated authors; arXiv 2606.05806, 4 Jun 2026) [fetched]: 2x2 perturbation taxonomy (explicit/implicit x transient/permanent) over DAG task topologies. Perturbation Recovery Rate drops ~37% under implicit semantic failures; models over-trust corrupted outputs; fault tolerance improves with scale 3.66x more slowly than basic task execution. — [arXiv 2606.05806](https://arxiv.org/abs/2606.05806)
- **RITE: Evaluating End-to-End Resilience to Silent Tool Errors in E-Commerce Agentic Systems** (Zhang et al.; arXiv 2610.27777, 20 Oct 2026) [fetched]: 167 matched units, 9 industrial workflows, 501 instances (silent / correct / explicit-failure). Across 10 LLMs silent errors roughly halve task success and are consistently harder than explicit failures. Identifies three bottlenecks: recognising the error, using an available verification path, integrating the evidence. Proposes a lightweight "State Checker" intervention (effect size not in abstract). — [arXiv 2610.27777](https://arxiv.org/abs/2610.27777)
- **From Confident Closing to Silent Failure: Characterizing False Success in LLM Agents** (Advani; arXiv 2606.09863; FAGEN@ICML 2026) [fetched]: 9,876 tau2-bench and 1,879 AppWorld trajectories. False success = 45-48% of failures in single-control tau2 domains, 3% in dual-control telecom, 75.8% in AppWorld coding-agent trajectories with explicit status claims. LLM judges never exceed AUROC 0.65 (tau2) / 0.54 (AppWorld); TF-IDF detectors reach 0.83 / 0.95 and recover 4-8x more false successes at equal flag rate with 3,300x lower latency. — [arXiv 2606.09863](https://arxiv.org/abs/2606.09863)
- **Silent Failures in Agent-Tool Interaction: An Audit of ToolUniverse** (arXiv 2609.26836) [search-snippet]: audit of 15 real scientific tools; dominant failure is wrappers reporting success with empty results and no flag. — [arXiv 2609.26836](https://arxiv.org/pdf/2609.26836)
- **AgentNoiseBench** (arXiv 2602.11348) [search-snippet]: robustness of tool-using agents under noisy conditions. — [arXiv 2602.11348](https://arxiv.org/pdf/2602.11348)
- **FAMA: Failure-Aware Meta-Agentic Framework for open-source LLMs in interactive tool use** (arXiv 2604.25135) [search-snippet]. — [arXiv 2604.25135](https://arxiv.org/pdf/2604.25135)
- **Silence Is Endorsement: Verification-Status Laundering in LLM Agent Pipelines** (arXiv 2609.20211) [search-snippet only; title suggests unverified results being passed on as verified]. — [arXiv 2609.20211](https://arxiv.org/pdf/2609.20211)

**Failure taxonomies**
- **Model or Harness? An Interaction-Centric Taxonomy for Localizing Agent Failures** (Raj et al., Scale-affiliated authors; arXiv 2607.28802, 30 Jul 2026) [fetched]: 41 failure modes each assigned to an edge between components (e.g. model<->harness) plus a "fault side" saying where the repair belongs (post-training, harness, environment, benchmark). Best LLM judge kappa = 0.76 vs human labels. Abstract gives no harness-vs-model split. — [arXiv 2607.28802](https://arxiv.org/abs/2607.28802)
- **MAST, "Why Do Multi-Agent LLM Systems Fail?"** (Cemri et al., 2025) [prior knowledge, not re-fetched]: 14 failure modes in 3 categories (specification/system design, inter-agent misalignment, task verification/termination); "task verification" failures (premature termination, no or incorrect verification) are a whole category. — [arXiv 2503.13657](https://arxiv.org/abs/2503.13657)

**Earlier (2023-2025) foundations** [prior knowledge, not re-fetched]
- **ToolEmu** (Ruan et al., ICLR 2024): LM-emulated tool sandbox for risk; 36 toolkits / 144 test cases; ~68.8% of emulator-identified failures validated as real; even the safest agent failed ~23.9% of the time. — [arXiv 2309.15817](https://arxiv.org/abs/2309.15817)
- **tau-bench** (Yao et al., 2024): tool-agent-user benchmark graded on final database state; introduced pass^k; GPT-4o-class agents <50% success and pass^8 <25% in retail. tau2-bench adds dual-control. — [arXiv 2406.12045](https://arxiv.org/abs/2406.12045)
- **ToolSandbox** (Lu et al., Apple, 2024): stateful tools with implicit state dependencies, on-policy user simulator, milestone-based evaluation. — [arXiv 2408.04682](https://arxiv.org/abs/2408.04682)
- **AppWorld** (Trivedi et al., ACL 2024): state-based unit-test grading of API-using agents. — [arXiv 2407.18901](https://arxiv.org/abs/2407.18901)
- **BFCL v3 multi-turn** (Berkeley Gorilla, 2024): multi-turn function calling with state-based checking of backend API state in addition to response checking. — [BFCL blog](https://gorilla.cs.berkeley.edu/blogs/13_bfcl_v3_multi_turn.html)
- **CRITIC** (Gou et al., ICLR 2024): LLMs verify and revise outputs via external tool interaction; argues self-verification without tools is unreliable. — [arXiv 2305.11738](https://arxiv.org/abs/2305.11738)
- **Reflexion** (Shinn et al., NeurIPS 2023): verbal self-reflection from environment feedback. — [arXiv 2303.11366](https://arxiv.org/abs/2303.11366)
- **"Large Language Models Cannot Self-Correct Reasoning Yet"** (Huang et al., ICLR 2024): intrinsic self-correction without external feedback does not reliably help. — [arXiv 2310.01798](https://arxiv.org/abs/2310.01798)
- **ToolBeHonest** (Zhang et al., EMNLP 2024): tool hallucination under unsolvable tasks (missing/unavailable tools). — [arXiv 2406.20015](https://arxiv.org/abs/2406.20015)
- **AgentDojo** (Debenedetti et al., NeurIPS 2024 D&B): prompt injection via tool outputs; 97 tasks, 629 security cases. Relevant as "tool result is adversarially wrong" rather than faulty. — [arXiv 2406.13352](https://arxiv.org/abs/2406.13352)

### Inferences
- The field has converged on: (a) silent >> loud in difficulty; (b) model-side self-checking and LLM judges are weak; (c) harness-side mechanisms dominate. SilentGuard ("warning still 70.1% wrong") and Outcome Monitors ("timing showed no difference; recovery-tool list is the active ingredient") both bear directly on the user's design, where recovery message is held fixed and trigger varies. The user should cite both and discuss: SilentGuard suggests the *response* (withhold vs warn) matters more than detection; Outcome Monitors suggests the *content* of the notice matters more than timing. The user's paper isolates the complementary variable (trigger/detector).
- Detection methods in all fetched 2026 work are contract/invariant-based on the returned value. Independent *state read-back* (re-reading the world after a write) as a trigger appears only implicitly (RITE's "State Checker", tau/AppWorld graders used offline). The user's `on_readback` vs `on_contract` comparison looks novel; silent_drop/silent_partial writes where the echo is correct are exactly the faults contract checks cannot see.

### Gaps
- Could not read full texts; RITE's State Checker effect size, ToolUniverse audit numbers, and AgentNoiseBench/FAMA details unverified.
- Did not find any paper comparing confidence-based triggers vs contract vs read-back with recovery fixed; absence is from ~15 searches/fetches, not exhaustive.
- Pre-2025 numbers above are from memory.

---

## Q2. How production harnesses handle tool errors, retries, timeouts, validation, truncation

### Takeaway
Production harnesses treat tool failure as a *loud* event: exceptions/non-zero exits are converted into an error string returned to the model, which decides what to do. Retries are mostly at the LLM-API layer, not the tool layer. Truncation and timeouts are blunt. No mainstream harness verifies post-conditions of side-effecting tools by default; the nearest are Aider's auto-lint/auto-test after edits and Claude Code's user-programmable PostToolUse hooks. One 2026 study found agent stack (framework) mattered more than model scale for fault tolerance.

### Cited Findings
- MCP-Injector study (Iannillo et al., NeurIPS 2026 poster; arXiv 2610.32555) [fetched]: fault model calibrated on 57,240 issue/PR threads across 1,774 open-source MCP repos; 1,350 cells over gpt-oss-20B/120B x three stacks (custom plan-and-execute, OpenAI Agents SDK, LangChain) x three fault conditions. Permanent-heavy faults cut completion score ~60% (8.08 -> 3.23 of 10); 120B kept no larger share of fault-free score than 20B (p = 0.96); stacks differ in fault absorption, "framework-level error handling matters more than model scale". — [arXiv 2610.32555](https://arxiv.org/abs/2610.32555)
- Codex: long exec output is truncated keeping head and tail; an open issue asks that the full output be saved where the model can read it. — [openai/codex issue #49907](https://github.com/openai/codex/issues/49907)
- Claude Code reportedly spills large outputs to a file instead of truncating (single blog source, unverified). — [Composio comparison](https://composio.dev/content/claude-code-vs-openai-codex)
- Timeouts: Claude Code Bash default timeout 2 min (BASH_DEFAULT_TIMEOUT_MS); Codex MCP defaults startup_timeout_sec 10, tool_timeout_sec 60; neither CLI enforces a wall-clock limit in headless mode (community sources). — [DEV: 9 timeouts](https://dev.to/gabrielanhaia/9-timeouts-in-claude-code-codex-and-gemini-cli-that-cut-long-test-runs-short-17eb); [aq.dev headless guide](https://aq.dev/guides/headless-claude-code-and-codex/)
- Output-text heuristics for error detection misfire: a wrapper flagged successful Codex runs as errors because output contained "timeout" and "limit". — [agent-convert-lean issue #11](https://github.com/theoriclabs/agent-convert-lean/issues/11)
- Orphaned child processes holding stdout open can block output collection on timeout/cancel. — [NVIDIA-NeMo/Gym PR #3689](https://github.com/NVIDIA-NeMo/Gym/pull/3689)
- [prior knowledge, not re-fetched] Behaviours worth verifying in docs before citing:
  - **MCP spec**: distinguishes protocol errors (JSON-RPC error) from tool execution errors (`isError: true` in CallToolResult) that are meant to be shown to the model. Nothing in the spec signals "succeeded but wrong". — [MCP spec, tools](https://modelcontextprotocol.io/specification/2025-06-18/server/tools)
  - **Anthropic API**: `tool_result` with `is_error: true`; the model is expected to retry or explain. — [Anthropic tool use docs](https://docs.anthropic.com/en/docs/agents-and-tools/tool-use/implement-tool-use)
  - **Claude Code hooks**: PreToolUse/PostToolUse hooks can run user scripts; exit code 2 blocks/feeds stderr back to the model. This is the only general place to put post-condition checks, but it's user-written. — [Claude Code hooks docs](https://docs.anthropic.com/en/docs/claude-code/hooks)
  - **OpenAI Agents SDK**: `function_tool` has `failure_error_function`; by default exceptions become an error string sent to the model; guardrails apply to agent input/output, not tool post-conditions. — [Agents SDK tools docs](https://openai.github.io/openai-agents-python/tools/)
  - **LangGraph**: `ToolNode(handle_tool_errors=...)` catches exceptions and returns a ToolMessage with the error; node-level `RetryPolicy` for retries. — [LangGraph docs](https://langchain-ai.github.io/langgraph/)
  - **Aider**: auto-lint and auto-test after edits, feeding failures back to the model: the clearest built-in post-condition check, but specific to code. — [Aider lint/test docs](https://aider.chat/docs/usage/lint-test.html)
  - **OpenHands**: errors come back as error observations; a stuck detector stops repeated identical action/observation loops. — [OpenHands repo](https://github.com/All-Hands-AI/OpenHands)
  - **mini-swe-agent**: bash-only; timeouts and output truncation are returned to the model as plain messages, with trajectories saved as JSON. — [mini-swe-agent repo](https://github.com/SWE-agent/mini-swe-agent)
  - **Cline**: human approval per action plus workspace checkpoints/restore; recovery is human-driven. — [Cline repo](https://github.com/cline/cline)
  - **OpenCode**: not investigated in this session.

### Inferences
- The universal contract is "exception -> string to model". A tool that returns success with wrong content goes straight through every harness above. Detecting silent faults is left to the model, which the 2026 literature shows is the weakest place for it.
- Transparent, configurable retry/timeout/truncation policy, with full output kept on disk and referenced, is cheap and differentiating. SilentGuard plus MCP-Injector's "stack matters more than scale" support putting detection and enforcement in the harness.

### Gaps
- Did not verify the current (Dec 2026) docs for any harness; behaviour may have changed. OpenCode not covered.
- Found no harness that ships default post-condition verification for side-effecting tools (absence from limited search).

---

## Q3. Post-condition / state verification for sysadmin, IT ops, infrastructure agents; Windows

### Takeaway
Ops-agent benchmarks now grade on verified end state (DBA-Bench) and action-level safety (NetOps), and show that verification is the main bottleneck (62.1% drop from diagnosis to verified outcome). Per-action pre/post-condition contracts exist as preprints. Windows is almost absent: the one rigorous Windows result is a fault-injection/idempotency study, and there is no established Windows/PowerShell admin-agent benchmark.

### Cited Findings
- **DBA-Bench** (arXiv 2607.22165) [search-snippet]: agents on live, writable PostgreSQL under workload; outcome-first scoring on whether DB state shows the fault is gone, plus trace-based operational safety; 62.1% drop from diagnosis to verified outcome. — [arXiv 2607.22165](https://arxiv.org/pdf/2607.22165v1); [Pith summary](https://pith.science/paper/2607.22165)
- **Safety Signals to Verify NetOps Agents with Action-Level Granularity** (arXiv 2609.14422) [search-snippet]: checks each network-ops action against a formal model; notes most benchmarks only score final outcome. — [arXiv 2609.14422](https://arxiv.org/pdf/2609.14422)
- **AgentVerify** (preprint, Apr 2026) [search-snippet]: per-step pre/post-condition contracts plus LTL model checking; local contracts about as effective as post-hoc analysis on its small benchmark. — [Preprints.org 202604.1029](https://www.preprints.org/manuscript/202604.1029)
- **Talk is Cheap, Logic is Hard** [search-snippet]: LLMs write pre-conditions better than post-conditions; verifier-accepted specs often still wrong or incomplete. This matters if Gavel plans LLM-generated post-conditions. — [ResearchGate](https://www.researchgate.net/publication/402743873_Talk_is_Cheap_Logic_is_Hard_Benchmarking_LLMs_on_Post-Condition_Formalization)
- **Idempotency Is Not Recovery** (Song Xu; arXiv 2611.23353, Nov 2026) [fetched]: **runs on Windows and Linux**, 7,513 trials each; runtime with authorisation, action ledger, target-side idempotency, reconciliation, evidence sealing, checked by a target-side oracle independent of the ledger. Full config 0/200 repeated effects vs 117/200 for simpler baselines; without the ledger 170/170 orphaned effects; recovery 300/300 vs 200/300 for the ledger ablation; without reconciliation 100/100 post-effect crashes ambiguous; throughput ~1/7 of fail-open; evidence-write faults left 75/100 unresolved per platform. — [arXiv 2611.23353](https://arxiv.org/abs/2611.23353)
- **Your Harness is Not Secure** (CLI-agent threat benchmark, arXiv 2510.06607) [search-snippet]: uses a separate verify step to check end state. — [arXiv 2510.06607](https://arxiv.org/pdf/2510.06607)
- Windows: no established Windows/PowerShell admin-agent benchmark found. SecGenEval-PS (arXiv 2601.06419) evaluates PowerShell *code generation* security, not agents. A GitHub proof of concept runs coding agents on PowerShell 5.1 in a Windows Server 2025 VM. WindowsWorld (arXiv 2604.27776) is GUI-agent focused. AgentBench's OS split is Linux/bash. — [arXiv 2601.06419](https://arxiv.org/pdf/2601.06419); [windows-powershell-benchmark-poc](https://github.com/2409324124/windows-powershell-benchmark-poc); [WindowsWorld](https://arxiv.org/pdf/2604.27776)

### Inferences
- Windows admin actions (services, registry, scheduled tasks, firewall rules, users/ACLs) have cheap, deterministic read-back queries (Get-Service, Get-ItemProperty, Get-NetFirewallRule...). That makes the user's `on_readback` trigger more practical there than in generic API settings. A windows-admin-mcp with declared read-back post-conditions per tool would be, as far as found, a first.
- Idempotency Is Not Recovery is the closest Windows-relevant prior art, but it covers crash/replay (duplicate and orphaned effects), not semantically wrong results. Complementary, so cite it.

### Gaps
- DBA-Bench, NetOps and AgentVerify not fetched; numbers come from snippets.
- AIOps-specific agent benchmarks (e.g. AIOpsLab, ITBench) were not re-searched this session. [prior knowledge: Microsoft AIOpsLab and IBM ITBench exist as 2025 ops-agent benchmarks; not verified here.]

---

## Q4. Fault injection / chaos testing for agents; record/replay

### Takeaway
Agent fault injection became a sub-field in 2026 (AgentChaos at ASE 2026, MCP-Injector at NeurIPS 2026, SSCBench questioning test validity, several OSS chaos proxies). Most of it injects *loud* faults (timeouts, rate limits, schema drift, not-found) or transport-level faults. Semantic silent faults on side-effecting writes (dropped, partial, wrong-field writes with correct echo) are rarer. Record/replay exists mainly as frozen tool behaviour in benchmarks and trace logging, not as a first-class harness feature.

### Cited Findings
- **AgentChaos** (arXiv 2608.06790; reportedly ASE 2026) [search-snippet]: runtime fault injection into LLM API responses using a taxonomy adapted from distributed-systems fault classification. — [arXiv 2608.06790](https://arxiv.org/html/2608.06790v1)
- **MCP-Injector** [fetched]: permanent, transient and intermittent faults with seedable, reproducible schedules on the MCP path (see Q2 for numbers). Search snippet says it cites **ReliabilityBench** (timeouts, rate limits, schema drift) as closest prior work. Not confirmed on the abstract page. — [arXiv 2610.32555](https://arxiv.org/abs/2610.32555)
- **SSCBench: Evaluating the Evidential Validity of Fault-Injection Tests for Tool-Using LLM Agents** (arXiv 2610.11514) [search-snippet]. — [arXiv 2610.11514](https://arxiv.org/pdf/2610.11514)
- **Observability and Fault Injection for LLM-Based Multi-Agent Systems in SE** (arXiv 2608.24271) [search-snippet]: injects delays and tool-not-found at tool-call, LLM-call and agent-to-agent boundaries, recorded in traces. — [arXiv 2608.24271](https://arxiv.org/pdf/2608.24271)
- **When Messages Go Wrong** (arXiv 2610.15459) [search-snippet]: communication faults in multi-agent systems. — [arXiv 2610.15459](https://arxiv.org/pdf/2610.15459)
- OSS: **faultline**, a deterministic chaos layer plus MCP proxy whose benchmark "scores what the agent says against what actually changed", including timeout-after-commit and schema drift. **agentic-chaos** (DeepAgentLabs) injects tool-call failures and memory/handoff corruption. — [faultline](https://github.com/pritichaudhariii/faultline); [agentic-chaos](https://github.com/DeepAgentLabs/agentic-chaos)
- Practitioner guidance: inject at specific turns or after particular calls, and compose faults. — [TianPan blog](https://tianpan.co/blog/2026/04/12/chaos-engineering-ai-agents-injecting-failures-before-production)
- Record/replay: RITE freezes tool behaviour on fixed workflow prefixes for reproducibility [fetched]; Idempotency Is Not Recovery uses 96 *captured model responses* replayed under faults [fetched]. Both are replay-for-evaluation, not harness features. — [RITE](https://arxiv.org/abs/2610.27777); [arXiv 2611.23353](https://arxiv.org/abs/2611.23353)

### Inferences
- The user's fault set (silent_drop/wrong/partial/read/delayed) differs from most injectors, which do transport/loud faults. faultline's "say vs actually changed" is the closest OSS analogue and should be checked for overlap.
- A harness that ships a built-in, seeded fault injector *and* deterministic trajectory record/replay (replaying model responses against a faulted tool layer, as Song Xu does) would make Gavel itself an evaluation platform. No mainstream harness does this.

### Gaps
- Did not fetch AgentChaos, SSCBench, ReliabilityBench or faultline; claims are snippet-level. No dedicated "record/replay of agent trajectories" paper was searched specifically. Tools like LangSmith and other tracing platforms exist but were not verified this session.

---

## Q5. Clear open gaps (candidates for the user's paper + Gavel)

### Takeaway
The open niche is the *combination*: harness-level, per-tool declared post-conditions verified by independent state read-back, applied to side-effecting system-administration tools on Windows, with a chosen trigger policy and enforcement (not just a warning), plus built-in fault injection and replay for evaluation. Each piece exists somewhere; the combination does not, as far as found.

### Cited Findings
- Warnings don't work and enforcement does (70.1% vs 0.5-1.7% wrong). — [SilentGuard, arXiv 2611.20595](https://arxiv.org/abs/2611.20595)
- Recovery affordances (concrete recovery tools) matter more than notice timing or detail; contract mining misses out-of-vocabulary faults (46% detection). — [Outcome Monitors, arXiv 2608.19303](https://arxiv.org/abs/2608.19303)
- LLM judges can't detect false success (AUROC <= 0.65), so verification must be state-grounded. — [arXiv 2606.09863](https://arxiv.org/abs/2606.09863)
- Verification is the bottleneck in ops agents (62.1% diagnosis-to-verified-outcome drop). — [DBA-Bench](https://arxiv.org/pdf/2607.22165v1)
- Framework error handling matters more than scale. — [arXiv 2610.32555](https://arxiv.org/abs/2610.32555)
- Crash/replay correctness needs a ledger plus reconciliation; Windows validated. — [arXiv 2611.23353](https://arxiv.org/abs/2611.23353)

### Inferences (gap list)
1. **Trigger choice with recovery held fixed**: no fetched work isolates *when* to flag. SilentGuard varies the response, Outcome Monitors varies notice content and timing. The user's paper owns this axis.
2. **Read-back vs contract**: all 2026 detectors are value-contract/invariant based. Independent world-state read-back as an online trigger for *writes whose echo is correct* is not studied head-to-head. This is the user's core comparison.
3. **Silent write faults**: most injectors do loud or read-side faults. Silent *write* faults (dropped, partial, wrong-field with correct echo) are underexplored outside the user's paper and Idempotency Is Not Recovery's orphaned effects.
4. **Windows admin agents**: no benchmark and no harness with declared post-conditions for Windows admin tools. Gavel plus windows-admin-mcp could release both (a tool-manifest schema with a `postcondition`/`readback` per tool, and a small sealed Windows task suite).
5. **Harness transparency**: mainstream harnesses have ad-hoc truncation and timeouts, no default post-condition verification, and no built-in fault injection or replay. A "transparent" harness can make every flag, read-back, retry and truncation an explicit logged event.
6. **Combining enforcement with abstention**: SilentGuard notes agents act on evidence only when told they may abstain. The user's recover/abstain arms connect directly. A study of graded responses (warn / withhold / block-and-readback / abstain) per trigger is open.
7. **Coding-agent extension**: Aider-style lint/test is the only built-in post-condition in coding harnesses. Generalising "declared read-back" to file edits (e.g. verify that the diff applied, then run the build) is a natural Gavel phase-2 study.

### Gaps
- Novelty claims rest on ~17 searches/fetches. A dedicated sweep (Semantic Scholar, Google Scholar for "readback", "state verification", "post-condition", "silent write") is needed before asserting novelty in a paper.
- Full texts of SilentGuard and Outcome Monitors should be read to confirm they contain no read-back trigger comparison.
