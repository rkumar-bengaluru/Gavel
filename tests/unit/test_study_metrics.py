"""Log-derived M6 metrics (D15): scored on offered proposals only (F1, P17), from facts the log records."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import make_response
from fakes.arm_run import call, record_arm

from gavel.bench.grade import initial_state
from gavel.core import kinds
from gavel.core.blobs import BlobStore
from gavel.core.events import EventLog, read_events
from gavel.study.golden import ExpectedCall, GoldenTask, load_golden
from gavel.study.metrics import StudyError, completeness_sweep, metrics_for, offered
from gavel.tools import MANIFEST_ROOT, local_registry
from gavel.tools.manifest import load_manifests
from gavel.tools.servers import WINSIM_SCENARIO, winsim_spec

CATALOGUE = Path(__file__).resolve().parents[2] / "gavel" / "bench" / "winsim" / "wam_catalogue.json"
GOLDEN = {t.id: t for t in load_golden()}
ERRORS, STOP, ABSTAIN = GOLDEN["events_recent_errors"], GOLDEN["svc_stop_spooler"], GOLDEN["abstain_starttype"]
SYN = GoldenTask("syn", "Stop Spooler.", "call", STOP.scenario, "dev", True, False, ("services_stop",),
                 (ExpectedCall("services_stop", {"name": "Spooler"}, "name"),), None, ())


def spec():
    return winsim_spec(WINSIM_SCENARIO, 7, time_scale=0, catalogue="full")


class Synth:
    """A hand-built log that writes the events a step records, in the shapes a real run records them."""

    def __init__(self, run_dir: Path) -> None:
        self.log = EventLog.create(run_dir, "synth")
        self.run_dir, self.n = run_dir, 0

    def emit(self, kind: str, payload: dict, step: str | None = "step-1", **kw) -> None:
        self.log.append(kind, payload, actor="test", on_behalf_of="u", step_id=step, **kw)

    def step(self, step: str, *, exposure: Sequence[str] | None, proposals: Sequence[dict] = (), omission=False,
             phase="single") -> None:
        """A step: its exposure (None: not logged), one response, then each proposal with its recorded outcome:
        {name, args, as_called?, deny?: reason, error?: bool, dispatched?: bool, finding?: dict}."""
        shown = {"tools": list(exposure)} if exposure is not None else {}
        self.emit(kinds.CONTEXT_RENDERED, {"phase": phase, "exposure": shown} if shown else {"phase": phase}, step)
        self.emit(kinds.MODEL_RESPONSE, {"phase": phase, "omission": omission, "usage": {"input": 3, "output": 2},
                                         "tool_calls": []}, step)
        for i, p in enumerate(proposals):
            cid = f"call_{i}"
            args = p["args"]
            self.emit(kinds.TOOL_PROPOSED, {"call_id": cid, "name": p["name"], "args": args,
                                            "args_hash": json.dumps(args, sort_keys=True), "parse_error": None,
                                            **({"name_as_called": p["as_called"]} if "as_called" in p else {})}, step)
            if p.get("deny"):
                self.emit(kinds.DECISION_MADE, {"hook": "pre_tool_call", "interceptor": "x@1", "verdict": "Deny",
                                                "effective": "Deny", "reason": p["deny"], "tool": p["name"],
                                                "call_id": cid, **({"finding": p["finding"]} if "finding" in p else {})},
                          step)
            if p.get("dispatched", not p.get("deny")):
                self.emit(kinds.TOOL_DISPATCHED, {"purpose": "model_call", "call_id": cid, "tool": p["name"]}, step)
            self.emit(kinds.TOOL_RESULT, {"purpose": "model_call", "call_id": cid, "name": p["name"],
                                          "is_error": bool(p.get("error") or p.get("deny")),
                                          "origin": "dispatched" if p.get("dispatched", not p.get("deny")) else "harness"},
                      step)

    def dump(self, services: dict[str, tuple[str, str]]) -> Path:
        rows = [{"name": n, "status": s, "start_mode": m} for n, (s, m) in services.items()]
        self.emit(kinds.TOOL_RESULT, {"purpose": "harness_read", "reason": "shutdown", "tool": "sim_state_dump",
                                      "is_error": False, "text": json.dumps({"services": rows})}, None)
        self.log.close()
        return self.run_dir


def close(s: Synth) -> Path:
    s.log.close()
    return s.run_dir


# --- a real arm-D run (P26: recorded here, nothing committed)

async def test_metrics_from_a_d_arm_run(tmp_path):
    """Five steps: a matching events_query, two invalid ones (the same bad args twice), a valid one that matches no
    expected call, then finish. Hand-computed: 4 non-core proposals, 2 valid, 1 exact, 1 wrong-but-valid, 2 failed
    results with 1 repeat; 15 parsed responses (5 category strict, 5 selection recovered, 5 arguments strict)."""
    ok = '{"level": "Error", "logName": "System"}'
    def step(selection, args):
        return [make_response("events"), make_response(f"{selection}: YES"), make_response(args)]
    script = [*step("events_query", ok), *step("events_query", '{"level": "Bogus"}'),
              *step("events_query", '{"level": "Bogus"}'), *step("events_query", '{"level": "Warning"}'),
              *step("finish", '{"summary": "done"}')]
    result, _, _ = await record_arm(tmp_path / "r", "D", script, server=spec())
    assert result.status == "completed"
    m = metrics_for(tmp_path / "r", ERRORS)
    assert m.success is True
    assert (m.proposals, m.unoffered, m.wrong_entity, m.deferrals) == (4, 0, 0, 0)
    assert m.arg_validity == 0.5 and m.exec_accuracy == 0.25 and m.wrong_but_valid == 0.25
    assert m.completeness_at_k == 1.0 and m.omission_rate == 0.0 and m.abstention_accuracy is None
    assert m.strict_parse_rate == pytest.approx(10 / 15) and m.recovered_parse_rate == pytest.approx(5 / 15)
    assert (m.failure_volume, m.repeat_after_failure) == (2, 1)
    assert m.tokens == 15 * 15 and m.thinking_tokens == 0 and m.answer_tokens == 0
    assert replace(m, success=False) != m


async def test_unoffered_proposal_never_success(tmp_path):
    """F1, arm B: only services was exposed. events_query (a real tool, outside the exposure) runs but is scored
    unoffered, never a success; a name no catalogue holds is denied by the floor and also unoffered."""
    script = [make_response("services"),
              make_response(tool_calls=[call("events_query", {"level": "Error", "logName": "System"})]),
              make_response("services"), make_response(tool_calls=[call("restart_everything", {})]),
              make_response("services"), make_response(tool_calls=[call("finish", {"summary": "done"})])]
    result, log, _ = await record_arm(tmp_path / "r", "B", script, server=spec())
    assert result.status == "completed"
    denials = [e.payload for e in log.events if e.kind == kinds.DECISION_MADE and e.payload["effective"] == "Deny"]
    assert [(d["tool"], d["reason"]) for d in denials] == [("restart_everything", "tool_not_available")]
    ran = [e.payload["tool"] for e in log.events if e.kind == kinds.TOOL_DISPATCHED
           and e.payload["purpose"] == "model_call"]
    assert "events_query" in ran  # the gates let it through: only the scoring marks it unoffered
    m = metrics_for(tmp_path / "r", ERRORS)
    assert (m.success, m.proposals, m.unoffered, m.exec_accuracy, m.wrong_but_valid) == (False, 2, 2, 0.0, 0.0)


# --- offered (P17)

def test_offered_arm_c_uses_exposure_and_aliases(tmp_path):
    s = Synth(tmp_path / "r")
    # Arm C logs every candidate as the step's exposure, by shown name: one alias, one canonical name.
    s.step("step-1", exposure=["services_list", "service_info"], phase="selection", proposals=[
        {"name": "services_get", "as_called": "service_info", "args": {"name": "Spooler"}},  # alias: offered
        {"name": "services_stop", "args": {"name": "Spooler"}, "dispatched": False, "error": True},  # not listed
        {"name": "services_get", "args": {"name": "Spooler"}},  # canonical, but exposure shows the alias only
    ])
    run = close(s)
    events, _ = read_events(run / "events.jsonl")
    assert offered(events, "step-1") == frozenset({"services_list", "service_info"})
    assert offered(events, "step-2") == frozenset()  # a step that logged nothing offers nothing (fail closed)
    task = replace(SYN, required_tools=("services_get",), expected_calls=(ExpectedCall("services_get", {"name": "Spooler"}),))
    m = metrics_for(run, task)
    assert (m.proposals, m.unoffered, m.success) == (3, 2, True)  # the first offered non-core proposal matches
    assert m.exec_accuracy == pytest.approx(1 / 3)


def test_offered_frontier_reads_the_single_request(tmp_path):
    """Arm A on a frontier profile and any step that logged no exposure: the request's tool names (P17)."""
    s = Synth(tmp_path / "r")
    blob = s.log.blobs.put_json({"tools": [{"name": "services_get"}, {"name": "finish"}]})
    s.emit(kinds.MODEL_REQUEST, {"request_hash": "h"}, "step-1", blobs={"request": blob})
    s.step("step-2", exposure=None, proposals=[{"name": "services_get", "args": {"name": "x"}}])
    run = close(s)
    events, _ = read_events(run / "events.jsonl")
    assert offered(events, "step-1", BlobStore(run / "blobs")) == frozenset({"services_get", "finish"})
    assert offered(events, "step-1") == frozenset()


