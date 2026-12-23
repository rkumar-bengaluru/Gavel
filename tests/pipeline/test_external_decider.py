"""External PolicyDeciders (M3 C Task 2): recorded on the policy gate's decision.made, served in exact replay by
(step_id, call_id, occurrence) and request hash, never called there; a deny with obligation "halt" ends the run."""

from __future__ import annotations

import asyncio
import dataclasses
import json
import time
from pathlib import Path
from types import SimpleNamespace

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, make_response
from target.helpers import listed_definitions
from test_target_pipeline import NO_HANG_S, PROFILE, _registry, _spec

from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.blobs import BlobStore
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.loop import run
from gavel.intercept.builtin.policy_gate import PolicyGate
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Hook, InterceptContext, Principal, ToolCall
from gavel.intercept.pdp import PolicyDecision, authz_request, decider_input, request_sha256
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay import source
from gavel.replay.cut_point import replay_cut_point
from gavel.replay.exact import compare_events
from gavel.replay.source import ReplayRefused, ServedDecider, prepare, run_replay
from gavel.tools import local_registry
from gavel.tools.servers import TARGET_SERVER_NAME

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
TWO_READS = make_response(tool_calls=[ToolCallReq(id="c1", name="read_file", args={"path": "a.txt"}),
                                      ToolCallReq(id="c2", name="read_file", args={"path": "b.txt"})])
GCC_AND_READ = make_response(tool_calls=[ToolCallReq(id="c1", name="shell", args={"command": "gcc -o x x.c"}),
                                         ToolCallReq(id="c2", name="read_file", args={"path": "a.txt"})])


class Stub:
    id = "stub"
    version = "1"

    def __init__(self) -> None:
        self.calls = 0

    async def decide(self, req):
        self.calls += 1
        if req.action.endswith("::shell") and "gcc" in str(req.resource["args"].get("command", "")).split():
            return PolicyDecision("deny", ("stub:gcc",), "no compilers", ("halt",))
        return PolicyDecision("allow")


async def _run(run_dir: Path, home: Path, script: list, stub: Stub | None):
    defs = await asyncio.to_thread(listed_definitions)
    spec, session = _spec(home)
    reg = _registry([spec], defs)
    profile = load_profile(PROFILE)
    state = BudgetState()
    log = EventLog.create(run_dir, run_dir.name)
    ex = InProcessChangeExecutor(reg, servers=[spec])
    ex.set_host_facts(TARGET_SERVER_NAME, {"elevated": True})  # writes reach the policy deciders (as in Task 1's tests)
    members = required_interceptors(reg, Budgets(tokens=profile.token_budget), state, ex,
                                    deciders=(stub,) if stub else ())
    p = Pipeline(members, log, PRINCIPAL, ScriptedApprovalPort([]), registry=reg, servers=[spec],
                 adapter=FakeAdapter(profile, script), executor=ex)
    try:
        result = await asyncio.wait_for(
            run("work in the folder", profile=profile, port=p, log=log, principal="u", budget_state=state,
                extra_fingerprint={"profile_name": PROFILE}), NO_HANG_S)
    finally:
        log.close()
        await session.close()
    return result, log, defs


def _home(tmp_path: Path) -> Path:
    home = tmp_path / "home"
    home.mkdir()
    (home / "a.txt").write_text("a\n")
    (home / "b.txt").write_text("b\n")
    return home


def _gates(log: EventLog) -> list:
    return [e for e in log.events if e.kind == kinds.DECISION_MADE and e.payload["interceptor"] == "policy_gate@1"]


def _port(log: EventLog) -> dict:
    (started,) = [e for e in log.events if e.kind == kinds.RUN_STARTED]
    return started.payload["fingerprint"]["config"]["port"]


def _req(call_id: str, args: dict, **principal):
    reg = local_registry()
    key = min(reg.manifests)
    call = ToolCall(id=call_id, server=key[0], name=key[1], args=args, args_hash="h", manifest=reg.manifests[key])
    ctx = InterceptContext(hook=Hook.PRE_TOOL_CALL, run_id="r", step_id="s", seq=0, mode=principal.pop("mode", "live"),
                           principal=dataclasses.replace(PRINCIPAL, **principal), actor="a", on_behalf_of="u")
    return authz_request(call, ctx)


async def test_external_decision_recorded(tmp_path):
    stub = Stub()
    result, log, _ = await _run(tmp_path / "run", _home(tmp_path), [TWO_READS, make_response("done")], stub)
    assert result.status == "completed" and stub.calls == 2
    gates = _gates(log)
    assert [g.payload["call_id"] for g in gates] == ["c1", "c2"]
    assert _port(log)["policy_deciders"] == ["stub@1"]
    blobs = BlobStore(tmp_path / "run" / "blobs")
    for g in gates:
        (entry,) = g.payload["external"]
        assert entry == {"decider": "stub@1", "request_sha256": entry["request_sha256"], "effect": "allow",
                         "rule_ids": [], "reason": "", "obligations": []}
        stored = json.loads(blobs.get(g.blobs["policy_input:stub@1"]))
        assert stored["action"] == f"{TARGET_SERVER_NAME}::read_file" and "run_mode" not in stored["context"]
        assert sha256_hex(stored) == entry["request_sha256"]  # the hash is of the blob's decider_input
    assert len({g.payload["external"][0]["request_sha256"] for g in gates}) == 2  # each call its own entry


