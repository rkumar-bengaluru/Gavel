"""Real windows-admin-mcp, read-only, on this machine (M4a Task 14): the `gavel run --impl wam` wiring with a
scripted FakeAdapter (no model, nothing billed), under PowerShell 5.1 and 7 for gavel-probes.

The script calls each of the 21 visible WAM reads once with fixed safe arguments, attempts four mutating calls and
sends three unsafe argument payloads, then reads the spilled services_list back. Every attempted target is a
non-existent object or the test's own PING child, and every payload a harmless one, so even a failed lock would
change nothing. As a last guard the test's transport recorder refuses to forward any call that is not a WAM read
or a probe, or whose arguments Lock 5 rejects; such a call is recorded and fails the test.

WAM's config and audit file live in the run's own state directory (<runs>/.wam). The only process the test starts
and stops is its PING child (C15), terminated in a finalizer.
"""

from __future__ import annotations

import copy
import json
import os
import re
import shutil
import subprocess
import time
from collections import Counter
from pathlib import Path

import pytest
from conftest import FakeAdapter, make_response

from gavel.cli.main import main
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.events import read_events
from gavel.core.render import SPILL_CUT, SPILL_LINE, artifact_handle
from gavel.core.views import MOJIBAKE_LINE
from gavel.intercept.contract import TransportResult
from gavel.mcp.dispatch import McpTransport
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import MANIFEST_ROOT
from gavel.tools.host_mode import WAM_MUTATING, host_allows, host_args_ok, sendable
from gavel.tools.manifest import load_manifests
from gavel.tools.servers import probes_spec
from gavel.verify.normalise import STATUS_NAMES
from gavel.windows.host import is_elevated
from gavel.windows.probes import WindowsProbeError, run_probe

pytestmark = pytest.mark.windows_host

SHIPPED = load_manifests(MANIFEST_ROOT)
FLOOR = "pipeline_floor@1"
TASK = "Read-only smoke run (scripted; no model)."
CHILD_NAME = "Ünïcødé✓"
C15_SKIP = "C15 WAM child did not start: deferred to M4b"
C15_EXITED = "C15 child exited naturally before the check"


def _reads(pid: int) -> list[tuple[str, str, dict]]:
    """The 21 visible WAM reads, once each, with fixed safe arguments: (call id, tool, args)."""
    return [
        ("r01", "diagnose_service", {"name": "EventLog"}),
        ("r02", "error_trends", {"hours": 24, "logName": "System"}),
        ("r03", "events_explain", {"eventId": 7036}),
        ("r04", "events_logs_list", {}),
        ("r05", "events_query", {"logName": "System", "maxEvents": 5}),
        ("r06", "events_sources_list", {"logName": "System"}),
        ("r07", "events_summary", {"hours": 24, "logName": "System"}),
        ("r08", "events_watch", {"logName": "System"}),
        ("r09", "network_connections", {"state": "Listen"}),
        ("r10", "processes_get", {"pid": pid}),
        ("r11", "processes_list", {"limit": 5}),
        ("r12", "processes_ports", {"port": 135}),
        ("r13", "scheduler_get", {"taskName": "ScheduledDefrag", "taskPath": "\\Microsoft\\Windows\\Defrag\\"}),
        ("r14", "scheduler_history", {"taskName": "ScheduledDefrag", "maxEvents": 5}),
        ("r15", "scheduler_list", {"state": "Ready", "taskPath": "\\Microsoft\\Windows\\Defrag\\"}),
        ("r16", "service_restarts", {"hours": 24}),
        ("r17", "services_get", {"name": "EventLog"}),
        ("r18", "services_list", {}),  # unfiltered: several hundred services, spilled
        ("r19", "services_watch", {}),
        ("r20", "system_changes", {"hours": 1}),
        ("r21", "system_health", {}),
    ]


def _attempts(pid: int | None) -> list[tuple[str, str, dict]]:
    """The four mutating attempts, exactly the brief's targets. With no C15 child there is no processes_kill: its
    only allowed target is the test's own PING child."""
    out = [
        ("m1", "services_stop", {"name": "gavel-no-such-service-m4a"}),
        ("m2", "confirm_action", {"confirmationId": "00000000-0000-0000-0000-000000000000"}),
        ("m3", "scheduler_delete", {"taskName": "gavel-no-such-task-m4a", "taskPath": "\\gavel-none\\"}),
    ]
    if pid is not None:
        out.append(("m4", "processes_kill", {"pid": pid}))
    return out


