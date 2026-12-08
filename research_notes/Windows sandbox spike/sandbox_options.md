# Spike: isolated, revertible Windows test environment for Gavel

Research date: 2026-12-08. Research only; nothing was installed or changed on the host.
Tags: **[V]** = verified against an official/primary source during this spike; **[S]** = secondary source (press, forum, aggregator); **[U]** = unverified / my inference — check before relying on it.

## Host recap (measured by caller)

Ryzen 9 5900HX 8C/16T, 31 GB RAM, 145 GB free, Windows 11 **Home Single Language** build 26300, Windows hypervisor already running (WSL2 + Docker Desktop, VBS/HVCI on). No Hyper-V Manager, no Sandbox, no third-party hypervisor.

Key consequence: because the Windows hypervisor is always on (WSL2, VBS/HVCI), every third-party type-2 hypervisor on this box will run through the Windows Hypervisor Platform (WHP) API, not direct AMD-V. Hyper-V itself is the only "native" option, and it needs Pro.

---

## 1. Windows Sandbox / Windows 11 Pro upgrade

**Home support.** Not supported. Learn: "Windows Sandbox is currently not supported on Windows Home edition"; supported editions are Pro, Enterprise, Pro Education/SE, Education. **[V]** <https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/>

**Hyper-V on Home.** "The Hyper-V role can't be installed on Windows 10 Home or Windows 11 Home." Requires Pro or Enterprise. **[V]** <https://learn.microsoft.com/en-us/windows-server/virtualization/hyper-v/get-started/install-hyper-v>

**Unofficial DISM enablement on Home.** Community batch scripts `dism /online /add-package` the Containers*.mum packages from `%SystemRoot%\servicing\Packages` and then enable `Containers-DisposableClientVM`. This is **unsupported by Microsoft**, licence-wise outside entitlement (Sandbox entitlement comes with Pro/Enterprise/Education licences **[V]**), and reports include "feature name unknown" on Insider builds, error 0x800f0920 and a boot loop **[S]** (Beebom, Winaero comments, Microsoft Q&A). Host is on an Insider-range build (26300) which makes package-matching even less predictable. **Verdict: do not do this** on the daily-driver laptop.

**Upgrade to Pro: cost.**
- Microsoft documents Home -> Pro via product key or Store purchase (`ms-windows-store://windowsupgrade/`), reboot required. **[V]** <https://learn.microsoft.com/en-us/windows/deployment/upgrade/windows-edition-upgrades>. The table lists "Home"; it does not explicitly list Home *Single Language* — confirm the Store offers the upgrade on this device before buying **[U]**.
- USD: Home->Pro Store upgrade is commonly cited as US$99 (some answers say $99–$129 by region) **[S]** (Microsoft Q&A community answers, not an official price page).
- INR: Microsoft India store listing for full Windows 11 Pro showed **₹16,515 incl. GST** in search snippets **[S]**; the page itself timed out on fetch, and the *upgrade* price in INR could not be confirmed **[U]**. The exact figure is shown on-device via Settings > System > Activation > Upgrade (opens the Store in INR).
- Avoid grey-market keys (₹260–₹2,000 listings) — licence validity questionable.

**What Pro unlocks.**
- Hyper-V (VMs, standard + production checkpoints, Hyper-V PowerShell module, PowerShell Direct, Default Switch NAT). **[V]**
- Windows Sandbox and, on 24H2+, the `wsb` CLI. **[V]**

**`wsb` CLI (Windows 11 24H2+, Store-delivered Sandbox)** **[V]** <https://learn.microsoft.com/en-us/windows/security/application-security/application-isolation/windows-sandbox/windows-sandbox-cli>
- `wsb start [--id] [-c/--config "<Configuration>...</Configuration>"]` -> returns sandbox ID
- `wsb list`
- `wsb exec --id <ID> -c <command> -r <ExistingLogin|System> [-d <dir>]` -> returns **exit code only**. "Currently, there is no support for process I/O" (no stdout). `ExistingLogin` needs an active session (do `wsb connect` first); `System` works headless.
- `wsb share --id <ID> -f <hostPath> -s <sandboxPath> [-w/--allow-write]`
- `wsb stop --id <ID>`, `wsb connect --id <ID>`, `wsb ip --id <ID>`
- Common: `--raw` (JSON output) — so Python can `subprocess.run(["wsb","start","--raw"])` and parse.