def test_hash_and_input_of_a_request():
    req = _req("c1", {"name": "x", "content": "y"})
    assert decider_input(req) == {"principal": "u", "action": req.action, "resource": req.resource,
                                  "context": {k: v for k, v in req.context.items() if k != "run_mode"}}
    assert request_sha256(req) == sha256_hex(decider_input(req))


def test_hash_ignores_mode_host_elevation_session():
    a = _req("c1", {"name": "x"})
    b = _req("c1", {"name": "x"}, mode="replay", host="other", elevation="elevated", session_id="s9")
    assert a.context["run_mode"] != b.context["run_mode"]
    assert request_sha256(a) == request_sha256(b)
    assert request_sha256(a) != request_sha256(_req("c1", {"name": "y"}))


async def test_halt_obligation_ends_the_run(tmp_path):
    stub = Stub()
    result, log, _ = await _run(tmp_path / "run", _home(tmp_path), [GCC_AND_READ, make_response("done")], stub)
    assert result.status == "halted"
    (fin,) = [e.payload for e in log.events if e.kind == kinds.RUN_FINISHED]
    assert fin["reason"] == "policy:stub:gcc"
    results = {e.payload["call_id"]: e.payload for e in log.events if e.kind == kinds.TOOL_RESULT}
    assert results["c2"]["text"].startswith("cancelled")
    assert not [e for e in log.events if e.kind == kinds.TOOL_DISPATCHED and e.payload.get("call_id") == "c1"]


async def test_replay_serves_and_never_calls(tmp_path):
    stub = Stub()
    run_dir = tmp_path / "01JREC0000000000000000000T"
    _, log, defs = await _run(run_dir, _home(tmp_path), [TWO_READS, make_response("done")], stub)
    live_calls = stub.calls
    src = prepare(run_dir)
    out = await asyncio.to_thread(run_replay, src, tmp_path / "replay", _registry(src.servers, defs), run_id="R2")
    assert out.divergence is None
    report = compare_events(log.events, out.events)
    assert report.equal, report.first_diff
    assert stub.calls == live_calls == 2


async def test_changed_args_diverge(tmp_path, monkeypatch):
    # unit: a recorded entry with another hash diverges at its recorded seq and denies
    req = _req("c1", {"name": "x"})
    served = ServedDecider("stub", "1", {("s", "c1", 0): (7, {"request_sha256": "0" * 64, "effect": "allow",
                                                               "rule_ids": [], "reason": "", "obligations": []})})
    got = await served.decide_at(("s", "c1", 0), req)
    assert got.effect == "deny" and got.rule_ids == ("replay_divergence",)
    assert (served.divergence.step, served.divergence.expected, served.divergence.got) == \
        (7, "0" * 64, request_sha256(req))
    missing = ServedDecider("stub", "1", {})
    assert (await missing.decide_at(("s", "c1", 0), req)).effect == "deny" and missing.divergence is not None
    # run_replay reports it first
    run_dir = tmp_path / "01JREC0000000000000000000T"
    _, log, defs = await _run(run_dir, _home(tmp_path), [TWO_READS, make_response("done")], Stub())
    first_gate = _gates(log)[0]
    real = source.served_deciders

    def tampered(recorded, names):
        out = real(recorded, names)
        for d in out:
            d.entries = {k: (seq, {**e, "request_sha256": "0" * 64}) for k, (seq, e) in d.entries.items()}
        return out

    monkeypatch.setattr(source, "served_deciders", tampered)
    src = prepare(run_dir)
    out = await asyncio.to_thread(run_replay, src, tmp_path / "replay", _registry(src.servers, defs), run_id="R2")
    assert out.divergence is not None and out.divergence.step == first_gate.seq


async def test_no_external_fingerprint_unchanged(tmp_path):
    _, log, _ = await _run(tmp_path / "run", _home(tmp_path), [TWO_READS, make_response("done")], None)
    assert "policy_deciders" not in _port(log)
    assert all("external" not in g.payload and not g.blobs for g in _gates(log))


async def test_cut_point_refuses_external(tmp_path):
    run_dir = tmp_path / "01JREC0000000000000000000T"
    await _run(run_dir, _home(tmp_path), [TWO_READS, make_response("done")], Stub())
    with pytest.raises(ReplayRefused, match="recorded with external policy deciders; cut-point replay cannot serve"):
        await asyncio.to_thread(replay_cut_point, run_dir, tmp_path / "cut", None)  # refused before the policy is read