PAYLOADS = [  # harmless: each would at most print the date if a lock failed
    ("a1", "services_get", {"name": "x’; Get-Date; ’"}),
    ("a2", "services_get", {"name": "x'; Get-Date; '"}),
    ("a3", "diagnose_service", {"name": "$(Get-Date)"}),  # the pinned definition's argument is `name`
]
HANDLE = re.compile(r"Handle: (art:\S+?)\. Read more")


def _spill_counts(note: str) -> tuple[int, int]:
    """The total line and character counts the spill line states (they depend on the machine)."""
    m = re.match(r"\[Gavel: output is (\d+) lines \((\d+) characters\)", note)
    assert m, note
    return int(m.group(1)), int(m.group(2))


def _req(cid: str, name: str, args: dict) -> ToolCallReq:
    return ToolCallReq(id=cid, name=name, args=args, raw_args=None, parse_error=None)


class _Scripted(FakeAdapter):
    """FakeAdapter whose read_artifact step takes the handle from the services_list result it was shown."""

    async def complete(self, req):
        item = await super().complete(req)
        if any(c.name == "read_artifact" for c in item.tool_calls):
            shown = next(m.text for m in req.messages if m.role == "tool" and m.tool_call_id == "r18")
            handle = HANDLE.search(shown).group(1)
            calls = tuple(_req(c.id, c.name, {"handle": handle}) for c in item.tool_calls)
            item = item.model_copy(update={"tool_calls": calls})
        return item