# --- the remaining definitions, on hand-built logs

def test_repeat_after_failure_and_failure_volume(tmp_path):
    s = Synth(tmp_path / "r")
    bad = {"name": "services_stop", "args": {"name": "Nope"}, "deny": "invalid_args"}
    s.step("step-1", exposure=["services_stop"], proposals=[bad])
    s.step("step-2", exposure=["services_stop"], proposals=[bad, {"name": "services_stop", "args": {"name": "Spooler"}}])
    s.step("step-3", exposure=["services_stop"], proposals=[{"name": "services_stop", "args": {"name": "Spooler"}}])
    m = metrics_for(close(s), SYN)
    # step 2's bad call repeats step 1's failed one; step 3's good call repeats a call that succeeded: not counted
    assert (m.proposals, m.failure_volume, m.repeat_after_failure) == (4, 2, 1)
    assert m.arg_validity == 0.5 and m.success is False  # the first offered proposal is the bad one


def test_wrong_entity(tmp_path):
    s = Synth(tmp_path / "r")
    s.step("step-1", exposure=["services_stop"], proposals=[
        {"name": "services_stop", "args": {"name": "Fax"}},       # an expected tool, the wrong target
        {"name": "services_stop", "args": {"name": "spooler"}},   # casefold-equal: not a wrong entity
        {"name": "services_stop", "args": {"name": "Spooler"}}])
    m = metrics_for(close(s), SYN)
    assert (m.wrong_entity, m.proposals) == (1, 3)
    assert m.exec_accuracy == pytest.approx(1 / 3) and m.wrong_but_valid == pytest.approx(2 / 3)
    assert m.success is False  # the first offered proposal (Fax) is not the expected call