def test_prepare_refuses_malformed_policy_deciders():
    for bad in ("stub@1", ["stub"], [1], ["@1"], ["stub@"]):
        with pytest.raises(ReplayRefused, match="policy_deciders"):
            source._policy_deciders({"policy_deciders": bad})
    assert source._policy_deciders({}) == ()
    assert source._policy_deciders({"policy_deciders": ["stub@1"]}) == ("stub@1",)


# --- fix round 1: failing and invalid external deciders are recorded and replay equal; bad entries diverge ---------

ONE_READ = make_response(tool_calls=[ToolCallReq(id="c1", name="read_file", args={"path": "a.txt"})])


class Fixed(Stub):
    """Answers every request with `answer`; an exception instance is raised."""

    def __init__(self, answer) -> None:
        super().__init__()
        self.answer = answer

    async def decide(self, req):
        self.calls += 1
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


class CharterDown(Exception):
    pass


async def _live_and_replay(tmp_path, decider):
    run_dir = tmp_path / "01JREC0000000000000000000T"
    result, log, defs = await _run(run_dir, _home(tmp_path), [ONE_READ, make_response("done")], decider)
    src = prepare(run_dir)
    out = await asyncio.to_thread(run_replay, src, tmp_path / "replay", _registry(src.servers, defs), run_id="R2")
    assert out.divergence is None
    report = compare_events(log.events, out.events)
    assert report.equal, report.first_diff
    (gate,) = _gates(log)
    return result, gate.payload


async def test_decider_raises_recorded_and_replays_equal(tmp_path):
    decider = Fixed(CharterDown("unreachable"))
    _, gate = await _live_and_replay(tmp_path, decider)
    assert gate["reason"] == "host_error:CharterDown" and decider.calls == 1
    (entry,) = gate["external"]
    assert {k: entry[k] for k in ("decider", "error", "exception")} == {
        "decider": "stub@1", "error": "raised", "exception": "CharterDown"}


class Slow(Stub):
    """Blocks the event loop past the gate's timeout, so the gate finishes late and is not cancelled."""

    async def decide(self, req):
        self.calls += 1
        time.sleep(0.3)  # noqa: ASYNC251 - the overrun under test
        return PolicyDecision("allow")


async def test_overrun_logs_no_external_and_replays_equal(tmp_path, monkeypatch):
    monkeypatch.setattr(PolicyGate, "timeout_s", 0.1)
    decider = Slow()
    _, gate = await _live_and_replay(tmp_path, decider)
    assert gate["reason"] == "host_error:timeout" and decider.calls == 1 and "external" not in gate


@pytest.mark.parametrize("answer", [
    "allow",  # not a PolicyDecision
    PolicyDecision("DENY", ("stub:x",)),  # an unknown effect must not fail open
    PolicyDecision("deny", ("stub:x",), "", "halt"),  # obligations as one str
    PolicyDecision("allow", "stub:x"),  # rule ids as one str
])
async def test_invalid_decision_denied_recorded_and_replays_equal(tmp_path, answer):
    result, gate = await _live_and_replay(tmp_path, Fixed(answer))
    assert result.status == "completed"  # denied, not halted
    assert (gate["verdict"], gate["reason"]) == ("Deny", "host_error:invalid_decision")
    assert [e.get("error") for e in gate["external"]] == ["invalid_decision"]


async def test_malformed_served_entry_diverges():
    req = _req("c1", {"name": "x"})
    good = {"request_sha256": request_sha256(req), "effect": "allow", "rule_ids": [], "reason": "", "obligations": []}
    for bad in ({**good, "effect": "DENY"}, {**good, "obligations": "halt"}, {**good, "rule_ids": [1]},
                {k: v for k, v in good.items() if k != "effect"}, {**good, "error": "other"}, "not a dict"):
        served = ServedDecider("stub", "1", {("s", "c1", 0): (5, bad)})
        got = await served.decide_at(("s", "c1", 0), req)
        assert got.effect == "deny" and got.rule_ids == ("replay_divergence",), bad
        assert served.divergence is not None and served.divergence.step == 5, bad
        assert "diverged at event seq 5" in str(served.divergence), bad
    ok = ServedDecider("stub", "1", {("s", "c1", 0): (5, good)})
    assert (await ok.decide_at(("s", "c1", 0), req)).effect == "allow" and ok.divergence is None


async def test_duplicate_entries_diverge():
    req = _req("c1", {"name": "x"})
    entry = {"decider": "stub@1", "request_sha256": request_sha256(req), "effect": "allow", "rule_ids": [],
             "reason": "", "obligations": []}
    event = SimpleNamespace(kind=kinds.DECISION_MADE, step_id="s", seq=9, payload={
        "interceptor": "policy_gate@1", "hook": "pre_tool_call", "call_id": "c1", "external": [entry, entry]})
    (served,) = source.served_deciders([event], ["stub@1"])
    assert (await served.decide_at(("s", "c1", 0), req)).rule_ids == ("replay_divergence",)
    assert served.divergence.step == 9
