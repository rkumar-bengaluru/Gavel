# Interceptor / middleware / hook architectures in agent harnesses and frameworks (for Gavel's interceptor core)

Scope note: about 18 tool calls were used. Items marked **[unverified]** come from background knowledge or search snippets and were not checked against a primary page in this session. Microsoft Agent Framework, Semantic Kernel and the Agent Governance Toolkit are covered by another researcher and are left out on purpose. Semantic Kernel's "filters" (function-invocation and prompt-render filters, in a nested `next()` chain) are the Microsoft analogue of the patterns below **[unverified]**.

---

## 1. Claude Code hooks: events, payloads, decision semantics, limitations (especially Windows)

### Takeaway
Claude Code has the richest hook surface of any harness: more than 30 events, five handler types, and JSON decisions (allow/deny/ask/defer plus `updatedInput`). Its rules are subtle, though: silence is not approval, timeouts fail open unless `onFailure: block`, and all hooks run in parallel. It also has a long history of Windows bugs where hooks never fire, get empty stdin, or have their block ignored. That makes an out-of-process, shell-spawned hook a weak enforcement boundary on Windows.

### Cited Findings
- **Events**: `SessionStart`, `Setup`, `UserPromptSubmit`, `UserPromptExpansion`, `PreSkillShellCommand`, `PreToolUse`, `PermissionRequest`, `PermissionDenied`, `PostToolUse`, `PostToolUseFailure`, `PostToolBatch`, `Notification`, `MessageDisplay`, `SubagentStart`, `SubagentStop`, `TaskCreated`, `TaskCompleted`, `Stop`, `StopFailure`, `TeammateIdle`, `InstructionsLoaded`, `ConfigChange`, `CwdChanged`, `DirectoryAdded`, `FileChanged`, `WorktreeCreate`, `WorktreeRemove`, `PreCompact`, `PostCompact`, `PreModelSwitch`, `PostModelSwitch`, `Elicitation`, `ElicitationResult`, `SessionEnd`. Grouped by cadence: per session, per turn and per tool call. — [Claude Code hooks reference](https://code.claude.com/docs/en/hooks)
- **Common payload** (JSON on stdin, or as the POST body for HTTP hooks): `session_id`, `prompt_id` (correlates with the OpenTelemetry `prompt.id` attribute), `transcript_path` (the docs warn it "may lag the current turn"), `cwd`, `permission_mode` (`default|plan|acceptEdits|auto|dontAsk|bypassPermissions`), `effort`, `hook_event_name`, and `agent_id`/`agent_type` inside subagents. `PreToolUse` adds `tool_name`, `tool_input` and `tool_use_id`. — [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- **PreToolUse decision**: `hookSpecificOutput.permissionDecision` is one of `allow|deny|ask|defer`, with `permissionDecisionReason` and `updatedInput` (rewrite). "A hook can deny a call, but silence does not approve it." Exit 2 blocks even if the JSON says allow. — [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- **PostToolUse / UserPromptSubmit** use top-level `decision: "block"` plus `reason`. PostToolUse "runs after the tool has already executed, so blocking there gives feedback rather than prevention." `additionalContext` injects text into the model context. On **Stop**, `decision: "block"` keeps the agent working. A universal `continue: false` halts the whole agent. — [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- **Exit codes**: 0 means success, and JSON on stdout is parsed. 2 is a blocking error, with stderr used as the reason; it blocks on PreToolUse, UserPromptSubmit and PermissionRequest, prevents stopping on Stop, and is ignored on Notification. Any other non-zero code is a *non-blocking* error and the action proceeds unless `"onFailure": "block"` is set. — [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- **Timeouts and failure mode**: the default is 600 s for command/http/mcp_tool hooks, 30 s for prompt hooks and 60 s for agent hooks. "On PreToolUse, a timed-out hook does not block by default". In other words it **fails open**, and `onFailure: block` makes it fail closed (needs v2.1.295 or later). — [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- **Composition**: "All matching hooks for an event run in parallel" (at most 12 prompt or agent hooks at once). Identical handlers are de-duplicated. Matchers are exact strings, `|`-lists or unanchored JavaScript regexes (for example `mcp__memory__.*`). A handler-level `if` uses permission-rule syntax such as `Bash(git *)`. — [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- **Handler types**: `command` (shell or exec form via `args`, with `async`/`asyncRewake`), `http` (POST, with env-var interpolation restricted by `allowedEnvVars`), `mcp_tool` (calls a tool on an MCP server, with `${tool_input.file_path}` substitution), `prompt` (single-turn LLM judgement), and `agent` (a verifier subagent, experimental). — [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- **Windows specifics (official)**: shell-form hooks run in Git Bash if it is installed, otherwise in PowerShell. Exec form cannot spawn `.cmd`/`.bat` shims. "Without Git Bash, any exit code other than 0 or 2 from a PreToolUse … hook counts as a failure." The docs give a `powershell.exe -NoProfile -ExecutionPolicy Bypass -File` example. — [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- **Windows bug reports** (from search snippets on a claudeissues.com mirror of the GitHub issues; many are closed, and which fixes landed is unverified):
  - Hooks load but never fire. — [#25981](https://claudeissues.com/issue/25981-pretooluse-and-posttooluse-hooks-loaded-but-never-fire-on-windows), [#88896 v2.1.240](https://claudeissues.com/issue/88896-pretooluse-hooks-never-fire-on-windows-v2-1-240), [#85904 closed "not planned"](https://claudeissues.com/issue/85904-bug-pretooluse-hooks-are-registered-and-listed-by-hooks-but-never-execute-v2-1-2)
  - Hooks do not fire for MCP tool calls on Windows. — [#85479](https://claudeissues.com/issue/85479-pretooluse-hooks-do-not-fire-on-mcp-tool-calls-from-settings-json-on-windows-pos)
  - Hooks receive empty stdin. — [#17424](https://claudeissues.com/issue/17424-bug-pretooluse-hooks-receive-empty-stdin-on-windows)
  - WSAENOBUFS pipe error. — [#24346](https://claudeissues.com/issue/24346-bug-windows-pretooluse-hooks-fail-with-wsaenobufs-0x80072747-socket-buffer-error)
  - Backslash paths get mangled. — [#54640](https://claudeissues.com/issue/54640-bug-hook-command-on-windows-backslashes-in-absolute-paths-are-shell-mangled-befo), [#26759](https://claudeissues.com/issue/26759-hooks-windows-backslash-paths-broken-in-2-1-47-module-not-found)
  - `echo` corrupts JSON, and pre-approved permissions bypass hooks. — [#44482](https://claudeissues.com/issue/44482-pretooluse-hooks-two-windows-bugs-echo-corrupts-json-pre-approved-permissions-by)
  - A "block" response is ignored on Windows. — [#22009](https://claudeissues.com/issue/22009-bug-pretooluse-hook-block-response-ignored-on-windows)
  - "Hook error" is shown despite exit 0. — [#45065](https://claudeissues.com/issue/45065-pretooluse-posttooluse-hooks-always-show-hook-error-on-windows-despite-exit-0)
  - A path-guard hook shared with Linux denies every edit on Windows. — [#94256](https://claudeissues.com/issue/94256-bug-windows-path-guard-hook-shared-with-linux-denies-every-edit-write-even-on-it)
- A practitioner argues that some "bash hook bypass" reports are really authoring bugs: `startswith` or `^`-anchored regexes miss chained commands like `cd x && rm -rf`. — [LinkedIn post (snippet only)](https://es.linkedin.com/in/treybrooks)

### Inferences
- Claude Code's decision vocabulary (allow / deny / ask / defer / rewrite input / add context / stop) is the de facto standard. Codex and Gemini CLI copy much of it, so Gavel should be able to map its decisions onto it.
- The Windows bug cluster has a common root: the hook boundary is a spawned shell process with stdin/stdout JSON over pipes, with shell quoting and encoding in between. For a Windows-first, safety-first harness, the **core** interceptors should run in-process (Python), with out-of-process (subprocess/HTTP) handlers as an adapter on top.
- Fail-open on timeout or crash is a design choice that suits a developer tool, not a governance tool. Gavel should default to fail-closed for gating hook points.
- Parallel execution of gating hooks makes composition order-free but prevents chained rewrites. If two hooks both return `updatedInput`, the result is ambiguous. Gavel should run gates sequentially and deterministically.

### Gaps
- The full `updatedInput` contract (merge versus replace, and how it interacts with `ask`) lay in the part of the page I did not read (about 200K characters of a 300K-character page).
- I did not confirm which Windows bugs are fixed in current versions. The claudeissues.com mirror is a secondary source.

---

## 2. Other coding harnesses: Codex CLI, OpenCode, Cline/Roo, Gemini CLI, Goose, Pi

### Takeaway
By late 2026 the coding CLIs have converged on Claude Code's shell-hook model: Codex has near-identical event names, and Gemini CLI uses `BeforeTool`/`AfterTool`. They differ in gaps such as Codex not supporting `ask`, and in explicitly warning that hooks are "a useful guardrail, not a complete enforcement boundary". OpenCode is the outlier with in-process JS plugin hooks.

### Cited Findings
- **Codex events**: `SessionStart`, `SessionEnd`, `SubagentStart`, `SubagentStop`, `PreToolUse`, `PermissionRequest`, `PostToolUse`, `PreModelRequest`, `PostModelRequest`, `PreCompact`, `PostCompact`, `UserPromptSubmit`, `Stop`, `Interrupt`. Tool events carry `turn_id`, `tool_name`, `tool_use_id` and `tool_input`, and PostToolUse adds `tool_response`. — [Codex hooks docs](https://learn.chatgpt.com/docs/hooks)
- **Codex PreToolUse**: deny via `permissionDecision: "deny"` (the legacy `decision: "block"` is also accepted). Allow with `updatedInput` rewrites the call: Bash and `apply_patch` need a string `command`, while MCP and function tools have their argument object replaced. **`ask` is "parsed but not supported yet"**: the hook is marked failed and the call continues. — [Codex hooks](https://learn.chatgpt.com/docs/hooks)
- **Codex PermissionRequest**: `behavior: allow|deny`, and "if any matching hook denies, the deny wins". It fires only when Codex would ask for approval. Returning `updatedInput` here makes it "fail closed today". — [Codex hooks](https://learn.chatgpt.com/docs/hooks)
- **Codex limitations**:
  - Coverage: Bash/exec_command, apply_patch, MCP and local function tools are covered. Hosted tools (WebSearch) are not, and `write_stdin` does not re-run PreToolUse.
  - The docs warn that some specialized tool paths can opt out: "Treat tool hooks as a useful guardrail, not a complete enforcement boundary."
  - Matching hooks run concurrently.
  - Async hooks cannot block.
  - Output over about 2,500 tokens is spilled to disk.
  - `prompt` and `agent` handlers are parsed but skipped.
  - Non-managed hooks must be reviewed and trusted, and re-reviewed when they change.
  - Windows: a `commandWindows` override and `%ProgramData%\OpenAI\Codex\hooks.json` for managed config.
  - Source: [Codex hooks](https://learn.chatgpt.com/docs/hooks)
- Codex hooks are enabled by default (`[features] hooks = false` disables them). They can live in `hooks.json` or in inline `[hooks]` tables in config.toml. For org-wide enforcement NVIDIA recommends putting them in `requirements.toml`, where users cannot disable them; this needs Codex 0.124.0 or later. — [Codex hooks search snippet](https://developers.openai.com/codex/hooks); [NVIDIA NeMo Guardrails Codex guide](https://docs.nvidia.com/nemo/guardrails/latest/run-guardrailed-inference/using-hooks-server/codex.md)
- **Codex approval and sandbox**: separately from hooks, Codex has approval policies (for example `untrusted`, `on-request`, `never`) and sandbox modes (`read-only`, `workspace-write`, `danger-full-access`) **[unverified in this session; from background knowledge, so check the names]**. The hooks page does not describe how hooks interact with the sandbox. — [Codex hooks](https://learn.chatgpt.com/docs/hooks)
- **Gemini CLI events**: `SessionStart`, `SessionEnd`, `BeforeAgent`, `AfterAgent`, `BeforeModel` (can block or mock the response), `AfterModel` (can redact), `BeforeToolSelection` (can filter tools), `BeforeTool` (can block or rewrite), `AfterTool`, `PreCompress`, `Notification`.
  - Exit codes: 0 means the JSON is parsed (`{"decision":"deny"}`), 2 is a system block with stderr as the reason, and any other code is a warning that proceeds. **Invalid JSON on stdout defaults to allow.** The default timeout is 60 s.
  - Gemini CLI was "replaced by Antigravity CLI on June 18, 2026".
  - Source: [Gemini CLI hooks](https://geminicli.com/docs/hooks/)
- **OpenCode**: the plugin config pages fetched did not document the hook API. They do confirm that plugin entries are processed in order and that config arrays merge from lowest to highest precedence. — [OpenCode plugins](https://opencode.ai/docs/plugins/). Background **[unverified]**: OpenCode server plugins are in-process TS/JS functions with hooks such as `tool.execute.before` / `tool.execute.after` receiving `(input, output)`. A plugin blocks by throwing and modifies by mutating `output.args`. There have been reports that subagent and MCP tool calls bypass `tool.execute.before`.
- **Cline / Roo Code** **[unverified]**: Cline added file-based hooks (for example `PreToolUse`/`PostToolUse`-style scripts, a JSON response with `cancel` and `contextModification`) in late 2025. Roo relies mainly on per-mode auto-approve settings rather than hooks. Neither was verified this session.
- **Goose** **[unverified]**: Block's Goose leans on permission modes (autonomous / smart-approve / manual / chat-only) and per-tool permissions. Its extensions are MCP servers, and it has no general hook pipeline that I could confirm.
- **Pi (pi-mono coding agent)** **[unverified]**: an extension API in TypeScript with events such as `tool_call` (which can return `{block: true, reason}`) and `tool_result`. Its philosophy is "no built-in permission system; build it via extensions". Not verified.

### Inferences
- The industry vocabulary is now stable enough that Gavel can expose a **compatibility adapter**: accept Claude/Codex-style JSON hook output from external scripts and map it onto Gavel's native decisions. That gives users their existing hook scripts for free.
- Every vendor warns that hooks are not an enforcement boundary, because some tool paths bypass them. Gavel's USP should be the opposite guarantee: *every* side-effecting call goes through one choke point (the MCP client call), with no bypass paths, and that property is tested.
- Gemini's "invalid JSON means allow" and Codex's "`ask` unsupported, so continue" are fail-open defaults. Gavel should make the failure mode explicit per hook and fail closed for gates.

### Gaps
- I could not fetch the OpenCode plugin hook API page (it lives at /build/plugins/server). The Cline, Roo, Goose and Pi details are unverified.
- How the Codex sandbox and approval policy relate to hooks was not covered on the fetched page.

---

## 3. Agent frameworks and MCP-layer interception (LangChain/LangGraph, OpenAI Agents SDK, ADK, Strands, Pydantic AI, CrewAI, MCP gateways, MCP spec)

### Takeaway
Frameworks split into two styles. Some use **node-style before/after hooks that return a replacement value or None** (ADK, CrewAI). Others combine that with **wrap-style "onion" middleware** (LangChain v1 `wrap_tool_call`, Strands' ordered before/after with reverse after-order). LangChain v1 has the most complete model: before hooks run in order, after hooks run in reverse, wrap hooks nest, and explicit `jump_to` handles short-circuits. At the protocol level, MCP itself has no interceptor concept. It offers untrusted hints (tool annotations), "SHOULD keep a human in the loop" guidance and elicitation, so interception has to live in the client/harness or in a proxy/gateway.

### Cited Findings
- **LangChain v1 hooks**: node-style `before_agent`, `before_model`, `after_model` and `after_agent` (they return dict state updates), and wrap-style `wrap_model_call` and `wrap_tool_call` ("wrap each call and control whether the handler runs"). Async variants exist (`abefore_model`, and so on). — [LangChain custom middleware](https://docs.langchain.com/oss/python/langchain/middleware/custom)
- **LangChain ordering**: "before_* hooks: First to last", "after_* hooks: Last to first (reverse)", "wrap_* hooks: Nested" (middleware1 wraps middleware2, which wraps the model). — [LangChain custom middleware](https://docs.langchain.com/oss/python/langchain/middleware/custom)
- **LangChain short-circuit**: return `{"jump_to": "end"|"tools"|"model"}`. Allowed targets must be declared with `can_jump_to` via `@before_model(can_jump_to=["end"])` or `@hook_config`. — [LangChain custom middleware](https://docs.langchain.com/oss/python/langchain/middleware/custom)
- **LangChain state extension**: a middleware declares `state_schema` (an `AgentState` subclass with `NotRequired` fields). Updates merge through graph reducers. "Middleware is not a separate runtime: hooks run inside the compiled LangGraph." — [LangChain custom middleware](https://docs.langchain.com/oss/python/langchain/middleware/custom); [LangChain middleware overview](https://docs.langchain.com/oss/python/langchain/middleware)
- **LangChain HITL**: `HumanInTheLoopMiddleware(interrupt_on={"send_email": True})`, which "matches against each tool's `.name`". The decision types approve / edit / reject (the edit form is called a response in some versions) and the use of LangGraph `interrupt()` with checkpointer-based resume are **[unverified this session]**. — [LangChain middleware](https://docs.langchain.com/oss/python/langchain/middleware)
- **OpenAI Agents SDK guardrails**:
  - Input guardrails run "only for the first agent in the chain". Output guardrails run on the agent that produces the final output.
  - Tripwires raise `InputGuardrailTripwireTriggered` / `OutputGuardrailTripwireTriggered` and halt the run.
  - Input guardrails are **parallel by default** (`run_in_parallel=True`), so "the agent may have already consumed tokens and executed tools before being cancelled". Blocking mode (`run_in_parallel=False`) means "the agent never executes".
  - Source: [OpenAI Agents SDK guardrails](https://openai.github.io/openai-agents-python/guardrails/)
- **OpenAI Agents SDK tool guardrails**:
  - `tool_input_guardrails` and `tool_output_guardrails` wrap `FunctionTool` and local MCP servers.
  - `ToolGuardrailFunctionOutput.allow()` passes a call, `.reject_content("…")` rejects it with a message, and a tripwire raises.
  - They do **not** apply to handoffs, to hosted tools (WebSearch, FileSearch), to ComputerTool/ShellTool, or to `Agent.as_tool()`.
  - Source: [OpenAI Agents SDK guardrails](https://openai.github.io/openai-agents-python/guardrails/)
  - Tracing uses pluggable `TracingProcessor`s (`add_trace_processor`, `set_trace_processors`) with on_trace/on_span start and end callbacks **[unverified this session]**.
- **Google ADK callbacks**: before/after agent, model and tool. "Return None to proceed", and a returned object overrides:
  - `before_model` → `LlmResponse` "skips the call to the external LLM"
  - `before_tool` → dict "skips the execution of the actual tool"
  - `after_model` / `after_tool` → replace the response or result
  - `after_agent` → `Content` appends rather than replaces
  - ADK recommends "ADK Plugins for better modularity" for security guardrails and policies.
  - Source: [ADK callbacks](https://adk.dev/callbacks/)
  - Plugins are registered on the Runner and apply globally ahead of agent callbacks, and there are `on_tool_error_callback`/`on_model_error_callback` hooks **[unverified this session]**.
- **Strands Agents hooks**:
  - Events: `BeforeInvocationEvent`/`AfterInvocationEvent`, `BeforeModelCallEvent`/`AfterModelCallEvent`, `BeforeToolCallEvent`/`AfterToolCallEvent`, and `BeforeNodeCallEvent`/`AfterNodeCallEvent` for multi-agent use.
  - Writable fields: `selected_tool`, `tool_use` (name and input), `cancel_tool`, `result`, `retry` on AfterToolCall/AfterModelCall, and `messages` on BeforeInvocation.
  - Ordering: "After event callbacks run in reverse registration order for cleanup symmetry". An `order` option sorts with lower values first, with presets `SDK_FIRST=-100`, `DEFAULT=0`, `SDK_LAST=100`.
  - Registration: `HookProvider.register_hooks(registry)` or `@hook` plugins.
  - Source: [Strands hooks](https://strandsagents.com/latest/documentation/docs/user-guide/concepts/agents/hooks/)
- **Pydantic AI** **[unverified]**: tool-level `prepare` functions can modify or omit a tool definition per step. Deferred tools / `requires_approval=True` return `DeferredToolRequests` so a human can approve and the run can resume later. Durable execution integrates Temporal/DBOS. More recent versions added a capabilities/hooks API. Not verified this session.
- **CrewAI** **[unverified]**: `@before_tool_call` / `@after_tool_call` hooks (return `False` to block) and before/after LLM-call hooks were added in 2025, alongside `step_callback`/`task_callback`. Not verified.
- **MCP spec (2025-11-25)**:
  - "For trust & safety and security, there SHOULD always be a human in the loop with the ability to deny tool invocations."
  - Clients SHOULD "Present confirmation prompts", "Show tool inputs to the user before calling the server", "Validate tool results before passing to LLM", "Implement timeouts" and "Log tool usage for audit purposes".
  - "Clients MUST consider tool annotations to be untrusted unless they come from trusted servers."
  - Tool execution errors come back as `isError: true` results, which the model can self-correct from. Protocol errors are JSON-RPC errors.
  - Tools may declare `execution.taskSupport` (task-augmented execution).
  - Source: [MCP spec: tools](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)
- **MCP annotation hints**: `readOnlyHint` (default false), `destructiveHint` (default true, meaningful only if not read-only), `idempotentHint` (default false) and `openWorldHint` (default true). These defaults are **[unverified this session: from the 2025-03-26/06-18 schema; the fetched page no longer lists them inline]**. MCP **elicitation** (`elicitation/create`, from 2025-06-18) lets a *server* ask the user for structured input through the client. Claude Code exposes `Elicitation`/`ElicitationResult` hook events around it. — [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- **MCP gateways**:
  - Invariant Guardrails is a transparent proxy for LLM and MCP traffic. Its rules use a Python-like language that matches *sequences* of tool calls across a trace (for example, a read of sensitive data followed by an outbound send). Policies can be tested locally with `invariant-ai` `LocalPolicy.from_string`. It is Apache-2.0, and Snyk reportedly acquired Invariant Labs. — [invariant-ai on PyPI](https://pypi.org/project/invariant-ai/); [Invariant guardrails blog](https://invariantlabs.ai/blog/guardrails)
  - Other gateways (Portkey, Bifrost with CEL, TrueFoundry with Cedar) offer similar MCP guardrail hooks. — [Portkey MCP gateway guardrails](https://portkey.ai/docs/product/mcp-gateway/guardrails.md); [TrueFoundry Cedar guardrails](https://www.truefoundry.com/docs/ai-gateway/cedar-guardrails.md)
  - Lasso MCP Gateway (plugin-based sanitization and guardrails) and the Docker MCP Gateway (containerized servers, secret blocking, call interceptors) are **[unverified this session]**.
- **OpenTelemetry GenAI semantic conventions** are still in "Development" status. They define `execute_tool` spans and message-part tool_call arguments. Third-party libraries disagree on attribute names (`gen_ai.tool.call_id` versus `gen_ai.tool.call.id`). — [OTel GenAI spans](https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/index.md); [adk-telemetry semconv.rs](https://docs.rs/adk-telemetry/1.0.0/src/adk_telemetry/semconv.rs.html); Datadog ingests OTel 1.37+ GenAI semconv — [Datadog](https://docs.datadoghq.com/llm_observability/instrument/otel_instrumentation/)

### Inferences
- Two orthogonal primitives cover every framework surveyed:
  - **Typed lifecycle events with writable fields** (Strands, ADK, Claude Code), which suit gating and observing.
  - **Wrap / around middleware** (LangChain `wrap_tool_call`, Semantic Kernel filters), which suits retries, timing, snapshot-before / verify-after, and transactions.
  - Gavel needs both. Its "snapshot → execute → verify" safety loop is naturally a wrap.
- The "parallel by default" input guardrail in the OpenAI SDK is a known footgun, because side effects can happen before a trip. For Windows admin actions every gate must be blocking.
- Because MCP annotations are untrusted hints, Gavel should use them only as *defaults* for risk classification, and let a local trusted manifest (per server and tool) override them.
- An MCP gateway (Invariant-style) is the best place for *trace-level* (sequence) policies. Gavel already owns the full step record, so it can evaluate sequence rules in-process without running a proxy.

### Gaps
- Pydantic AI, CrewAI, Lasso and the Docker MCP gateway were not verified against primary docs.
- The LangChain HITL decision payload and resume mechanics were not fetched.
- The exact current OTel attribute names for tool-call arguments and results were not confirmed against the registry.

---

## 4. Policy engines for agents: OPA/Rego, Cedar (AgentCore Policy), Invariant. How do they plug in?

### Takeaway
Policy engines plug in at a single PDP (policy decision point) call made by a PEP (enforcement point) located at the tool-call choke point. AWS AgentCore puts Cedar in the MCP Gateway as default-deny, with LOG_ONLY and ENFORCE modes and a schema generated from the MCP tool manifest. Invariant evaluates trace-level rules in a proxy. OPA typically runs as a sidecar or library that is queried with JSON input. Gavel's interceptor contract only needs to produce a well-typed `(principal, action, resource, context)` request and accept allow, deny or obligations back.

### Cited Findings
- **AgentCore Policy**:
  - The Gateway intercepts every tool request and evaluates it against a Cedar policy engine before the tool runs. Attaching a policy makes the Gateway **default-deny**: policies selectively `permit`/`forbid`.
  - Each tool maps to one Cedar action entity, and wildcard actions are not supported.
  - Policies target a specific Gateway ARN, and the schema is auto-generated from the Gateway's MCP tool manifest.
  - Conditions can test principal, tool, resource and input parameters.
  - Sources: [AWS Security Blog: why AgentCore Policy chose Cedar](https://aws.amazon.com/blogs/security/why-policy-in-amazon-bedrock-agentcore-chose-cedar-for-securing-agentic-workflows/); [AgentCore Policy devguide](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy.html) (search snippets)
- **AgentCore modes**: `LOG_ONLY` records decisions without blocking, and `ENFORCE` blocks. The getting-started guide uses ENFORCE. — [AWS Builder Center tutorial](https://builder.aws.com/content/3MTGoeKOI26yMf1PLwfVw8cmSFc/day-16-enforce-ai-tool-permissions-with-amazon-bedrock-agentcore-policy); [AgentCore getting started](https://docs.aws.amazon.com/bedrock-agentcore/latest/devguide/policy-getting-started.html) (snippets; mode names flagged for verification)
- **AgentCore Lambda interceptors** sit alongside Policy in the Gateway. They handle token validation, issuing tenant-scoped tokens and filtering responses, so policy (authorization) and interceptors (transformation) are separate. — [AWS ML blog: Policy and Lambda interceptors](https://aws.amazon.com/blogs/machine-learning/secure-ai-agents-with-policy-and-lambda-interceptors-in-amazon-bedrock-agentcore-gateway/)
- **Invariant**: rules over the agent trace, built-in detectors (for example prompt injection), and enforcement in the gateway before and after LLM and MCP calls. Policies can also be evaluated locally against recorded traces. — [invariant-ai PyPI](https://pypi.org/project/invariant-ai/); [Invariant blog](https://invariantlabs.ai/blog/guardrails)
- **OPA/Rego** **[unverified this session]**: the usual integration POSTs `{"input": {...}}` to `/v1/data/<pkg>/allow` on a sidecar, or embeds the engine (Go SDK, WASM). It is used in some agent-gateway products. Cedar's Python bindings (`cedarpy`) and AWS's open-source Cedar engine allow in-process evaluation **[unverified]**.

### Inferences
- Gavel should adopt a **PEP/PDP split**. The interceptor pipeline is the PEP. A `PolicyDecider` interface (`decide(request) -> Decision`) is the PDP, and it can be implemented in Python rules, Cedar (cedarpy), OPA over HTTP, or an LLM judge, all swappable.
- The AgentCore **LOG_ONLY → ENFORCE** progression maps directly onto Gavel: every policy hook should support a shadow/audit mode that records "would have denied" without blocking. This is valuable for rollout and fits Gavel's transparency USP.
- Auto-generating the policy schema from the MCP tool manifest, as AgentCore does, is cheap for Gavel too: windows-admin-mcp's `tools/list` gives the action catalogue.
- Invariant-style trace rules argue for passing the **step history** (or a handle to the event log) into the policy context, not just the current call.

### Gaps
- I did not read the Cedar policy examples or the full AgentCore schema constraints. OPA agent integrations were not researched this session.

---

## 5. Design patterns: ordering, composition, short-circuit, mutate vs observe, async, failure modes, performance, testability, event sourcing and replay, OTel

### Takeaway
The surveyed systems converge on a few patterns: deterministic ordering with after-hooks reversed; separate "gate" (can decide), "transform" (can mutate) and "observe" (read-only, async) roles; short-circuit by returning a substitute result; and an explicit per-hook failure policy. The recurring failure points are parallel gates, fail-open defaults, unaudited mutation, and bypass paths.

### Cited Findings
- **Ordering**:
  - LangChain: before hooks run in order, after hooks in reverse, wrap hooks nest. — [LangChain custom middleware](https://docs.langchain.com/oss/python/langchain/middleware/custom)
  - Strands: after hooks reverse for "cleanup symmetry", and a numeric `order` sorts with lower first. — [Strands hooks](https://strandsagents.com/latest/documentation/docs/user-guide/concepts/agents/hooks/)
  - Claude Code and Codex run all matching hooks in **parallel**. — [Claude Code hooks](https://code.claude.com/docs/en/hooks); [Codex hooks](https://learn.chatgpt.com/docs/hooks)
- **Conflict resolution**: in Codex PermissionRequest, "if any matching hook denies, the deny wins" — [Codex hooks](https://learn.chatgpt.com/docs/hooks). In Claude Code, exit 2 overrides JSON allow and silence does not approve — [Claude Code hooks](https://code.claude.com/docs/en/hooks).
- **Short-circuit by substitute value**: ADK's `before_tool` returns a dict to skip the tool. OpenAI's `reject_content` replaces the output with a message. LangChain uses `jump_to`. — [ADK callbacks](https://adk.dev/callbacks/); [OpenAI guardrails](https://openai.github.io/openai-agents-python/guardrails/)
- **Mutate**: Claude Code and Codex use `updatedInput`, Strands has writable `tool_use`/`result`, and ADK's `after_tool` replaces the result. — [Claude Code hooks](https://code.claude.com/docs/en/hooks); [Strands hooks](https://strandsagents.com/latest/documentation/docs/user-guide/concepts/agents/hooks/); [ADK callbacks](https://adk.dev/callbacks/)
- **Retry from hooks**: Strands `retry` on AfterToolCall and AfterModelCall, and Gemini AfterAgent "retry or halt". — [Strands hooks](https://strandsagents.com/latest/documentation/docs/user-guide/concepts/agents/hooks/); [Gemini CLI hooks](https://geminicli.com/docs/hooks/)
- **Async / observe-only**: Codex `async: true` hooks "cannot block or modify" (at most 8 concurrent). Claude Code has `async`/`asyncRewake`. — [Codex hooks](https://learn.chatgpt.com/docs/hooks); [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- **Failure modes**:
  - Claude Code PreToolUse timeouts are non-blocking unless `onFailure: block`. — [Claude Code hooks](https://code.claude.com/docs/en/hooks)
  - Gemini treats invalid JSON as allow. — [Gemini CLI hooks](https://geminicli.com/docs/hooks/)
  - Codex treats unsupported `ask` as "continue" but fails closed on unsupported PermissionRequest fields. — [Codex hooks](https://learn.chatgpt.com/docs/hooks)
  - AgentCore is default-deny once a policy is attached. — [AWS Security Blog](https://aws.amazon.com/blogs/security/why-policy-in-amazon-bedrock-agentcore-chose-cedar-for-securing-agentic-workflows/)
- **Performance**: the default hook timeouts are long (600 s for command hooks in Claude Code and Codex, 60 s for Gemini). Spawning a process per tool call is the main cost and the main Windows fragility. — [Claude Code hooks](https://code.claude.com/docs/en/hooks); [Codex hooks](https://learn.chatgpt.com/docs/hooks)
- **Hook trust**: Codex requires users to review and trust non-managed hooks and to re-review them when they change, and managed hooks cannot be disabled. — [Codex hooks](https://learn.chatgpt.com/docs/hooks)
- **Testability / replay**: Invariant evaluates policies offline against recorded traces (`LocalPolicy`). — [invariant-ai PyPI](https://pypi.org/project/invariant-ai/). Claude Code's `prompt_id` correlates hook events with OTel. — [Claude Code hooks](https://code.claude.com/docs/en/hooks)
- **OTel**: the GenAI semconv is still in Development, and attribute names are still moving. — [OTel GenAI spans](https://opentelemetry.io/docs/specs/semconv/gen-ai/gen-ai-spans/index.md)

### Inferences
- **Sequential gates, parallel observers.** Run gating and mutating interceptors sequentially in a deterministic order (priority, then registration). Run observers concurrently after the event is committed to the log. This avoids the ambiguity of parallel `updatedInput`.
- **Most-restrictive-wins merge.** Combine decisions as deny > ask > allow > abstain, and treat abstain as "no opinion", never as approval.
- **Every mutation is an event.** If an interceptor rewrites input or output, record the original value, the new value and the interceptor ID in the step record. Unaudited mutation contradicts the transparency USP.
- **Fail closed by default for gates.** Exceptions or timeouts in gate or transform hooks become deny, with a recorded reason. Observers fail open but are logged. Make the failure policy a declared attribute, as Claude Code's `onFailure` does.
- **Event sourcing for replay.** The interceptor pipeline should be the *producer* of the append-only event log. On replay, Gavel substitutes recorded tool results and model responses at the `wrap_tool` / `wrap_model` layer, so the same pipeline drives both live runs and replay. The decisions are recorded, and on replay they can either be re-evaluated (to test a new policy against old traces, like Invariant `LocalPolicy` and AgentCore LOG_ONLY) or reused.
- **OTel as a sink, not the source of truth.** Emit `gen_ai` spans from an observer interceptor, but keep Gavel's own versioned event schema canonical, because the semconv is unstable.

### Gaps
- I found no published latency benchmarks for hook overhead in any harness.
- I found no primary source on event-sourced replay inside these harnesses (LangGraph checkpointers and Pydantic AI durable execution are the closest analogues, both unverified here).

---

## 6. Recommended minimal interceptor contract for Gavel

### Takeaway
Gavel needs a small, typed, in-process Python contract:
- About 8 hook points.
- One `Context`/payload shape per point.
- A closed set of decisions: `Continue`, `Deny`, `Ask`, `Modify`, `Substitute`, `Retry`.
- Wrap-style "around" interceptors for the tool and model calls, which is where snapshot, dry-run and verify live.
- Sequential, deterministic composition with most-restrictive-wins merging.
- Fail-closed gates.
- Every decision and mutation written to the event log.

Governance (policy, approvals, audit) then plugs in as ordinary interceptors plus a PDP interface.

### Cited Findings (design anchors from the sources above)
- The decision vocabulary to stay compatible with: Claude Code `allow|deny|ask|defer` + `updatedInput` + `additionalContext` + `continue:false` ([Claude Code hooks](https://code.claude.com/docs/en/hooks)), and Codex's subset ([Codex hooks](https://learn.chatgpt.com/docs/hooks)).
- Return-value control flow (None means proceed, an object means substitute) from ADK ([ADK callbacks](https://adk.dev/callbacks/)). Nested wrap and reverse after-order from LangChain ([LangChain](https://docs.langchain.com/oss/python/langchain/middleware/custom)) and Strands ([Strands](https://strandsagents.com/latest/documentation/docs/user-guide/concepts/agents/hooks/)).
- Blocking (not parallel) guardrails, to avoid side effects before a trip ([OpenAI guardrails](https://openai.github.io/openai-agents-python/guardrails/)). LOG_ONLY/ENFORCE shadow mode ([AgentCore tutorial](https://builder.aws.com/content/3MTGoeKOI26yMf1PLwfVw8cmSFc/day-16-enforce-ai-tool-permissions-with-amazon-bedrock-agentcore-policy)). MCP annotations treated as untrusted hints ([MCP spec](https://modelcontextprotocol.io/specification/2025-11-25/server/tools)).

### Inferences (concrete recommendations)

**Hook points (minimal set):**
1. `session_start` / `session_end`: load the policy bundle, pin config hashes into the log, and flush audit records.
2. `user_input`: gate or redact the prompt and add context. The fixed visible prompt means this is the only place where context gets injected, and every injection is logged.
3. `tools_list`: filter or annotate the tool catalogue once per session and on `list_changed`. This is where MCP hints are merged with the trusted local risk manifest (`read_only | mutating | destructive`, `idempotent`, `supports_dry_run`). It is equivalent to Gemini's BeforeToolSelection.
4. `wrap_model` (around): before the call it can modify the request or substitute a response (mock/replay). After the call it can redact, or Retry/Deny.
5. `tool_call` (gate, before): the main governance point. It returns Continue, Deny, Ask, Modify or Substitute.
6. `wrap_tool` (around, inside the gate): this is where the Windows safety loop lives as nested interceptors. The `outer`/`inner` labels mark nesting order:
   - `DryRunInterceptor` (outer): calls the tool's preview/WhatIf, then emits a `preview` event and can escalate to Ask with the diff.
   - `SnapshotInterceptor`: captures state before execution.
   - the actual MCP `tools/call`
   - `VerifyInterceptor` (inner, after): runs post-change checks. On failure it emits `verification_failed` and can trigger compensation or rollback.
   - `ReplayInterceptor` (outermost when replaying): returns the recorded result without calling MCP.
7. `tool_result` (after, reverse order): redact, validate against `outputSchema`, add context, or Retry.
8. `turn_end` / `stop`: completion checks, which can block the stop and keep the agent working, as Claude Code's Stop hook does.
9. Plus `error` (`on_tool_error` / `on_model_error`), which can substitute, Retry or Deny.

**Payload (one dataclass, event-specific fields):**
`InterceptContext{ event, run_id, step_id, parent_step_id, seq, timestamp, mode: live|replay|shadow, principal (user, host, elevation), tool: {server, name, args, risk, annotations, trusted_annotations}, model_request/response, history_handle (read-only view of the event log), snapshot_ref, preview, attrs (namespaced per-interceptor state) }`. The context is immutable. Interceptors return decisions rather than mutating the context in place, so every change can be diffed and logged.

**Decision types (closed union):**
- `Continue()`: abstain or allow.
- `Deny(reason, user_message?)`: return an MCP-style `isError` result to the model so it can self-correct, rather than crashing.
- `Ask(prompt, choices=[approve, edit, reject], timeout, default=deny)`: suspend on an approval port (CLI prompt now, governance service later). The run is resumable from the event log.
- `Modify(patch, reason)`: change args or output, recording the original.
- `Substitute(result, reason)`: skip execution and return a result (mocks, cache, replay).
- `Retry(after, max)`, `Halt(reason)`: stop the whole run (equivalent to `continue:false`).

**Composition rules:**
- Ordering is `(priority, registration order)`. Before and gate hooks run ascending, after hooks run descending, and wrap hooks nest.
- Gates are evaluated sequentially and the most restrictive result wins: Halt > Deny > Ask > Substitute > Modify > Continue.
- A Modify is applied before the next gate sees the call, so later policies judge the final arguments.
- Re-run the full gate chain after any Modify or Ask-edit. Without this, a human's edit could bypass policy.

**Failure policy:**
- Each interceptor declares `on_error: deny|continue` and `timeout`.
- Defaults: gate, transform and wrap fail closed (deny); observers fail open (logged).
- Timeouts are short (around 5 s for in-process gates) with an explicit override.

**Kinds:** `Gate`, `Transform`, `Wrap` and `Observer` are separate base classes. Observers receive committed events asynchronously, for example through an OTel exporter, a JSONL audit sink or a UI stream, and cannot affect control flow. This keeps the hot path fast and the semantics clear.

**Governance plug-in points:**
- `PolicyDecider` protocol (PDP): `decide(AuthzRequest{principal, action=server::tool, resource, context}) -> Decision`. It is wrapped by a stock `PolicyGate` interceptor with a mode of `enforce`, `shadow` or `off`. The first implementation is Python rules or YAML, with Cedar (cedarpy) or OPA (HTTP) adapters later.
- `ApprovalPort`: approvals over CLI or TUI, later Slack or web.
- `AuditSink`: an observer.

**External hook compatibility:** an optional `SubprocessHookAdapter` runs Claude/Codex-style JSON hook scripts and maps their output to Gavel decisions. On Windows it should use exec form with explicit `powershell.exe -NoProfile -File` or `python.exe`, UTF-8 pipes, and treat any non-JSON output or non-zero exit as Deny for gates. This avoids the documented Windows failure classes.

**Testability:**
- Interceptors are pure-ish functions of `(context) -> Decision`, so they can be unit-tested with fixture contexts.
- A `PipelineHarness` replays a recorded JSONL trace through a new interceptor set in `shadow` mode and diffs the decisions. This is policy regression testing, borrowed from Invariant's offline evaluation and AgentCore's LOG_ONLY.
- Ship an invariant test that no tool call reaches the MCP client without passing the gate chain. This is the "no bypass paths" guarantee that Codex and Claude Code explicitly do not give.

**Event log:** the pipeline appends `step.started`, `decision.made` (interceptor ID, decision, reason, latency), `input.modified`, `preview.generated`, `approval.requested/resolved`, `snapshot.taken`, `tool.executed`, `verification.passed/failed` and `step.completed`. This log is both the transparency record and the replay source. OTel GenAI spans are derived from it by an observer.

### Gaps
- None of the recommendations above has been validated against windows-admin-mcp's actual tool surface. In particular, which of its tools support a native preview/WhatIf is unknown, and that drives the DryRun interceptor's design.
- Approval resume semantics (in-process await versus persisted suspend and resume across process restarts) need a decision. LangGraph interrupts and Pydantic AI deferred tools are the reference designs, but they were not verified this session.
