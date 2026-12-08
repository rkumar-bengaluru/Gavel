# Core agent loop and tool-calling architecture of current coding-agent harnesses (as of Dec 2026)

Scope note: ~16 tool calls of research. Primary sources were fetched for pi (Zechner blog), mini-swe-agent (README, FAQ, `default.py`), Codex (OpenAI "Unrolling the Codex agent loop" post, `codex-rs` tree, app-server README), Claude Agent SDK (official agent-loop docs), OpenCode (tools docs, server API docs), Aider (edit-formats docs), smolagents (conceptual guide), and gptme (tools docs). Goose, Cline and Open Interpreter rest on search snippets and third-party summaries, which are weaker sources and are marked as such. Anything I could not source is listed under Gaps rather than stated as fact.

## Q1. How is the loop structured (while-loop, state machine, event bus, client/server split)?

### Takeaway
Every harness surveyed runs the same core loop: call the model, run any tool calls it requests, append the results, and repeat until the model replies with no tool call (or with an explicit "submit" or exit signal). The real differences sit around the loop. The mature products (Codex, OpenCode, Claude Code/Agent SDK, Goose) wrap it in a client/server or event-stream layer, while the minimal ones (pi, mini-swe-agent) keep it as a plain loop over a message list.

### Cited Findings
**Codex CLI (Rust, `codex-rs`)**
- A turn starts with user input and can contain many cycles of inference and tool calls. The model either requests a tool call, which the agent runs and feeds back, or it emits a final message, which ends the turn. — [OpenAI: Unrolling the Codex agent loop](https://openai.com/index/unrolling-the-codex-agent-loop/)
- Codex uses the Responses API. It deliberately does not use `previous_response_id`, so requests stay stateless and Zero Data Retention works; the full history is resent each time. — [OpenAI](https://openai.com/index/unrolling-the-codex-agent-loop/)
- On prompt caching, each new prompt has the previous prompt as an exact prefix, so "sampling the model is linear rather than quadratic" when the cache hits. Changing tools, the model, or the sandbox or approval settings mid-conversation is recorded by appending new messages rather than editing earlier ones, which keeps the cache intact. — [OpenAI](https://openai.com/index/unrolling-the-codex-agent-loop/)
- Compaction uses the Responses `/responses/compact` endpoint, which returns a `compaction` item. It triggers automatically once `auto_compact_limit` is exceeded. — [OpenAI](https://openai.com/index/unrolling-the-codex-agent-loop/)
- The `codex-rs` workspace now contains many crates. Among them are `core`, `protocol`, `exec`, `cli`, `apply-patch`, `execpolicy`, `linux-sandbox`, `bwrap`, `rmcp-client`, `codex-mcp`, `hooks`, and `code-mode*`. There is a whole app-server family (`app-server`, `app-server-protocol`, `app-server-transport`, `app-server-daemon`, `app-server-remote-client`) and multi-agent crates (`agent-roles`, `agent-graph-store`, `message-board`). — [github.com/openai/codex/tree/main/codex-rs](https://github.com/openai/codex/tree/main/codex-rs)
- The **app-server** speaks JSON-RPC over stdio and WebSocket. Its primitives are **Thread** (`thread/start|resume|fork|read|list|archive`), **Turn** (`turn/start`), and **Item** (`ThreadItem`, where "Live notifications and turn history return the same `ThreadItem`"). Notifications include `turn/completed`, `item/commandExecution/requestApproval`, and `thread/sample/textDelta`. `codex-tui` is a bundled in-process client, and the README also mentions Codex Desktop stdio sessions. — [codex-rs/app-server/README.md](https://github.com/openai/codex/blob/main/codex-rs/app-server/README.md)

**OpenCode**
- OpenCode exposes an HTTP API documented by an OpenAPI 3.1.0 spec covering "205 operations and 579 schemas". Route groups include Session, Agent, Provider, MCP, Permission, and Filesystem. — [opencode.ai/docs/server](https://opencode.ai/docs/server/)
- `POST /api/session/{sessionID}/prompt` returns once the message is **queued**. Clients then wait on `/api/experimental/session/{id}/wait` or `session.execution.*` events, which makes the loop asynchronous and server-side. — [opencode.ai/docs/server](https://opencode.ai/docs/server/)
- A client can host its own MCP server over a WebSocket (`GET /api/experimental/client-mcp`). — [opencode.ai/docs/server](https://opencode.ai/docs/server/)

**Claude Code / Claude Agent SDK**
- The documented loop has five steps. (1) The prompt arrives with the system prompt, tools, and history, and the SDK yields `SystemMessage(init)`. (2) Claude responds with text and/or tool calls, yielding one `AssistantMessage` per content block. (3) The SDK executes the tools and yields a `UserMessage` with the results. (4) This repeats "until it produces a response with no tool calls". (5) A `ResultMessage` reports final text, usage, cost, and session_id. — [Claude Agent SDK: How the agent loop works](https://code.claude.com/docs/en/agent-sdk/agent-loop)
- The SDK is "the same execution loop that powers Claude Code". The Python and TypeScript SDKs bundle a native Claude Code binary and drive it as a subprocess, so they are effectively a client around the CLI loop. — [same](https://code.claude.com/docs/en/agent-sdk/agent-loop)
- Termination is reported through `ResultMessage.subtype`, which is one of `success`, `error_max_turns`, `error_max_budget_usd`, `error_during_execution`, or `error_max_structured_output_retries`. `max_turns` and `max_budget_usd` default to no limit. — [same](https://code.claude.com/docs/en/agent-sdk/agent-loop)
- Hooks (`PreToolUse`, `PostToolUse`, `UserPromptSubmit`, `Stop`, `SubagentStart/Stop`, `PreCompact`) run in the host process and can short-circuit tool calls. Auto-compaction emits a `compact_boundary` system message. — [same](https://code.claude.com/docs/en/agent-sdk/agent-loop)

**pi (Mario Zechner)**
- pi is split into four packages. `pi-ai` is a unified LLM API over OpenAI Completions, OpenAI Responses, Anthropic Messages, and Google GenAI, with TypeBox tool schemas, streaming, and cross-provider context handoff. `pi-agent-core` holds the agent loop: tool execution, validation, and event streaming, plus an `Agent` class with state, subscriptions, and message queuing. `pi-tui` is a differential-rendering terminal UI that writes to native scrollback. `coding-agent` is the CLI. — [Zechner: What I learned building an opinionated and minimal coding agent](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/) (Nov 2025)
- The loop "runs until the model produces a response with no tool calls"; there is **no max-steps setting**. Queued user messages can be injected after each turn, and events are emitted for the UI. — [same](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/)

**mini-swe-agent**
- In `DefaultAgent.run()` in `src/minisweagent/agents/default.py`, the agent resets `messages`, renders the system and instance templates, then loops over `step()` until the last message has role `"exit"`. The trajectory is saved after every iteration. `step()` is just `self.execute_actions(self.query())`. — [default.py](https://raw.githubusercontent.com/SWE-agent/mini-swe-agent/main/src/minisweagent/agents/default.py)
- `query()` enforces the step, cost, and wall-time limits (`LimitsExceeded`, `TimeExceeded`). `FormatError`s are fed back to the model, and after `max_consecutive_format_errors` the run exits with `RepeatedFormatError`. Control flow uses exceptions (`InterruptAgentFlow` subclasses) carrying messages. — [default.py](https://raw.githubusercontent.com/SWE-agent/mini-swe-agent/main/src/minisweagent/agents/default.py)
- History is linear: "the trajectory and the prompt history are the same" message list. — [mini-swe-agent README](https://github.com/SWE-agent/mini-swe-agent)

**smolagents**
- Every agent is a `MultiStepAgent`, which is a ReAct loop. Each step calls `write_memory_to_messages()`, sends the messages to the `Model`, parses an action (a JSON blob for `ToolCallingAgent`, a code snippet for `CodeAgent`), executes it, logs an `ActionStep`, and runs `step_callbacks`. The system prompt is stored as a `SystemPromptStep` and the query as a `TaskStep`. With planning enabled, a `PlanningStep` periodically revises the plan. — [HF smolagents: How do multi-step agents work?](https://huggingface.co/docs/smolagents/conceptual_guides/react)

**Goose (third-party and secondary sources)**
- Goose is split into an interface (desktop or CLI) and an agent that "manages the interactive loop". The described flow is user input → agent → provider (streaming) → tool calls → extension manager → MCP extensions → results back to the provider. — [goose architecture docs](https://goose-docs.ai/docs/goose-architecture/) (seen via search snippet)
- Goose is moving toward an ACP-based architecture in which it can delegate to external ACP agents such as Claude Code or Codex. A GitHub discussion describes a "pluggable, configurable, resumable agent loop". — [goose discussion #9848](https://github.com/aaif-goose/goose/discussions/9848) (via search; rollout status unknown). The project appears to have moved to the Linux Foundation's AAIF: [aaif.io](https://aaif.io/?p=1789), [dev.to review](https://dev.to/pickuma/goose-cli-review-blocks-open-source-agent-after-the-linux-foundation-handoff-4ail).

**Open Interpreter (third-party sources)**
- An `OpenInterpreter` orchestrator plus an `Llm` handler over LiteLLM keep state in `interpreter.messages`, a list of dicts. A central `respond()` (in `respond.py`) loops LLM → `interpreter.computer.run(language, code, stream=True)` → output until the LLM signals completion or the user interrupts. Approval is required by default, and auto-run is opt-in. — [DeepWiki: open-interpreter](https://deepwiki.com/OpenInterpreter/open-interpreter) (auto-generated analysis, may lag the code)

### Inferences
- The loop itself is close to a solved pattern and the same everywhere: `while True: resp = model(messages, tools); if no tool calls: break; messages += results`. What differs is everything around it: (a) the transport/UI split (app-server JSON-RPC in Codex, an HTTP+OpenAPI server in OpenCode, a subprocess-wrapped CLI in the Claude SDK, in-process in pi and mini), (b) stop and limit handling, (c) compaction, and (d) permission gating.
- For a Python learning harness, the cleanest design to copy is mini-swe-agent's: a linear message list, `step = execute(query())`, and exceptions for control flow. Add pi's event emission if you later want a TUI.
- The Codex append-only rule (never edit earlier messages, so the cached prefix survives) is a cheap, high-value design rule to adopt from day one.

### Gaps
- Exact Rust module and function names for the Codex core loop (e.g. `codex-rs/core/src/codex.rs`, `run_turn`, the Submission/Event queue `Op`/`EventMsg` in `codex-rs/protocol`): from my training knowledge, not verified in this session. The `tui` crate was not visible in the truncated listing.
- OpenCode's internal loop file (training knowledge suggests `packages/opencode/src/session/prompt.ts` on the Vercel AI SDK `streamText`) was not verified. Neither was its event transport (SSE vs. log-follow); the docs page fetched does not name SSE. The `opencode serve` command and TUI-as-client were not covered by the page fetched.
- Claude Code's internal loop implementation is closed source. Only the documented behaviour above is citable.
- Cline: the `src/core/task/index.ts` fetch returned 404 (the file has likely moved), so its loop structure (`recursivelyMakeClineRequests`) is unverified.
- Aider's loop (`aider/coders/base_coder.py`, `run`/`send_message`, the reflection loop on lint/test failures) was not fetched.
- gptme's loop internals were not fetched.

## Q2. How are tools defined and called (native function calling vs. text/XML vs. code-as-action vs. bash-only)? Parallel? Streaming?

### Takeaway
The field has split four ways. Native JSON function calling is now the default for Codex, Claude, OpenCode, pi, Goose, and current Cline (which moved off XML). Text formats survive where model-agnosticism matters: Aider's edit formats, gptme's markdown codeblocks, mini-swe-agent's triple-backtick bash. Code-as-action is used by smolagents `CodeAgent` and Open Interpreter. Parallel execution is documented explicitly only by the Claude Agent SDK: read-only tools run concurrently and mutating tools run sequentially.

### Cited Findings
- **Claude Agent SDK, parallelism:** "Read-only tools (like `Read`, `Glob`, `Grep`, and MCP tools marked as read-only) can run concurrently. Tools that modify state (like `Edit`, `Write`, and `Bash`) run sequentially." Custom tools default to sequential unless they set `readOnlyHint`. — [Agent SDK agent loop](https://code.claude.com/docs/en/agent-sdk/agent-loop)
- **Claude Agent SDK, streaming:** `StreamEvent` carries raw API deltas (text and tool-input chunks) when `include_partial_messages` is enabled. Core tool schemas are sent on every request; MCP and other tools are deferred behind `ToolSearch` by default. — [same](https://code.claude.com/docs/en/agent-sdk/agent-loop)
- **Codex:** tools are sent in the `tools` field of a Responses API request. The tools named are the shell tool, `update_plan`, a Responses web-search tool, and user MCP tools. — [OpenAI](https://openai.com/index/unrolling-the-codex-agent-loop/)
- **Codex `apply_patch`:** third-party reimplementations describe it as a **custom/freeform tool** whose input must match a **Lark grammar** for the `*** Begin Patch` … `*** End Patch` envelope. When grammar tools are unavailable, ports fall back to a JSON function tool with an `input` string. — [pkg.go.dev/github.com/fgn/applypatch](https://pkg.go.dev/github.com/fgn/applypatch); [pi-apply-patch](https://pi.dev/packages/@d3ara1n/pi-apply-patch?name=Free); [OpenClaw apply-patch docs](https://docs.openclaw.ai/tools/apply-patch). No official OpenAI page was found in search, so the grammar should be verified against `codex-rs/apply-patch`.
- **pi:** tool schemas are written with TypeBox and validated in `pi-agent-core`. Native tool calling is used across all four provider APIs. — [Zechner](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/)
- **mini-swe-agent:** "Actions are parsed from triple-backtick blocks (rather than assuming a function calling/tool calling format)", and the agent "doesn't even use the tool-calling interface of the LMs". — [mini-swe-agent FAQ](https://mini-swe-agent.com/latest/faq/). In v2, `DefaultAgent` reads actions from `message["extra"]["actions"]` and parsing is moved into the model class. `outputs = [self.env.execute(action) for action in ...actions]` shows that multiple actions per message are run sequentially. — [default.py](https://raw.githubusercontent.com/SWE-agent/mini-swe-agent/main/src/minisweagent/agents/default.py)
- **mini-swe-agent, execution:** every action is an independent `subprocess.run`, with no persistent shell. Three reasons are given: it is not obvious when a command has terminated, a bad command can kill the session, and interrupts corrupt later output. The workaround is to prefix actions with `cd` or `export`. Sandboxing works by swapping in `docker exec`. — [FAQ](https://mini-swe-agent.com/latest/faq/); [README](https://github.com/SWE-agent/mini-swe-agent)
- **smolagents:** `CodeAgent` emits its tool calls as Python code snippets, while `ToolCallingAgent` emits JSON. JSON is suggested for cases such as web browsing, where each interaction requires waiting. — [smolagents conceptual guide](https://huggingface.co/docs/smolagents/conceptual_guides/react)
- **gptme:** the default is **markdown codeblocks**, where the language tag selects the tool and the block body is routed to `ToolSpec.execute(code, args, kwargs)`. Python goes through IPython `run_cell()` and shell through a **stateful** bash via `subprocess.Popen`. `xml` is a second text format. In both text formats no JSON schemas are sent. A native `"tool"` format converts `ToolSpec` params to JSON Schema for the OpenAI and Anthropic APIs; the docs say this trades "context-rot resilience" for provider-side routing. — [gptme tools docs](https://gptme.org/docs/tools.html)
- **Cline:** v3.35 replaced XML-in-text tool calls with native tool calling (JSON schemas), enabled by default for Claude 4+, Gemini 2.5, Grok 4, Grok Code, and GPT-5. The older XML names (`read_file`, `replace_in_file`, `execute_command`, `attempt_completion`) are legacy; the current runtime uses names such as `read_files`, `apply_patch`, `bash`, and `submit_and_exit`. — [Cline v3.35 blog](https://cline.bot/blog/cline-v3-35); [Cline all tools reference](https://docs.cline.bot/tools-reference/all-cline-tools) (via search summary)
- **Open Interpreter:** the original README described "a function-calling language model with an `exec()` function" that takes a language and code. The current code streams execution via `computer.run(language, code, stream=True)`. — [DeepWiki](https://deepwiki.com/OpenInterpreter/open-interpreter) (secondary)
- **Goose:** tools come only from **MCP extensions**. The built-in "Developer" extension supplies `shell` and `text_editor` and is on by default. — [goose Developer extension docs](https://goose-docs.ai/docs/mcp/developer-mcp) (via search)
- **OpenCode:** an `execute` tool runs JavaScript in "Code Mode" to call and combine other tools, which is a code-as-action layer on top of native calls. Codex has analogous `code-mode*` crates. — [OpenCode tools](https://opencode.ai/docs/tools/); [codex-rs tree](https://github.com/openai/codex/tree/main/codex-rs)

### Inferences
- The convergence is clear. Frontier products use native function calling, but several (OpenCode `execute`, Codex `code-mode`, Claude `ToolSearch`) now add a layer that either lets the model compose tools in code or defers schemas, in order to save context.
- Text-parsed actions (mini, gptme, older Aider and Cline) remain the most portable option across arbitrary or local models. This is a deliberate choice, not technical debt.
- For a learning harness, native tool calling is the easiest to get right. Parallel execution of read-only tools is a small, well-bounded optimisation, and Claude's read-only-concurrent / mutating-sequential rule is a good template.

### Gaps
- Whether Codex and OpenCode run parallel tool calls concurrently was not found. The Codex post does not discuss it.
- Aider's mechanism (it does not use function calling for edits; it parses fenced edit blocks from text) is from training knowledge and was not re-verified beyond the edit-formats page.

## Q3. Minimal built-in tool sets and file-editing strategies

### Takeaway
The near-universal core is read / write / edit (exact-string replace) / bash, with grep, glob, and ls as optional extras. Edit strategy splits between **exact old→new string replacement** (Claude, pi, OpenCode `edit`, Goose `text_editor`), **Codex-style `apply_patch` envelopes** (Codex, OpenCode `patch` for GPT models, current Cline), **search/replace blocks in text** (Aider `diff`, legacy Cline), and **whole-file rewrite** (Aider `whole`, every harness's `write`).

### Cited Findings
| Harness | Built-in tools (as documented) | Edit mechanism |
|---|---|---|
| Claude Agent SDK / Claude Code | `Read`, `Edit`, `Write`, `Glob`, `Grep`, `Bash`, `WebSearch`, `WebFetch`, `ToolSearch`, `Agent`, `Skill`, `AskUserQuestion`, `TaskCreate`, `TaskUpdate` — [docs](https://code.claude.com/docs/en/agent-sdk/agent-loop) | `Edit` (string replace) / `Write`; edit internals not in this page |
| pi | `read`, `write`, `edit`, `bash` on by default; `grep`, `find`, `ls` read-only and off by default; no web tools — [Zechner](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/) | `edit`: `oldText` must match exactly, including whitespace, replaced by `newText`; `write` for new files or full rewrites |
| OpenCode | `read` (also lists directories, supports offset/limit, images, PDF), `glob`, `grep`, `edit`, `write`, `patch`, `shell`, `webfetch`, `websearch`, `question`, `skill`, `subagent`, `execute` (Code Mode), worktree/session/browser utilities — [opencode tools](https://opencode.ai/docs/tools/) | `edit`: `oldString` must match **exactly once** unless `replaceAll`; may auto-format. `patch` (multi-file add/update/move/delete) is exposed **for supported GPT models; others get edit+write** |
| Codex | shell, `update_plan`, web search, MCP tools — [OpenAI](https://openai.com/index/unrolling-the-codex-agent-loop/); `apply-patch` crate — [tree](https://github.com/openai/codex/tree/main/codex-rs) | `apply_patch` freeform grammar envelope (third-party sources above) |
| mini-swe-agent | bash only — [README](https://github.com/SWE-agent/mini-swe-agent) | whatever bash does (sed, heredoc, python) |
| Aider | n/a (not a tool-calling agent) | `whole`; `diff` (search/replace blocks); `diff-fenced` (path inside the fence, used for Gemini); `udiff` (simplified unified diff, used for GPT-4 Turbo to cut "lazy coding"); `editor-diff` / `editor-whole` for architect mode — [aider edit formats](https://aider.chat/docs/more/edit-formats.html) |
| gptme | Read, Save, Patch, Morph, Hashline Edit, Patch many, Python, Shell, Browser, Tmux, Subagent, Todo, Complete, MCP, and more — [gptme tools](https://gptme.org/docs/tools.html) | Patch / Patch many ("atomically"); the patch syntax was not described on the page fetched |
| Goose | Developer extension: `shell`, `text_editor` (read/write/edit; rated high risk) — [goose docs](https://goose-docs.ai/docs/mcp/developer-mcp) | `text_editor` |
| Cline (current) | `read_files`, `apply_patch`, `bash`, `submit_and_exit`, … — [Cline tools](https://docs.cline.bot/tools-reference/all-cline-tools) | `apply_patch` now; legacy `replace_in_file` used SEARCH/REPLACE blocks — [Cline blog: improving diff edits](https://cline.bot/blog/improving-diff-edits-by-10) |

- Aider's architect mode: an architect model "resolves the coding task and provides plain text instructions", and an editor model with a simpler prompt turns them into syntactically valid diff or whole edits. — [aider edit formats](https://aider.chat/docs/more/edit-formats.html)

### Inferences
- The minimal viable tool set is `read`, `write`, `edit` (exact unique-match replace), and `bash`. Both pi and Claude converge on this core, and mini-swe-agent shows that `bash` alone is enough for SWE-bench-class work.
- Adopt OpenCode's "must match exactly once" rule, returning an error otherwise. It is the key safety property of string-replace editing.
- Match edit format to model family. OpenCode gives `patch` only to GPT models, and Aider picks diff-fenced for Gemini and udiff for GPT-4 Turbo. Models are trained on specific formats.

### Gaps
- Claude Code `Edit` semantics (uniqueness requirement, `replace_all`) are not on the page fetched here; they are widely known but not cited.
- No benchmark comparing edit formats across harnesses was fetched; the Aider leaderboards are the likely source.

## Q4. Subagents / multi-agent, planning/todo tools, stop conditions

### Takeaway
Subagents are first-class in Claude (`Agent` tool), OpenCode (`subagent`), gptme (`Subagent`), smolagents (managed agents), and increasingly Codex (agent-roles and message-board crates). Minimalists reject them: pi uses bash self-invocation, and mini-swe-agent has none. Planning ranges from tools (`update_plan` in Codex, `TaskCreate/TaskUpdate` in Claude, `Todo` in gptme, `PlanningStep` in smolagents) to plain files (pi's TODO.md / PLAN.md). The stop condition is almost always "no tool calls in the response", with optional turn, budget, or time caps. The bash-only and code-action agents need an explicit submit or final_answer signal.

### Cited Findings
- **Claude:** the `Agent` tool spawns subagents. "A subagent returns only its final response, so your main agent's context grows by a summary." The budget cap covers subagent spend. Task tracking uses `TaskCreate` / `TaskUpdate`, and a `plan` permission mode exists. — [Agent SDK agent loop](https://code.claude.com/docs/en/agent-sdk/agent-loop)
- **Codex:** has the `update_plan` tool. — [OpenAI](https://openai.com/index/unrolling-the-codex-agent-loop/). It also has the `agent-roles`, `agent-graph-store`, `agent-message-board-*`, and `message-board-mcp` crates. — [codex-rs tree](https://github.com/openai/codex/tree/main/codex-rs) (inferred from crate names; behaviour not verified)
- **OpenCode:** `subagent` "starts a background child session with a configured subagent". — [opencode tools](https://opencode.ai/docs/tools/)
- **pi:** has no subagent tool and spawns itself via bash when needed (e.g. for review). The author calls mid-session context-gathering subagents a sign of poor planning and parallel subagents an anti-pattern. There is no built-in todo or plan mode; TODO.md / PLAN.md files are used instead, which the author says gives better visibility than Claude Code's plan mode. — [Zechner](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/)
- **gptme:** includes `Subagent`, `Todo`, `Complete`, `Tmux`, and `Lessons` tools. — [gptme tools](https://gptme.org/docs/tools.html)
- **smolagents:** optional periodic planning via `PlanningStep`. — [smolagents guide](https://huggingface.co/docs/smolagents/conceptual_guides/react)
- **Stop conditions:**
  - Claude stops on no tool calls, or on `max_turns` / `max_budget_usd`. — [docs](https://code.claude.com/docs/en/agent-sdk/agent-loop)
  - Codex stops when the model "produces a message for the user". — [OpenAI](https://openai.com/index/unrolling-the-codex-agent-loop/)
  - pi stops on no tool calls, with no step limit. — [Zechner](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/)
  - mini-swe-agent stops on an `exit`-role message, the step, cost, or wall-time limit, or repeated format errors. — [default.py](https://raw.githubusercontent.com/SWE-agent/mini-swe-agent/main/src/minisweagent/agents/default.py)
  - Current Cline stops on `submit_and_exit`, formerly `attempt_completion`. — [Cline tools](https://docs.cline.bot/tools-reference/all-cline-tools)

### Inferences
- A learning harness needs two stop signals: no tool call, and a hard step/cost cap. An explicit "submit" tool is only needed when the model cannot simply stop talking (text-action and bash-only loops).
- For subagents, the simplest correct design (as in Claude and pi) is to run a fresh loop with its own message list and return only the final text to the parent.

### Gaps
- The exact mini-swe-agent submit sentinel (training knowledge: the command `echo COMPLETE_TASK_AND_SUBMIT_FINAL_OUTPUT`) lives in the environment/config, not in `default.py`, and was not verified.
- smolagents `final_answer` tool and managed-agents details were not on the page fetched.
- Aider has no subagents; it uses architect/editor two-model mode instead (cited above), with no further multi-agent features found.

## Q5. What does a minimal viable harness look like (line counts, design lessons)?

### Takeaway
The minimal reference points are mini-swe-agent (an agent class of about 100–150 lines, bash-only, linear history, over 74% on SWE-bench Verified per its README) and pi (system prompt plus tool definitions under 1,000 tokens, four tools, no MCP, no subagents, YOLO by default). Both argue that frontier models are already trained to be coding agents, so the harness should be small, observable, and stay out of the way.

### Cited Findings
- mini-swe-agent's agent class is "Just some 100 lines of python". The fetched `default.py` is about 150 lines including the docstring and config. The rest of the system is `environments/local.py`, `models/litellm_model.py`, and `run/hello_world.py`. — [README](https://github.com/SWE-agent/mini-swe-agent); [default.py](https://raw.githubusercontent.com/SWE-agent/mini-swe-agent/main/src/minisweagent/agents/default.py)
- mini-swe-agent "Scores >74% on the SWE-bench verified benchmark" (README claim, model unspecified on the page). It also references a bash-only SWE-bench leaderboard for comparing LMs. — [README](https://github.com/SWE-agent/mini-swe-agent)
- pi: "pi's system prompt and tool definitions together come in below 1000 tokens." By comparison, the Playwright MCP server adds about 13.7k tokens and the Chrome DevTools MCP server about 18k. — [Zechner](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/)
- pi's design lessons, from the author:
  - keep the prompt and tool set minimal, because frontier models are trained for coding-agent work;
  - control context explicitly, with no invisible injection;
  - keep sessions, plans, and subagent output observable;
  - prefer CLI tools with READMEs over MCP (or wrap MCP with `mcporter`);
  - safeguards are "mostly security theater", so run in a container instead. — [Zechner](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/)
- mini-swe-agent's design lessons:
  - the trajectory equals the prompt, which makes debugging and fine-tuning data trivial;
  - stateless subprocess execution is more robust than a persistent shell;
  - no tool-calling API means any model works. — [FAQ](https://mini-swe-agent.com/latest/faq/); [README](https://github.com/SWE-agent/mini-swe-agent)
- Codex's lesson for minimal harnesses is to keep the prompt prefix stable and append-only so the prompt cache stays effective. — [OpenAI](https://openai.com/index/unrolling-the-codex-agent-loop/)
- The Claude docs warn about context cost: every tool definition consumes context, and large tool outputs consume "thousands of tokens in a single turn". Subagents and deferred tool schemas are the documented mitigations. — [Agent SDK](https://code.claude.com/docs/en/agent-sdk/agent-loop)

### Inferences
Suggested skeleton for a learning Python harness (synthesised from the above):
1. A `messages` list.
2. `while True: resp = llm(messages, tools)`. Append `resp`. If there are no tool calls, return. Otherwise run each call (concurrently only for read-only tools), append the results, and check the step/cost caps.
3. Tools: `read(path, offset, limit)`, `write(path, content)`, `edit(path, old, new)` with exact unique-match replacement, and `bash(cmd, timeout)` run as a stateless subprocess.
4. Emit events (a callback or generator) for UI and logging, as pi and the Claude SDK do.
5. Save the trajectory as JSON every step, as mini-swe-agent does.
6. Treat compaction, subagents, MCP, and permissions as later layers.

Realistically this is about 150–300 lines of Python using a provider SDK or LiteLLM.

### Gaps
- "nanocode"-style ~200-line agents: I found no primary source in this session. Exact repo names and line counts are unverified and should not be quoted.
- pi's actual source line counts (e.g. the size of `pi-agent-core`) are not given in the blog.
- No independent verification of the mini-swe-agent ">74%" claim, nor the model it was achieved with, was fetched.