**Sandbox fitness for Gavel.**
- It is a real Windows kernel with SCM, Task Scheduler, registry, event log, admin (WDAGUtilityAccount is admin; `-r System` available). Services/tasks/registry changes inside it work in principle **[U — not tested; general Windows behaviour]**. Restart *inside* the sandbox preserves state since 22H2 **[V]**.
- Limitations **[V]**: disposable only — closing discards everything; **no snapshots/mid-state checkpoints**; **one instance at a time**; guest OS is always the **same build as the host** (here an Insider build, no Server SKU); optional features ("Turn Windows features on/off") not supported inside; exec gives no stdout (work around via a writable shared folder or by running sshd/MCP inside and talking over `wsb ip`).
- Every run needs re-bootstrap (Node 18+, windows-admin-mcp, OpenSSH) via a logon command or `wsb exec`, adding ~1–3 min/run **[U estimate]** unless Node is shared read-only from the host.
- Good as a **cheap smoke-test tier**, not as the main fidelity environment.

---

## 2. Oracle VirtualBox 7.2.x

- **Latest:** 7.2.22 (20 Oct 2026, security maintenance); 7.2.20 (22 Sep 2026), 7.2.18 (15 Sep 2026). **[V]** <https://www.virtualbox.org/wiki/Changelog>
- **Licence:** base package GPLv3 (free incl. commercial). Extension Pack under **PUEL v12 (22 Jul 2024)**: personal/educational only; *any* commercial use needs a paid Enterprise licence, and the evaluation right was removed. **[V]** <https://www.virtualbox.org/wiki/Downloads>. Gavel does not need the Extension Pack (it adds USB 2/3 passthrough, VRDE, disk encryption, etc.); vTPM/EFI Secure Boot are in the base package since 7.0 **[U — believed, confirm in manual]**.
- **Coexistence with the running Windows hypervisor:** VirtualBox detects it and runs via Hyper-V/WHP ("NEM" mode, green-turtle icon). The manual lists running alongside Hyper-V as a known source of poor performance and recommends turning off Hyper-V/VMP/WHP — which here would kill WSL2/Docker and VBS. **[V/S]** (manual text via Debian source of 7.2.2 docs). Forum reports: with VBS/HVCI on, VBox is forced into NEM even with Hyper-V features off; hangs/black screens reported on 7.2.10 with HVCI **[S]** (Whonix forum); on AMD hosts the log shows "fall back to NEM: AMD-V is not available" and slow Windows 11 guests **[S]**. 7.2.0 improved CPU feature reporting/xsave under Hyper-V; 7.2.14 another Hyper-V xcr0 fix **[V changelog]**. Net: works, but slower and less stable than native; expect several-x slower guest disk/CPU-heavy ops **[U magnitude]**.
- **Windows 11 guest:** TPM 2.0 + Secure Boot emulation since 7.0 **[S]**; 7.2.x fixed Win11 guest BSOD (7.2.8), Secure Boot DBX update bug-check (7.2.14) **[V changelog]**.
- **Snapshots** **[V]** (VBoxManage reference): `VBoxManage snapshot <vm> take <name> [--live]`, `... restore <name>`, `... restorecurrent`. Restore requires VM powered off/saved; snapshots taken while running include memory state, so restore + `startvm` resumes the saved state.
- **Guest exec** **[V]**: `VBoxManage guestcontrol <vm> run --exe=... --username=... --passwordfile=... --wait-stdout --wait-stderr --timeout=... -- args` (needs Guest Additions; captures stdout/stderr and exit code). Also `copyto`/`copyfrom`.
- **Python:** shell out to `VBoxManage` (simplest, most robust) or the SDK's `vboxapi` COM bindings (needs pywin32) **[U]**.

## 3. VMware Workstation Pro

