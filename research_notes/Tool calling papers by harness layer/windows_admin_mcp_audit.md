# windows-admin-mcp audit: fitness as Gavel's first tool backend

Audit method: read-only source review of a shallow clone of `devladpopov/windows-admin-mcp` (the repo path given in the brief was correct). Commit `35b2c93050cba8b426cb980fbbf0117729974db6`, dated 2026-05-18 12:33 +0100. Nothing from the repo was installed, built or run. A few facts about the system cmdlets the repo calls were checked against this machine's own `powershell.exe` 5.1.26100 and pwsh 7, without running any repo code. Those checks are marked "[local check]".

Base URL used for citations below: `R` = https://github.com/devladpopov/windows-admin-mcp/blob/35b2c93050cba8b426cb980fbbf0117729974db6

## Q1. Project facts: runtime, PowerShell invocation, admin rights, audit, confirmation, annotations, license, tests, activity

### Takeaway
This is a small TypeScript/Node MCP server: about 2,300 lines of source, 42 tools and 3 resources. Each tool builds a PowerShell string and runs it through `powershell.exe -Command` with no encoding handling, no timeout and no MCP tool annotations. Its "safety layer" has three parts. The first is an in-memory confirmation token, and it gates only 6 of the 13 state-changing tools. The second is a name blocklist, which covers only 3 tools. The third is a JSONL audit log that skips every ungated write. The project is young: 10 stars, 11 commits and MIT-licensed.