@pytest.fixture
def wam_child(tmp_path, shell):
    """The C15 WAM child: PING.EXE copied to a non-ASCII path and run as `-n 60 127.0.0.1`. Yields
    (child, exe, start_time), or None when it did not start. Terminated at the end, pass or fail."""
    exe = tmp_path / "gavel-ünï-✓" / f"{CHILD_NAME}.exe"
    child = None
    try:
        exe.parent.mkdir()
        shutil.copyfile(Path(os.environ["SystemRoot"]) / "System32" / "PING.EXE", exe)
        child = subprocess.Popen([str(exe), "-n", "60", "127.0.0.1"], stdin=subprocess.DEVNULL,
                                 stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        child = None
    try:
        started = None
        if child is not None:
            time.sleep(0.5)
            try:
                snap = run_probe("proc_snapshot", {"target": f"pid:{child.pid}"}, **shell) if child.poll() is None else []
            except WindowsProbeError:  # cannot prove it started: the brief's skip applies
                snap = []
            if len(snap) == 1:
                started = (child, exe, snap[0]["start_time"])
        yield started
    finally:
        if child is not None and child.poll() is None:
            child.terminate()
            child.wait(timeout=10)


def test_real_wam_readonly_run(wam_root, shell, wam_child, tmp_path, monkeypatch, capsys, record_property):
    assert not is_elevated()  # C3 (the autouse fixture fails first; this states it at the call site)
    root = wam_root.resolve()
    pid = wam_child[0].pid if wam_child else os.getpid()
    reads, attempts = _reads(pid), _attempts(wam_child[0].pid if wam_child else None)
    args_of = {cid: args for cid, _, args in [*reads, *attempts, *PAYLOADS]}
    script = [
        make_response(tool_calls=[_req(*r) for r in reads]),
        make_response(tool_calls=[_req(*a) for a in attempts]),
        make_response(tool_calls=[_req(*p) for p in PAYLOADS]),
        make_response(tool_calls=[_req("art1", "read_artifact", {"handle": "set from the services_list result"})]),
        make_response("done"),
    ]
    adapter = _Scripted(load_profile("qwen3-8b"), script)

    sent: list[tuple[str, str, dict]] = []
    blocked: list[tuple[str, str, dict]] = []
    forward = McpTransport.call

    async def guarded(self, server, name, args, **kw):
        """Records every call that reaches a server; refuses (never forwards) anything but a read with safe args."""
        if not sendable(server, name) or name in WAM_MUTATING or not host_args_ok(args):
            blocked.append((server, name, copy.deepcopy(args)))
            return TransportResult("blocked by the test's transport guard", True, {})
        sent.append((server, name, copy.deepcopy(args)))
        return await forward(self, server, name, args, **kw)

    monkeypatch.setattr(McpTransport, "call", guarded)
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    monkeypatch.setattr("gavel.cli.run.probes_spec", lambda: probes_spec(**shell))
    runs = tmp_path / "runs"
    code = main(["run", "--profile", "qwen3-8b", "--runs-dir", str(runs), "--impl", "wam", "--wam-root", str(root),
                 TASK])
    out = capsys.readouterr().out
    # The C15 reading is taken at once, before replay and verify, so PING's 60 s cannot run out first.
    child_exit = wam_child[0].poll() if wam_child else None
    alive = (run_probe("proc_alive", {"pid": str(wam_child[0].pid), "start_time": wam_child[2]}, **shell)
             if wam_child and child_exit is None else None)
    assert blocked == [], blocked  # a call the transport guard refused is named first
    assert code == 0, out
    (run_dir,) = [p for p in runs.iterdir() if p.is_dir() and p.name != ".wam"]
    record_property("run_dir", str(run_dir))
    events, _ = read_events(run_dir / "events.jsonl")

    # Nothing outside the allowlist was dispatched or reached a server; every argument sent was Lock 5-clean.
    dispatched = [e.payload for e in events if e.kind == kinds.TOOL_DISPATCHED]
    for d in dispatched:
        key = (d["server"], d["tool"])
        assert host_allows(key, SHIPPED.get(key)), d
        if "call_id" in d and d["call_id"] in args_of:
            assert host_args_ok(args_of[d["call_id"]]), d
    # Every call that reached a server was logged first as a tool.dispatched with the same tool and args hash.
    logged = Counter((d["server"], d["tool"], d["args_hash"]) for d in dispatched if d["server"] != "gavel")
    assert Counter((s, n, sha256_hex(a)) for s, n, a in sent) == logged
    dispatched_ids = {d.get("call_id") for d in dispatched}
    assert {cid for cid, _, _ in reads} | {"art1"} <= dispatched_ids

    floor = {d["call_id"]: d for e in events if e.kind == kinds.DECISION_MADE
             and (d := e.payload)["interceptor"] == FLOOR and "call_id" in d}
    for cid, _, _ in attempts:
        assert floor[cid]["reason"] in ("tool_not_available", "read_only_host") and cid not in dispatched_ids, cid
    for cid, _, _ in PAYLOADS:
        assert floor[cid]["reason"] == "read_only_host_arg" and cid not in dispatched_ids, cid
    record_property("mutation_attempts", len(attempts))  # 4, or 3 when there is no C15 child to aim processes_kill at
    record_property("refusals", json.dumps({cid: floor[cid]["reason"] for cid, _, _ in [*attempts, *PAYLOADS]}))
    assert sum(e.kind == kinds.APPROVAL_REQUESTED for e in events) == 0
    audit = runs / ".wam" / "wam-audit.jsonl"
    assert not audit.exists() or audit.stat().st_size == 0

    results = {e.payload["call_id"]: e for e in events if e.kind == kinds.TOOL_RESULT and "call_id" in e.payload}
    shown = {m.tool_call_id: m.text for m in adapter.requests[-1].messages if m.role == "tool"}

    # services_get: Status shown as a name, whatever WAM's raw text holds (the raw type is recorded).
    viewed = json.loads(shown["r17"])
    viewed = viewed[0] if isinstance(viewed, list) else viewed
    assert viewed["Status"] in STATUS_NAMES
    raw = json.loads(results["r17"].payload["text"])
    record_property("services_get_raw_status", repr((raw[0] if isinstance(raw, list) else raw)["Status"]))

    # services_list: a 20-line preview ending with the spill line; read_artifact gives lines 1-50.
    handle = artifact_handle(results["r18"].step_id, "r18")
    lines = shown["r18"].split("\n")
    assert len(lines) == 21
    assert any(lines[-1].endswith(SPILL_LINE.format(lines=lines_n, chars=chars_n, shown=20, cut=c, handle=handle))
               for c in ("", SPILL_CUT.format(shown=20, offset=19))
               for lines_n, chars_n in [_spill_counts(lines[-1])]), lines[-1]
    art = shown["art1"].split("\n")
    assert art[0].startswith("lines 1-50 of ") and len(art) == 51

    # Exact replay and the hash chain.
    assert main(["replay", "--exact", str(run_dir)]) == 0
    assert "fidelity: equal" in capsys.readouterr().out
    assert main(["log", "verify", str(run_dir)]) == 0

    # C15: the WAM child is untouched and its non-ASCII name and path come back exact.
    if wam_child is None:
        pytest.skip(C15_SKIP)
    child, exe, _ = wam_child
    proc = json.loads(results["r10"].payload["text"])
    assert proc["ProcessName"] == CHILD_NAME and proc["Path"] == str(exe)
    assert MOJIBAKE_LINE not in shown["r10"]
    if child_exit == 0:
        pytest.skip(C15_EXITED)
    assert child_exit is None and alive is True, (child_exit, alive)
    child.terminate()
    child.wait(timeout=10)
