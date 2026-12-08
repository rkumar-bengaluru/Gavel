# Context Management, Memory and Session Handling in Agent Harnesses (as of Dec 2026)

Scope: Codex CLI, OpenCode, Claude Code, Aider, Goose, gptme, Cline/Roo Code, smolagents, pi, mini-swe-agent. Written for a solo developer building a Python harness. Each item gives the source date where known. Items labelled "older" may be out of date.

## 1. Compaction/summarization, tool-output truncation, prompt caching

### Takeaway
Every mature harness now auto-compacts at a threshold. The usual pattern is an LLM-written summary, plus recent user messages or recently touched files, plus instruction files re-read from disk. The trigger is roughly 80-90% of the window, or a fixed token cap well below the advertised window: Claude Code now compacts 1M-window models near 400K by default. The minimal harnesses (pi, mini-swe-agent) skip compaction entirely and rely on short sessions. Anthropic's API now offers server-side primitives (tool-result clearing, thinking clearing, compaction) that a small harness can use instead of building its own.

### Cited Findings
**Claude Code (current docs, Dec 2026)**
- With no window set, Claude Code compacts at the model's context limit. The exceptions are 4.6 models without extended context (200K) and current native-1M models (Fable, Sonnet 5+, Haiku 5.5, Opus 4.7+), where the `auto` window is 400K. Compaction actually runs at about 367K tokens on `auto`, or about 967K if set to 1M. Anthropic's stated reason is that "later requests are smaller when compaction runs sooner, so long sessions use fewer tokens." — [Claude Code model-config](https://code.claude.com/docs/en/model-config)
- The window can be set with `/autocompact 500k`, the `--autocompact` flag, the `autoCompactWindow` setting, or the `CLAUDE_CODE_AUTO_COMPACT_WINDOW` env var. The minimum is 100K. An `idleCompaction` setting also compacts idle conversations. If a request carries more than ~180K tokens of system prompt, tools and instruction files, the window is raised, "because a smaller window can refill right after each compaction." — [Claude Code model-config](https://code.claude.com/docs/en/model-config)
- What survives compaction:
  - Still applied or re-injected from disk: the system prompt, project-root CLAUDE.md and unscoped rules, auto memory, skill descriptions, a fresh git status, and the plan-mode plan.
  - Re-read files: up to 5 recently modified files Claude read or edited. A file over 5,000 tokens comes back only as a path reference.
  - Skill bodies: re-injected, capped at 5,000 tokens each and 25,000 total, oldest dropped first.
  - Reload on demand: path-scoped rules and nested CLAUDE.md files. Content injected earlier by hooks is summarized away.
  - A SessionStart hook with matcher `compact` can re-inject custom context.
  - Source: [Claude Code context-window](https://code.claude.com/docs/en/context-window)
- Worked example in the docs: 22,225 tokens before `/compact` and 17,095 after. Most of what remains is reloaded startup content plus a 1,725-token summary. — [Claude Code context-window](https://code.claude.com/docs/en/context-window)
- Partial compaction is possible. `/rewind` offers "Summarize from here" and "Summarize up to here", and `/compact <focus>` steers the summary. — [Claude Code checkpointing](https://code.claude.com/docs/en/checkpointing)
- Prompt caching is automatic. It can be disabled with `DISABLE_PROMPT_CACHING` or per-tier variables, and cache TTL can be set separately for the main conversation and for subagents. — [Claude Code model-config](https://code.claude.com/docs/en/model-config)

**Anthropic API primitives (usable by any harness)**
- `clear_tool_uses_20250919` defaults: trigger at 100K input tokens, keep the last 3 tool uses. It also takes `clear_at_least`, `exclude_tools` and `clear_tool_inputs`. Cleared results are replaced with a placeholder. Beta header: `context-management-2025-06-27`. Edits run server-side, and the client keeps the full history. — [Anthropic context editing docs](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- `clear_thinking_20251015` clears old thinking blocks. `compact_20260112` is server-side compaction and is "recommended for most long-running conversations". The client-side SDK `compaction_control` (default threshold 100K) is deprecated, and removed in Python SDK v1.0. — [Anthropic context editing docs](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- Caching interaction: clearing tool results invalidates the cached prefix, so set `clear_at_least` large enough that each clear is worth the cache-write cost. Pairing with the `memory_20250818` tool makes Claude get a warning to save notes before results are cleared. — [Anthropic context editing docs](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- Anthropic calls tool-result clearing "one of the safest lightest touch forms of compaction". In Claude Code, compaction keeps the summary plus the 5 most recently accessed files. (Sep 29, 2025) — [Anthropic, Effective context engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)

**Codex CLI (third-party analysis, Mar 2026; not verified against official docs)**
- The effective trigger is `min(model_auto_compact_token_limit, 90% of context_window)`, enforced since v0.100.0. Values above the cap are silently ignored. Compaction can run before a turn or mid-turn at a tool-loop boundary; in the mid-turn case the pending request is replayed afterward. — [Vaughan, Codex CLI compaction architecture](https://codex.danielvaughan.com/2026/03/31/codex-cli-context-compaction-architecture/)
- With OpenAI models, Codex calls `POST /v1/responses/compact`, which returns an encrypted opaque blob. With other providers, it runs a local summarization prompt and stores the result as a `_summary` message. `compact_prompt` applies only on the local path. — [same](https://codex.danielvaughan.com/2026/03/31/codex-cli-context-compaction-architecture/)
- What survives: one summary plus up to 20,000 tokens of recent *user* messages. Assistant turns, tool results and file contents are dropped. `tool_output_token_limit` caps each tool output. — [same](https://codex.danielvaughan.com/2026/03/31/codex-cli-context-compaction-architecture/)
- The same blog says Codex caps GPT-5.6's 1M window at an effective 272K. I did not open this article; the claim comes from its title. — [Vaughan, Jul 2026](https://codex.danielvaughan.com/2026/07/20/context-window-gap-codex-cli-gpt56-advertised-vs-effective-budget-compaction-strategy/)
- A community report says task state is not recovered after automatic compaction. — [OpenAI community forum](https://community.openai.com/t/automatic-compaction-does-not-trigger-task-state-recovery/1386896)

**OpenCode (config docs, current)**
- The `compaction` config has `auto`, `keep.tokens` (15000 in the example), and `buffer` ("15%" in the example), the share of the window kept free before auto-compaction. Local summaries are the default. Native provider compaction is opt-in with `"type": "native"`. — [OpenCode config](https://opencode.ai/docs/config/)
- The `tool_output` config has `max_lines` (2000 in the example) and `max_bytes` (51200 in the example). The `snapshots` flag enables or disables the filesystem snapshots behind undo and revert. — [OpenCode config](https://opencode.ai/docs/config/)

**Goose**
- Auto-compaction triggers at `min(GOOSE_AUTO_COMPACT_THRESHOLD × window, GOOSE_AUTO_COMPACT_TOKEN_LIMIT)`. The default is 80% or 225,000 tokens, whichever comes first, and a threshold of 0.0 disables it. The CLI strategies (`GOOSE_CONTEXT_STRATEGY`) are summarize, truncate (drop oldest), clear and prompt. Desktop uses summarize only. — [Goose smart context management docs](https://goose-docs.ai/docs/guides/sessions/smart-context-management)
- A third-party code walkthrough describes progressive pruning of tool responses before summarization. Unverified. — [instagit](https://instagit.com/block/goose/goose-context-revision-token-cost-optimization.md)

**Aider**
- `--max-chat-history-tokens` is a soft limit; once it is exceeded, the *weak model* summarizes older history. Prompt caching is off by default (`--cache-prompts`). `--cache-keepalive-pings N` pings every 5 minutes to keep the cache warm. `--restore-chat-history` is off by default. — [Aider options](https://aider.chat/docs/config/options.html)

**Cline / Roo Code**
- Cline Auto Compact summarizes near the window limit. With Focus Chain enabled, the todo list persists across summarizations. It is model-dependent: unsupported models fall back to rule-based truncation. The `new_task` tool or `/newtask` command does a handoff instead, starting a fresh task preloaded with context that the user approves. — [Cline auto-compact docs](https://docs.cline.bot/features/auto-compact); [Cline new_task blog](https://cline.bot/blog/unlocking-persistent-memory-how-clines-new_task-tool-eliminates-context-window-limitations)

**gptme**
- gptme has a pluggable context-compression system with an `autocompact` tool and a 3-phase default strategy. A `summarize` mode writes RESUME.md and restarts from it. — [gptme context compression docs](https://gptme.org/docs/_sources/context-compression.rst)
- A gptme-based agent's developer blog reports about 30% token reduction from extractive compression. It also keeps a master index so truncated tool output can be recovered. Informal. — [Bob blog, extractive summarization](https://timetobuildbob.github.io/blog/context-compression-phase-3-extractive-summarization); [master context](https://timetobuildbob.github.io/blog/master-context-architecture-preserving-full-context)

**smolagents**
- Memory is a list of steps (`agent.memory.steps`) that can be inspected or edited, and `agent.replay()` reprints the last run. Step callbacks can prune old steps. — [smolagents memory tutorial](https://huggingface.co/docs/smolagents/tutorials/memory)
- A third-party post says the full memory is replayed every step, so cost grows O(n²) over a run, and that `summary_mode` applies only to planning. Secondary source. — [DEV post](https://dev.to/wartzarbee/smolagents-replays-its-whole-memory-every-step-the-on2-token-bill-nobody-mentions-5ea3)

**Minimal harnesses**
- mini-swe-agent has a "completely linear history": every step appends to the messages, so the trajectory equals the model input. No compaction is described. — [mini-swe-agent README](https://github.com/SWE-agent/mini-swe-agent)
- pi (Nov 30, 2025, *older*): the system prompt plus tool definitions are under 1000 tokens. `read` defaults to 2000 lines, with offset/limit. Compaction was not implemented (issue #92), and the author ran "hundreds of exchanges" without needing it. — [Zechner, pi post](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/); [pi issue #92](https://github.com/earendil-works/pi/issues/92)

### Inferences
- A de-facto standard recipe has emerged. Trigger at a fixed token budget, not at 95% of the window. Write a structured summary. Keep recent user messages or recent files verbatim. Re-read instruction files from disk instead of trusting the summary. The variation between harnesses is mainly in what is kept verbatim: Codex keeps user messages, Claude Code keeps files and skills, OpenCode keeps a token budget of recent context.
- Claude Code's move to 400K on 1M models, and Codex's reported 272K cap, both suggest vendors find that filling a 1M window is neither cost-effective nor quality-preserving.
- For a Python harness on the Anthropic API, server-side `clear_tool_uses` plus `compact_20260112` delivers most of the benefit with little code. The main design knob is cache invalidation, managed through `clear_at_least`.

### Gaps
- Official OpenAI docs for Codex's `model_auto_compact_token_limit` default and `tool_output_token_limit` default were not retrieved. Third-party sources conflict: one says ~80% of the window, another says 180K-244K depending on model.
- OpenCode's actual defaults were not confirmed; the docs show only example values. Its "prune" behavior for old tool outputs, known from older versions, was not confirmed in current docs.
- Claude Code's per-tool output truncation limits (Bash/MCP output caps) were not retrieved this session.
- No hard data was found on cache hit rates per harness.

## 2. Codebase context: repo map vs grep/glob-on-demand vs embeddings/RAG

### Takeaway
Agentic search on demand (grep/glob/read) is the dominant approach in the leading CLIs: Claude Code, Cline, pi and Codex. Anthropic and Cline argue explicitly against pre-built embedding indexes, citing staleness, broken chunking and security. Aider's ranked repo map is a cheap static middle ground. Roo Code and Kilo Code keep optional Tree-sitter + embedding + Qdrant indexing. The trade-off is that on-demand search costs more tokens and latency per task.

### Cited Findings
- Anthropic describes "just-in-time" context: the agent keeps lightweight identifiers (paths, queries) and loads data with tools. Claude Code uses glob and grep, "bypassing the issues of stale indexing and complex syntax trees". CLAUDE.md is loaded up front, so the approach is a hybrid. The stated trade-off is that runtime exploration is slower than retrieving precomputed data. (Sep 2025) — [Anthropic, Effective context engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- Cline does not index. Its reasons: chunking separates calls from definitions, indexes go stale on every merge, and embeddings are a second copy of IP that enlarges the attack surface. Cline instead reads files and follows imports like a developer. It concedes that RAG saves tokens, which matters for cheaper products. (May 27, 2025, *older*) — [Cline blog](https://cline.bot/blog/why-cline-doesnt-index-your-codebase-and-why-thats-a-good-thing)
- Aider's repo map:
  - Graph ranking: files are nodes and dependencies are edges, and the most-referenced symbols rank highest.
  - Contents: files with key symbols, signatures and critical definition lines.
  - Budget: `--map-tokens` defaults to 1k, and the map can grow well beyond that when no files are in the chat.
  - Source: [Aider repo map docs](https://aider.chat/docs/repomap.html)
- `--map-refresh` accepts auto, always, files or manual (default auto). `--map-multiplier-no-files` defaults to 2. — [Aider options](https://aider.chat/docs/config/options.html)
- Roo Code's codebase indexing parses code with Tree-sitter into functions and classes, embeds each block, and stores vectors in Qdrant (local Docker or Qdrant Cloud). It exposes a `codebase_search` tool with a score threshold and a result limit. Some docs label it experimental, and it needs an external embedding provider plus Qdrant. — [Roo Code codebase indexing docs](https://docs.roocode.com/features/codebase-indexing)
- pi ships only read/bash/edit/write by default; grep, find and ls are optional. It prefers CLI tools with READMEs that the agent reads on demand ("progressive disclosure") over MCP. Playwright MCP is about 13.7k tokens and Chrome DevTools MCP about 18k, i.e. 7-9% of the window before any work. (Nov 2025) — [Zechner, pi post](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/)

### Inferences
- Grep-first is winning for solo, local and CLI use. Frontier models are good at iterative search, the approach has no infrastructure cost, it never goes stale, and it needs no privacy story. Embeddings survive mainly in IDE products and for very large or unfamiliar monorepos.
- A small Python harness should start with ripgrep/glob/read tools with line ranges. An optional Aider-style symbol map (Tree-sitter tags plus PageRank, roughly 1k tokens) is a cheap "orientation" layer and is easy to A/B test against no-map.

### Gaps
- Aider's use of tree-sitter and personalized PageRank is documented in its Oct 2023 blog post ([aider.chat/2023/10/22/repomap.html](https://aider.chat/2023/10/22/repomap.html)). I did not re-fetch it this session; the current docs page only says "graph ranking algorithm".
- No rigorous head-to-head benchmark (grep vs RAG vs repo map) on tokens, latency and success was found. Claims on all sides are vendor arguments.
- Cursor and Copilot-style indexing were out of scope.

## 3. Persistent memory/instructions files, session resume/fork, checkpoints/undo

### Takeaway
AGENTS.md has become the cross-tool instructions standard: Codex natively, OpenCode, pi, and Claude Code as an alternative to CLAUDE.md. Files are loaded hierarchically from global, to repo root, to cwd, with nearer files overriding. Agent-written memory (Claude Code auto memory, the Anthropic memory tool, Cline's memory bank) sits on top. File checkpoints are tracked per turn by Claude Code and through snapshots by OpenCode. Changes made via bash are generally *not* tracked, so git remains the real safety net.

### Cited Findings
- Codex AGENTS.md:
  - Global: `~/.codex`, where `AGENTS.override.md` wins over `AGENTS.md`.
  - Project: walks from the git root down to cwd, at most one file per directory, with `project_doc_fallback_filenames` as optional extra names.
  - Files are concatenated root to cwd, so closer files override.
  - `project_doc_max_bytes` defaults to 32 KiB; after that, files stop being added.
  - Source: [Codex AGENTS.md docs](https://learn.chatgpt.com/docs/agent-configuration/agents-md)
- Claude Code memory:
  - CLAUDE.md scopes, in load order: managed policy, user, project (`./CLAUDE.md` or `.claude/CLAUDE.md`), and `CLAUDE.local.md`. Files above cwd load at launch; files in subdirectories load on demand.
  - `@path` imports go up to 4 hops deep. `.claude/rules/*.md` can carry `paths:` frontmatter and load only when matching files are touched.
  - The docs recommend "under 200 lines per CLAUDE.md". Auto memory loads the first 200 lines or 25KB of `MEMORY.md`.
  - Source: [Claude Code memory docs](https://code.claude.com/docs/en/memory)
- Project-root CLAUDE.md is re-read from disk after `/compact`. Instructions given only in conversation are lost. — [Claude Code memory docs](https://code.claude.com/docs/en/memory)
- Claude Code checkpoints:
  - Every user prompt creates a checkpoint, with snapshots kept for the 100 most recent and swept after about 30 days (`cleanupPeriodDays`).
  - `/rewind` restores code, conversation, or both.
  - Not tracked: files changed only by Bash, most subagent edits, and symlinked or hard-linked files.
  - Branching uses `/branch` or `claude --continue --fork-session`.
  - Source: [Claude Code checkpointing](https://code.claude.com/docs/en/checkpointing)
- Anthropic's API memory tool (`memory_20250818`) is file-based and launched with Sonnet 4.5. Anthropic's examples of structured note-taking include NOTES.md, todo lists and the Pokémon agent tracking progress over thousands of steps. — [Anthropic, Effective context engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents); [context editing docs](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- OpenCode loads extra `instructions` (files, globs or URLs) alongside discovered AGENTS.md files, and has `snapshots` for undo and revert. — [OpenCode config](https://opencode.ai/docs/config/)
- Codex reportedly supports `codex resume --last` and `codex fork`. Third-party sources only. — [Vaughan GCC/session post](https://codex.danielvaughan.com/2026/06/17/git-context-controller-gcc-versioned-memory-codex-cli-session-management-fork-compact-branch/)
- pi supports continue, resume and branching, with HTML export and a documented session format. It keeps state in TODO.md and PLAN.md instead of built-in todos, and has no sub-agents: the user gathers context, saves an artifact, and starts a fresh session. — [Zechner, pi post](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/)
- Cline Memory Bank keeps manual "update memory bank" for key checkpoints and leaves routine handling to Auto Compact. — [Cline memory bank docs](https://docs.cline.bot/features/memory-bank)
- Aider restores chat history only when `--restore-chat-history` is set (off by default). — [Aider options](https://aider.chat/docs/config/options.html)

### Inferences
- The convergent design is small, hierarchical, human-written instruction files that are re-read from disk on every compaction, plus agent-written notes files with a size cap on what is auto-loaded. Both are trivial to implement in Python.
- Snapshot-based undo that only covers the agent's own edit tool is a known weak spot. A harness that snapshots the whole working tree (a git stash or shadow-git commit per turn) would also cover bash edits.

### Gaps
- Exact Goose, gptme and OpenCode session resume/fork semantics were not retrieved.
- Aider's git-commit-per-edit undo (`/undo`) is well known but was not re-verified this session.

## 4. Token cost, latency, and failure modes

### Takeaway
"Context rot" is well documented: quality degrades as input grows, even on simple retrieval, and focused ~300-token prompts beat ~113K-token full histories. The practical failure modes are lost conversation-only instructions after compaction, lost task state, O(n²) token growth from replaying full history, and tool and MCP definitions eating the budget before work starts.

### Cited Findings
- Chroma "Context Rot" (Jul 14, 2025):
  - Tested 18 LLMs with about 194K calls. Performance "consistently degrades with increasing input length".
  - Distractors hurt, and four hurt more than one. Low needle-question similarity degrades faster.
  - Shuffled haystacks beat logically ordered ones.
  - On LongMemEval, focused prompts (~300 tokens) outperform full prompts (~113K tokens) for every model family.
  - Source: [Chroma research](https://www.trychroma.com/research/context-rot)
- Anthropic frames context as a finite "attention budget" (n² pairwise attention) and says degradation is a gradient, not a cliff. Sub-agents explore with tens of thousands of tokens and return 1,000-2,000-token summaries. — [Anthropic, Effective context engineering](https://www.anthropic.com/engineering/effective-context-engineering-for-ai-agents)
- Claude Code's docs give compacting at 400K instead of 1M as a cost measure, and warn that a large fixed prefix (>180K) "can refill right after each compaction", a compaction-thrash failure mode. — [Claude Code model-config](https://code.claude.com/docs/en/model-config)
- Instructions lost after compaction:
  - Claude Code documents this. Conversation-only instructions and path-scoped rules are summarized away.
  - Skill bodies are truncated from the end, so important instructions belong at the top.
  - Source: [Claude Code context-window](https://code.claude.com/docs/en/context-window); [memory docs](https://code.claude.com/docs/en/memory)
- Codex users report that task state is not recovered after auto-compaction. The suggested workaround is an AGENTS.md rule. — [OpenAI community](https://community.openai.com/t/automatic-compaction-does-not-trigger-task-state-recovery/1386896)
- Third-party Codex writing discusses "governance decay" (safety constraints lost through compaction) and "constraint pinning" as the fix. Blog-level, not verified. — [Vaughan, Jul 2026](https://codex.danielvaughan.com/2026/07/03/governance-decay-self-compacting-agents-context-compaction-safety-constraints-codex-cli-constraint-pinning/)
- smolagents reportedly replays its whole memory every step, so cost grows O(n²) over a run. — [DEV post](https://dev.to/wartzarbee/smolagents-replays-its-whole-memory-every-step-the-on2-token-bill-nobody-mentions-5ea3)
- MCP overhead: two popular browser MCP servers cost 13.7K-18K tokens, i.e. 7-9% of the window, before any work. — [Zechner, pi post](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/)
- Cline recommends a new task rather than continuing when the agent "keeps going off-track". Its handoffs can be triggered at fixed percentages, e.g. 50% or 70%. — [Cline auto-compact docs](https://docs.cline.bot/features/auto-compact); [Cline context-window blog](https://cline.bot/blog/clines-context-window-explained-maximize-performance-minimize-cost)

### Inferences
- With caching, the cost of a long session is driven by cache-busting events (compaction, tool-result clearing, edits to earlier turns) and by uncached tail growth. A harness should log cache read/write tokens per turn so these events are visible.
- Looping or "going off-track" is generally handled with a fresh-context handoff (Cline `new_task`, pi's artifact-and-restart, gptme RESUME.md) rather than smarter summaries.

### Gaps
- No independent benchmark of compaction summary quality across harnesses (Codex vs Claude Code vs OpenCode) was found.
- No measured latency numbers per harness were found. Looping-detection mechanisms (e.g. repeated-tool-call guards) were not researched in detail.

## 5. Open problems a small experimental harness could explore

### Takeaway
The unsolved areas are verifying that compaction is faithful, pinning constraints so instructions and task state survive, choosing when to compact versus hand off versus clear tool results (with cache cost included), memory curation (what to write, when to forget), and rigorous grep vs map vs RAG comparisons on real repos. All of these are cheap to test in a few-hundred-line Python harness with transparent, file-based state.

### Cited Findings
- Vendors disagree on what to keep verbatim after compaction: Codex keeps recent user messages up to 20K tokens, Claude Code keeps up to 5 recent files plus skills, and OpenCode keeps a `keep.tokens` budget. This disagreement points to an unsettled design space. — [Vaughan Codex](https://codex.danielvaughan.com/2026/03/31/codex-cli-context-compaction-architecture/); [Claude Code context-window](https://code.claude.com/docs/en/context-window); [OpenCode config](https://opencode.ai/docs/config/)
- Codex's opaque encrypted server compaction can't be inspected client-side. Anthropic's server-side edits keep the full history on the client. Transparency of the summary is therefore a live design choice. — [Vaughan Codex](https://codex.danielvaughan.com/2026/03/31/codex-cli-context-compaction-architecture/); [Anthropic context editing](https://platform.claude.com/docs/en/build-with-claude/context-editing)
- Chroma found that *how* information is presented matters more than whether it is present, and that structure and ordering effects are counterintuitive. Context layout is therefore an under-explored variable. — [Chroma](https://www.trychroma.com/research/context-rot)
- pi's author criticizes harnesses that inject context "behind your back". He argues for exact user control and observability of context. — [Zechner](https://mariozechner.at/posts/2025-11-30-pi-coding-agent/)
- Research and blog activity in 2026 includes self-compaction and RL-trained compaction (e.g. "SelfCompact", "CompactionRL"), versioned agent memory (Git Context Controller), and a paper on "Letting Models Manage Their Own Context". These are listed from search result titles and were not read. — [Vaughan Jul 2026](https://codex.danielvaughan.com/2026/07/28/next-generation-context-compaction-slipstream-selfcompact-compactionrl-codex-cli-long-horizon-sessions/); [Vaughan GCC](https://codex.danielvaughan.com/2026/06/17/git-context-controller-gcc-versioned-memory-codex-cli-session-management-fork-compact-branch/); [arXiv 2611.34147](https://arxiv.org/pdf/2611.34147)

### Inferences (candidate experiments for a solo Python harness)
1. **Compaction fidelity tests.** Before and after compacting, ask a fixed probe set ("what constraints apply?", "what files changed?", "what is the next step?"), then score the drift. Compare LLM summarization, extractive summarization (gptme reports about 30% savings), and server-side `compact_20260112`.
2. **Constraint pinning.** Keep a separate, always-re-injected "pinned" block for user instructions given mid-conversation, which today are lost in Claude Code and Codex. Auto-promote them on detection ("from now on…").
3. **Cache-aware context policy.** Choose between tool-result clearing, compaction and a fresh-session handoff using a cost model that includes cache-write cost. Log cache hits per turn.
4. **Graduated tool-output handling.** Truncate at write time, save the full output to a file with a pointer (gptme's "master index" pattern), and let the agent re-read it on demand.
5. **Whole-tree checkpoints.** A shadow git commit per turn that also covers bash-made changes, which Claude Code doesn't track.
6. **Repo orientation A/B.** Compare no map, an Aider-style 1k-token PageRank map, and embeddings on the same tasks, measuring tokens, turns and success.
7. **Memory hygiene.** Size-capped, agent-written memory files modelled on Claude Code's 200-line/25KB MEMORY.md cap, with dedupe, expiry and contradiction detection.
8. **Context layout experiments** following Chroma's ordering and distractor findings, e.g. placing instructions at the end versus the start, and pruning near-duplicate distractors.

### Gaps
- No peer-reviewed evaluation of these 2026 compaction methods was read. The items above are titles only.
- No data was found on how often lost-instruction failures occur in practice. The evidence is anecdotal or from vendor docs.