- **Licensing:** free for commercial, educational and personal use since 11 Nov 2024 (Broadcom KB 368667) **[S — KB page wouldn't render for fetch; widely reported, incl. Broadcom's own announcement quoted by press]**. Download requires a free **Broadcom support account** (support.broadcom.com) **[S]**.
- **Current line:** 25H2 (Oct 2025, calendar versioning, HW version 22, USB 3.2, Hyper-V/WHP detection, new `vmcli`), 25H2u1 fixes incl. "VMs quitting unexpectedly on Windows hosts with Hyper-V enabled" **[S]**. Anything newer (e.g. "26H1") seen only in unverified guides **[U]**.
- **Coexistence:** since 15.5.5 uses WHP ("ULM" mode) automatically when Hyper-V is on **[S, VMware blog 2020]**. Broadcom KB 389469: with Hyper-V/VBS on, Workstation uses "the slower Hyper-V APIs ... reducing performance" **[S — KB snippet]**; KB 417896 on post-24H2 performance degradation exists but could not be read **[U]**. No nested virtualization under Hyper-V in 25H2 **[S]**. Forum claims WHP mode less stable on AMD **[S, single forum post]**.
- **Snapshots/guest ops:** `vmrun -T ws snapshot <vmx> <name>`, `vmrun -T ws revertToSnapshot <vmx> <name>` (leaves VM powered off or suspended — follow with `vmrun start`), `vmrun -T ws -gu <user> -gp <pw> runProgramInGuest <vmx> <exe> [args]`, `runScriptInGuest`, `copyFileFromHostToGuest`/`copyFileFromGuestToHost`. Requires VMware Tools. **[S — Fusion docs + older vmrun PDF; syntax stable for years]**. `runProgramInGuest` returns exit code, not stdout **[U]**.
- **Win11 guest:** vTPM supported (requires VM encryption, which in Workstation can be "partial" since 17) **[U]**.

## 4. QEMU + WHPX

- WHPX is documented and maintained (x86_64 tested from Win10 2004; arm64 needs 24H2 + 2025 updates) **[V]** <https://www.qemu.org/docs/master/system/whpx.html>. Known limits: poor performance with legacy VGA, no MMX/SSE/AVX-based MMIO decode, IRQ-chip caveats. **[V]**
- Win11 guest needs OVMF Secure Boot + a TPM 2.0 emulator (swtpm is not a first-class Windows build) **[U]**; snapshots via qcow2 `savevm/loadvm` through QMP. Workable for experts, but highest setup effort and least-tested path on Windows hosts. **Fallback only.**

## 5. Guest images

- **Windows 11 Enterprise evaluation:** 90 days, **ISO only** (no VHDX), Enterprise and Enterprise LTSC, x64, no product key. Expired/non-activated: black wallpaper, "not genuine" notice, **hourly shutdown**. Page currently references 26H2 and states a Microsoft account sign-in is required during setup (local account "at final release") **[V]** <https://www.microsoft.com/en-us/evalcenter/download-windows-11-enterprise>. LTSC eval is a good choice for a quieter, more deterministic client guest (no inbox Store apps churn) **[U judgement]**.
- **Windows Server 2025 evaluation:** 180 days, ISO (multi-language) **and VHD (English)**; must activate online within the first 10 days or it auto-shuts down; run Windows Update after install. OpenSSH Server is installed by default on 2025 **[V]** <https://www.microsoft.com/en-us/evalcenter/download-windows-server-2025>, <https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh_install_firstuse>.
- **Prebuilt "Windows 11 development environment" VMs:** effectively **discontinued** — `developer.microsoft.com/windows/downloads/virtual-machines` now 301-redirects to the generic "Windows developer tools" page with no VM downloads **[V, redirect observed]**; pulled Oct 2024, partially restored, then gone **[S]**.
- **Eval + snapshot licensing:**
  - Rearm: `slmgr /rearm` (+reboot) resets the eval timer; count is limited (sources disagree: 2 for Win10/11 Enterprise eval vs "up to 6"; Server eval ~3–5) **[S, conflicting]**. Check `slmgr /dlv`.
  - Reverting a snapshot restores the guest's licensing store (incl. rearm count) but **wall-clock time keeps moving**; expiry is evaluated against the real clock after time sync, so reverting does **not** extend the evaluation **[U — inference]**. Server: activate *before* taking the golden checkpoint so the 10-day rule never bites.
  - Practical policy: fully script the golden image build (autounattend + post-install script) and rebuild every ~80 days (client) / ~170 days (Server). Eval licences are for evaluation/testing — fits a test harness; don't use for production **[U — read the eval EULA]**.

## 6. Host <-> guest connection for the MCP server