### Cited Findings
**Identity and activity**
- Package `windows-admin-mcp` v1.1.0, MIT, author Vladislav Popov. Node >=18, TypeScript, single dependency `@modelcontextprotocol/sdk ^1.12.0`. Runs with `npx -y windows-admin-mcp` — [package.json](R/package.json)
- 10 stars, 3 forks, 11 commits on master, MIT. No GitHub releases are published — [GitHub repo page](https://github.com/devladpopov/windows-admin-mcp)
- Last commit 2026-05-18 (from the cloned HEAD). No `.github/` CI directory exists in the tree — [repo tree](https://github.com/devladpopov/windows-admin-mcp/tree/35b2c93050cba8b426cb980fbbf0117729974db6)
- Tool count is 42. The code hard-codes services 6, events 5, scheduler 8, processes 4, network 4, diagnostics 4, safety 6, observability 5, and the setup text prints "(42 tools)". Three resources are also exposed: `system://info`, `system://health`, `system://services`. Each module can be switched off in config (`modules.*`) — [src/index.ts L212, L227-230](R/src/index.ts); [src/resources.ts](R/src/resources.ts); [src/config.ts L24-52](R/src/config.ts)
- The server exits on any platform other than win32 — [src/index.ts L21-24](R/src/index.ts)

**PowerShell invocation and encoding**
- Every call runs `execFile(POWERSHELL_EXE || "powershell.exe", ["-NoProfile","-NonInteractive","-Command", command], {maxBuffer: 10MB, windowsHide: true})`. Each call spawns a fresh process, so there is no session reuse and no `-EncodedCommand`. The script is passed as a raw command-line argument — [src/utils/powershell.ts L6, L21-32](R/src/utils/powershell.ts)
- **Encoding:** the code does nothing about encoding. It never sets `[Console]::OutputEncoding`, never calls `chcp`, and never uses `-OutputFormat`. Node decodes stdout with its default utf8. A grep for `encoding|OutputEncoding|chcp` in `src/` finds no hits — [src/utils/powershell.ts](R/src/utils/powershell.ts)
- **No timeout.** `execFile` is called without `timeout`, so a `Stop-Service` stuck in StopPending or a slow `Get-WinEvent` can block the tool call indefinitely — [src/utils/powershell.ts L22-30](R/src/utils/powershell.ts)
- The helpers handle errors differently. `runPowerShellChecked` throws if *any* stderr text appears, even when the command succeeded. `runPowerShellJson` appends `| ConvertTo-Json -Depth 5` and throws only if stderr is set *and* stdout is empty. It returns `null` for empty output, and a single object rather than a one-item array when there is one result — [src/utils/powershell.ts L34-45](R/src/utils/powershell.ts)
- Input escaping is one function, `escapePsString`, which doubles `'` for embedding inside single quotes. Its safety therefore depends on every interpolation being inside `'...'` — [src/utils/powershell.ts L17-19](R/src/utils/powershell.ts)
- **[local check] Under the default Windows PowerShell 5.1, `ConvertTo-Json` emits enums as integers.** `Get-Service Spooler | Select Name,Status,StartType | ConvertTo-Json` gives `{"Status":4,"StartType":2}`, and `Get-ScheduledTask | Select TaskName,State` gives `"State":3`. As a result, `services_get/list/start/stop/restart/set_startup` and `scheduler_enable/disable/run/create/list` return numeric codes, not strings. Only the observability tools, the bulk tools and `diagnose_service` call `.ToString()` — [services module](R/src/modules/services/index.ts); [observability L82](R/src/modules/observability/index.ts)
  - The codes are ServiceControllerStatus 1=Stopped, 2=StartPending, 3=StopPending, 4=Running, 5=ContinuePending, 6=PausePending, 7=Paused, and ScheduledTask StateEnum 0=Unknown, 1=Disabled, 2=Queued, 3=Ready, 4=Running. These are standard .NET/CIM enum values, recalled from documentation rather than fetched in this session. Spooler=4 (Running) and a Ready task=3 were observed locally and are consistent with them.

**Admin rights**
- The README lists "Administrator privileges (for service control and some event logs)" as a requirement. The code never checks for elevation, so a non-elevated server fails at call time with an access-denied message on stderr — [README.md L233](R/README.md)

**Confirmation mechanism**
- `requestConfirmation()` stores `{id: randomUUID(), tool, params, preview, createdAt, execute}` in a **process-memory `Map`**. Tokens expire after `confirmationTimeoutMs` (default 300,000 ms = 5 min) and are deleted on first use. `confirm_action(id)` runs the stored closure. Tokens do not survive a server restart — [src/safety.ts L14-97](R/src/safety.ts); [src/config.ts L53-55](R/src/config.ts)
- Nothing ties a token to a human. The same MCP client (the LLM) that got the token can call `confirm_action` straight away. The `confirm_action` tool description even tells the model to "Call this tool with that ID to proceed" — [src/modules/safety/index.ts L38-47](R/src/modules/safety/index.ts)
- The "preview" is a fixed English sentence, for example `Will stop service 'X' (force, including dependents)`. It is not a computed state diff and contains no dependents list or current status. The exception is the bulk tools: they resolve the pattern and return matched names with their current status/state before confirmation — [services L76-89](R/src/modules/services/index.ts); [diagnostics services_bulk/scheduler_bulk](R/src/modules/diagnostics/index.ts)
- Confirmation is a single global switch, `safety.requireConfirmation` (default true). `config_reload` re-reads `config.json` from disk, so anyone who can write that file can turn confirmation off at runtime — [src/safety.ts L156-158](R/src/safety.ts); [src/modules/safety/index.ts L20-35](R/src/modules/safety/index.ts)
- Blocklist/allowlist: names are matched case-insensitively with `*`/`?` wildcards. The default blocklist is TrustedInstaller, lsass, csrss, wininit, smss, services, winlogon, svchost. A non-empty allowlist switches to allow-only mode. `checkSafety()` is called **only** by `services_stop`, `services_restart` and `processes_kill`, and for `processes_kill` only when a name (not a PID) is given — [src/config.ts L56-66, L138-166](R/src/config.ts); [processes L78-81](R/src/modules/processes/index.ts)
- The config defines `limits.maxProcessesToKill` (5) and `limits.maxEventsToReturn` (500), but neither is referenced anywhere outside `config.ts`, so they have no effect. Only `maxBulkOperations` (20) is enforced — [src/config.ts L12-16, L68-72](R/src/config.ts)

**Audit log**
- The log is JSONL, written with `appendFileSync`. The default path is `./windows-admin-mcp-audit.jsonl`, resolved against the process **cwd**. Each entry has `{timestamp ISO, tool, params, result: success|error|blocked|pending_confirmation, message?, durationMs?}` — [src/audit.ts L5-41](R/src/audit.ts); [src/config.ts L73-77](R/src/config.ts)
- When the file grows past `maxSizeMB` (50), writing **silently stops**: there is no rotation and no error. Write failures are also swallowed — [src/audit.ts L19-41](R/src/audit.ts)
- What gets logged: `auditedCall` wraps only the six confirmation-gated execute closures, plus `blocked` and `pending_confirmation` events. **These state-changing tools are never audited:** `services_start`, `services_set_startup`, `scheduler_enable`, `scheduler_disable`, `scheduler_run`, `scheduler_create`. No entry records state before or after the change — [services L46-51, L143-148](R/src/modules/services/index.ts); [scheduler L66-105, L122-155](R/src/modules/scheduler/index.ts)

**MCP annotations**
- Tools are registered with the legacy `server.tool(name, description, zodShape, handler)` signature. There are **no `annotations` / `readOnlyHint` / `destructiveHint` / `idempotentHint`** anywhere in `src/`, and grep finds no hits. Return values are text-only `content[]`: no `structuredContent` and no `outputSchema`. "Structured" output here means a JSON string inside a text block — [all module files](R/src/modules)

**Tests**
- There are 5 test files with about 30 `it()` cases. They cover config loading/blocklist, audit read/write, the confirmation map, `escapePsString`, a few `runPowerShell` smoke calls, and the event-ID knowledge base. **No tool handler is tested**: no services/scheduler/process tool tests and no JSON-shape tests. No CI is configured — [test/](https://github.com/devladpopov/windows-admin-mcp/tree/35b2c93050cba8b426cb980fbbf0117729974db6/test)

**Defects found while reading (relevant to Gavel)**
- **`services_bulk` with `action:"Start"` always fails.** It runs `${action}-Service -Name '...' -Force`, but `Start-Service` has no `-Force` parameter. [local check] `Start-Service` Force=False; `Stop-Service` and `Restart-Service` Force=True. `Stop` and `Restart` *always* pass `-Force`, which stops dependent services without saying so — [diagnostics services_bulk](R/src/modules/diagnostics/index.ts)
- **`services_set_startup` with `AutomaticDelayedStart` fails under the default `powershell.exe` 5.1.** The schema offers this value, but [local check] 5.1's `Set-Service -StartupType` enum is `Boot,System,Automatic,Manual,Disabled`. Delayed-start would need `sc.exe config <svc> start= delayed-auto` or pwsh 7 — [services L136-148](R/src/modules/services/index.ts)
- **Input-validation defect (details withheld pending private report to the maintainer) in `scheduler_create`.** This tool is also ungated and unaudited.
- `processes_kill` by name runs `Stop-Process -Name`, which kills **all** matching instances. A PID target skips the blocklist entirely — [processes L65-120](R/src/modules/processes/index.ts)
- Bulk-tool preview/execute race: the matched list is fixed at preview time and is not re-resolved at confirm time. This is good for predictability, but state can drift during the 5-minute window — [diagnostics](R/src/modules/diagnostics/index.ts)
- `services_bulk` does not call `checkSafety`, so a pattern such as `*` (if ≤20 matches) or `Win*` goes through without a blocklist check — [diagnostics](R/src/modules/diagnostics/index.ts)

### Inferences
- The output does not follow a typed contract. Gavel's verifier must normalize enum integers and also accept strings, because different tools return different forms, and it must handle the "object vs one-element array vs null" split.
- Any non-ASCII text, such as localized event messages, service display names or Russian/other-locale Windows output, may arrive as mojibake. That happens whenever the spawned console's output code page is not UTF-8. This machine reports utf-8 for `[Console]::OutputEncoding` [local check], but that depends on system settings (e.g., the "Beta: Use Unicode UTF-8" option) and should not be relied on.
- The confirmation token is a speed bump for a human-in-the-loop *client*, not a guarantee. Gavel must own approval itself and must not expose `confirm_action` to the model.

### Gaps
- The open-issue count and npm download figures were not visible on the fetched GitHub page.
- I did not confirm whether `Stop-Service`'s "Waiting for service ... to stop" WARNING reaches stderr under `-NonInteractive -Command`, or how `runPowerShellChecked` treats it. If it does reach stderr, a slow but successful stop would be reported as an error.
- I did not test how Node's argument quoting interacts with `powershell.exe` 5.1 for scripts containing `"`, such as `diagnose_service`'s `-Filter "Name='...'"`. The code was deliberately not run.

## Q2. Per-tool table (all 42 tools)

### Takeaway
29 tools are read-only. 13 change state: services_start/stop/restart/set_startup, scheduler_enable/disable/run/create/delete, processes_kill, services_bulk and scheduler_bulk, with `confirm_action` as the trigger that executes gated actions. Five state-changing tools call no blocklist check and have no confirmation: services_start, services_set_startup, scheduler_enable, scheduler_disable, scheduler_run. scheduler_create is the sixth ungated one. Most writes do an *immediate* read-back with no settle wait. scheduler_delete and processes_kill return no state at all.

### Cited Findings
Sources for every row: [services](R/src/modules/services/index.ts), [scheduler](R/src/modules/scheduler/index.ts), [processes](R/src/modules/processes/index.ts), [diagnostics](R/src/modules/diagnostics/index.ts), [events](R/src/modules/events/index.ts), [network](R/src/modules/network/index.ts), [observability](R/src/modules/observability/index.ts), [safety module](R/src/modules/safety/index.ts), [src/safety.ts](R/src/safety.ts). "Gate" means a confirm-token (`confirmationId` → `confirm_action`) when `requireConfirmation=true`. No tool supports `-WhatIf`/dry-run, and none carries MCP annotations. "Echo" means the tool re-queries state right after the change, in the same call, with no wait.

#### State-changing tools (13)

| Tool | What it does (cmdlet) | Risk | Preview / gate / WhatIf | Output & echo | Verifier tool in WAM | Async / pending states | Inverse / snapshot | Idempotency & other concerns |
|---|---|---|---|---|---|---|---|---|
| services_start | `Start-Service -Name` | write | **none**: no gate, no blocklist, no audit | JSON `{Name, Status}`; Status is an int in PS5.1 | services_get | Yes. Start-Service waits for Running but can throw on timeout; the service may then sit at StartPending (2) or crash to Stopped (1) seconds later | services_stop | Idempotent if already Running. A later crash shows only after a delay (poll + check event 7031/7034) |
| services_stop | `Stop-Service -Name [-Force]` | destructive | gate + blocklist; static preview string; no dependents listed | `{Name, Status}` after confirm | services_get | Yes: StopPending (3). No timeout, so a hang is possible | services_start (snapshot StartType and **dependent services' Status** first: `-Force` also stops dependents, and services_start does not restart them) | Idempotent if already Stopped. A recovery policy (SCM failure actions) may restart it, so Gavel should verify again after the settle wait |
| services_restart | `Restart-Service [-Force]` | destructive | gate + blocklist; static preview | `{Name, Status}` | services_get | Yes: Stop→Start pending states | None (self-restoring). Snapshot Status of the service and its dependents | Not idempotent in effect (it always bounces). Dependents stopped by `-Force` may not come back |
| services_set_startup | `Set-Service -StartupType` | write | **none** (no gate, blocklist or audit) | `{Name, StartType}`; StartType is an int | services_get / services_list | No (registry write takes effect at once) | Set back to the snapshot StartType | Idempotent. `AutomaticDelayedStart` fails on PS5.1 [local check]. `Get-Service.StartType` in 5.1 cannot show delayed-auto. Disabling a dependency of critical services is not blocked |
| scheduler_enable | `Enable-ScheduledTask -TaskName -TaskPath` | write | **none** | `{TaskName, State}`; State is an int | scheduler_get | No (mostly synchronous) | scheduler_disable | Idempotent. Default path `\` gives "not found" for tasks in subfolders |
| scheduler_disable | `Disable-ScheduledTask` | write | **none** | `{TaskName, State}` | scheduler_get | No. Does not stop an instance that is already Running | scheduler_enable | Idempotent. A running instance keeps running (State may stay 4) |
| scheduler_run | `Start-ScheduledTask` | write (side effects of the task are unknown) | **none** | `{TaskName, State}` read immediately, so it may still be Ready (3) | scheduler_get (LastRunTime/LastTaskResult), scheduler_history | **Yes**: Queued (2) → Running (4) → Ready (3). LastTaskResult 0x41301 (267009) = running, 0x41303 (267011) = has not yet run [values from Task Scheduler docs, not re-fetched] | None (Stop-ScheduledTask exists but is not exposed). The task's own effects are not reversible | Not idempotent (each call is a new run). Disabled tasks fail |
| scheduler_create | `New-ScheduledTaskAction/Trigger` + `Register-ScheduledTask` | write (can be persistence/privilege: `-RunLevel Highest`, arbitrary `execute`) | **none**; no gate, no audit; **input-validation defect (withheld)** | `{TaskName, TaskPath, State}` | scheduler_get | No | scheduler_delete (gated) | Not idempotent: an existing task name causes an error (no `-Force`). Principal/user is not settable, so it defaults to the calling user |
| scheduler_delete | `Unregister-ScheduledTask -Confirm:$false` | destructive | gate (no blocklist); static preview | text "Task 'X' deleted successfully." **No read-back** | scheduler_get (expect not-found) / scheduler_list | No | **No inverse in WAM. Needs a snapshot**: `Export-ScheduledTask` XML before deletion, then `Register-ScheduledTask -Xml` to restore (stored credentials are lost) | Second call errors (not found). Default path `\` |
| processes_kill | `Stop-Process -Id/-Name [-Force]` | destructive | gate; blocklist only by name; preview "Will terminate process X" lists no matching PIDs/count | text "terminated successfully." **No read-back** | processes_get (expect not-found) / processes_list | Slightly: process exit is async, so a short poll is needed | **Irreversible.** Snapshot Path + CommandLine (Win32_Process) to allow a manual relaunch, which is not a true rollback | By name it kills all instances; `maxProcessesToKill` is not enforced. A PID can be reused |
| services_bulk | `Start/Stop/Restart-Service -Force` per match of `Get-Service -Name <pattern>` | destructive | gate. **Best preview in the repo**: matched names + current status; ≤`maxBulkOperations` (20); **no blocklist** | JSON summary with per-service `newStatus` (string, read immediately) | services_get / services_list | Yes (per service) | Per-service inverse from the snapshot taken in the preview response | **Start always fails (invalid `-Force`)**. Stop/Restart always force-stop dependents. Partial failure leaves mixed state |
| scheduler_bulk | Enable/Disable-ScheduledTask per match of `TaskName -like <pattern>` across all paths | write | gate; matched tasks + current state in preview; ≤20 | Summary with per-task `newState` string | scheduler_get / scheduler_list | No | Per-task enable↔disable from the preview snapshot | Pattern matches across *all* folders, including `\Microsoft\Windows\` |
| confirm_action | Runs the stored closure for a confirmationId | (inherits the target's risk) | is the gate itself | the target tool's output | n/a | n/a | n/a | One-shot token, 5-minute TTL, in memory, not bound to a human |

#### Read-only tools (29)

| Tool | What it does | Output | Notes for Gavel (verifier use) |
|---|---|---|---|
| services_list | `Get-Service [-Name pattern]` filtered by Status | JSON array of Name, DisplayName, Status, StartType (ints in 5.1) | Verifier for service state across many services |
| services_get | `Get-Service -Name` + DependentServices, ServicesDependedOn | JSON. Nested dependency objects are serialized to depth 5, so the output is large and noisy | **Primary service verifier.** Lacks delayed-auto, recovery actions, binary path and account (only diagnose_service shows those) |
| scheduler_list | `Get-ScheduledTask [-TaskPath]`, state filter | JSON array of TaskName, TaskPath, State, Description | Existence check after create/delete |
| scheduler_get | Get-ScheduledTask + Get-ScheduledTaskInfo | JSON: State, Triggers (string), Actions, LastRunTime, LastTaskResult, NextRunTime, missed runs | **Primary task verifier.** Default path `\`. Not a full XML snapshot (principal, settings and conditions are missing) |
| scheduler_history | `Get-WinEvent` TaskScheduler/Operational `Data='<taskName>'` | JSON events | The operational log is often disabled. The Data match needs the exact value used in the event (often the full path) |
| processes_list | Get-Process sorted, top N | JSON | Verifier for kill (absence) |
| processes_get | Get-Process by Id or Name | JSON incl. Path | Verifier for kill. No CommandLine (needs Win32_Process) |
| processes_ports | Get-NetTCPConnection + owning process | JSON | Read only |
| events_query | Get-WinEvent -FilterHashtable (log, level, provider, time, keyword) | JSON | Post-change evidence (7036 service state change, 7031/7034 crash) |
| events_logs_list | Get-WinEvent -ListLog * (top 50 by count) | JSON | — |
| events_sources_list | Get-WinEvent -ListProvider * filtered by log | JSON | Slow (enumerates all providers) |
| events_explain | Static lookup in a built-in event-ID table | JSON | No system access |
| events_summary | Event counts by level over N hours | JSON | — |
| events_watch | Delta Critical/Error events since an in-memory watermark | JSON with nextWatermark | Watermark is per server process. Useful for "did errors appear after the change" |
| services_watch | Auto-start services not Running | JSON (strings) | Good post-change regression check |
| system_changes | Events 7045 (new services), 7036 (state changes, max 20), tasks with recent `Date` | JSON | Coarse audit. Task "Date" is the author date, not the registration time |
| error_trends | Hourly Critical/Error counts + trend | JSON | — |
| service_restarts | Restart/crash frequency from 7036/7031/7034 | JSON | Parses an English message regex for 7036, so it breaks on localized Windows |
| diagnose_service | Status, WMI config (account, binary path), events, dependencies, optional port, hypothesis | JSON report | Uses `Get-WmiObject`, which is missing in pwsh 7 (works in default 5.1) |
| system_health | CPU, memory, disk, top processes, recent errors, stopped auto services | JSON | Before/after health snapshot |
| network_ping | Test-Connection | JSON | — |
| network_check_port | Test-NetConnection -Port | JSON | Functional verifier (e.g., "service is listening") |
| network_dns | Resolve-DnsName | JSON | — |
| network_connections | Get-NetTCPConnection (first 100) | JSON | — |
| config_get | Returns the in-memory config | JSON | Gavel should check `requireConfirmation` at startup |
| config_reload | Re-reads config.json | JSON | **Changes the server's safety policy.** Treat as privileged and hide from the model |
| pending_actions | Lists pending confirmations | JSON | — |
| cancel_action | Deletes a pending token | text | Changes only server memory |
| audit_query | Tails the audit JSONL with filters | JSON | Incomplete (ungated writes are missing) |

### Inferences
- Only `services_bulk` and `scheduler_bulk` give a real "what will be touched + current state" preview. Every single-target write either has no preview or a static sentence.
- Every echo is taken immediately, with no wait. That is fine for registry-like changes (startup type, task enable/disable) but not proof of the final state for service start/stop/restart or scheduler_run.

### Gaps
- MCP clients may also see the three resources (`system://info|health|services`), which are read-only. They were not tabulated per tool.

## Q3. Gaps Gavel must fill, and recommendation

### Takeaway
Wrap it: do not adopt it raw, and a full replacement is not needed yet. WAM's read tools already cover most verification. Gavel needs four things on its own side: a manifest (risk class, verifier, settle policy, inverse, snapshot recipe per tool), a handful of extra read-only verifier/snapshot probes, its own human approval gate (never exposing `confirm_action`/`config_reload` to the model), and a blocklist for the ungated writes. Six problems should be patched if the project is forked, or Gavel should refuse those calls in its manifest: the scheduler_create input-validation defect (withheld), the services_bulk Start bug, AutomaticDelayedStart on 5.1, the missing timeout, enum-int output, and the audit gaps.

### Cited Findings
- (a) **State-changing tools with no adequate read-back, and a proposed read-only verifier for each.** All are standard in-box cmdlets; source facts are as cited in Q1/Q2.
  - `scheduler_delete` returns only a text message. Verifier: `Get-ScheduledTask -TaskName X -TaskPath P -ErrorAction SilentlyContinue` should return `$null`. Snapshot first with `Export-ScheduledTask -TaskName X -TaskPath P`, keeping the XML for rollback by `Register-ScheduledTask -Xml`.
  - `processes_kill` returns only a text message. Verifier: `Get-Process -Id <pid> -ErrorAction SilentlyContinue` should return `$null` after a poll (≤5 s). For name targets, record the PID set beforehand and verify each one. Snapshot: `Get-CimInstance Win32_Process -Filter "ProcessId=<pid>" | Select ProcessId,Name,ExecutablePath,CommandLine,ParentProcessId`.
  - `services_start/stop/restart/bulk` echo immediately with no settle. Verifier: poll `(Get-Service X).Status.ToString()` every 500 ms–1 s until it reaches a terminal state (Running/Stopped), timing out after 30–60 s. StartPending/StopPending/ContinuePending/PausePending count as "not yet settled". Add a stability re-check at T+10–30 s, plus `Get-WinEvent @{LogName='System'; Id=7031,7034; StartTime=<t0>}`, to catch a crash right after start. For `-Force`, snapshot `(Get-Service X).DependentServices | Select Name,@{n='Status';e={$_.Status.ToString()}}` and verify each one.
  - `services_set_startup` cannot show delayed-auto in 5.1. Verifier: `Get-CimInstance Win32_Service -Filter "Name='X'" | Select StartMode,DelayedAutoStart` (DelayedAutoStart is exposed on recent Windows), or `Get-ItemProperty HKLM:\SYSTEM\CurrentControlSet\Services\X | Select Start,DelayedAutostart` (Start 2=auto, 3=manual, 4=disabled).
  - `scheduler_run` returns State immediately. Verifier: poll `Get-ScheduledTaskInfo -TaskName X -TaskPath P | Select LastRunTime,LastTaskResult` until LastRunTime > t0, then until LastTaskResult ≠ 267009 (still running). Success means 0.
  - `scheduler_create`'s echo omits the action, trigger and principal. Verifier: `Export-ScheduledTask` XML (or `(Get-ScheduledTask X -TaskPath P).Actions/.Triggers/.Principal`), compared field by field against the requested parameters.
  - `scheduler_enable/disable`: the existing echo is sufficient once the int is normalized (1=Disabled, 3=Ready). For disable, also check that no instance is running: `(Get-ScheduledTask X).State -ne 'Running'`.
- (b) **Tools lacking preview, and how Gavel can compute one.** None of the cmdlets get `-WhatIf` from WAM. [local check] `Start/Stop/Restart/Set-Service`, `Stop-Process` and `Unregister-ScheduledTask` support `-WhatIf` natively, but their WhatIf output is host text ("What if: Performing the operation...") that names the target only. A state-derived preview is more useful than WhatIf:
  - services_start/stop/restart/set_startup: preview = `Get-Service X | Select Name,Status,StartType,DependentServices,ServicesDependedOn` + `Win32_Service` StartMode/DelayedAutoStart/StartName/PathName. Show "Status A → B" and list the dependents that will stop under `-Force`, and any running dependents that would block a non-force stop.
  - scheduler_enable/disable/run/delete: preview = scheduler_get + `Export-ScheduledTask` XML, showing current state, next run time, action command line and whether an instance is Running.
  - scheduler_create: preview = render the would-be task XML or parameter set harness-side. Check whether a task with that name already exists (`Get-ScheduledTask` → conflict). Flag `RunLevel Highest`, executables outside approved paths, and AtStartup/AtLogon persistence.
  - processes_kill: preview = resolve name → list of `{PID, Path, CommandLine, StartTime, owner}` via `Win32_Process`, and convert the request to a PID list so the preview matches what executes. Flag a count above N (WAM's `maxProcessesToKill` is not enforced).
  - Bulk tools: the WAM preview is usable. Gavel should still re-resolve the pattern at approval time and refuse if the set changed.
- (c) **Recommendation: wrap**, with an optional thin fork for the defects.
  - Gavel-side **manifest** (YAML/py) per tool: `risk`, `gate=gavel` (Gavel runs its own approval and calls `confirm_action` itself only after human or policy approval), `preview_probe`, `snapshot_probe`, `verifier` (WAM tool or companion probe + expected predicate), `settle` (poll interval, timeout, pending-state set), `inverse` (tool + args from snapshot) or `rollback=snapshot-restore` or `irreversible→escalate`, `idempotency_key`.
  - **Companion verifier/probe server.** It can be a small Python MCP server or in-process Python calling `pwsh`/`powershell.exe` with `-NoProfile -NonInteractive -EncodedCommand` (base64 UTF-16LE). That avoids quoting problems. It should set `[Console]::OutputEncoding=[Text.UTF8Encoding]::new($false)` first, force `.ToString()` on enums, emit `ConvertTo-Json -Compress`, always wrap results in arrays, and apply a subprocess timeout. Expose read-only probes only: `svc_state`, `svc_config` (Win32_Service + registry), `svc_dependents`, `task_export_xml`, `task_info`, `proc_snapshot`, `events_since(ids, t0)`.
  - **Hide or deny for the model:** `confirm_action`, `cancel_action`, `config_reload`, `scheduler_create` (until the reported defect is fixed, or Gavel strictly allow-lists every argument), and `services_bulk` with `Start`. Use the WAM `allowlist` config (non-empty means allow-only) to limit targets, but remember it is enforced only on 3 tools, so Gavel must enforce target policy for all writes.
  - Run WAM with `requireConfirmation: true` so that even a Gavel bug cannot skip the gate on the 6 gated tools. Set an absolute `audit.path`, and keep Gavel's own authoritative audit with before/after snapshots, because WAM's log misses 6 writers and stops silently at 50 MB.
  - **Fork** only if upstream does not accept fixes. The fixes are small: the privately reported fix, drop `-Force` for Start, add an `execFile` timeout, use UTF-8 output and `.ToString()` enums, add annotations (`readOnlyHint` on 29 tools, `destructiveHint` on stop/restart/kill/delete/bulk), and audit all writers. **Replacing** it is not justified for a first backend: the code base is ~2.3k lines, and Gavel's companion server will already contain most of the PowerShell plumbing. If the companion grows to cover the write paths too, WAM becomes optional.
- **Alternative noted briefly:** `cezarypiatek/PoshMCP` exposes only explicitly whitelisted cmdlets from configured modules/scripts, building schemas from `Get-Command`/`Get-Help`. It requires PowerShell 7+, is MIT-licensed, and has about 5 stars and 4 commits. Its page does not mention WhatIf or confirmation — [PoshMCP repo](https://github.com/cezarypiatek/PoshMCP). It could serve as the generic "verifier probe" host if Gavel prefers to author probes as PowerShell module functions rather than Python.

### Inferences
- The windows-admin-mcp design matches Gavel's loop only at the "confirm" step, and that step is weaker than Gavel's. Snapshot, settle/poll, verify and rollback all have to live in Gavel. WAM is best treated as an *executor plus a library of read tools*.
- Because the echoed state is taken immediately and uses int enums, Gavel's verifier should never trust a write tool's own return value as verification. It should always re-read with a separate probe after the settle policy.
- The small user base (10 stars, 11 commits) and the absence of handler tests mean regressions upstream are likely. Pin the commit or npm version (1.1.0) and run Gavel's verifier tests against a VM.

### Gaps
- I did not fetch Microsoft documentation in this session for the LastTaskResult codes (267009/267011), the ServiceControllerStatus numbering or the `Win32_Service.DelayedAutoStart` availability. They are given from established knowledge and should be confirmed before they are hard-coded.
- I did not check whether `Enable/Disable/Start-ScheduledTask` support `-WhatIf` under `powershell.exe` 5.1. In pwsh 7 [local check], `Get-Command` reported no `WhatIf` parameter for those three.
- I did not check upstream for an open issue or PR about any of the defects above.
