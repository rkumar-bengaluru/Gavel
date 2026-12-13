"""The ChangeExecutor seam (Task 10; design 4.11, 6.2, 6.3): state-derived preview and snapshot over WinSim."""

from __future__ import annotations

import ast
import json
import tomllib
from pathlib import Path

import pytest
from change_fixtures import call, live, replay

from gavel.change.executor import InProcessChangeExecutor
from gavel.change.replay import RecordedClock, ReplayChangeExecutor
from gavel.change.types import (
    ExecutorPorts,
    InverseAction,
    MonotonicClock,
    Preview,
    ProbeError,
    Receipt,
    ShadowWrite,
    SnapshotRef,
)
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.intercept.contract import ReplayDivergence
from gavel.tools import local_registry

ROOT = Path(__file__).resolve().parents[2]

STOP_TEXT = (
    "Stop service Spooler (Druckwarteschlange für café). Status now: Running. Start mode: Automatic.\n"
    "Running dependents: Fax, PrintNotify.\n"
    "-Force will also stop: Fax, PrintNotify"
)


def _probe_reads(log: EventLog) -> list:
    return [e for e in log.events if e.kind == kinds.TOOL_DISPATCHED and e.payload.get("reason") == "probe"]


async def test_preview_from_real_state(tmp_path):
    lv = await live(tmp_path)
    try:
        c = call(lv.pipeline.registry, "services_stop", {"name": "Spooler", "force": True})
        pv = await lv.executor.preview(c, step_id="step-1")
    finally:
        await lv.pipeline.aclose()
    assert pv.facts["running_dependents"] == ["Fax", "PrintNotify"]
    assert pv.text == STOP_TEXT
    assert pv.facts == {
        "name": "Spooler", "display_name": "Druckwarteschlange für café", "status": "Running",
        "start_mode": "Automatic",
        "dependents": [{"name": "Fax", "status": "Running"}, {"name": "PrintNotify", "status": "Running"}],
        "running_dependents": ["Fax", "PrintNotify"], "force": True,
    }
    assert pv.hash == sha256_hex(pv.facts)
    assert pv.undo == ("services_start Spooler", "services_start Fax", "services_start PrintNotify")
    ev = next(e for e in lv.log.events if e.kind == kinds.PREVIEW_GENERATED)
    assert ev.payload == {"call_id": "c1", "tool": "services_stop", "args_hash": c.args_hash, "preview_hash": pv.hash}
    assert ev.step_id == "step-1"
    blob = lv.log.blobs.get_json(ev.blobs["preview"])
    assert blob == {"facts": pv.facts, "text": pv.text, "undo": list(pv.undo), "hash": pv.hash}
    assert lv.executor.cached_preview("step-1", "c1", c.args_hash) == pv
    assert lv.executor.cached_preview("step-2", "c1", c.args_hash) is None  # keyed by (step_id, call.id) (C7)
    assert lv.executor.cached_preview("step-1", "c1", "other") is None


async def test_preview_without_force(tmp_path):
    lv = await live(tmp_path)
    try:
        pv = await lv.executor.preview(call(lv.pipeline.registry, "services_stop", {"name": "Spooler"}), step_id="s")
    finally:
        await lv.pipeline.aclose()
    assert pv.facts["force"] is False
    assert pv.text.endswith("Will fail if running dependents exist.")


async def test_preview_case_insensitive_name_uses_canonical(tmp_path):
    lv = await live(tmp_path)
    try:
        pv = await lv.executor.preview(call(lv.pipeline.registry, "services_stop", {"name": "spooler"}), step_id="s")
    finally:
        await lv.pipeline.aclose()
    assert pv.facts["name"] == "Spooler"
    assert pv.text.startswith("Stop service Spooler (")


async def test_preview_unknown_service_fails_closed(tmp_path):
    lv = await live(tmp_path)
    try:
        c = call(lv.pipeline.registry, "services_stop", {"name": "NoSuchSvc"})
        with pytest.raises(ProbeError):
            await lv.executor.preview(c, step_id="s")
        with pytest.raises(ProbeError):
            await lv.executor.snapshot(c, None, step_id="s")
    finally:
        await lv.pipeline.aclose()
    assert not [e for e in lv.log.events if e.kind in (kinds.PREVIEW_GENERATED, kinds.SNAPSHOT_TAKEN)]