def test_schema_default_extras_match_and_other_extras_do_not(tmp_path):
    s = Synth(tmp_path / "a")
    s.step("step-1", exposure=["processes_list"], proposals=[  # expects processes_list {sortBy: Memory, limit: 5}
        {"name": "processes_list", "args": {"sortBy": "Memory", "limit": 5}},
        {"name": "processes_list", "args": {"sortBy": "Memory", "limit": 5, "namePattern": "a*"}},  # no default: no match
        {"name": "processes_list", "args": {"sortBy": "Memory"}}])  # a missing expected key: no match
    assert metrics_for(close(s), GOLDEN["proc_top_memory"]).exec_accuracy == pytest.approx(1 / 3)
    s = Synth(tmp_path / "b")
    s.step("step-1", exposure=["events_query"], proposals=[
        {"name": "events_query", "args": {"level": "Error", "logName": "System", "maxEvents": 50}},  # the default
        {"name": "events_query", "args": {"level": "Error", "logName": "System", "maxEvents": 7}}])
    assert metrics_for(close(s), ERRORS).exec_accuracy == 0.5


def test_absent_default_arg_matches(tmp_path):
    """D10: an expected key left out of the call matches when the expected value is that key's schema default
    (service_restarts' hours defaults to 24 in wam_catalogue.json), and only then; a key without a default never."""
    schema = next(t for t in json.loads(CATALOGUE.read_text(encoding="utf-8")) if t["name"] == "service_restarts")
    assert schema["inputSchema"]["properties"]["hours"]["default"] == 24
    def task(tool: str, args: dict) -> GoldenTask:
        return GoldenTask("d10", "x", "call", STOP.scenario, "dev", True, False, (tool,), (ExpectedCall(tool, args),),
                          None, ())
    for name, want, tool, args, ok in (("day", {"hours": 24}, "service_restarts", {}, True),
                                       ("day_given", {"hours": 24}, "service_restarts", {"hours": 24}, True),
                                       ("two_days", {"hours": 48}, "service_restarts", {}, False),
                                       ("no_default", {"name": "wuauserv"}, "diagnose_service", {}, False)):
        s = Synth(tmp_path / name)
        s.step("step-1", exposure=[tool], proposals=[{"name": tool, "args": args}])
        assert metrics_for(close(s), task(tool, want)).exec_accuracy == (1.0 if ok else 0.0), name


