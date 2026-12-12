"""also_changed and the effects/also_changed payload of verification.completed (M3c Task 2)."""

from __future__ import annotations

from change_fixtures import call
from scenario.harness import fake_model, human, run_scenario
from test_settle import REG, Events, FakeWam, Script, _dispatched, _settle, _snap

from gavel.bench.winsim.clock import ManualClock
from gavel.change.facts import also_changed
from gavel.change.settle import Stability, settle_and_verify
from gavel.core import kinds
from gavel.core.events import read_events
from gavel.tools.manifest import Effect

STOPPED = Effect(resource="x", field="status", equals="Stopped")


def test_also_changed_lists_dependents_stopped_with_target():
    effects = [("service:Spooler", STOPPED), ("service:Fax", STOPPED), ("service:PrintNotify", STOPPED)]
    before = {"service:Spooler": {"status": "Running"}, "service:Fax": {"status": "Running"},
              "service:PrintNotify": {"status": "Stopped"}}
    assert also_changed(effects, before, "service:Spooler") == [
        {"resource": "service:Fax", "field": "status", "from": "Running", "to": "Stopped"}]


def test_also_changed_is_case_insensitive_and_skips_missing_and_valueless():
    effects = [("service:spooler", STOPPED), ("service:fax", STOPPED), ("service:Gone", STOPPED),
               ("service:Fax", Effect(resource="x", field="status", absent=True))]
    before = {"service:Spooler": {"status": "Running"}, "service:Fax": {"status": "Running"}}
    assert also_changed(effects, before, "service:Spooler") == [
        {"resource": "service:fax", "field": "status", "from": "Running", "to": "Stopped"}]
    assert also_changed(effects, {}, "service:Spooler") == []


async def _verify(reads, snap):
    ev = Events()
    c = call(REG, "services_stop", {"name": "Spooler", "force": True})
    effects = [("service:Spooler", STOPPED), ("service:Fax", STOPPED)]
    await settle_and_verify(
        c, _settle(), effects, [], snap, Script(reads), ManualClock(), ev, Stability(0.0, "fixed", {}),
    )
    (v,) = ev.of(kinds.VERIFICATION_COMPLETED)
    return v


async def test_verified_settle_logs_effects_and_also_changed():
    snap = _snap({"service:Spooler": {"name": "Spooler", "status": "Running", "start_mode": "Automatic"},
                  "service:Fax": {"name": "Fax", "status": "Running", "start_mode": "Automatic"}})
    v = await _verify([{"service:Spooler": "Stopped", "service:Fax": "Stopped"}], snap)
    assert v["outcome"] == "verified"
    assert v["effects"] == [{"resource": "service:Spooler", "field": "status", "equals": "Stopped"},
                            {"resource": "service:Fax", "field": "status", "equals": "Stopped"}]
    assert v["also_changed"] == [{"resource": "service:Fax", "field": "status", "from": "Running", "to": "Stopped"}]


async def test_also_changed_empty_unless_verified_and_with_a_snapshot():
    snap = _snap({"service:Spooler": {"name": "Spooler", "status": "Running", "start_mode": "Automatic"},
                  "service:Fax": {"name": "Fax", "status": "Running", "start_mode": "Automatic"}})
    v = await _verify([{"service:Spooler": "Stopped", "service:Fax": "Running"}], snap)
    assert v["outcome"] == "mismatch" and v["also_changed"] == [] and len(v["effects"]) == 2
    v = await _verify([{"service:Spooler": "Stopped", "service:Fax": "Stopped"}], None)  # a restore verify
    assert v["outcome"] == "verified" and v["also_changed"] == []


def _verifications(run_dir):
    events, _ = read_events(run_dir / "events.jsonl")
    return [e.payload for e in events if e.kind == kinds.VERIFICATION_COMPLETED]


def test_forced_stop_logs_effects_and_also_changed(tmp_path):
    run_dir = run_scenario(tmp_path, "clean", adapter=fake_model(), approvals=human())
    v = next(p for p in _verifications(run_dir) if p["outcome"] == "verified"
             and any(e["resource"] == "service:Spooler" for e in p["effects"]))
    assert {"resource": "service:Spooler", "field": "status", "equals": "Stopped"} in v["effects"]
    assert [c["resource"] for c in v["also_changed"]] == ["service:Fax", "service:PrintNotify"]


def test_silent_drop_mismatch_logs_no_also_changed(tmp_path):
    run_dir = run_scenario(tmp_path, "silent_drop", adapter=fake_model(), approvals=human())
    vs = _verifications(run_dir)
    assert vs and all("effects" in p for p in vs)
    bad = [p for p in vs if p["outcome"] != "verified"]
    assert bad, "silent_drop must produce a non-verified verification"
    assert all(p["also_changed"] == [] for p in bad)


def test_also_changed_reports_a_resource_once_case_insensitively():
    effects = [("service:Spooler", STOPPED), ("service:Fax", STOPPED), ("service:fax", STOPPED)]
    before = {"service:Spooler": {"status": "Running"}, "service:Fax": {"status": "Running"}}
    assert [c["resource"] for c in also_changed(effects, before, "service:Spooler")] == ["service:Fax"]


async def _forced_stop(shadow):
    wam = FakeWam({"Spooler": "Running", "Fax": "Running"}, {"Spooler": ["Fax"]})
    ex = wam.executor(ManualClock())
    c = call(REG, "services_stop", {"name": "Spooler", "force": True})
    snap = await ex.snapshot(c, None, step_id="step-9")
    wam.statuses.update(Spooler="Stopped", Fax="Stopped")
    f = await ex.verify(c, _dispatched(), snap, step_id="step-9", shadow=shadow)
    assert f.outcome == "verified"
    (done,) = wam.events.of(kinds.VERIFICATION_COMPLETED)
    return done


async def test_executor_verify_logs_also_changed():
    done = await _forced_stop(shadow=False)
    assert "shadow" not in done
    assert done["also_changed"] == [{"resource": "service:Fax", "field": "status", "from": "Running", "to": "Stopped"}]


async def test_shadow_verification_logs_empty_also_changed():
    done = await _forced_stop(shadow=True)
    assert done["shadow"] is True and done["also_changed"] == []
    assert len(done["effects"]) == 2