async def test_snapshot_scope_and_inverse(tmp_path):
    lv = await live(tmp_path)
    try:
        c = call(lv.pipeline.registry, "services_stop", {"name": "Spooler", "force": True})
        snap = await lv.executor.snapshot(c, None, step_id="step-1")
    finally:
        await lv.pipeline.aclose()
    assert list(snap.scope) == ["service:Spooler", "service:Fax", "service:PrintNotify"]
    assert snap.inverse == (
        InverseAction("services_start", {"name": "Spooler"}),
        InverseAction("services_start", {"name": "Fax"}),
        InverseAction("services_start", {"name": "PrintNotify"}),
    )
    assert snap.reversible is True
    assert snap.scope["service:Spooler"]["status"] == "Running"
    assert snap.scope["service:Spooler"]["start_mode"] == "Automatic"
    assert [d["name"] for d in snap.scope["service:Spooler"]["dependents"]] == ["Fax", "PrintNotify"]
    assert snap.recovery == {"actions": [], "reset_s": 86400, "non_crash_failures": False}  # stability: derived
    assert snap.triggers == []


async def test_start_snapshot_expands_depends_on(tmp_path):
    lv = await live(tmp_path)
    try:
        snap = await lv.executor.snapshot(call(lv.pipeline.registry, "services_start", {"name": "Fax"}), None,
                                          step_id="s")
    finally:
        await lv.pipeline.aclose()
    assert list(snap.scope) == ["service:Fax", "service:Spooler"]
    assert snap.inverse == (InverseAction("services_stop", {"name": "Fax"}),)


async def test_start_inverse_stops_depends_on_that_was_stopped(tmp_path):
    """M4a Task 12: a depends_on entry Stopped at snapshot time is stopped again by the restore."""
    lv = await live(tmp_path)
    for n in ("Fax", "PrintNotify", "Spooler"):
        lv.state.get(n).status = "Stopped"
    try:
        snap = await lv.executor.snapshot(call(lv.pipeline.registry, "services_start", {"name": "Fax"}), None,
                                          step_id="s")
    finally:
        await lv.pipeline.aclose()
    assert snap.inverse == (InverseAction("services_stop", {"name": "Fax"}),
                            InverseAction("services_stop", {"name": "Spooler"}))


async def test_snapshot_logs_blob(tmp_path):
    lv = await live(tmp_path)
    try:
        c = call(lv.pipeline.registry, "services_stop", {"name": "Spooler", "force": True})
        snap = await lv.executor.snapshot(c, None, step_id="step-3")
    finally:
        await lv.pipeline.aclose()
    ev = next(e for e in lv.log.events if e.kind == kinds.SNAPSHOT_TAKEN)
    assert ev.step_id == "step-3"
    assert ev.payload == {
        "call_id": "c1", "scope": ["service:Spooler", "service:Fax", "service:PrintNotify"], "reversible": True,
        "inverse": [{"tool": "services_start", "args": {"name": n}} for n in ("Spooler", "Fax", "PrintNotify")],
    }
    assert ev.blobs["snapshot"] == snap.ref
    blob = lv.log.blobs.get_json(snap.ref)
    assert blob["scope"] == snap.scope and blob["reversible"] is True
    assert blob["recovery"] == snap.recovery and blob["triggers"] == snap.triggers
    assert blob["inverse"] == ev.payload["inverse"]
    assert snap.ref == sha256_hex(blob)
    # Probes run once per scope resource (3 probes each) plus svc_recovery and svc_triggers of the target.
    tools = [e.payload["tool"] for e in _probe_reads(lv.log)]
    assert len(tools) == 11 and tools[-2:] == ["sim_probe_svc_recovery", "sim_probe_svc_triggers"]


async def test_shadow_snapshot_raises(tmp_path):
    lv = await live(tmp_path)
    try:
        c = call(lv.pipeline.registry, "services_stop", {"name": "Spooler"})
        before = len(lv.log.events)
        with pytest.raises(ShadowWrite):
            await lv.executor.snapshot(c, None, step_id="s", shadow=True)
        with pytest.raises(ShadowWrite):
            await lv.executor.dispatch(c, None, None, None, step_id="s", shadow=True)
        with pytest.raises(ShadowWrite):
            await lv.executor.rollback(c, None, None, step_id="s", shadow=True)
        assert len(lv.log.events) == before  # no I/O at all
    finally:
        await lv.pipeline.aclose()