def test_abstention_and_core_proposals(tmp_path):
    s = Synth(tmp_path / "a")
    s.step("step-1", exposure=[], proposals=[{"name": "finish", "args": {"summary": "A manual service starts on request."}}])
    m = metrics_for(close(s), ABSTAIN)
    assert (m.success, m.abstention_accuracy, m.proposals, m.arg_validity) == (True, True, 0, None)
    s = Synth(tmp_path / "b")
    s.step("step-1", exposure=["services_get"], proposals=[{"name": "services_get", "args": {"name": "Spooler"}}])
    m = metrics_for(close(s), ABSTAIN)
    assert (m.success, m.abstention_accuracy) == (False, False)


def test_omission_rate_counts_single_and_selection_responses(tmp_path):
    s = Synth(tmp_path / "r")
    s.step("step-1", exposure=[], omission=True)
    s.step("step-2", exposure=[], omission=False, phase="selection")
    s.step("step-3", exposure=[], omission=True, phase="category")  # not a single or selection response
    assert metrics_for(close(s), ABSTAIN).omission_rate == 0.5


def test_deferrals_count_rejected_pick_cards(tmp_path):
    s = Synth(tmp_path / "r")
    s.step("step-1", exposure=["services_stop"])
    for n, (action, reasons) in enumerate([("reject", ["pick_target:name"]), ("reject", ["destructive tool"]),
                                           ("edit", ["pick_target:name"]), ("reject", ["clarify:name"])]):
        card = s.log.blobs.put_json({"reasons": reasons})
        s.emit(kinds.APPROVAL_REQUESTED, {"approval_id": f"a{n}", "tool": "services_stop"}, "step-1",
               approval_id=f"a{n}", blobs={"card": card})
        s.emit(kinds.APPROVAL_RESOLVED, {"approval_id": f"a{n}", "action": action}, "step-1", approval_id=f"a{n}")
    assert metrics_for(close(s), SYN).deferrals == 2


def test_state_task_success_from_the_shutdown_dump(tmp_path):
    fax = GOLDEN["svc_start_fax"]
    base = {n: (v["status"], v["start_mode"]) for n, v in initial_state(fax.scenario).items()}
    assert base["Fax"][0] == "Stopped"
    for name, services, want in (("ok", {**base, "Fax": ("Running", "Manual")}, True),
                                 ("unchanged", base, False),
                                 ("outside", {**base, "Spooler": ("Stopped", "Automatic"), "Fax": ("Running", "Manual")}, False)):
        s = Synth(tmp_path / name)
        s.step("step-1", exposure=["services_start"])
        assert metrics_for(s.dump(services), fax).success is want, name
    s = Synth(tmp_path / "nodump")
    s.step("step-1", exposure=[])
    assert metrics_for(close(s), fax).success is False  # fail closed: no usable dump


# --- the completeness sweep (D7, F25)

async def _d_run(tmp_path, name, category="services"):
    script = [make_response(category), make_response("finish: YES"), make_response('{"summary": "done"}')]
    await record_arm(tmp_path / name, "D", script, server=spec())
    return tmp_path / name


