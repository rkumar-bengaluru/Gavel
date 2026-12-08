# Microsoft agent governance frameworks and tooling: fit for Gavel (Python harness, Windows admin over MCP)

Research date: 2026-12-08. Repo and PyPI metadata come from live GitHub API and PyPI JSON queries run on that date. Everything else is cited inline. Items I could not verify are flagged.

## Q1. Microsoft Agent Governance Toolkit (AGT): does it exist, what is in it, and how mature is it?

### Takeaway
It exists and is real: **github.com/microsoft/agent-governance-toolkit**, MIT-licensed, announced April 2, 2026. It is a framework-agnostic runtime governance layer covering a policy engine, identity and trust, a sandbox or privilege rings, a kill switch, SRE, compliance evidence and an MCP security gateway. It has Python, TS, .NET, Rust and Go SDKs and needs no Azure. It is popular (about 6.6k stars) and moves fast (v3.6 to v4.1 in under a month), but PyPI marks it "Beta". Several of its claims are vendor marketing. Gavel should align with it now and integrate it later as an optional interceptor. Gavel should not adopt it as its core.

### Cited Findings
- Exact name and repo: "Agent Governance Toolkit", github.com/microsoft/agent-governance-toolkit, MIT. Announced on the Microsoft Open Source blog on 2026-04-02 — [opensource.microsoft.com](https://opensource.microsoft.com/blog/2026/04/02/introducing-the-agent-governance-toolkit/); also covered by [Help Net Security](https://helpnetsecurity.com/2026/04/03/microsoft-ai-agent-governance-toolkit) and [InfoWorld](https://www.infoworld.com/article/4155591/microsofts-new-agent-governance-toolkit-targets-top-owasp-risks-for-ai-agents.html). Docs site: microsoft.github.io/agent-governance-toolkit.
- GitHub API on 2026-12-08: about 6,652 stars, about 1,139 forks, repo created 2026-03-02, last push 2026-12-07, license MIT. Releases: v3.6.0 and v3.7.0 (2026-05-18), v4.0.0 (2026-06-01), v4.1.0 (2026-06-09) — [GitHub API](https://api.github.com/repos/microsoft/agent-governance-toolkit). The API listed no release after v4.1.0, even though pushes are ongoing.
- PyPI `agent-governance-toolkit` is at 4.1.0, MIT, with the classifier "Development Status :: 4 - Beta" — [PyPI](https://pypi.org/project/agent-governance-toolkit/).
- Components as announced (seven packages) — [OSS blog](https://opensource.microsoft.com/blog/2026/04/02/introducing-the-agent-governance-toolkit/):
  - **Agent OS**: a stateless policy engine that intercepts every action before execution. Policies can be written in YAML, OPA Rego or Cedar. The post calls it "the kernel for AI agents".
  - **Agent Mesh**: DID identities (Ed25519), an inter-agent trust protocol, and trust scores from 0 to 1000.
  - **Agent Runtime**: execution rings, saga orchestration and a kill switch.
  - **Agent SRE**: SLOs, error budgets, circuit breakers, chaos engineering and progressive delivery.
  - **Agent Compliance**: regulatory mapping (EU AI Act, HIPAA, SOC2) and OWASP evidence collection.
  - **Agent Marketplace**: plugin signing and trust-tiered capability gating.
  - **Agent Lightning**: governance for RL training.
- In v4.1.0, the README says the 45 packages were consolidated into 5 distributions — [README](https://raw.githubusercontent.com/microsoft/agent-governance-toolkit/main/README.md):
  - `agent-governance-toolkit` (meta, with a `[full]` extra)
  - `-core` (policy engine, audit, MCP gateway, identity, trust scoring)
  - `-runtime` (privilege rings, saga orchestration, command denylist)
  - `-sre`
  - `-cli` (`agt` CLI, OWASP verification, policy linting)
  - The legacy `agent-os-kernel` is deprecated and now only a stub.
- The README describes itself as "Policy enforcement, identity, sandboxing, and SRE for autonomous AI agents". It also says "AGT enforces governance at the application middleware layer, not at the OS kernel level" and "Every layer is optional. Start with `govern()` and add layers as your risk profile grows." — [README](https://raw.githubusercontent.com/microsoft/agent-governance-toolkit/main/README.md)
- SDKs: Python (full stack), TypeScript (`@microsoft/agent-governance-sdk`), .NET (`Microsoft.AgentGovernance`), Rust (`agent-governance`) and Go. The README also lists developer surfaces for Copilot CLI, Claude Code, Codex CLI and OpenCode — [README](https://raw.githubusercontent.com/microsoft/agent-governance-toolkit/main/README.md).
- Integrations: an MCP Security Gateway that detects tool poisoning and monitors drift; native middleware for Microsoft Agent Framework; and adapters for LangChain/LangGraph, Semantic Kernel, AutoGen, CrewAI, OpenAI Agents SDK, Google ADK, LlamaIndex, Haystack, PydanticAI and Dify — [README](https://raw.githubusercontent.com/microsoft/agent-governance-toolkit/main/README.md); [OSS blog](https://opensource.microsoft.com/blog/2026/04/02/introducing-the-agent-governance-toolkit/).
- Azure is not required. The Azure environment variables are optional and only needed for Azure-integrated features. AKS, Foundry Agent Service and Container Apps are optional deployment targets — [README](https://raw.githubusercontent.com/microsoft/agent-governance-toolkit/main/README.md); [OSS blog](https://opensource.microsoft.com/blog/2026/04/02/introducing-the-agent-governance-toolkit/).
- OWASP Agentic Top 10 (ASI) mapping from the launch post — [OSS blog](https://opensource.microsoft.com/blog/2026/04/02/introducing-the-agent-governance-toolkit/):

  | OWASP risk | AGT control |
  |---|---|
  | Goal hijack | Semantic intent classifier |
  | Tool misuse | Capability sandbox and MCP gateway |
  | Identity abuse | DID and trust scoring |
  | Supply chain | Ed25519 plugin signing |
  | Code execution | Execution rings |
  | Memory poisoning | Cross-Model Verification Kernel with majority voting |
  | Insecure inter-agent comms | Inter-Agent Trust Protocol encryption |
  | Cascading failures | Circuit breakers and SLOs |
  | Human-agent trust exploitation | Approval workflows with quorum |
  | Rogue agents | Ring isolation, trust decay and kill switch |

- Coverage claims conflict. The launch post calls AGT "the first toolkit to address all 10 OWASP agentic AI risks". The current README badge says "7 Full, 3 Partial", while its standards table says "All ASI risk categories mapped with deterministic controls" — [OSS blog](https://opensource.microsoft.com/blog/2026/04/02/introducing-the-agent-governance-toolkit/); [README](https://raw.githubusercontent.com/microsoft/agent-governance-toolkit/main/README.md).
- Performance claim: Agent OS runs at "<0.1ms p99". The claim comes with no published methodology — [OSS blog](https://opensource.microsoft.com/blog/2026/04/02/introducing-the-agent-governance-toolkit/).
- Future home: Microsoft states an "aspiration to move it into a foundation home" and mentions OWASP, LF AI & Data and CoSAI engagement. No date is given — [OSS blog](https://opensource.microsoft.com/blog/2026/04/02/introducing-the-agent-governance-toolkit/).
- The README is internally inconsistent on the minimum Python version: 3.11+ in the Quick Start, 3.10+ in Prerequisites — [README](https://raw.githubusercontent.com/microsoft/agent-governance-toolkit/main/README.md).

### Inferences
- AGT's policy-before-action interception is the same shape as Gavel's planned interceptor core. The cleanest integration is a Gavel `PolicyInterceptor` that calls AGT `-core` (YAML policy, audit) at pre-tool-call. Gavel's own step record stays the source of truth.
- AGT's command denylist, privilege rings and kill switch overlap with what Gavel needs for 42 Windows admin tools. They are generic, though. Gavel's typed tools with preview/dry-run, snapshot and verify give more precise safety than a generic denylist.
- High churn (5 versions in about 4 weeks, then 45 packages collapsed into 5) and the Beta status are reasons to keep AGT optional rather than a hard dependency.
- Some components (Mesh and DIDs, Marketplace, Lightning, CMVK majority voting) are irrelevant to a single-agent local harness.

### Gaps
- I did not independently verify the Rust and Go SDK maturity, whether OPA and Cedar actually work in Python (the README shows only YAML examples), or the quality of the "semantic intent classifier". Its model dependency is unknown.
- No release appeared after v4.1.0 (June 2026), although commits continue. I could not tell whether releases moved to per-package tags.

## Q2. Microsoft Agent Framework (MAF): middleware, human-in-the-loop, OpenTelemetry, Python API, and the new Agent Hooks contract

### Takeaway
MAF is GA (1.0 in April 2026) and is the successor to Semantic Kernel and AutoGen. Its Python package `agent-framework` is MIT and "Production/Stable". It offers:
- three middleware layers (agent, function, chat) with a `call_next` chain, termination and result override;
- tool-level human approval (`approval_mode="always_require"`);
- **Agent Hooks**, an experimental fail-closed interception contract based on a framework-neutral open spec, AGENT-HOOKS-0.1 (github.com/responsibleai/agent-hooks).

Agent Hooks is the single most relevant finding for Gavel's interceptor design. Gavel should align its interceptor points and verdict model with it.

### Cited Findings
- MAF 1.0 went GA around April 2–3, 2026 for .NET and Python, after a release candidate in February 2026. Microsoft positions it as the successor to Semantic Kernel and AutoGen, with migration guides and assistants. Sources disagree on whether SK and AutoGen are in "maintenance mode" — [MS DevBlogs](https://devblogs.microsoft.com/agent-framework/microsoft-agent-framework-version-1-0/); [Visual Studio Magazine](https://visualstudiomagazine.com/articles/2026/04/06/microsoft-ships-production-ready-agent-framework-1-0-for-net-and-python.aspx); [migration post](https://devblogs.microsoft.com/semantic-kernel/migrate-your-semantic-kernel-and-autogen-projects-to-microsoft-agent-framework-release-candidate/).
- InfoQ reports that the MAF "Agent Harness" and Foundry Hosted Agents later went GA — [InfoQ](https://infoq.com/news/2026/08/agent-framework-harness-ga). I did not open this article.
- PyPI `agent-framework` is at 1.26.0, with "Development Status :: 5 - Production/Stable", MIT, and `requires_python >= 3.11` — [PyPI](https://pypi.org/project/agent-framework/).
- GitHub microsoft/agent-framework: MIT, pushed 2026-12-07. The API returned only about 214 stars against about 895 forks, which looks anomalous and may mean the repo was transferred or renamed. This needs verification — [GitHub API](https://api.github.com/repos/microsoft/agent-framework).
- Python middleware types — [MS Learn: Agent Middleware](https://learn.microsoft.com/en-us/agent-framework/agents/middleware/):
  - **Agent middleware** uses `AgentContext`, which carries messages, session, options, stream, metadata, `result`, and `function_invocation_kwargs`.
  - **Function middleware** uses `FunctionInvocationContext`, which carries `function`, the validated `arguments`, session, metadata, `result`, and kwargs.
  - **Chat middleware** uses `ChatContext`. It runs for each model call inside the tool loop.
  - Each type can be written as a function, a class (`AgentMiddleware` / `FunctionMiddleware` / `ChatMiddleware` with `process(context, call_next)`), or with a decorator (`@agent_middleware`, `@function_middleware`, `@chat_middleware`).
  - Registration is at agent level or run level. The order is `A1 -> A2 -> R1 -> R2 -> Agent -> R2 -> R1 -> A2 -> A1`.
  - Early stop: set `context.result` and raise `MiddlewareTermination`.
  - Results can be overridden, both streaming and non-streaming.
- Tool approval: `@tool(approval_mode="always_require")` makes the agent return approval requests (`user_input_requests` with `function_call`) instead of executing. The caller answers with `to_function_approval_response(True/False)` — [MS Learn: Tool approval](https://learn.microsoft.com/en-us/agent-framework/agents/tools/tool-approval).
- **Agent Hooks** (Python only, experimental, emits `ExperimentalWarning`) — [MS Learn: Agent hooks](https://learn.microsoft.com/en-us/agent-framework/agents/agent-hooks):
  - It implements the framework-neutral AGENT-HOOKS-0.1 contract.
  - It is "a control plane, not a telemetry plane". Every interceptor returns a verdict.
  - Modes are `enforce` and `evaluate_only`.
  - Guarantees: fail closed (interceptor errors, timeouts and invalid verdicts all deny), transform write-back, buffered streaming, verdict-gated persistence, and installation as a complete bundle.
  - Eight interception points: `agent_startup`, `input`, `pre_model_call`, `post_model_call`, `pre_tool_call`, `post_tool_call`, `output`, `agent_shutdown`.
  - Verdicts: allow, `warn`, deny, `escalate` (a deny that a configured approval resolver can lift) and transform. Transform paths start at `$target`.
  - A deny at a tool seam returns a control error to the model and the loop continues. A host failure halts the run.
  - `record_sink` receives payload-free `InterceptionRecord`s (decision, reason, mode, identity, sequence). Context identity is content-bound, defaulting to `jcs-sha256`.
  - The default interceptor timeout is 5 seconds. Composition defaults to `first_deny`.
  - Install with `pip install agent-hooks-sdk`. JSON host declarations are loaded with `create_agent_hooks_middleware_from_declaration`.
  - Stated limitation: "Cooperative boundary: Agent Hooks doesn't sandbox interceptors or protect against a hostile host."
- `MiddlewareFailure`: by default, function middleware turns exceptions into tool-error results and the loop continues (fail-open). Raising `MiddlewareFailure` aborts the run instead. Docs warn that catching it "changes fail-closed behavior to fail-open behavior" — [MS Learn: Agent hooks](https://learn.microsoft.com/en-us/agent-framework/agents/agent-hooks).
- The Agent Hooks spec repo github.com/responsibleai/agent-hooks has the description "Framework-neutral control contract for AI agents: eight interception points, three verdicts, and a conformance kit". It is MIT, owned by an organization, created 2026-06-19, active as of 2026-12-08, and has only about 32 stars. PyPI `agent-hooks-sdk` is at 0.1.0b3, MIT. The README says "Status: Beta"; it also says Agent Hooks "is not a policy engine" and "is not a sandbox". By default every interceptor failure becomes a deny with reason `host_error:*`, and zero interceptors in enforce mode also denies — [GitHub API](https://api.github.com/repos/responsibleai/agent-hooks); [README](https://raw.githubusercontent.com/responsibleai/agent-hooks/main/README.md); [PyPI](https://pypi.org/project/agent-hooks-sdk/).
- OpenTelemetry: the docs name "observability" as the passive tracing, metrics and logs layer, separate from hooks — [MS Learn: Agent hooks](https://learn.microsoft.com/en-us/agent-framework/agents/agent-hooks). The Go SDK ships an `otelprovider` middleware — [MS Learn: Agent Middleware](https://learn.microsoft.com/en-us/agent-framework/agents/middleware/). I did not fetch the Python observability page.
- Approval through middleware also exists as a third-party PyPI package, `azureaicommunity-agent-approval`. It is not official — [PyPI](https://pypi.org/project/azureaicommunity-agent-approval/).

### Inferences
- **Gavel should borrow AGENT-HOOKS-0.1's vocabulary directly**: the 8 points, allow/deny/transform plus warn and escalate, fail-closed defaults, payload-free records with content hashes, and enforce vs evaluate_only. This is a small MIT spec with a conformance kit. Making Gavel's interceptor core spec-conformant would let any AGT, MAF or third-party Agent Hooks control plug in later, without Gavel depending on MAF.
- `evaluate_only` (shadow mode) fits Gavel's record/replay idea well. Replaying a recorded session through a new policy in evaluate_only shows what would have been blocked.
- Lesson from MAF's fail-open default: an exception in function middleware becomes a tool error and the loop continues. Gavel should make fail-closed the default for safety interceptors and require an explicit opt-in for best-effort (as the spec does with `on_error: continue`).
- MAF's approval protocol also has a pitfall: a transform after approval re-requests approval. Gavel should bind approval to the exact canonical arguments (a hash) and re-prompt if they change.
- Adopting MAF itself as Gavel's runtime would conflict with the "fixed visible prompt / own harness" USP. Many MAF samples also assume a Foundry or Azure client, though OpenAI and other clients exist. Align, don't adopt.

### Gaps
- I did not verify which spec version (0.1 vs the draft) the MAF Python integration conforms to, or whether the conformance kit runs standalone against a non-MAF host.
- I did not fetch the Python OpenTelemetry semantic-convention details (GenAI semconv span names) for MAF.
- The star count on the agent-framework repo looks anomalous and is unexplained.

## Q3. Semantic Kernel filters

### Takeaway
SK has three GA filter types: function invocation, prompt render and auto function invocation, available in Python. They are conceptually superseded by MAF middleware and hooks. For a new harness they are a historical reference only, so ignore them.

### Cited Findings
- The three filter types are function invocation (every function call), prompt render (prompt functions only) and auto function invocation (only during automatic tool calling) — [MS Learn: SK filters](https://learn.microsoft.com/semantic-kernel/concepts/enterprise-readiness/filters).
- Filters for .NET and Python went GA in November 2024 — [SK DevBlog](https://devblogs.microsoft.com/semantic-kernel/announcing-the-ga-release-of-filters-for-net-and-python-in-semantic-kernel).
- SK is still active (about 28.9k stars, pushed 2026-12-07, MIT) — [GitHub API](https://api.github.com/repos/microsoft/semantic-kernel). Microsoft recommends MAF for new work — [Visual Studio Magazine](https://visualstudiomagazine.com/articles/2026/04/06/microsoft-ships-production-ready-agent-framework-1-0-for-net-and-python.aspx).

### Inferences
- SK's split between "auto function invocation" and "function invocation" reflects a useful distinction for Gavel: a model-proposed tool call is a different event from the actual execution. AGENT-HOOKS' `post_model_call` vs `pre_tool_call` captures the same split.

### Gaps
- No authoritative statement was found on SK's formal support or maintenance status after MAF GA. Sources conflict.

## Q4. Azure AI Foundry: guardrails, Prompt Shields, task adherence, Control Plane, evaluators, red teaming

### Takeaway
Foundry guardrails (including the tool-call and tool-response intervention points, task adherence and Prompt Shields) are cloud services that apply only to agents built in Foundry Agent Service. Gavel can only use them as remote APIs (Azure AI Content Safety) with an Azure subscription. Two items are usable locally from Python:
- the `azure-ai-evaluation` agent evaluators, though they need an LLM judge;
- PyRIT, MIT and fully local, which is the most useful Foundry-adjacent tool for Gavel's red-teaming and evals.

### Cited Findings
- Foundry guardrail intervention points are user input, tool call (preview, agents only), tool response (preview, agents only) and output. A tool-call control inspects the tool and its arguments and can block execution. Each point adds about 50–100 ms of latency — [MS Learn: intervention points](https://learn.microsoft.com/azure/foundry/guardrails/intervention-points).
- Task adherence (preview) flags tool calls that diverge from user intent and can block them or escalate to a human. Microsoft's example: the user asks about their leave balance and the agent plans `apply_leave()` — [MS Learn: task adherence](https://learn.microsoft.com/azure/foundry/guardrails/task-adherence).
- Prompt Shields cover user prompt attacks and indirect attacks. Tool responses are scanned for indirect injection, and guided setup enables spotlighting — [MS Learn: guardrails overview](https://learn.microsoft.com/azure/ai-foundry/guardrails/guardrails-overview); [guided setup](https://learn.microsoft.com/en-au/AZURE/foundry/guardrails/guided-set-up).
- Scope: the guardrail system "currently applies only to agents developed in the Foundry Agent Service, not to other agents registered in the Foundry Control Plane" — [MS Learn: guardrails overview](https://learn.microsoft.com/en-my/Azure/foundry/guardrails/guardrails-overview).
- The Foundry Control Plane was announced in preview at Ignite 2025 to observe, secure and manage agents. Defender is built in (alerts and posture recommendations), and Purview integration covers interaction data — [Purview for Foundry](https://learn.microsoft.com/en-us/purview/ai-azure-foundry); [MS Security blog](https://techcommunity.microsoft.com/blog/microsoft-security-blog/announcing-new-microsoft-purview-capabilities-to-protect-genai-agents/4470696).
- Agent evaluators in `azure-ai-evaluation` (`pip install azure-ai-evaluation`) are IntentResolution, ToolCallAccuracy and TaskAdherence. They are LLM-judge evaluators configured through an Azure OpenAI model config, in public preview, and billed for judge usage — [MS Learn: agent evaluators](https://learn.microsoft.com/en-us/azure/ai-foundry/concepts/evaluation-evaluators/agent-evaluators); [agent evaluate SDK](https://learn.microsoft.com/azure/ai-foundry/how-to/develop/agent-evaluate-sdk).
- Docs conflict on ToolCallAccuracy: the classic docs say it supports only function tools, while newer docs list some built-in tools — same sources as above.
- The AI Red Teaming Agent is `azure-ai-evaluation[redteam]`, built on PyRIT. A `RedTeam(...)` object points at an Azure AI project and a credential, then `.scan(target)` runs. Attack strategies come in easy, moderate and difficult tiers (for example Base64 or ROT13 chaining). The local mode is noted as "not compatible with the Foundry (new) portal and SDK", and cloud runs only target Azure OpenAI deployments — [MS Learn: run scans](https://learn.microsoft.com/en-us/azure/ai-foundry/how-to/develop/run-scans-ai-red-teaming-agent); [Foundry blog Nov 2025](https://devblogs.microsoft.com/foundry/assess-agentic-risks-with-the-ai-red-teaming-agent-in-microsoft-foundry/).
- PyRIT itself: github.com/microsoft/PyRIT, MIT, about 5.3k stars, pushed 2026-12-08. PyPI `pyrit` is at 1.2.1 — [GitHub API](https://api.github.com/repos/microsoft/PyRIT); [PyPI](https://pypi.org/project/pyrit/).

### Inferences
- Foundry's tool-call intervention point and task-adherence check are good **design patterns** for Gavel. Gavel can do an "intent vs action mismatch" check locally: compare a read-only user intent against a mutating tool. The 42 typed tools can carry a read/write/destructive class, so this check can be deterministic and needs no cloud classifier.
- If an enterprise user wants it, an optional Gavel interceptor could call the Azure AI Content Safety Prompt Shields API on tool outputs (indirect injection). That should be integrate-later and opt-in.
- PyRIT is worth adopting for Gavel's test or red-team suite, run against Gavel's recorded sessions or a local target. It does not need the Foundry wrapper.
- The `azure-ai-evaluation` evaluators are optional. Their metric definitions (intent resolution, tool call accuracy, task adherence) are good names to align Gavel's replay-based eval metrics with.

### Gaps
- I did not confirm whether `azure-ai-evaluation` evaluators accept non-Azure (OpenAI or local) judge model configs in the current version.
- I did not confirm whether PyRIT's own `PromptTarget` can wrap an arbitrary local agent loop without custom code. That is likely, but I did not verify it.
- I did not retrieve PII guardrail specifics for agents.

## Q5. Entra Agent ID, Agent 365, Purview (DSPM for AI, audit), Defender for AI agents

### Takeaway
These are enterprise identity, inventory and audit planes tied to Entra, M365 and Azure licensing. Entra Agent ID and Agent 365 are GA (2026). Agent 365 is licensed per user (reported at $15 per user per month), with Agent ID included in Agent 365 and M365 E7. None of them runs locally. For Gavel they matter only as a future enterprise integration: giving an agent its own identity and exporting audit records. Ignore them now and integrate later if enterprise demand appears.

### Cited Findings
- Microsoft's Entra docs say Entra Agent ID is generally available — [MS Learn: What's new in Agent ID](https://learn.microsoft.com/en-za/entra/agent-id/whats-new-agent-id).
- Agent ID capabilities ship in the Agent 365 and Microsoft 365 E7 plans — [Microsoft Entra Agent ID product page](https://www.microsoft.com/en-us/security/business/identity-access/microsoft-entra-agent-id).
- Agent 365 and M365 E7 are announced as GA — [TechCommunity](https://techcommunity.microsoft.com/blog/microsoft_365blog/microsoft-365-e7-and-agent-365-are-now-generally-available/4516295).
- Agent 365 is licensed per user. The $15 per user per month figure comes from third parties ([Licensing School](https://www.licensingschool.co.uk/licensing-blog/2026/03/23/agent-365-ga-announcement/)); Microsoft points to its own pricing pages — [MS Learn: Agent 365 overview](https://learn.microsoft.com/en-ca/microsoft-agent-365/overview).
- Microsoft pages conflict on whether E5 is a prerequisite: one says it "works best" with E5, another says there is no licensing prerequisite — same sources as above.
- New Entra service plans for Conditional Access and ID Protection for agents roll into Agent 365 and E7 (GA rollout July–August 2026) — [MC1395007](https://mc.merill.net/message/MC1395007).
- Purview: Foundry and Agent 365 activity is searchable in Purview Audit. DSPM for AI has an AI observability view with an agent inventory and risk levels. Purview policies for Foundry interactions require pay-as-you-go billing — [MS Learn: Purview for Foundry](https://learn.microsoft.com/en-us/purview/ai-azure-foundry); [MS Learn: Agent 365 data security](https://learn.microsoft.com/microsoft-agent-365/admin/data-security); [Purview blog](https://techcommunity.microsoft.com/blog/microsoft-purview-blog/data-security-posture-management-for-ai/4484148).
- Defender is built into the Foundry Control Plane (alerts and posture), and AI signals flow to Defender XDR — [MS Security blog](https://techcommunity.microsoft.com/blog/microsoft-security-blog/announcing-new-microsoft-purview-capabilities-to-protect-genai-agents/4470696).

### Inferences
- A Windows admin agent acting in an enterprise domain will eventually face the question "which identity performed this change?". Entra Agent ID is Microsoft's answer. Gavel's step record should already carry an `actor` / `on_behalf_of` field so that mapping to an Entra Agent ID later is a data change, not a redesign.
- Gavel's records could later be exported to Purview Audit or a SIEM (Sentinel) through OTel or log export. That is integrate-later.

### Gaps
- No API details were found for how a self-hosted, non-Foundry Python agent registers with Entra Agent ID or emits Purview audit events. The SDK surface for third-party agents is unverified.
- Defender for Cloud's "AI threat protection" docs were not fetched.

## Q6. Microsoft Responsible AI Standard and mappings to NIST AI RMF, EU AI Act and ISO 42001

### Takeaway
The Microsoft RAI Standard v2 (June 2022) is a principle-level internal standard. Microsoft says it aligns the standard with ISO 42001 and the NIST AI RMF (Govern/Map/Measure/Manage), but there is no public, control-level Microsoft crosswalk usable as a policy baseline. For a concrete baseline, the OWASP Agentic Top 10 (via AGT's mapping) plus NIST AI RMF and the NIST to ISO 42001 crosswalk are more actionable. Align at the documentation level only.

### Cited Findings
- Microsoft says it has committed to the NIST AI RMF and "aligned our Responsible AI Standard with the ISO 42001 AI Management System". It also commits to implement standards emerging from the EU AI Act — [Microsoft RAI Transparency Report](https://www.microsoft.com/corporate-responsibility/responsible-ai-transparency-report); [2025 RAI Transparency Report PDF](https://cdn-dynmedia-1.microsoft.com/is/content/microsoftcorp/microsoft/msc/documents/presentations/CSR/2025-Responsible-AI-Transparency-Report.pdf).
- Primary document: [Microsoft RAI Standard v2 General Requirements (PDF, June 2022)](https://blogs.microsoft.com/wp-content/uploads/prod/sites/5/2022/06/Microsoft-Responsible-AI-Standard-v2-General-Requirements-3.pdf).
- Microsoft's ISO 42001 offering covers specific services such as Foundry Models, Security Copilot and M365 Copilot — [MS Learn: ISO 42001](https://learn.microsoft.com/compliance/regulatory/offering-iso-42001).
- NIST publishes an AI RMF to ISO/IEC 42001 crosswalk that does not cover Microsoft's standard — [NIST](https://airc.nist.gov/docs/NIST_AI_RMF_to_ISO_IEC_42001_Crosswalk.pdf).
- Community mappings exist, such as [FSI-AgentGov](https://judeper.github.io/FSI-AgentGov/reference/microsoft-rai-v2-mapping/) and [VerifyWise](https://verifywise.ai/ai-governance-library/governance-frameworks/microsoft-responsible-ai-standard). Both are unofficial and unverified.
- AGT's Agent Compliance package claims regulatory mapping for the EU AI Act, HIPAA and SOC2 — [OSS blog](https://opensource.microsoft.com/blog/2026/04/02/introducing-the-agent-governance-toolkit/). I did not verify its depth.

### Inferences
- Gavel's transparency features (fixed visible prompt, full step record, replay) directly support the RAI "transparency and accountability" goals and the NIST "Measure/Manage" functions. Gavel can document that alignment in a short compliance-mapping doc rather than importing any Microsoft policy artifact.

### Gaps
- I did not retrieve the RAI Standard v2 goal tables. There is no machine-readable policy baseline from Microsoft.

## Q7. Windows-specific: MCP on Windows, On-device Agent Registry, agent workspace and containment

### Takeaway
At Build and Ignite 2025, Windows added native MCP support (public preview), an **On-device Agent Registry (ODR)** for "agent connectors" (MCP servers), an MCP proxy, and contained execution: a separate agent user account and Windows session, user-consent prompts for file access, and code-signed MSIX packaging. Agent workspace is in private preview, and admin policies are in preview.

This is directly relevant and cuts both ways:
- A contained connector cannot touch "user settings, registry, and credentials". That rules out most Windows admin work.
- So windows-admin-mcp cannot be a contained ODR connector in practice. If registered at all, it would have to be registered unpackaged, with reduced protections.

Gavel's own preview/snapshot/verify model is therefore filling a gap that the Windows platform's containment does not address for admin tools.

### Cited Findings
- Ignite 2025 (2025-11-18) brought a public preview of native MCP on Windows, so agents can use apps and tools "with user consent". Connectors in the ODR are by default "contained in a secure environment with their own identity and audit trail", and traffic goes through an MCP proxy — [Windows Developer blog](https://blogs.windows.com/windowsdeveloper/2025/11/18/ignite-2025-furthering-windows-as-the-premier-platform-for-developers-governed-by-security); [Windows Experience blog](https://blogs.windows.com/windowsexperience/2025/11/18/preparing-for-whats-next/).
- Agent workspace is in private preview as an isolated, policy-controlled environment. IT admin policies (enable or disable, registry access, default vs permissive security) are in public preview — [Windows Experience blog](https://blogs.windows.com/windowsexperience/2025/11/18/preparing-for-whats-next-windows-security-and-resiliency-innovations-help-organizations-mitigate-risks-recover-faster-and-prepare-for-the-era-of-ai/); [Thurrott](https://www.thurrott.com/dev/329764/ignite-2025-mcp-comes-to-windows-developers-in-preview).
- Containment details (pre-release docs, updated 2025-12-04) — [MS Learn: MCP containment](https://learn.microsoft.com/en-us/windows/ai/mcp/servers/mcp-containment):
  - Contained servers run "in a separate Windows session using a separate agent user account".
  - Requirements: a binary `.exe`, package identity through an MSIX package extension, and a `manifest.json` with a `_meta.com.microsoft.windows` section (`static_responses`, `tools/list`).
  - A contained server **cannot** access user files (without consent), "user settings, registry, and credentials", the user's apps and windows, or executables that modify the user session.
  - It **can** reach the internet, its own agent files and registry, and some user files with consent.
  - File-access consent is granted per host app, not per server.
  - MCP bundles (`.mcpb`) and unpackaged apps cannot be contained. There is a test toggle: Settings > System > Advanced > AI components > "Reduce protections for agent connectors".
- Build 2025 framing: ODR servers must meet baseline criteria, including mandatory code signing for provenance and revocation — [Windows Developer blog](https://blogs.windows.com/windowsdeveloper/2025/11/18/ignite-2025-furthering-windows-as-the-premier-platform-for-developers-governed-by-security).

### Inferences
- A Windows admin MCP server (services, registry, users, firewall and so on) by definition needs the user's or system's settings and registry, which the containment model denies. So windows-admin-mcp either runs outside ODR (as today, launched by Gavel over stdio) or registers unpackaged or with reduced protections. Either way, the platform gives no safety net, which strengthens Gavel's USP (preview/dry-run, snapshot, verify).
- Patterns worth aligning with:
  - per-host consent prompts (Gavel can show an approval UI per tool class);
  - a signed-server identity (Gavel could pin the windows-admin-mcp binary hash or signature in its step record);
  - the MCP proxy pattern (Gavel's interceptor pipeline is effectively an in-process MCP proxy).
- Later, Gavel could act as an ODR "host app" so it can discover Windows-provided connectors (File Explorer, Settings). That is integrate-later.

### Gaps
- I did not check whether containment or Agent workspace changed after Dec 2025 (Build 2026 or Ignite 2026), or whether Agent workspace reached GA. Status after Dec 2025 is unverified.
- I did not verify the exact client API or CLI (e.g. `odr.exe`) that a Python host uses to enumerate the ODR.

## Q8. Which can run locally without Azure, and which need Azure or M365 licensing? Recommendation per offering

### Takeaway
Fully local and open-source (MIT):
- Agent Governance Toolkit
- Agent Framework, including middleware, tool approval and Agent Hooks
- the `agent-hooks` spec and SDK
- Semantic Kernel
- PyRIT

Local SDK, but a cloud judge or project is assumed: `azure-ai-evaluation` evaluators and the red-team wrapper.

Azure only: Foundry guardrails, Prompt Shields, task adherence, the Control Plane and Defender for AI.

M365 or Entra licensing: Entra Agent ID, Agent 365 and Purview DSPM for AI.

Windows platform, preview, no licence: Windows MCP, ODR and containment.

### Cited Findings
- AGT needs no Azure; Azure targets are optional — [README](https://raw.githubusercontent.com/microsoft/agent-governance-toolkit/main/README.md).
- MAF is MIT, Production/Stable on PyPI, and works with non-Foundry clients. Its docs samples use `FoundryChatClient`, though — [PyPI](https://pypi.org/project/agent-framework/); [MS Learn: middleware](https://learn.microsoft.com/en-us/agent-framework/agents/middleware/).
- Foundry guardrails apply only to Foundry Agent Service agents — [MS Learn](https://learn.microsoft.com/en-my/Azure/foundry/guardrails/guardrails-overview).
- Agent 365 and Agent ID come with Agent 365 or E7 licensing — [Entra Agent ID page](https://www.microsoft.com/en-us/security/business/identity-access/microsoft-entra-agent-id); [MC1395007](https://mc.merill.net/message/MC1395007).
- Purview for Foundry interactions requires pay-as-you-go billing — [MS Learn](https://learn.microsoft.com/en-us/purview/ai-azure-foundry).

Recommendation matrix (my judgement, based on the findings above):

| Offering | Local / no Azure? | Recommendation for Gavel | Plug-in point in the interceptor core |
|---|---|---|---|
| **AGENT-HOOKS-0.1 spec** (responsibleai/agent-hooks, `agent-hooks-sdk` 0.1.0b3) | Yes, MIT | **Align now.** Model Gavel's interceptor points, verdicts (allow/deny/transform plus warn and escalate), fail-closed defaults, enforce/evaluate_only and payload-free records on it. Consider conformance later. | The core contract itself |
| **Agent Governance Toolkit** (`agent-governance-toolkit` 4.1.0, Beta) | Yes, MIT | **Align now, integrate later.** Ship an optional `agt` policy interceptor (YAML policy at pre_tool_call, audit export). Don't make it core; it churns fast. Reuse its OWASP ASI mapping as a checklist. | pre_tool_call / post_tool_call policy plugin; kill-switch hook |
| **Agent Framework** middleware and tool approval (`agent-framework` 1.26.0, GA) | Yes, MIT | **Align, don't adopt.** Copy the patterns: three middleware layers, `MiddlewareTermination`, approval bound to arguments, explicit fail-closed vs fail-open. Adopting it as the runtime would undercut the "own transparent harness" USP. | Design reference only; optional MAF adapter later |
| **Semantic Kernel filters** | Yes, MIT | **Ignore** (superseded by MAF). | None |
| **PyRIT** (`pyrit` 1.2.1) | Yes, MIT | **Adopt for testing** (red-team prompt-injection and goal-hijack tests against Gavel sessions). | Test harness, not runtime |
| **azure-ai-evaluation** agent evaluators | SDK local, judge on Azure OpenAI | **Align metric names** (IntentResolution, ToolCallAccuracy, TaskAdherence). Optional integration for Azure users. | Offline eval over recorded step logs |
| **Foundry guardrails / Prompt Shields / task adherence** | No (Azure) | **Align with the patterns** (tool-call and tool-response intervention points, intent-action mismatch). **Integrate later** as an opt-in Content Safety API interceptor. | pre_tool_call (task adherence) and post_tool_call (indirect injection scan) |
| **Foundry Control Plane / Defender for AI** | No (Azure) | **Ignore for now.** | None |
| **Entra Agent ID / Agent 365** | No (Entra or M365 licensing) | **Integrate later** for enterprise. Add an `actor` / `on_behalf_of` identity field to step records now. | Identity field in records; auth interceptor later |
| **Purview DSPM for AI / Audit** | No (M365, pay-as-you-go) | **Integrate later** through log or OTel export. | Record sink / exporter |
| **Microsoft RAI Standard v2** | N/A (document) | **Align at the documentation level.** Use OWASP ASI plus NIST AI RMF as the concrete baseline instead. | None (docs) |
| **Windows MCP / ODR / containment** | Windows preview, no licence | **Align** (consent model, signed-server identity, proxy pattern). Note that contained connectors cannot do admin work. **Integrate later** as an ODR host. | Tool-source discovery; approval UI per tool class |

### Inferences
- The highest-value, lowest-cost move is to make Gavel's interceptor core AGENT-HOOKS-shaped from day one. AGT, MAF-style controls and future third-party controls then become drop-in interceptors, and Gavel keeps its own transparent loop.
- Gavel's Windows safety features (preview, snapshot, post-change verification) have no Microsoft equivalent at the tool level. Microsoft's offerings govern whether an action may happen; none of them checks whether the Windows change actually did what was intended, or rolls it back. That is a defensible differentiator.

### Gaps
- Pricing for Foundry guardrails and Content Safety API calls was not checked.
- Nothing announced at Ignite 2026 (Nov 2026) on Windows agent containment GA or AGT v5 was verified. One search listing mentioned a "v5.0.0 banner" for AGT, but the GitHub releases API showed v4.1.0 as the latest release, so that is unconfirmed.