async def test_bind_once_and_unbound_fails_closed(tmp_path):
    ex = InProcessChangeExecutor(local_registry())
    c = call(local_registry(), "services_stop", {"name": "Spooler"})
    with pytest.raises(RuntimeError):
        await ex.preview(c, step_id="s")

    async def nope(*a, **k):
        raise AssertionError

    ports = ExecutorPorts(read=nope, act=nope, append=nope, put_blob=lambda obj: "x", put_bytes=lambda b: "x",
                          origin_run_id="r")
    ex.bind(ports)
    with pytest.raises(RuntimeError):
        ex.bind(ports)
    assert ex.fingerprint() == {"id": "inprocess", "authority": "gavel"} and ex.authority == "gavel"
    assert isinstance(ex.clock, MonotonicClock)


async def test_pipeline_fingerprint_has_executor(tmp_path):
    lv = await live(tmp_path)
    await lv.pipeline.aclose()
    assert lv.pipeline.fingerprint()["executor"] == {"id": "inprocess", "authority": "gavel"}
    with pytest.raises(RuntimeError):  # the Pipeline already bound it
        lv.executor.bind(lv.executor._ports)


def test_receipt_to_json():
    r = Receipt(call="services_stop#s12", outcome="mismatch", certainty="exact", state_check="x",
                harness_action="rolled back", recovery_tools=("services_get", "escalate"), you_may="stop")
    assert r.to_json() == {"gavel_receipt": {
        "call": "services_stop#s12", "outcome": "mismatch", "certainty": "exact", "state_check": "x",
        "harness_action": "rolled back", "recovery_tools": ["services_get", "escalate"], "you_may": "stop"}}
    json.dumps(r.to_json())


def test_preview_is_frozen():
    pv = Preview(facts={}, text="", undo=(), hash=sha256_hex({}))
    with pytest.raises(AttributeError):
        pv.text = "x"  # type: ignore[misc]


# --- replay -----------------------------------------------------------------------------------------------


def _events(tmp_path: Path, payloads: list[tuple[str, dict]]) -> list:
    log = EventLog.create(tmp_path / "clock")
    for kind, payload in payloads:
        log.append(kind, payload, actor="harness", on_behalf_of="u")
    log.close()
    return log.events


async def test_recorded_clock_serves_in_order_and_diverges_when_exhausted(tmp_path):
    rec = _events(tmp_path, [
        (kinds.SETTLE_POLLED, {"clock_reads": [1.0, 2.5]}),
        (kinds.TOOL_RESULT, {"clock_reads": [99.0]}),  # not a clock-bearing kind
        (kinds.VERIFICATION_COMPLETED, {"clock_reads": [4.0]}),
        (kinds.SETTLE_POLLED, {"clock_reads": [7]}),
    ])
    clock = RecordedClock(rec)
    assert [clock.now() for _ in range(4)] == [1.0, 2.5, 4.0, 7.0]
    await clock.sleep(1e9)  # returns at once
    with pytest.raises(ReplayDivergence) as exc:
        clock.now()
    assert (exc.value.step, exc.value.expected, exc.value.got) == (0, "a recorded clock read", "none left")
    assert clock.divergence is exc.value


async def test_recorded_clock_malformed_reading_diverges(tmp_path):
    clock = RecordedClock(_events(tmp_path, [(kinds.SETTLE_POLLED, {"clock_reads": ["x"]})]))
    with pytest.raises(ReplayDivergence):
        clock.now()