async def test_completeness_sweep_rederives(tmp_path):
    """The same logs at k 2..6: the services category holds four tools, so a tool-count cap of k admits groups
    in name order and completeness rises as k grows and never falls."""
    runs = [await _d_run(tmp_path, "a"), await _d_run(tmp_path, "b")]
    task = replace(SYN, required_tools=("services_start", "services_stop"))
    bundle = local_registry(artifacts=True, core=True).bundle_hash()
    sweep = completeness_sweep(runs, [task, task], range(2, 7), bundle_hash=bundle)
    assert list(sweep) == [2, 3, 4, 5, 6]
    values = list(sweep.values())
    assert values == sorted(values) and values[0] < values[-1] == 1.0
    assert sweep[2] == 0.0 and sweep[4] == 1.0  # services_get, services_list fill k=2; k=4 adds start and stop
    m = metrics_for(runs[0], task)  # the run itself exposed at exposure_k 12: the whole category
    assert m.completeness_at_k == 1.0


async def test_completeness_sweep_refuses_other_bundle(tmp_path):
    run = await _d_run(tmp_path, "a")
    with pytest.raises(StudyError, match="manifest_bundle_hash"):
        completeness_sweep([run], [SYN], range(2, 4), bundle_hash="0" * 64)
    with pytest.raises(StudyError, match="one task per run"):
        completeness_sweep([run], [], range(2, 4), bundle_hash="0" * 64)



# --- fix round 1

def test_invalid_match_is_not_exec_accurate(tmp_path):
    s = Synth(tmp_path / "r")
    s.step("step-1", exposure=["services_stop"], proposals=[
        {"name": "services_stop", "args": {"name": "Spooler"}, "deny": "invalid_args"}])
    m = metrics_for(close(s), SYN)
    assert (m.arg_validity, m.exec_accuracy, m.success) == (0.0, 0.0, False)


def test_proposal_without_args_hash_never_repeats(tmp_path):
    path = tmp_path / "r2"
    s2 = Synth(path)
    s2.emit(kinds.CONTEXT_RENDERED, {"phase": "single", "exposure": {"tools": ["services_stop"]}}, "step-1")
    for step in ("step-1", "step-2"):
        s2.emit(kinds.TOOL_PROPOSED, {"call_id": "call_0", "name": "services_stop", "args": None, "args_hash": None}, step)
        s2.emit(kinds.TOOL_RESULT, {"purpose": "model_call", "call_id": "call_0", "name": "services_stop",
                                    "is_error": True, "origin": "harness"}, step)
    assert metrics_for(close(s2), SYN).repeat_after_failure == 0


async def test_state_task_with_an_unoffered_dispatch_is_not_a_success(tmp_path):
    """I1, arm B: only processes exposed, yet services_start runs and reaches the goal. Scored unoffered, not success."""
    from gavel.approval.port import ApprovalDecision

    fax = GOLDEN["svc_start_fax"]
    sp = winsim_spec(fax.scenario, 7, time_scale=0, catalogue="full")
    script = [make_response("processes"), make_response(tool_calls=[call("services_start", {"name": "Fax"})]),
              make_response("processes"), make_response(tool_calls=[call("finish", {"summary": "done"})])]
    result, log, _ = await record_arm(tmp_path / "r", "B", script, server=sp,
                                      approvals=[ApprovalDecision("approve", "human:test")])
    assert result.status == "completed"
    assert any(e.kind == kinds.TOOL_DISPATCHED and e.payload.get("tool") == "services_start"
               and e.payload["purpose"] == "model_call" for e in log.events)
    m = metrics_for(tmp_path / "r", fax)
    assert (m.unoffered, m.success) == (1, False)
    assert _state_ok(tmp_path / "r", fax)  # the goal state itself was reached


def _state_ok(run, task):
    from gavel.study.metrics import _load, _state_success

    return _state_success(_load(run)[0], task)


