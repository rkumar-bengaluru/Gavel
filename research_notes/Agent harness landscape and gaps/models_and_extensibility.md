# Model/Provider Support (incl. Local Models) and Extensibility in Agent Harnesses — Dec 2026

Research date: 2026-12-08. About 16 tool calls, so coverage is broad but shallow. Many practitioner sources are dev.to/blog posts: they are labelled as such. Items marked "PRIOR KNOWLEDGE (unverified)" come from the researcher's training data (mid-2026 cutoff) and were NOT confirmed by a 2026 source in this session. The report writer should treat them as background, not as cited fact.

## Provider abstraction and local-model support per harness

### Takeaway
By late 2026 the major local runtimes (Ollama, llama.cpp, LM Studio) expose OpenAI-compatible AND Anthropic Messages-compatible endpoints. That lets nearly every harness, including Claude Code and Codex CLI, run local models. The real differentiator is not *whether* a harness connects but how robustly its loop handles imperfect tool calls from small models. The harness changes results as much as the model does.

### Cited Findings
**Codex CLI (OpenAI)**
- `codex --oss` is the entry point for local models. The default local model is `gpt-oss:20b`, and `-m` selects the 120B variant. Persistent setup uses TOML profiles in config — [Ollama docs: Codex](https://docs.ollama.com/integrations/codex)
- Codex chooses the local backend from `--local-provider`, the `oss_provider` config key, or a prompt offering LM Studio or Ollama. `codex exec` errors out instead of prompting, so CI must set the provider explicitly — [Apidog (third-party)](https://apidog.com/blog/codex-open-source-models-oss-mode/)
- A community project reports that Ollama's `/v1/responses` endpoint (used by Codex) did not properly handle tool calling with local models. This may be outdated — [HF codex-ollama-protocol-bridge (community)](https://huggingface.co/Sheikylife/codex-ollama-protocol-bridge)
- From Codex 0.134.0, `--profile` no longer reads `[profiles.X]` in config.toml. It uses separate `~/.codex/X.config.toml` files — [OpenAI Codex config docs (ja)](https://developers.openai.com/ja-JP/docs/config-file/config-advanced)
- Raschka (June 2026) ran Codex with Qwen3.6 35B-A3B via Ollama (`codex --profile ollama`). Qwen3.6 did *better* under Codex than under its native Qwen Code harness on his small benchmark, and Codex used the fewest tokens of the harnesses tested — [Raschka, "Using Local Coding Agents"](https://magazine.sebastianraschka.com/p/using-local-coding-agents)

**Claude Code (Anthropic, proprietary)**
- Ollama has supported (a subset of) the Anthropic Messages API since v0.14.0 (Jan 2026). Claude Code is pointed at it by setting a base URL (port 11434) and a dummy auth token, e.g. `claude --model qwen3-coder` — [Ollama Anthropic compatibility](https://docs.ollama.com/api/anthropic-compatibility); [Ollama blog](https://ollama.com/blog/claude)
- Hosted WebSearch and "advanced tool controls" are not fully supported via Ollama — [Ollama docs: Claude Code](https://docs.ollama.com/integrations/claude-code)
- llama.cpp added an Anthropic Messages endpoint in Jan 2026 so it can serve Claude Code — [HF/ggml-org blog](https://huggingface.co/blog/ggml-org/anthropic-messages-api-in-llamacpp)
- LM Studio reportedly added native `/v1/messages` in 0.4.1. This comes from a blog and was not independently verified — [dev.to (reneza)](https://dev.to/reneza/claude-code-with-local-llms-and-anthropicbaseurl-ollama-lm-studio-llamacpp-vllm-1g6j)
- Open issue: Claude Code hangs on a local Ollama backend even for trivial prompts, while the same model answers fine via `/v1/messages` directly — [anthropics/claude-code #51239](https://github.com/anthropics/claude-code/issues/51239)
- Raschka: `ollama launch claude` with Qwen3.6, North Mini Code and Nemotron 3 Nano each scored 5/5 on his agent tasks (the best of the harnesses he tried). But Claude Code used the most tokens (one run: ~578k input vs ~4.5k output over 25 turns). He disliked it because the code isn't inspectable. He also notes Claude Code sends telemetry to Anthropic and Datadog — [Raschka](https://magazine.sebastianraschka.com/p/using-local-coding-agents)
- vLLM needs `--tool-call-parser qwen3_coder` for Qwen3-Coder. Without it, tool calls come out in a format Claude Code can't parse — [search snippet, via local coding agents wiki copy of Raschka (secondary)](https://raw.githubusercontent.com/QianJinGuo/wiki/main/raw/articles/using-local-coding-agents.md)

**OpenCode (anomalyco/opencode, TypeScript)**
- Uses the Vercel AI SDK plus Models.dev for "75+ LLM providers" and supports local models — [OpenCode providers docs](https://opencode.ai/docs/en/providers/)
- v2 docs: auto-discovers models from Ollama, LM Studio and vLLM at default addresses. Any OpenAI-compatible server can be added by hand. IDs look like `ollama/gemma3:4b` or `vllm/Qwen/Qwen3-Coder-30B-A3B-Instruct` — [OpenCode v2 models docs](https://opencode.ai/v2/docs/models)
- Older pattern: a custom provider with `"npm": "@ai-sdk/openai-compatible"` and `baseURL` (Ollama `:11434/v1`, LM Studio `:1234/v1`). v1 and v2 config shapes differ (`provider` vs `providers`, `options` vs `settings`) — [OpenCode v1 providers](https://opencode.ai/v1/docs/providers/)
- An issue requested auto-discovery because listing models by hand is tedious — [opencode #6231](https://github.com/anomalyco/opencode/issues/6231). A community plugin adds runtime discovery for Ollama, LM Studio, llama.cpp, vLLM, Exo and llama-swap — [opencode-local-provider](https://github.com/goniz/opencode-local-provider)
- Tip: if tool calls fail with Ollama, raise `num_ctx` to 16k–32k — [dev.to (tobrun)](https://dev.to/tobrun/configure-local-llm-with-opencode-1gdb)
- OpenCode test: gpt-oss-20b stalls when WebFetch fails, and Devstral gets confused by basic file operations — [dev.to (rosgluk)](https://dev.to/rosgluk/best-llms-for-opencode-tested-locally-499l)

**Aider (Python)**
- Uses LiteLLM for providers and relies on LiteLLM's `model_prices_and_context_window.json` for metadata. Unknown models are described in `.aider.model.metadata.json` — [Aider LLM docs](https://aider.chat/docs/llms.html); [Aider adv model settings](https://aider.chat/docs/config/adv-model-settings.html)
- It does not use native function calling. It uses text "edit formats" (whole, diff, etc.). "For lesser known models aider will default to using the 'whole' editing format since it is the easiest format for an LLM to use" — [Aider editing format](https://aider.chat/docs/llms/editing-format.html)
- Aider sizes Ollama's context window to the request plus 8k for the reply. The docs warn that "most local models are just barely capable of working with aider" — [Aider + Ollama](https://aider.chat/docs/llms/ollama.html); [edit errors](https://aider.chat/docs/troubleshooting/edit-errors.html)

**Goose (Rust)**
- Moved from block/goose to the Agentic AI Foundation (AAIF, Linux Foundation). Built in Rust. The README says it works with "15+ providers" (Anthropic, OpenAI, Google, Ollama, OpenRouter, Azure, Bedrock…). A third-party listing says 85+, so the counts are inconsistent — [aaif-goose/goose README](https://github.com/aaif-goose/goose)
- License Apache-2.0 per a third-party review — [goose review 2026](https://baeseokjae.github.io/posts/goose-ai-agent-review-2026/)
- June 2026 AAIF blog: local inference "substantially better" in recent releases, plus stricter GGUF validation. A third-party review says it can run models in-process without a separate server — [AAIF blog](https://aaif.io/blog/goose-doubles-down-on-open-in-latest-two-releases)
- Goose implements ACP — [ACP agents page](https://agentclientprotocol.com/overview/agents)

**Cline / Roo Code (VS Code extensions, TypeScript)**
- Cline v3.35 switched to native tool calling (JSON schemas sent to the API) instead of XML in prompt text — [Cline v3.35 blog](https://cline.bot/blog/cline-v3-35)
- June 2026 blog: Cline's Ollama integration errors (HTTP 400/500) for models without native tool support, and qwen2.5-coder loops on JSON tool calls. Fix PRs #11301 and #11319 were unmerged as of 2026-06-07 — [dev.to](https://dev.to/jovan_chan_9500711396d4e6/cline-ollama-stuck-in-a-loop-in-2026-the-qwen25-coder-json-tool-call-bug-and-the-90-second-98i)
- Roo Code v3.36.13 made native the default and kept XML selectable. Later the XML path was removed entirely: calls without an ID are rejected — [Roo v3.36.13 notes](https://docs.roocode.com/update-notes/v3.36.13); [DeepWiki](https://deepwiki.com/RooCodeInc/Roo-Code/6.2-native-tool-calling-protocol)
- A user on qwen3-next-80b via LM Studio reported that all tool calling broke after Roo 3.36.16 — [Roo issue #10541](https://github.com/RooCodeInc/Roo-Code/issues/10541)
- Roo had earlier blogged that "XML tags may be more reliable than native function calling" — [Roo blog](https://roo-code-website-3lbno5tr4-roo-code.vercel.app/blog/xml-tags-may-be-more-reliable-than-native-function-calling)
- Third-party claim: Roo Code was discontinued on 15 May 2026, with last release 3.54.0. UNCONFIRMED by Roo's own channels — [llmconfigurator](https://llmconfigurator.com/en/tools/agent-harness-matrix/roo-code)

**gptme (Python)**
- One of the first agent CLIs (Spring 2023) and still active. Providers: Anthropic, OpenAI, Google, xAI, DeepSeek, OpenRouter, or fully local via llama.cpp. Tools: shell, Python, patch, browser, vision, RAG. 2026-01 news: MCP support, morph edit tool, auto-commit, redesigned server API — [gptme GitHub](https://github.com/gptme/gptme); [gptme.org](https://www.gptme.org/)

**Open Interpreter (Python)**
- A DataCamp guide (Oct 2026) says Apache-2.0. Another article says AGPL-3.0, so the license is CONFLICTING. The guide says it now "emulates the harness each model was tuned for" (e.g. Claude Code or Kimi Code). Local command: `interpreter --oss --local-provider ollama -m qwen3-coder:30b` — [DataCamp](https://www.datacamp.com/tutorial/open-interpreter); [dev.to (conflicting)](https://dev.to/jovan_chan_9500711396d4e6/open-interpreter-review-2026-code-interpreter-offline-4g80)

**pi (pi-mono, TypeScript)**
- A monorepo with a unified multi-provider LLM API (`pi-ai`), an agent runtime (`pi-agent-core`), the CLI (`pi-coding-agent`) and a TUI library (`pi-tui`). Built-in providers include OpenRouter, Vercel AI Gateway, Hugging Face, Fireworks and others. Custom providers go in `~/.pi/agent/models.json` if they speak the OpenAI, Anthropic or Google APIs. Otherwise you write an extension — [pi README](https://unpkg.com/@mariozechner/pi-coding-agent@0.73.1/README.md)
- The npm scope moved from `@mariozechner` to `@earendil-works` around 0.80+, with the repo at earendil-works/pi — [pi README 0.83](https://unpkg.com/@earendil-works/pi-coding-agent@0.83.0/README.md); [raw README](https://raw.githubusercontent.com/earendil-works/pi/HEAD/README.md)

### Inferences
- Local runtimes now speak both OpenAI Chat/Responses and Anthropic Messages. "Supports provider X" is no longer the differentiator. What matters is the robustness of tool-call parsing, the default context size (Ollama's small default `num_ctx` is a recurring cause of failures), and token overhead (Claude Code's large system prompts are costly at local speeds of 20–40 tok/s).
- The industry trend (Cline, then Roo) is to drop prompt-based XML tool formats for native function calling. This *hurts* small local models and backends without solid tool-call parsers. That is a gap a harness with a text-format fallback (Aider-style edit formats, or a parse-and-repair layer) could fill.
- Aider's no-tool-calling design is the most forgiving for weak local models. Native-tool harnesses rely on the server's chat template and tool parser being correct.

### Gaps
- No controlled head-to-head of Qwen3-Coder vs gpt-oss vs Devstral across the same harnesses was found. Evidence is anecdotal.
- Goose's "toolshim" (a fallback that uses a second local model to turn text into tool calls) — PRIOR KNOWLEDGE (unverified, 2025 era). The search turned up no 2026 docs on it.
- smolagents provider support was not searched. PRIOR KNOWLEDGE (unverified): it is Hugging Face's library (Apache-2.0) and its default CodeAgent writes Python code as actions rather than JSON tool calls. That inherently sidesteps native function calling. It supports LiteLLM, HF Inference and transformers models.
- Licenses and runtimes not confirmed this session. PRIOR KNOWLEDGE (unverified): Codex CLI is Apache-2.0 and Rust. OpenCode is MIT and TypeScript/Bun. Claude Code is proprietary, Node/TypeScript. Aider is Apache-2.0, Python. gptme is MIT, Python. Cline and Roo are Apache-2.0, TypeScript. pi is MIT, TypeScript.

## Tool calling by small local models and format fallbacks

### Takeaway
Small open models' tool-calling quality depends heavily on harness and serving format. gpt-oss in particular is sensitive to its native "harmony" format. Vendor-reported agentic scores often don't reproduce in third-party harnesses.

### Cited Findings
- arXiv 2604.00362 ("In harmony with gpt-oss", Apr 2026): converting gpt-oss to Chat Completions format is lossy. A native harmony-format harness reproduced gpt-oss-20b SWE-bench Verified at 60.4% (high) vs 60.7% published. gpt-oss calls tools from its training prior (e.g. `apply_patch`) even when they aren't defined. The author calls this "a strong prior, not a hallucination", and defining that tool removed the failures — [arXiv 2604.00362](https://arxiv.org/abs/2604.00362)
- Search snippet from the same area: Devstral Small 2 scores 68% under its vendor harness vs 56.4% under an open-source harness. gpt-oss-120b is listed at 62.4% published vs 26% on a leaderboard harness. This came from the search summary of the PDF and was not verified in the abstract — [arXiv PDF](https://arxiv.org/pdf/2604.00362)
- Raschka tool-use benchmark (June 2026): Qwen3.6 35B-A3B 3/5, North Mini Code 1/5, Gemma 4 E2B 0/5. Failures were mostly wrong tool *choice*, not formatting. Qwen3.6 at 50k context ran at ~40 tok/s on a Mac Mini M4 and ~30 tok/s on a DGX Spark — [Raschka](https://magazine.sebastianraschka.com/p/using-local-coding-agents)
- Rust coding-agent test: devstral-small-2 and glm-4.7-flash passed its tool-calling tasks — [dev.to (kuroko1t)](https://dev.to/kuroko1t/what-happens-when-local-llms-fail-at-tool-calling-testing-7-models-with-a-rust-coding-agent-cep)
- OpenHands, Aider and Cline give different scores for the same model on the same benchmark, because loop details (retries, tool format, turn limits) drive outcomes — [search summary of practitioner benchmark (dev.to/HF)](https://huggingface.co/datasets/witcheer/local-agentic-coding-bench-8gb-vram-2026-05)
- Qwen3-Coder in an Unreal Engine MCP test over-executed (changed the scene without permission) and misreported its own verification — [Unreal forums](https://forums.unrealengine.com/t/local-llms-i-ve-tested-for-unreal-engine-5-8-epic-mcp/2763362)
- Harness-level config tuning changed local results substantially ("The Config That Changed Everything") — [lostechies, Jun 2026](https://lostechies.com/erichexter/2026/06/03/local-llm-bench-part-4-harness-optimization/)

### Inferences
- A harness aimed at local models should: (1) define the tools models expect from training (e.g. `apply_patch` for gpt-oss), (2) validate and retry malformed calls, (3) set the context size explicitly, and (4) keep system prompts lean.
- Wrong tool choice, not syntax, is the dominant failure for small models. Narrow, well-described toolsets (like a focused sysadmin MCP server) should help more than format tricks.

### Gaps
- No current Berkeley Function Calling Leaderboard (BFCL) numbers for these local models were retrieved. The leaderboard was not fetched.

## Extensibility: MCP, plugins, hooks, skills, commands, subagents, SDKs, ACP

### Takeaway
Claude Code and Codex CLI have converged on almost the same extension model: MCP plus hooks plus SKILL.md skills plus subagents plus plugins that bundle them. ACP has become the common editor-to-agent protocol, with a registry that lists most major CLIs.

### Cited Findings
**Claude Code / Claude Agent SDK**
- Plugins are "the packaging layer" that bundles skills, hooks, subagents and MCP servers into one installable unit — [Claude Code features overview](https://code.claude.com/docs/en/features-overview)
- The Agent SDK loads plugins from local directories programmatically (`plugins` option) — [Agent SDK plugins](https://code.claude.com/docs/en/agent-sdk/plugins.md)
- Skills must be filesystem artifacts (`.claude/skills/<name>/SKILL.md`). The SDK has no programmatic skill-registration API. Subagents are Markdown files in `.claude/agents/` and run in isolated context. Hooks can be defined two ways that run side by side. Filesystem features (skills, CLAUDE.md, project hooks) load only if `setting_sources` is set — [Agent SDK: Claude Code features](https://code.claude.com/docs/en/agent-sdk/claude-code-features)
- Claude Code is available over ACP via Zed's SDK adapter — [ACP agents](https://agentclientprotocol.com/overview/agents)

**Codex CLI**
- Lifecycle hooks come from `hooks.json` or `[hooks]` in config.toml and are enabled by default (`[features] hooks = false` turns them off). `/hooks` lets you inspect, trust or disable hooks. In untrusted projects Codex ignores project `.codex/` layers (config, hooks, rules). Plugin and command hooks aren't supported with cloud orchestration — [Codex hooks](https://developers.openai.com/codex/hooks); [config-advanced](https://developers.openai.com/codex/config-advanced)
- Skills are SKILL.md folders, with per-skill enable/disable in config.toml. Subagent roles go in an `[agents]` section — [Codex config reference](https://developers.openai.com/codex/config-reference)
- Plugins bundle skills, app integrations and MCP servers (`.codex-plugin/plugin.json`). Subagents are reportedly defined in `.codex/agents/<name>.toml`. Both come from a third-party guide and were not confirmed officially — [codex-cli-best-practice (third-party)](https://docsearch.algolia.com/mcp/docs/repo/shanraisshan/codex-cli-best-practice)

**pi**
- TypeScript extensions can register commands and replace the editor, add widgets, status lines, footers or overlays. They are shared as "pi packages" via npm or git. Custom APIs and OAuth providers are added via extensions — [pi README](https://unpkg.com/@mariozechner/pi-coding-agent@0.73.1/README.md)

**OpenCode**
- Plugins exist (e.g. `opencode-local-provider`, `opencode-lmstudio` add provider discovery). There is an SDK used by third parties such as promptfoo — [opencode-local-provider](https://github.com/goniz/opencode-local-provider); [promptfoo OpenCode SDK provider](https://www.promptfoo.dev/docs/providers/opencode-sdk/)

**gptme** — MCP support added 2026-01, plus a redesigned server API — [gptme GitHub](https://github.com/gptme/gptme)

**ACP (Agent Client Protocol)**
- The ACP Registry (Zed, Jan 2026) lists Claude Code, Codex CLI, GitHub Copilot CLI, OpenCode, Gemini CLI, Factory Droid, fast-agent, Kimi CLI, Mistral Vibe, Qwen Code and others. Only agents supporting authentication are included — [Zed: ACP Registry is live](https://zed.dev/blog/acp-registry); [ACP registry](https://agentclientprotocol.com/registry)
- The official agents page names Augment Code, Claude Code (adapter), Codex CLI and Goose — [ACP agents](https://agentclientprotocol.com/overview/agents)

### Inferences
- A new harness gets "free" editor integration by implementing ACP, and gets the tool ecosystem by being an MCP client. Neither needs to be reinvented.
- Since Claude Code and Codex both read SKILL.md, skills are becoming a cross-harness format. A sysadmin MCP server plus a SKILL.md bundle would be portable across both.

### Gaps
- Not verified this session: OpenCode plugin and hook API details, the Codex SDK (TypeScript `@openai/codex-sdk`, PRIOR KNOWLEDGE), Aider's extensibility (PRIOR KNOWLEDGE: no MCP or plugin system, scripting via Python API or `--message`), Cline/Roo MCP marketplace (PRIOR KNOWLEDGE: both are MCP clients).

## Python building blocks for a custom harness

### Takeaway
For full control of the loop, use a thin provider layer (LiteLLM or any-llm) plus the official MCP Python SDK, and write the loop yourself. Pydantic AI and the OpenAI Agents SDK are good but own the loop. Little 2026-specific comparison material was found.

### Cited Findings
- any-llm (Mozilla.ai): a "simple unified interface" over popular providers using official provider SDKs. Migrating from LiteLLM means changing imports and using `provider:model` strings. A separate gateway and platform exist (otari.ai line). PyPI `any-llm-sdk` is at 1.15.0 — [any-llm README](https://raw.githubusercontent.com/mozilla-ai/any-llm/main/README.md); [Mozilla blog](https://blog.mozilla.ai/introducing-any-llm-a-unified-api-to-access-any-llm-provider/); [PyPI mirror](https://simple-repository.app.cern.ch/project/any-llm-sdk)
- Positioning: LiteLLM suits multi-provider apps that need routing and cost controls. any-llm suits staying close to vendor SDKs without a proxy — [opensourcedev Substack](https://opensourcedev.substack.com/p/stop-wrestling-sdks-a-cheat-sheet?r=649tjg). One HN commenter reports many issues with the LiteLLM proxy — [HN](https://hn.svelte.dev/item/44650567)
- LiteLLM (gateway/router) and Pydantic AI (typed agent framework that retries on validation errors) serve different layers and are often combined. `pydantic-ai-litellm` bridges them — [blog (2026)](https://the-rogue-marketing.github.io/litellm-vs-pydantic-ai-production-pipelines/); [PyPI pydantic-ai-litellm](https://pypi.org/project/pydantic-ai-litellm/)
- Aider proves LiteLLM works as the sole provider layer for a production CLI, including its model metadata DB — [Aider docs](https://aider.chat/docs/llms.html)

### Inferences
- Since Ollama, llama.cpp, LM Studio and vLLM all speak the OpenAI API (and most also Anthropic Messages), a solo developer could skip abstraction libraries entirely. The `openai` and `anthropic` SDKs with a configurable `base_url` cover local plus OpenRouter plus the two main clouds. LiteLLM or any-llm add value mainly for long-tail providers and model metadata (context sizes, prices).
- Native-format issues (gpt-oss harmony) argue for keeping raw message control rather than going through layers that normalise formats lossily.

### Gaps
- Not researched this session (PRIOR KNOWLEDGE, unverified): OpenAI Agents SDK (MIT, works with non-OpenAI models via LiteLLM, owns the run loop, has tracing). smolagents (code-as-action, minimal). Official MCP Python SDK (`mcp`, which bundles FastMCP 1.x). Standalone FastMCP 2.x (jlowin) for servers and clients. Rich (rendering), prompt_toolkit (REPL input and keybindings) and Textual (full TUI framework, heavier) for the UI. Current versions and licenses should be checked before the final report.