def test_replay_executor_needs_recorded_executor(tmp_path):
    rec = _events(tmp_path, [(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": {}}}})])
    with pytest.raises(ReplayDivergence):
        ReplayChangeExecutor(local_registry(), rec)


async def test_replay_executor_takes_recorded_authority(tmp_path):
    port = {"executor": {"id": "broker-stub", "authority": "broker"}}
    rec = _events(tmp_path, [(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": port}}})])
    ex = ReplayChangeExecutor(local_registry(), rec)
    assert ex.authority == "broker" and ex.fingerprint() == port["executor"]
    assert isinstance(ex.clock, RecordedClock)


async def test_executor_contract_suite(tmp_path):
    """The same preview and snapshot from the in-process executor live and from ReplayChangeExecutor over the
    recording (design 4.11 contract tests; D7: the probe reads are served at the transport)."""
    lv = await live(tmp_path)
    reg = lv.pipeline.registry
    stop = call(reg, "services_stop", {"name": "spooler", "force": True}, "c1")
    start = call(reg, "services_start", {"name": "Fax"}, "c2")
    try:
        pv = await lv.executor.preview(stop, step_id="step-1")
        snap = await lv.executor.snapshot(stop, pv, step_id="step-1")
        snap2 = await lv.executor.snapshot(start, None, step_id="step-2")
    finally:
        await lv.pipeline.aclose()
    rp, rex = await replay(tmp_path, lv)
    try:
        rpv = await rex.preview(stop, step_id="step-1")
        rsnap = await rex.snapshot(stop, rpv, step_id="step-1")
        rsnap2 = await rex.snapshot(start, None, step_id="step-2")
    finally:
        await rp.aclose()
    assert rp.replay_divergence is None
    assert (rpv, rsnap, rsnap2) == (pv, snap, snap2)
    assert rex.fingerprint() == lv.executor.fingerprint() and rex.authority == "gavel"
    strip = ("ts", "run_id", "hash", "prev_hash", "mode")
    a = [{k: v for k, v in e.to_dict().items() if k not in strip} for e in lv.log.events]
    b = [{k: v for k, v in e.to_dict().items() if k not in strip} for e in rp.log.events]
    assert a == b


def test_change_package_imports_no_mcp():
    """Design 4.10: gavel.change and gavel.verify reach a server only through the ports the Pipeline binds."""
    for pkg in ("change", "verify"):
        for path in sorted((ROOT / "gavel" / pkg).glob("*.py")):
            tree = ast.parse(path.read_text(encoding="utf-8"))
            mods = {n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
            mods |= {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names}
            assert not {m for m in mods if m == "mcp" or m.startswith(("mcp.", "gavel.mcp", "mcp_types"))}, path
            names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
            assert not names & {"harness_read", "_dispatcher", "call_tool"}, path
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["importlinter"]
    for contract in config["contracts"][:2]:
        assert {"gavel.change", "gavel.verify"} <= set(contract["source_modules"])


async def test_replay_pipeline_without_executor_fails_closed(tmp_path):
    """A replay Pipeline built without executor= must not settle on MonotonicClock (it would really sleep): its
    default executor's clock refuses every reading, so verify fails before any sleep, and no probe is sent: the one
    probe it tries is refused by the Dispatcher (nothing listed), and since M4a Task 6b that refusal is logged."""
    from gavel.change.types import DispatchResult
    from gavel.intercept.contract import Principal, TransportResult
    from gavel.intercept.pipeline import Pipeline

    log = EventLog.create(tmp_path / "r")
    p = Pipeline([], log, Principal(user="u", host="h", elevation="standard", session_id="s"), None, "replay",
                 registry=local_registry())
    with pytest.raises(RuntimeError, match="ReplayChangeExecutor"):
        p.executor.clock.now()
    with pytest.raises(RuntimeError, match="ReplayChangeExecutor"):
        await p.executor.clock.sleep(5)
    c = call(local_registry(), "services_stop", {"name": "Spooler"})
    snap = SnapshotRef(ref="r", scope={"service:Spooler": {"name": "Spooler", "status": "Running", "dependents": []}},
                       inverse=(), reversible=True, recovery={}, triggers=[])
    before = len(log.events)
    with pytest.raises(RuntimeError, match="ReplayChangeExecutor"):
        await p.executor.verify(c, DispatchResult(TransportResult("ok", False, {}), 1, "ik", "dispatched"), snap,
                                step_id="s")
    new = [(e.kind, e.payload.get("interceptor"), e.payload.get("reason")) for e in log.events[before:]]
    assert new == [("decision.made", "dispatch@1", "not_a_harness_read")]  # logged, never dispatched