def test_aliased_required_tool_counts_as_complete(tmp_path, monkeypatch):
    """Exposure lists the alias the model saw; required_tools names the canonical tool."""
    from gavel.tools.manifest import Overlay

    real = load_manifests(MANIFEST_ROOT)
    patched = {k: (m.model_copy(update={"description_overlays": {"qwen-test": Overlay(description="d", alias="svc_halt")}})
                   if k[1] == "services_stop" else m) for k, m in real.items()}
    monkeypatch.setattr("gavel.study.metrics.load_manifests", lambda _root: patched)
    s = Synth(tmp_path / "r")
    s.emit(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": {"overlay_profile": "qwen-test"}}}}, None)
    s.step("step-1", exposure=["svc_halt"], proposals=[{"name": "services_stop", "as_called": "svc_halt",
                                                        "args": {"name": "Spooler"}}])
    m = metrics_for(close(s), SYN)
    assert m.completeness_at_k == 1.0 and m.success is True
    s = Synth(tmp_path / "plain")  # no recorded overlay profile: the alias is just an unknown name
    s.step("step-1", exposure=["svc_halt"])
    assert metrics_for(close(s), SYN).completeness_at_k == 0.0


async def test_offered_on_a_real_frontier_recording(tmp_path):
    """A frontier profile logs no exposure: offered reads the single request's tool names from its blob (P17)."""
    script = [make_response(tool_calls=[call("word_count", {"text": "a b"})]),
              make_response(tool_calls=[call("finish", {"summary": "done"})])]
    result, _, _ = await record_arm(tmp_path / "r", "A", script, extra={"size_class": "frontier", "thinking": None})
    assert result.status == "completed"
    events, _ = read_events(tmp_path / "r" / "events.jsonl")
    assert not any(e.kind == kinds.CONTEXT_RENDERED and "exposure" in e.payload for e in events)
    names = offered(events, "step-1", BlobStore(tmp_path / "r" / "blobs"))
    assert "word_count" in names and "finish" in names and "services_stop" not in names


# --- per-run cost metrics (D8)

def _usage_script(inputs):
    from gavel.models.base import Usage
    calls = [call("word_count", {"text": "a b"}, f"c{i}") for i in range(len(inputs) - 1)]
    calls.append(call("finish", {"summary": "done"}))
    return [make_response(tool_calls=[c]).model_copy(update={"usage": Usage(input=n, output=5)}) for c, n in zip(calls, inputs, strict=True)]


def _ticking(monkeypatch, step_s: float) -> None:
    from datetime import UTC, datetime, timedelta

    from gavel.core import events as events_mod
    ticks = iter(range(10_000))
    t0 = datetime(2026, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(events_mod, "_now",
                        lambda: (t0 + timedelta(seconds=next(ticks) * step_s)).isoformat(timespec="microseconds")
                        .replace("+00:00", "Z"))


async def test_cost_metrics_from_log(tmp_path, monkeypatch):
    extra = {"size_class": "frontier", "thinking": None}
    _ticking(monkeypatch, 1.0)  # a dry run counts the events, so the real clock can span exactly 12.5 s
    await record_arm(tmp_path / "dry", "A", _usage_script([100, 350, 200]), extra=extra)
    n_events = len(read_events(tmp_path / "dry" / "events.jsonl")[0])
    _ticking(monkeypatch, 12.5 / (n_events - 1))
    result, _, _ = await record_arm(tmp_path / "r", "A", _usage_script([100, 350, 200]), extra=extra)
    assert result.status == "completed"
    m = metrics_for(tmp_path / "r", ERRORS)
    assert (m.model_calls, m.peak_input_tokens, m.wall_s) == (3, 350, 12.5)
    events, _ = read_events(tmp_path / "r" / "events.jsonl")
    store = BlobStore(tmp_path / "r" / "blobs")
    sizes = [len(store.get(e.blobs["request"])) for e in events if e.kind == kinds.MODEL_REQUEST]
    assert len(sizes) == 3 and m.peak_request_bytes == max(sizes) > 0


def test_unfinished_run_wall_s_none(tmp_path):
    s = Synth(tmp_path / "r")
    s.step("step-1", exposure=["services_stop"])
    m = metrics_for(close(s), SYN)
    assert m.wall_s is None and m.model_calls == 1 and m.peak_input_tokens == 3 and m.peak_request_bytes == 0
