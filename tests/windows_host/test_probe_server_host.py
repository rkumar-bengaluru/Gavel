"""The gavel-probes server on this machine (M4a Task 3), under PowerShell 5.1 and 7, launched by the real
Dispatcher as a stdio child. Read-only: the probes only read, and the only processes started are the server
and its PowerShell children."""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import FakeAdapter, make_response

from gavel.change.executor import InProcessChangeExecutor
from gavel.change.probes import McpProbes
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.profiles import load_profile
from gavel.replay.exact import replay_exact
from gavel.tools import local_registry
from gavel.tools.servers import PROBES_SERVER_NAME, probes_spec
from gavel.verify.normalise import STATUS_NAMES

pytestmark = pytest.mark.windows_host

PROFILE = "test-frontier"
PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
RUN_ID = "01JPROBEHOST00000000000000"
SCRIPTS = Path(__file__).parent / "scripts"


def _harness_reads(events, tool: str) -> list:
    return [e for e in events if e.kind in (kinds.TOOL_DISPATCHED, kinds.TOOL_RESULT)
            and e.payload.get("purpose") == "harness_read" and e.payload.get("tool") == tool]


def test_startup_probe_read_replays_equal(shell, tmp_path):
    profile = load_profile(PROFILE)
    spec = probes_spec(**shell)
    reg = local_registry([spec])
    state = BudgetState()
    run_dir = tmp_path / RUN_ID
    log = EventLog.create(run_dir, RUN_ID)
    ex = InProcessChangeExecutor(reg, servers=[spec])
    p = Pipeline(
        required_interceptors(reg, Budgets(tokens=profile.token_budget), state, ex), log, PRINCIPAL, None,
        registry=reg, servers=[spec], adapter=FakeAdapter(profile, [make_response("done")]), executor=ex,
    )
    try:
        result = asyncio.run(run("hello", profile=profile, port=p, log=log, principal="u", budget_state=state,
                                 extra_fingerprint={"profile_name": PROFILE}))
    finally:
        log.close()
    assert result.status == "completed", log.events[-1].payload
    dispatched, res = _harness_reads(log.events, "probe_host_info")
    assert (dispatched.kind, res.kind) == (kinds.TOOL_DISPATCHED, kinds.TOOL_RESULT)
    assert dispatched.payload["reason"] == "startup" and res.payload["is_error"] is False, res.payload
    facts = json.loads(res.payload["text"])
    assert set(facts) == {"ps_version", "ps_edition", "os_build", "elevated"}  # elevated: M4b-1 T8 (D25)
    assert isinstance(facts["elevated"], bool)
    assert facts["ps_version"].startswith("5.1" if shell["shell"] == "powershell" else "7.")
    assert facts["ps_edition"] == ("Desktop" if shell["shell"] == "powershell" else "Core")
    report = replay_exact(run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff


async def test_executor_port_reads_real_probe(shell, tmp_path):
    spec = probes_spec(**shell)
    servers = [spec]
    reg = local_registry(servers)
    log = EventLog.create(tmp_path / "live")
    ex = InProcessChangeExecutor(reg, servers=servers)
    p = Pipeline(required_interceptors(reg, Budgets(tokens=10**9), BudgetState(), ex), log, PRINCIPAL, None,
                 registry=reg, servers=servers, executor=ex)
    try:
        await p.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": p.fingerprint()}}})
        await p.agent_startup()
        before = len(log.events)
        state = await McpProbes.for_servers(ex._ports.read, servers).svc_state("EventLog")
        added = log.events[before:]
    finally:
        await p.aclose()
        log.close()
    assert state["name"] == "EventLog" and state["status"] in STATUS_NAMES
    assert [e.kind for e in added] == [kinds.TOOL_DISPATCHED, kinds.TOOL_RESULT]
    for e in added:
        assert (e.payload["purpose"], e.payload["reason"]) == ("harness_read", "probe")
        assert (e.payload["server"], e.payload["tool"]) == (PROBES_SERVER_NAME, "probe_svc_state")


_STRIPPED_CHILD = """
import json, sys
from pathlib import Path
from gavel.windows.ps import run
from gavel.windows.probes import run_host_info, run_probe
shell, pwsh_path, scripts = sys.argv[1], (sys.argv[2] or None), Path(sys.argv[3])
first = run("first_task", {}, timeout_s=60, shell=shell, pwsh_path=pwsh_path, scripts_root=scripts)
out = {"first_fault": first.fault, "first": first.value, "stderr": first.stderr[-500:]}
if first.fault is None and first.value:
    out["task_info"] = run_probe("task_info", first.value[0], shell=shell, pwsh_path=pwsh_path, timeout_s=60)
out["host"] = run_host_info(shell=shell, pwsh_path=pwsh_path, timeout_s=60)
print(json.dumps(out))
"""


def test_cdxml_module_and_pwsh_resolve_under_the_stripped_env(shell):
    """With env exactly probes_spec's (no PSModulePath, NODE_OPTIONS or POWERSHELL_EXE), the ScheduledTasks
    CDXML cmdlets still load and the resolved pwsh still starts (Task 1 review). This is stricter than
    production, where stdio_client also merges get_default_environment() (PATH, APPDATA, ...): the safe
    direction."""
    env = dict(probes_spec(**shell).env)
    proc = subprocess.run(
        [sys.executable, "-c", _STRIPPED_CHILD, shell["shell"], shell["pwsh_path"] or "", str(SCRIPTS)],
        env=env, capture_output=True, timeout=240, check=False,
    )
    assert proc.returncode == 0, proc.stderr.decode("utf-8", "replace")
    out = json.loads(proc.stdout)
    assert out["first_fault"] is None and len(out["first"]) == 1, out
    assert set(out["task_info"]) == {"state", "last_run", "last_result", "next_run"}
    assert out["host"]["ps_edition"] == ("Desktop" if shell["shell"] == "powershell" else "Core")