windows-admin-mcp: Node 18+, PowerShell 5.1+, admin needed; launched as a local command (`npx -y windows-admin-mcp`) — the README names no transport, so treat it as **stdio-only** **[S/U]**. It has a confirm-ID flow for destructive ops, process blocklist, bulk cap 20, JSONL audit log **[S, README]**.

MCP spec 2025-11-25: two standard transports, stdio and Streamable HTTP; HTTP servers MUST validate Origin **[V]** <https://modelcontextprotocol.io/specification/2025-11-25/basic/transports>.

| Option | How | Pros | Cons |
|---|---|---|---|
| **A. stdio over OpenSSH (recommended)** | Gavel's MCP stdio client spawns `ssh -T -i key gavel@<guest> windows-admin-mcp` (pre-installed globally in the golden image, no npx fetch) | Server runs on real guest; Gavel, logs, Ollama stay on host and survive revert; key auth; no extra HTTP auth/Origin work; trivially recorded (tee stdio JSON-RPC to a log for replay); OpenSSH is built-in on Server 2025 and a capability on Win11 **[V]** | Network-dependent: tests that break guest networking/firewall kill the channel (use PowerShell Direct as out-of-band recovery); admin-token behaviour of SSH logon for admin users should be checked **[U]** |
| B. PowerShell Direct (Hyper-V only) | `Invoke-Command -VMName ... -Credential` over VMBus | Works "regardless of network configuration" **[V]**; ideal for read-only probes, setup, and post-test verification even if guest network is broken | Not a byte-stream pipe for stdio MCP (could be bridged, awkward); host needs Hyper-V admin; PowerShell-on-host dependency |
| C. WinRM / PS remoting | pywinrm or `Invoke-Command -ComputerName` | Mature, Python libs | Not a streaming stdin/stdout transport; NTLM/HTTPS config; larger attack surface |
| D. Streamable HTTP | Run an stdio->HTTP bridge in the guest (e.g. a proxy like mcp-proxy/supergateway **[U]**) on a host-only network | Survives reconnects, multi-client | Extra moving part; must bind to internal NIC, enforce Origin + auth token; more nondeterminism (sessions, SSE) |
| E. Gavel inside the guest | Whole harness in VM | Strongest host isolation | Revert wipes run logs unless shipped out first; guest needs to reach Ollama on host anyway; slows iteration |

Deterministic replay notes: always revert to the *same* checkpoint (taken with memory state, so boot-time nondeterminism is gone); keep the guest off the internet (internal/NAT switch with no default route or with firewall rules) and disable Windows Update / Defender scheduled scans / telemetry tasks in the golden image so background services don't drift; record the full JSON-RPC stream on the host; sync guest clock at start of each run (or record the time offset) because restoring a memory checkpoint resumes with stale time until integration services resync **[U]**.

Host safety: guest on an Internal or NAT switch, no writable host shares, separate guest admin credentials, SSH key usable only for the guest account. The MCP server never runs on the host.

## 7. Cloud alternative (brief)

- Azure Standard_D4s_v5 (4 vCPU/16 GB), Windows, pay-as-you-go: **$0.386/h Central India, $0.376/h East US**; Spot Windows ~$0.071/h Central India **[V — Azure Retail Prices API queried 2026-12-08]**. Plus managed disk + snapshot storage (small, cents/GB-month **[U]**).
- Revert = create disk from snapshot + swap OS disk (or rebuild from image): minutes, not seconds **[U]**; no memory-state restore. Scriptable from Python (`azure-mgmt-compute`). AWS EC2 Windows similar order of magnitude (~$0.3–0.4/h for 4 vCPU/16 GB **[U]**); EBS snapshots/`CreateReplaceRootVolumeTask` for revert.
- Good for CI later; poor for a tight local loop with Ollama on the laptop (latency, cost per run, internet exposure).

## 8. Recommendation

### Ranking for this host

