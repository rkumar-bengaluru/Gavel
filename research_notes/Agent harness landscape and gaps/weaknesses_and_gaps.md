# Weaknesses, User Complaints and Unmet Needs in Agent Harnesses / Coding-Agent CLIs (as of Dec 2026)

Scope note: research done 2026-12-08 with ~16 tool calls. Many sources are news write-ups, GitHub issues and dev.to/Medium posts; primary Anthropic/OpenAI docs are flagged where used. GitHub reaction counts could not be retrieved for most issues (gap). Reddit threads did not surface in search results (gap).

## Most common complaints (cost, limits, lock-in, local models, opacity, loops, Windows, permissions, privacy)

### Takeaway
The best-evidenced complaints in 2026 are (1) unpredictable quota/token burn on subscription plans, (2) opacity and silent behaviour changes (hidden system-prompt edits, hidden tool activity), (3) vendor lock-in made explicit by Anthropic banning subscription OAuth in third-party harnesses, (4) weak native Windows/PowerShell support in both Claude Code and Codex, (5) broken local-model tool calling, and (6) a permission-fatigue vs. destructive-auto-mode dilemma, shown by repeated `rm -rf` incidents.

### Cited Findings

**Cost / token burn / rate limits (Claude Code is the most-reported case)**
- Jan 2026: developers reported surprise usage-limit drops; one claimed ~60% reduction from token-level log analysis; Anthropic attributed it to an expiring holiday bonus and said it found no token-usage flaw — [The Register, 2026-01-05](https://www.theregister.com/2026/01/05/claude_devs_usage_limits/)
- Mar 2026: Anthropic publicly acknowledged "people are hitting usage limits in Claude Code way faster than expected... it's the top priority for the team" — [DevClass, 2026-04-01](https://www.devclass.com/ai-ml/2026/04/01/anthropic-admits-claude-code-users-hitting-usage-limits-way-faster-than-expected/5213575); [MacRumors, 2026-03-26](https://www.macrumors.com/2026/03/26/claude-code-users-rapid-rate-limit-drain-bug/)
- Anthropic attributed drain to peak-hour caps and ballooning contexts — [The Decoder](https://the-decoder.com/anthropic-says-claude-codes-usage-drain-comes-down-to-peak-hour-caps-and-ballooning-contexts/)
- User-filed bug reports: "Excessive token usage in Claude Code 2.1.1 - 4x+ faster rate consumption" (#16856) and "hitting usage limits in no time" (#17016) — [claudeissues.com #16856](https://claudeissues.com/issue/16856-bug-excessive-token-usage-in-claude-code-2-1-1-4x-faster-rate-consumption-than-p); [#17016](https://claudeissues.com/issue/17016-bug-claude-hitting-usage-limits-in-no-time-something-broken-for-sure)
- Primary confirmation of a harness bug driving token cost: Anthropic's April postmortem says a caching change (Mar 26 – Apr 10) meant to clear stale thinking "ran on every turn", making Claude "forgetful and repetitive", and cache misses likely drove faster usage-limit drain; fixed in v2.1.101; usage limits reset for all subscribers on Apr 23 — [Anthropic engineering postmortem](https://www.anthropic.com/engineering/april-23-postmortem)
- Older precedent (2025): Anthropic tightened Claude Code limits without telling users — [TechCrunch, 2025-07-17](https://techcrunch.com/2025/07/17/anthropic-tightens-usage-limits-for-claude-code-without-telling-users/)
- A July 2026 guide says Anthropic doubled subscription limits and removed peak-hour reductions in May 2026, described as temporary (secondary, unverified) — [DataCamp](https://www.datacamp.com/tutorial/claude-code-usage-limits)
- MCP tool definitions burn context: Playwright MCP (21 tools, 13.7k tokens), Chrome DevTools MCP (26 tools, 18k tokens) — [Mario Zechner, pi post, Nov 2025](https://www.mariozechner.at/posts/2025-11-30-pi-coding-agent/)

**Vendor lock-in**
- Anthropic deployed server-side blocks on subscription OAuth tokens outside Claude Code/Claude.ai (reported from Jan 9 2026); Thariq Shihipar said Anthropic acted to stop tools "spoofing the Claude Code harness"; a Feb 19 2026 docs update said consumer-plan OAuth in third-party tools violates terms — [VentureBeat](https://venturebeat.com/technology/anthropic-cracks-down-on-unauthorized-claude-usage-by-third-party-harnesses); [The Register, 2026-02-20](https://www.theregister.com/2026/02/20/anthropic_clarifies_ban_third_party_claude_access)
- OpenCode reportedly removed Anthropic OAuth and the spoofed Claude Code header after legal demands (Mar 2026; secondary timeline) — [falcao.org](https://falcao.org/posts/anthropic-claude-access-crackdown-ecosystem-fallout/)
- Supported route for third-party harnesses is the pay-per-token API, not subscription — [The New Stack](https://thenewstack.io/anthropic-claude-harness-restrictions/)

**Opacity / silent changes / can't see the prompt or loop**
- Claude Code v2.1.20 collapsed file read/edit listings to "Read 3 files (ctrl+o to expand)"; devs objected because file names help security review, catching wrong-context reads, and interrupting early ("saving thousands of tokens"); verbose mode called "way too much noise"; GitHub issue #21151; HN item 46978710 — [The Register, 2026-02-16](https://www.theregister.com/2026/02/16/anthropic_claude_ai_edits/); [DevClass](https://www.devclass.com/development/2026/02/16/claude-code-gets-more-opaque-devs-want-more-transparency/4091233)
- Anthropic's postmortem: three harness-side changes (default effort lowered high to medium Mar 4 – Apr 7, "the wrong tradeoff"; the caching bug; a verbosity-reduction system-prompt line Apr 16–20 that cost ~3% on evals) degraded quality while the API was unaffected. Remediations include per-model evals on every system-prompt change and tooling to audit prompt changes — [Anthropic postmortem](https://www.anthropic.com/engineering/april-23-postmortem)
- HN commenter: "Changing the system prompt out from underneath users when you've published benchmarks using an older system prompt feels deceptive" — via [InfoQ](https://infoq.com/news/2026/05/anthropic-claude-code-postmortem) (quote surfaced in search summary; not independently verified)
- Mid-2026 reverse-engineering claims of hidden per-request system-prompt modification (HN thread reportedly 2,444 points / 748 comments; Anthropic called it an experiment); proxy-fingerprinting claim is unverified — [@IT (Japanese)](https://atmarkit.itmedia.co.jp/ait/articles/2607/03/news033.html); [techstartups (unverified claims)](https://techstartups.com/2026/06/30/anthropics-claude-code-accused-of-hiding-proxy-fingerprints-inside-system-prompts-to-identify-china-linked-users/)
- Power-user critique (Nov 2025): Claude Code "has turned into a spaceship with 80% of functionality I have no use for"; system prompt/tools change every release; harnesses inject context "behind your back"; sub-agents are "a black box within a black box"; background bash forgotten after compaction — [Mario Zechner](https://www.mariozechner.at/posts/2025-11-30-pi-coding-agent/)

**Bad Windows / PowerShell support**
- Claude Code: crashes calling `cygpath` in PowerShell (#20118); Git Bash required, path detection failures (#25593); hang on domain accounts (#25628); Git Bash quirks such as `> nul` creating undeletable files and missing `python3` (#29346); bash expanding `$_`/`$var` before PowerShell sees them (#15471); "not really shell aware" (#5049) — [GitHub #20118](https://github.com/anthropics/claude-code/issues/20118); [claudeissues #29346](https://claudeissues.com/issue/29346-windows-git-bash-multiple-recurring-command-issues-nul-python-paths-flags-eval-e); [#15471](https://claudeissues.com/issue/15471-bug-claude-code-windows-shell-compatibility-issue); [#5049](https://claudeissues.com/issue/5049-bug-cc-native-on-windows-not-really-shell-aware)
- Changelog v2.1.120 reportedly dropped the Git Bash requirement with a PowerShell fallback, but docs lagged (#53068) — [claudeissues #53068](https://claudeissues.com/issue/53068-docs-windows-setup-docs-still-say-git-bash-is-required-despite-powershell-fallba)
- Codex: commands wrapped in `cmd.exe /c` while the model writes PowerShell; "program not found"; "logon session does not exist" on 0.143.0; near-every-command approval prompts after v0.80.0; flashing PowerShell windows even after closing the app; elevation error 740 — [openai/codex #2892](https://github.com/openai/codex/issues/2892); [#31768](https://github.com/openai/codex/issues/31768); [OpenAI forum](https://community.openai.com/t/codex-for-windows-recurring-visible-powershell-windows-including-after-closing-the-app/1389052); [forum: cannot be elevated](https://community.openai.com/t/windows-codex-app-cannot-be-elevated/1383996)
- OpenAI docs: most native Windows issues stem from sandbox setup, logon rights or filesystem permissions; WSL2 suggested as fallback — [OpenAI Codex Windows docs](https://developers.openai.com/codex/windows)
- Claude Code's sandbox is built on Seatbelt (macOS) and bubblewrap (Linux) — [Anthropic sandboxing post](https://www.anthropic.com/engineering/claude-code-sandboxing)

**Poor local-model experience**
- OpenCode: gemma4 tool calls not recognized via Ollama's OpenAI-compatible API (#20995); hangs with Ollama provider while raw endpoint works (#22132) — [opencode #20995](https://github.com/anomalyco/opencode/issues/20995); [#22132](https://github.com/anomalyco/opencode/issues/22132)
- Ollama default context too small for system prompt + tool schemas; fix is num_ctx 16k–32k — [dev.to](https://dev.to/dublecc/running-ai-coding-agents-locally-in-2026-what-actually-works-4ogl)
- Cline's switch to Ollama structured tools broke non-tool models (HTTP 400/500) and trapped qwen2.5-coder in a JSON loop — [dev.to](https://dev.to/jovan_chan_9500711396d4e6/cline-ollama-stuck-in-a-loop-in-2026-the-qwen25-coder-json-tool-call-bug-and-the-90-second-98i)
- Testing 7 local models in a Rust agent: 3 failed distinctly (refusing to act, format confusion, retry loops); strong models mask harness bugs — [dev.to](https://dev.to/kuroko1t/what-happens-when-local-llms-fail-at-tool-calling-testing-7-models-with-a-rust-coding-agent-cep)
- Libraries such as Vercel AI SDK handle self-hosted tool calling poorly — [Mario Zechner](https://www.mariozechner.at/posts/2025-11-30-pi-coding-agent/)

**Permission fatigue vs. unsafe auto modes**
- Anthropic telemetry: users approved ~93% of permission prompts; "the more approvals a user sees, the less attention they pay to each"; sandboxing cut prompts 84% internally (self-reported) — [Anthropic sandboxing](https://www.anthropic.com/engineering/claude-code-sandboxing); [Anthropic auto mode](https://anthropic.com/engineering/claude-code-auto-mode)
- Destructive incidents: Dec 2025 Claude CLI wiped a Mac home dir (agent had created a dir literally named `~`, then `rm -rf ~`); GitHub #10077 (WSL2) deleted user files without the skip-permissions flag; Cursor `rm -rf ~/` reports — [Docker blog](https://www.docker.com/blog/coding-agent-horror-stories-the-rm-rf-incident/); [Gigazine](https://gigazine.net/gsc_news/en/20251216-claude-code-cli-mac-deleted); [Cursor forum](https://forum.cursor.com/t/critical-safety-incident-seeking-fair-resolution-improved-safeguards/99351); [Tom's Hardware, 700 GB home dir](https://tomshardware.com/tech-industry/artificial-intelligence/claude-nukes-a-developers-700-gb-home-directory-while-testing-a-script-to-ensure-it-wouldnt-do-so-automatic-model-downgrade-may-have-contributed-to-the-screw-up)
- Counter-view: pi runs YOLO by default and calls most agent guardrails "mostly security theater" — [Mario Zechner](https://www.mariozechner.at/posts/2025-11-30-pi-coding-agent/)

**Telemetry / privacy**
- Claude Code native OTel traces are beta (`CLAUDE_CODE_ENHANCED_TELEMETRY_BETA=1`), off by default; Opik notes content is redacted by default in native OTel paths — [Claude docs](https://code.claude.com/docs/en/agent-sdk/observability); [Opik](https://www.comet.com/docs/opik/integrations/coding-agents/llms.txt)

**Project health of open alternatives (no evidence of abandonment)**
- Aider last pushed May 2026 (as checked Sep 2026), ~39K stars; Open Interpreter last updated Sep 4 2026; Goose ~55.7K stars; OpenCode described as the dominant OSS agent (secondary/SEO sources, numbers rough) — [terminaltrove](https://terminaltrove.com/compare/ai-coding-agents/aider-vs-open-interpreter/); [dev.to](https://dev.to/jovan_chan_9500711396d4e6/open-source-coding-agents-2026-which-one-to-run-5g14); [gptme alternatives page](https://gptme.org/docs/alternatives.html)

### Inferences
- Many "model got worse" complaints in 2026 came from harness changes (effort defaults, caching, system prompt), not the model. A harness with a pinned, versioned, user-visible prompt and loop would avoid this whole class of complaint.
- Windows is a second-class target for the big CLIs. Their shells assume bash, and their sandboxes are macOS/Linux-first. A PowerShell-native harness, or a PowerShell tool server with structured objects, fills a real gap.
- Lock-in pushes power users toward API-key/BYO-model harnesses. A provider-agnostic loop with first-class Ollama/llama.cpp support is aligned with where frustrated users are moving.
- Permission design has two bad poles (prompt fatigue at ~93% approval vs. YOLO wipes). A middle path for sysadmin work is typed, allow-listed operations with read-only by default, plus dry-run (`-WhatIf`) and an audit log.

### Gaps
- GitHub reaction counts for top issues (Claude Code, Codex, OpenCode, Aider, Goose, Cline/Roo) were not retrieved. A `gh api` sort-by-reactions query would fill this.
- No Reddit (r/LocalLLaMA, r/ClaudeAI, r/ChatGPTCoding) threads surfaced in search. Reddit sentiment is unquantified here.
- Runaway loops and cost blowups in Cline/Roo Code were not specifically sourced, beyond the Cline/Ollama JSON loop.
- No specific findings on Goose, gptme or Open Interpreter weaknesses beyond project-health signals.
- Codex CLI rate-limit/cost complaints were not researched separately.

## What power users build themselves and why

### Takeaway
"I built my own harness" posts share the same motives: full context control, seeing every model interaction, a small stable prompt, and freedom from bloat and provider churn. Their main lesson is that the loop is trivial. Context management, tool safety, error handling and provider quirks are where the work goes.

### Cited Findings
- pi (Mario Zechner, Nov 2025): system prompt + tool defs under 1,000 tokens; four tools (read/write/edit/bash); no MCP (CLI tools + READMEs instead); no sub-agents; no plan mode (uses PLAN.md/TODO.md files); tmux instead of background bash; split tool results (one for the LLM, one for the UI); cross-provider context handoff; benchmarked on Terminal-Bench 2.0 with 5 trials/task and noted error rates worsen at US peak hours. Guiding principle: "if I don't need it, it won't be built" — [mariozechner.at](https://www.mariozechner.at/posts/2025-11-30-pi-coding-agent/)
- Terminus 2, the Terminal-Bench team's minimal tmux-only agent, is "holding its own" against more sophisticated agents — [mariozechner.at](https://www.mariozechner.at/posts/2025-11-30-pi-coding-agent/)
- Thiago Pacheco: every "small" subsystem (memory, policy, tool dispatch, provider quirks) had its own thicket of edge cases — [dev.to](https://dev.to/pacheco/anatomy-of-a-coding-agent-what-i-learned-building-my-own-155f)
- Composio: the bottleneck isn't code generation but environment setup, error handling and integrations — [dev.to](https://dev.to/composiodev/im-building-my-own-coding-agent-harness-and-its-pretty-cool-1lpf)
- Other build-your-own write-ups: zot ("to understand coding agents from the inside") — [dev.to](https://dev.to/patriceckhart/zot-why-i-built-another-coding-agent-harness-1n0h); Martin Fowler site, Pydantic-AI CLI agent — [martinfowler.com](https://martinfowler.com/articles/build-own-coding-agent.html); Sebastian Raschka's minimal Python Mini Coding Agent — [Ahead of AI](https://magazine.sebastianraschka.com/i/193137515/on-the-relationship-between-llms-reasoning-models-and-agents); Addy Osmani on "agent harness engineering" — [addyosmani.com](https://addyosmani.com/blog/agent-harness-engineering/)
- Safety wrappers people build: hook-based blockers after home-directory deletions — [dev.to](https://dev.to/yurukusa/claude-code-deleted-my-entire-home-directory-heres-what-i-built-to-prevent-it-14e)

### Inferences
- A solo Python harness is a well-trodden, tractable path. The differentiation is not the loop but transparency (every request and response inspectable and editable), a minimal pinned prompt, and domain-specific tools.
- Building on files (PLAN.md, logs) rather than hidden state matches power-user preference and makes runs reviewable.

### Gaps
- No quantified outcome data, such as how often a self-built harness beats the stock ones on the same tasks, apart from benchmark anecdotes below.

## Observability and evaluation; does harness design matter for scores?

### Takeaway
Yes. Several sources show the same model moving several points, sometimes more than 15, on Terminal-Bench depending on harness and infrastructure, and leaderboards rarely test a model under more than one harness. Observability is mostly bolted on via OpenTelemetry exporters and hooks. Deterministic replay is largely missing.

### Cited Findings
- Terminal-Bench 2.0: 89 hard terminal tasks; frontier models/agents score below 65% (paper, Jan 2026) — [arXiv 2601.11868](https://arxiv.org/abs/2601.11868)
- Anthropic: holding model, harness and tasks fixed, varying only resource budgets moved Terminal-Bench 2.0 by ~6 points (p < 0.01); RAM alone 5x vs 1x gave ~1.5 points; the leaderboard's sandbox provider is more lenient — [Anthropic, infrastructure noise](https://www.anthropic.com/engineering/infrastructure-noise)
- Same model, different harness (secondary, unverified figures): Gemini 3 Flash 65.2% with the Dirac harness vs 47.8% in Google's run; ForgeCode appears 3 times in the top 10 with 3 different models — [dev.to, Focused Labs](https://dev.to/focused_dot_io/agent-benchmark-scores-are-measuring-the-harness-not-the-model-focused-labs-145l); [dev.to, harness leaderboards](https://dev.to/max_quimby/harness-leaderboards-are-the-new-model-leaderboards-2omm)
- Fable 5: 83.8% in Claude Code vs 80.4% in Terminus 2 on Terminal-Bench 2.1 (secondary) — [digitalapplied](https://www.digitalapplied.com/blog/osworld-terminal-bench-agent-benchmarks-explained)
- Kimi K3: 88.3 in Kimi Code vs 85.0 in Artificial Analysis's harness (secondary) — [AI Realist](https://msukhareva.substack.com/p/how-a-small-open-model-beat-a-frontier)
- A 2026 arXiv preprint reportedly finds Opus 4.5 at 45.9% vs 55.4% under Claude Code. The search snippet did not show which of these two papers it is — [arXiv 2605.23950](https://arxiv.org/pdf/2605.23950.pdf) / [arXiv 2605.27922](https://arxiv.org/pdf/2605.27922)
- Terminal-Bench 4.0 board: 35 rows, 23 models, and no model tested under a second harness (secondary) — [Towards AI](https://pub.towardsai.net/terminal-bench-4-0-ranks-35-setups-not-23-models-b2c8e62ea927); see also [vals.ai TB4](https://vals.ai/benchmarks/terminal-bench-4); leaderboard luck vs skill discussion — [LessWrong](https://www.lesswrong.com/posts/terminal-bench-leaderboard-rankings-luck-or-skill)
- Observability tooling: Claude Code OTLP traces (beta, each loop step a span) — [Claude docs](https://code.claude.com/docs/en/agent-sdk/observability); AWS CloudWatch Coding Agent Insights for Codex and Claude Code (tokens, latency, tool calls, approvals) — [AWS](https://docs.aws.amazon.com/AmazonCloudWatch/latest/monitoring/coding-agents-insights.html); open-source opentelemetry-hooks across agents — [GitHub](https://github.com/o11y-dev/opentelemetry-hooks); LangSmith tracing pitched as cracking open a "black box" — [LangChain](https://langchain.com/blog/your-coding-agents-are-a-black-box-heres-how-to-crack-them-open); LiteLLM Lens — [LiteLLM](https://docs.litellm.ai/docs/proxy/lens/coding-agents)
- Agents "fail silently" through loops, context loss and tool misuse; useful observability needs execution traces plus behavioural and cost signals — [Fiddler](https://www.fiddler.ai/blog/coding-agent-observability)
- Anthropic itself committed to per-model evals on every prompt change after its regressions — [Anthropic postmortem](https://www.anthropic.com/engineering/april-23-postmortem)

### Inferences
- Harness design is a measurable lever, so a small experimental harness can be meaningfully evaluated. The Terminal-Bench/Harbor-style task format (container + tests) is the natural eval harness to adopt, with multiple trials per task given the infrastructure noise.
- Built-in JSONL traces of every request, response and tool result, plus a replay mode that re-feeds recorded tool outputs, would be a differentiator. No surveyed tool offers deterministic replay natively.

### Gaps
- No source found on deterministic replay/record-replay for coding agents. One targeted search returned only OTel/tracing vendors.
- SWE-bench harness comparisons were not researched in this pass.
- Exact harness-delta numbers above are mostly from secondary write-ups and should be checked against leaderboard pages.

## Underserved niches (sysadmin/ops, Windows desktop maintenance, offline, reproducible runs, small-model recipes)

### Takeaway
Windows/PowerShell sysadmin is served only by a scattered set of community MCP servers. They range from read-only tutorials to "full access" tools with weak safety. Major harnesses treat Windows as secondary, and local or small-model tool calling is brittle. Reproducible, auditable runs for ops work are a clear gap.

### Cited Findings
- PowerShell MCP landscape: PSMCP tutorial exposing four read-only Windows tools — [AdamTheAutomator](https://adamtheautomator.com/powershell-mcp-server-automate-windows-admin-tasks/); PowerShell.MCP (operator watches every command in the same PS 7.4+ console) — [mcpservers.org](https://mcpservers.org/servers/yotsuda/powershell.mcp); IMRRD powershell-mcp (hidden processes, timeouts, WinRM remoting) — [glama](https://glama.ai/mcp/servers/IMRRD/powershell-mcp); mcp-powershell-exec by Doug Finke — [GitHub](https://github.com/dfinke/mcp-powershell-exec); Advanced PowerShell MCP (~131 tools incl. product-key install/activation) — [GitHub](https://github.com/RandyNorthrup/advanced-powershell-mcp); darkside-mcp ("full access", README advises backups) — [glama](https://images.glama.ai/mcp/servers/For-Sunny/darkside-mcp); PowerSkills for Windows control — [dev.to](https://dev.to/xlth/powerskills-giving-ai-agents-control-over-windows-with-powershell-1il2)
- Codex on Windows cannot run elevated in some setups (error 740), and flashes console windows — [OpenAI forum](https://community.openai.com/t/windows-codex-app-cannot-be-elevated/1383996); [OpenAI forum](https://community.openai.com/t/codex-for-windows-recurring-visible-powershell-windows-including-after-closing-the-app/1389052)
- Small-model tool-call failure modes (refusal, format confusion, retry loops) — [dev.to](https://dev.to/kuroko1t/what-happens-when-local-llms-fail-at-tool-calling-testing-7-models-with-a-rust-coding-agent-cep); NVIDIA playbooks list local-agent troubleshooting — [NVIDIA](https://build.nvidia.com/playbooks/local-coding-agent/troubleshooting)
- Destructive commands are "syntactically valid", so permission checks don't catch them; sandboxing/hooks are the recommended mitigation — [Docker blog](https://www.docker.com/blog/coding-agent-horror-stories-the-rm-rf-incident/); [@IT](https://atmarkit.itmedia.co.jp/ait/spv/2607/14/news031.html)

### Inferences
- Gaps a solo Python harness could fill, in priority order for the Gavel direction:
  1. **PowerShell-native, typed sysadmin tools.** Return structured objects (JSON) rather than text. Default to read-only. Write ops go through `-WhatIf`/dry-run, then explicit approval. Include an audit log and elevation-aware execution. None of the surveyed MCP servers clearly combine all of these.
  2. **Transparent loop.** Pin and version the system prompt, show it to the user, keep an editable on-disk transcript, and record every request and response (answers the opacity and silent-change complaints).
  3. **Deterministic "recipes" for small/local models.** Constrained, schema-validated tool calls with retries and grammar-based decoding, plus a fixed workflow per task such as "diagnose slow boot". This sidesteps the brittle free-form tool calling of local models.
  4. **Record/replay and an eval set of Windows-maintenance tasks.** Run in a VM snapshot or Windows Sandbox, Terminal-Bench style, with multiple trials, to measure harness changes.
  5. **Provider-agnostic, offline-capable.** API keys and local backends only, no subscription coupling, given the OAuth ban.
- The OS-level sandboxes of the big CLIs (Seatbelt, bubblewrap) do not cover Windows, so Windows Sandbox/Hyper-V checkpoint-based safety is an open niche (inference; no source directly compares).

### Gaps
- No evidence was found of a dedicated, maintained Windows desktop-maintenance agent product. Absence of evidence was based on limited searching.
- Air-gapped/offline agent demand was not quantified.
- Maintenance status and security of the listed PowerShell MCP servers was not verified.
