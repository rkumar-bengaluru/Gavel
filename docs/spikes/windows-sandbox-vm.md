# Spike: revertible Windows test environment

Status: **recommendation, awaiting owner decision**. Date: 2026-12-08.
Answers design decision 15.10. Full sourced notes: [`research_notes/Windows sandbox spike/sandbox_options.md`](../../research_notes/Windows%20sandbox%20spike/sandbox_options.md).

## Why

Gavel's tests deliberately change Windows services, scheduled tasks, processes and the registry. They must not run on the dev laptop. Each test needs a guest that is reset to a known clean state before it starts, under the control of Gavel's Python code.

## The host (measured)

| Fact | Value | Consequence |
|---|---|---|
| Edition | Windows 11 **Home Single Language**, build 26300 | Windows Sandbox and Hyper-V are not available |
| CPU / RAM | Ryzen 9 5900HX (8C/16T), 31 GB | One guest at a time is comfortable |
| GPU | RTX 3060 Laptop, 6 GB VRAM | Qwen3-8B Q4 (~5 GB) runs mostly in VRAM, which takes pressure off RAM |
| Disk | 145 GB free on C: | Two guests and their checkpoints need about 60–80 GB |
| Virtualization | Enabled in firmware; the Windows hypervisor is already running (WSL2 + memory integrity) | VirtualBox and VMware can only run through the slower Windows Hypervisor Platform |
| Installed | Docker Desktop (Linux engine), Ollama, winget; no VirtualBox, VMware or QEMU | Nothing to undo |

## Options ranked

| # | Option | Cost | Revert | Fidelity | Automation | Main issue |
|---|---|---|---|---|---|---|
| 1 | **Upgrade to Windows 11 Pro + Hyper-V VMs** | ~US$99, one-off (INR price shown in Settings › Activation, not confirmed) | ~10–20 s (estimated) | Real Windows 11 and Server 2025 | `Restore-VMSnapshot` plus PowerShell Direct (guest access without networking) | Costs money; must confirm the upgrade is offered for Home *Single Language* |
| 2 | VMware Workstation Pro | Free since Nov 2024 (Broadcom account required) | tens of seconds | Same guests | `vmrun snapshot / revertToSnapshot / runProgramInGuest` | Slower under the Windows hypervisor; reports of instability on AMD |
| 3 | VirtualBox 7.2 | Free (GPLv3 base) | tens of seconds | Same guests | `VBoxManage snapshot restore`, `guestcontrol run` | Its own manual warns of poor performance next to Hyper-V; hangs reported with memory integrity on AMD |
| 4 | Windows Sandbox (needs Pro) | Included with Pro | Always starts clean (no checkpoints) | Host build only, no Server | `wsb start/exec/stop`; `exec` returns only an exit code | Good for quick smoke tests only |
| 5 | Azure Windows VM | ~$0.38/h (Spot ~$0.07/h) | Minutes (rebuild disk from snapshot) | Any | Azure CLI | Later, for CI |
| 6 | QEMU + WHPX | Free | Slow | Win11 needs a separate TPM emulator | Scriptable | Most setup work |

Rejected: the unofficial DISM trick that enables Sandbox or Hyper-V on Home. It is unsupported, breaks the licence and has reports of boot loops. Also rejected: turning off memory integrity or WSL2 to speed up VirtualBox or VMware, because that weakens the host to make testing faster.

## Recommendation

1. **Preferred:** upgrade to Windows 11 Pro and use Hyper-V. It has the fastest revert, runs a Server 2025 guest, lets the harness inspect the guest out-of-band through PowerShell Direct even if a test breaks its network, and adds Windows Sandbox for smoke tests. Gavel can control VMs without running elevated by adding the user to the *Hyper-V Administrators* group.
2. **If you don't want to pay:** a one-hour bake-off of VMware Workstation Pro against VirtualBox on this laptop, measuring revert time and stability with memory integrity left on. Gavel's environment controller would be the same either way; only the backend changes.

## Shape of the test environment (either option)

```
host (dev laptop)                              guest VM (reverted per test)
┌──────────────────────────────┐   ssh -T      ┌───────────────────────────────┐
│ Gavel harness + event log    │──────────────▶│ windows-admin-mcp (stdio,     │
│ Ollama (Qwen3-8B on RTX 3060)│   stdio MCP   │   pinned version)             │
│ EnvController (Python)       │               │ Gavel probe scripts (.ps1)    │
│   revert / start / wait /    │──────────────▶│ OpenSSH server, Node          │
│   collect logs               │  PowerShell   │ no internet (internal switch) │
└──────────────────────────────┘  Direct (OOB) └───────────────────────────────┘
```

- Gavel, its logs and the model stay on the host, so reverting the guest never loses evidence.
- MCP runs over SSH as stdio (`ssh -T gavel@guest npx windows-admin-mcp`). Nothing listens on an HTTP port.
- Ground-truth checks and log collection use a separate channel (PowerShell Direct on Hyper-V, `guestcontrol`/`runProgramInGuest` otherwise), independent of the model's tools.

Guests:

| VM | Image | vCPU | RAM | Disk |
|---|---|---|---|---|
| `gavel-w11` | Windows 11 Enterprise LTSC evaluation (90 days) | 4 | 6 GB | 64 GB, grows as used |
| `gavel-srv25` | Windows Server 2025 evaluation (180 days) | 2–4 | 4 GB | 48 GB, grows as used |

Microsoft's prebuilt dev VMs are discontinued, so the golden image is built from an ISO by script: answer file, then activate, update once, disable Windows Update, install Node, the pinned WAM version, OpenSSH and a key, then checkpoint `clean-v1`. Reverting does not reset the evaluation clock, so the image build must be scripted and re-run roughly every 80 days (W11) or 170 days (Server).

Per-test control flow (`EnvController`, Hyper-V backend):

```text
Stop-VM -TurnOff -Force ; Restore-VMSnapshot -VMName gavel-w11 -Name clean-v1 -Confirm:$false ; Start-VM
wait until PowerShell Direct answers and sshd is up
run Gavel episode (MCP over ssh)
read-only ground-truth probes via PowerShell Direct  → final-state grading
copy out WAM audit log + probe outputs into the event log
revert again
```

Run one guest at a time. With Qwen3-8B mostly in VRAM and WSL2/Docker capped at 4 GB in `.wslconfig`, the budget is roughly 6–8 GB for host apps, 4 GB for WSL2, 1–3 GB of RAM for Ollama and 6 GB for one guest. That leaves plenty of headroom.

## To verify during setup (all estimates until measured)

- The Pro upgrade is offered for Home Single Language on this device, and the INR price.
- Revert-to-ready time (target ≤ 20 s) and cold boot time.
- Whether an SSH session as a local admin gets a full (non-filtered) token for service control.
- That WAM uses only stdio transport.
- How evaluation expiry behaves after reverts.

## Next steps once you choose

1. Pro route: back up, upgrade the edition, enable Hyper-V, create an internal switch, cap WSL2 memory. I'd give you the exact commands; enabling features and upgrading need you to run them elevated.
2. Script the golden image (`tools/vm/build-golden.ps1`) and `EnvController` with a Hyper-V backend and a stub backend for WinSim.
3. Measure revert time, then mark design decision 15.10 as closed.