| Rank | Option | Cost | Setup | Revert speed | Fidelity | Automation |
|---|---|---|---|---|---|---|
| 1 | **Upgrade to Win 11 Pro + Hyper-V VMs (Win11 Ent LTSC eval + Server 2025 eval), standard checkpoints** | ~US$99 one-off (INR on device) | Medium (½–1 day) | **~5–20 s** (apply checkpoint w/ memory + start) **[U estimate]** | Highest; native hypervisor, no WHP penalty; client + Server | PowerShell Hyper-V module + PowerShell Direct + SSH; first-party |
| 2 | VMware Workstation Pro 25H2 (free) on WHP | Free (Broadcom acct) | Medium | ~10–60 s (revert + start) **[U]** | Good, but WHP mode slower; AMD stability reports | `vmrun` CLI |
| 3 | VirtualBox 7.2.22 (GPL base) on WHP/NEM | Free | Medium | ~10–60 s **[U]** | Good OS fidelity, but NEM slow/flaky with HVCI on AMD | `VBoxManage` (best CLI incl. stdout capture) |
| 4 | Windows Sandbox (after Pro) | included with Pro | Low | Fresh start ~10–30 s, but re-bootstrap each run | Client only, host build only, no checkpoints, 1 instance | `wsb` CLI, no stdout |
| 5 | Cloud (Azure/AWS) | ~$0.38/h + storage | Medium | minutes | High (Server); client SKUs awkward | SDKs |
| 6 | QEMU+WHPX | Free | High | fast (loadvm) | Uncertain for Win11 (TPM) | QMP |

If the Pro upgrade is not acceptable, choose **#2 or #3** without disabling VBS/WSL; pick VirtualBox if stdout capture from `guestcontrol` matters, VMware if it proves more stable on this AMD box — run a 30-minute bake-off of both before committing **[U]**. Do **not** turn off HVCI/Hyper-V on the host just to speed up a type-2 hypervisor.

### Step-by-step plan (top choice: Pro + Hyper-V)

1. **Upgrade edition**: Settings > System > Activation > Upgrade (or `ms-windows-store://windowsupgrade/`), confirm the Single Language -> Pro offer and INR price, buy, reboot. Back up first.
2. **Enable Hyper-V** (admin PowerShell): `Enable-WindowsOptionalFeature -Online -FeatureName Microsoft-Hyper-V -All`, reboot **[V]**. Add the user to the local **Hyper-V Administrators** group so Gavel can drive VMs without running elevated.
3. **Cap WSL2/Docker memory** in `%UserProfile%\.wslconfig` (e.g. `memory=4GB`) so the RAM budget below holds **[U value]**.
4. **Network**: `New-VMSwitch -Name GavelInternal -SwitchType Internal` (+ optional `New-NetNat` for controlled outbound during image build only). Golden images get internet only while being built.
5. **Download eval media**: Windows 11 Enterprise (LTSC) eval ISO; Windows Server 2025 eval VHD or ISO (Evaluation Center links above).
6. **Create VMs** (Gen 2, Secure Boot, vTPM for Win11):
   - `gavel-w11`: 4 vCPU, **6 GB static RAM** (disable Dynamic Memory for reproducible checkpoints), 64 GB dynamic VHDX.
   - `gavel-srv25`: 2–4 vCPU, **4 GB static RAM**, 48 GB dynamic VHDX (Server Core is lighter; Desktop Experience if the MCP tools need GUI-only components **[U]**).
   - `Set-VM -CheckpointType Standard` (memory-inclusive; production checkpoints power the VM off on apply **[V/S]**).
   - `Set-VMKeyProtector -NewLocalKeyProtector; Enable-VMTPM` for Win11 **[U — standard Hyper-V cmdlets]**.
7. **Install guests** with an autounattend.xml (local admin, no OOBE prompts — note the Win11 eval's MS-account requirement **[V]**; test whether unattend bypasses it **[U]**). Script post-install: activate (Server within 10 days), Windows Update once, then disable WU/Defender scans/telemetry tasks, install Node LTS, `npm i -g windows-admin-mcp@<pinned>`, install/enable OpenSSH Server, drop Gavel's public key in `C:\ProgramData\ssh\administrators_authorized_keys` (with correct ACL), create any test fixtures (dummy services/tasks/registry keys).
8. **Golden checkpoint**: boot to idle, let it settle ~5 min, then `Checkpoint-VM -Name gavel-w11 -SnapshotName clean-v1`. Same for Server. Record checkpoint IDs + image build hash in Gavel config.
9. **Bake time-box**: calendar reminder/automation to rebuild images before eval expiry.

### Python snapshot/revert control flow

```python
import subprocess, json

PS = ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command"]

def ps(cmd: str) -> str:
    r = subprocess.run(PS + [cmd], capture_output=True, text=True, timeout=300)
    if r.returncode != 0:
        raise RuntimeError(r.stderr)
    return r.stdout

def revert(vm: str, snap: str):
    # Stop hard (state is disposable), apply memory-inclusive checkpoint, resume.
    ps(f"Stop-VM -Name '{vm}' -TurnOff -Force -ErrorAction SilentlyContinue; "
       f"Restore-VMSnapshot -VMName '{vm}' -Name '{snap}' -Confirm:$false; "
       f"Start-VM -Name '{vm}'")

def wait_ready(vm: str, user: str, pw_file: str):
    # Out-of-band readiness probe over VMBus (works even if guest net is broken).
    ps(f"$c = Import-Clixml '{pw_file}'; "
       f"Invoke-Command -VMName '{vm}' -Credential $c -ScriptBlock {{ (Get-Service sshd).Status }}")

def run_case(case):
    vm, snap = case.vm, case.snapshot           # e.g. "gavel-w11", "clean-v1"
    revert(vm, snap)
    wait_ready(vm, ...)
    # optional: resync guest clock, capture pre-state probe via PowerShell Direct
    # MCP over stdio-over-SSH (Python MCP SDK stdio_client):
    #   StdioServerParameters(command="ssh",
    #       args=["-T","-i",KEY,"-o","StrictHostKeyChecking=yes",
    #             f"gavel@{GUEST_IP}","windows-admin-mcp"])
    try:
        result = gavel.run(case)                 # tool calls, transcripts logged on host
        verdict = verify_via_powershell_direct(vm, case.expectations)  # read-only probes
    finally:
        collect_artifacts(vm)                    # Copy-Item -FromSession: event logs, MCP audit JSONL
        revert(vm, snap)                         # leave the VM clean for the next case
    return result, verdict
```

Equivalent one-liners if a type-2 hypervisor is used instead:
- VirtualBox: `VBoxManage controlvm gavel-w11 poweroff` -> `VBoxManage snapshot gavel-w11 restore clean-v1` -> `VBoxManage startvm gavel-w11 --type headless`.
- VMware: `vmrun -T ws revertToSnapshot C:\VMs\gavel-w11\gavel-w11.vmx clean-v1` -> `vmrun -T ws start ...vmx nogui`.

**Expected revert time** (all **[U estimates]**, measure in the spike): Hyper-V standard checkpoint apply ≈ 2–5 s + resume from saved memory ≈ 3–10 s (6 GB state on NVMe) + SSH reachable ≈ 2–5 s ⇒ **~10–20 s per case**. Cold boot fallback (production checkpoint / off-state) ≈ 30–90 s. WHP-based VirtualBox/VMware likely 1.5–3x slower.

### RAM / disk budget (31 GB host, Ollama Qwen3-8B on host)

| Consumer | RAM |
|---|---|
| Host Windows + apps + VBS | ~6–8 GB |
| WSL2/Docker (capped) | ≤4 GB (0 if Docker stopped during runs) |
| Ollama Qwen3-8B Q4_K_M (~5 GB weights + KV cache for ~8–16k ctx), if on CPU/RAM | ~6–8 GB **[U]** (less system RAM if the laptop's dGPU holds it) |
| `gavel-w11` | 6 GB static |
| `gavel-srv25` | 4 GB static |
| **Total, both guests up** | **~26–30 GB** — tight; run **one guest at a time** (~20–24 GB) by default |

Disk: Win11 VHDX ~25–30 GB used, Server ~15–20 GB, each memory-inclusive checkpoint adds a `.vmrs` ≈ guest RAM (6/4 GB) plus AVHDX differencing growth (reset on each revert), ISO/VHD downloads ~11 GB ⇒ **~60–80 GB** of the 145 GB free. Keep VMs on C: (only drive) and prune old checkpoints.

### Risks / open items
- INR upgrade price and Single Language -> Pro eligibility: confirm on device. **[U]**
- Host is on build 26300 (Insider-range); Hyper-V/Sandbox behaviour on Insider builds may change between flights.
- SSH-as-admin token elevation for windows-admin-mcp service control: verify in the spike. **[U]**
- windows-admin-mcp transport assumed stdio-only. **[U]**
- Eval expiry vs revert: confirm empirically (check `slmgr /dlv` after revert). **[U]**
