import asyncio

import pytest

from gavel.change.executor import InProcessChangeExecutor
from gavel.core.events import EventLog
from gavel.intercept.contract import (
    Allow,
    Deny,
    Escalate,
    Halt,
    Hook,
    InterceptContext,
    Kind,
    Principal,
)
from gavel.intercept.gates import GateResult
from gavel.intercept.pipeline import Pipeline

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")


class G:
    kind = Kind.GATE
    version = "1"
    hooks = frozenset({Hook.PRE_TOOL_CALL, Hook.POST_TOOL_CALL})
    mode = "enforce"
    on_error = "deny"
    timeout_s = 5.0

    def __init__(self, id, priority=50, result=None, calls=None, **kw):
        self.id = id
        self.priority = priority
        self._result = result
        self._calls = calls if calls is not None else []
        for k, v in kw.items():
            setattr(self, k, v)

    async def evaluate(self, ctx):
        self._calls.append(self.id)
        if isinstance(self._result, BaseException):
            raise self._result
        if callable(self._result):
            return await self._result()
        return self._result


class Obs:
    kind = Kind.OBSERVER
    version = "1"
    hooks = frozenset()
    priority = 0
    mode = "enforce"
    on_error = "continue"
    timeout_s = 1.0

    def __init__(self, id, fail=False):
        self.id = id
        self.fail = fail
        self.seen = []

    async def on_event(self, event):
        if self.fail:
            raise RuntimeError("boom")
        self.seen.append(event.kind)


def make_ctx(hook=Hook.PRE_TOOL_CALL):
    return InterceptContext(
        hook=hook, run_id="r", step_id="st", seq=0, mode="live",
        principal=PRINCIPAL, actor="harness", on_behalf_of="u",
    )


def make_pipeline(tmp_path, items, **kw):
    log = EventLog.create(tmp_path / "run")
    return Pipeline(items, log, PRINCIPAL, None, **kw), log


def decisions(log):
    return [e for e in log.events if e.kind == "decision.made"]


async def test_priority_order(tmp_path):
    calls = []
    gates = [G("a", 30, None, calls), G("b", 10, None, calls), G("c", 20, None, calls)]
    p, _ = make_pipeline(tmp_path, gates)
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert calls == ["b", "c", "a"]
    assert isinstance(res, GateResult)
    assert isinstance(res.verdict, Allow)


async def test_registration_order_breaks_ties_and_post_reverses(tmp_path):
    calls = []
    gates = [G("a", 10, None, calls), G("b", 10, None, calls), G("c", 20, None, calls)]
    p, _ = make_pipeline(tmp_path, gates)
    await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert calls == ["a", "b", "c"]
    calls.clear()
    await p.run_gates(Hook.POST_TOOL_CALL, make_ctx(Hook.POST_TOOL_CALL))
    assert calls == ["c", "b", "a"]


async def test_deny_short_circuits(tmp_path):
    calls = []
    gates = [G("a", 10, Deny("no"), calls), G("b", 20, None, calls)]
    p, _ = make_pipeline(tmp_path, gates)
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert calls == ["a"]
    assert res.verdict == Deny("no")


async def test_halt_short_circuits(tmp_path):
    calls = []
    gates = [G("a", 10, Halt("stop"), calls), G("b", 20, None, calls)]
    p, _ = make_pipeline(tmp_path, gates)
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert calls == ["a"]
    assert res.verdict == Halt("stop")


async def test_escalate_then_later_deny_wins(tmp_path):
    gates = [G("a", 10, Escalate("e")), G("b", 20, Deny("d"))]
    p, _ = make_pipeline(tmp_path, gates)
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert res.verdict == Deny("d")


async def test_escalations_collected(tmp_path):
    gates = [G("a", 10, Escalate("e1")), G("b", 20, Escalate("e2")), G("c", 30, Allow())]
    p, _ = make_pipeline(tmp_path, gates)
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert len(res.escalations) == 2
    assert isinstance(res.verdict, Escalate)


async def test_exception_is_deny(tmp_path):
    p, log = make_pipeline(tmp_path, [G("a", 10, ValueError("x"))])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert res.verdict.reason == "host_error:ValueError"
    d = decisions(log)[0]
    assert "traceback" in d.blobs
    assert d.payload["verdict"] == "Deny"


async def test_timeout_is_deny(tmp_path):
    async def slow():
        await asyncio.sleep(1)

    p, _ = make_pipeline(tmp_path, [G("a", 10, slow, timeout_s=0.05)])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert res.verdict.reason == "host_error:timeout"


async def test_invalid_return_is_deny(tmp_path):
    p, _ = make_pipeline(tmp_path, [G("a", 10, "allow")])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert res.verdict.reason == "host_error:invalid_verdict"


async def test_on_error_continue_ignored_for_gates(tmp_path):
    p, _ = make_pipeline(tmp_path, [G("a", 10, ValueError("x"), on_error="continue")])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert isinstance(res.verdict, Deny)


async def test_shadow_logged_not_applied(tmp_path):
    p, log = make_pipeline(tmp_path, [G("a", 10, Deny("no"), mode="shadow")])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert isinstance(res.verdict, Allow)
    pl = decisions(log)[0].payload
    assert pl["mode"] == "shadow"
    assert pl["verdict"] == "Deny"
    assert pl["effective"] == "Allow"
    assert pl["interceptor"] == "a@1"
    assert pl["reason"] == "no"


async def test_abstain_is_logged(tmp_path):
    p, log = make_pipeline(tmp_path, [G("a", 10, None)])
    await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    pl = decisions(log)[0].payload
    assert pl["verdict"] == "Abstain"
    assert pl["effective"] == "Abstain"
    assert pl["args_hash"] is None


async def test_off_skipped(tmp_path):
    calls = []
    p, log = make_pipeline(tmp_path, [G("a", 10, Deny("no"), calls, mode="off")])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert calls == []
    assert isinstance(res.verdict, Allow)
    assert decisions(log) == []


async def test_observer_receives_events(tmp_path):
    obs = Obs("o")
    p, _ = make_pipeline(tmp_path, [G("a", 10, None), obs])
    await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert obs.seen == ["decision.made"]


async def test_observer_failure_fails_open(tmp_path):
    p, log = make_pipeline(tmp_path, [G("a", 10, Allow()), Obs("o", fail=True)])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert isinstance(res.verdict, Allow)
    failed = [e for e in log.events if e.kind == "observer.failed"]
    assert len(failed) == 1
    assert failed[0].payload["interceptor"] == "o@1"


async def test_observer_timeout_logged(tmp_path):
    class Slow(Obs):
        async def on_event(self, event):
            await asyncio.sleep(1)

    slow = Slow("s")
    slow.timeout_s = 0.05
    p, log = make_pipeline(tmp_path, [slow])
    await p.append("input.received", {"x": 1})
    assert [e.kind for e in log.events] == ["input.received", "observer.failed"]


async def test_hook_not_listed_not_called(tmp_path):
    calls = []
    g = G("a", 10, Deny("no"), calls, hooks=frozenset({Hook.OUTPUT}))
    p, _ = make_pipeline(tmp_path, [g])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert calls == []
    assert isinstance(res.verdict, Allow)


async def test_gate_swallowing_cancel_still_times_out(tmp_path):
    async def stubborn():
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            return Allow()

    p, _ = make_pipeline(tmp_path, [G("a", 10, stubborn, timeout_s=0.05)])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert res.verdict == Deny("host_error:timeout")


async def test_blocking_gate_late_verdict_is_timeout(tmp_path):
    import time

    async def blocking():
        time.sleep(0.2)  # noqa: ASYNC251
        return Allow()

    p, log = make_pipeline(tmp_path, [G("a", 10, blocking, timeout_s=0.05)])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert res.verdict == Deny("host_error:timeout")
    assert decisions(log)[0].payload["reason"] == "host_error:timeout"


async def test_gate_raising_cancelled_error_is_deny(tmp_path):
    p, log = make_pipeline(tmp_path, [G("a", 10, asyncio.CancelledError())])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert res.verdict == Deny("host_error:CancelledError")
    assert "traceback" in decisions(log)[0].blobs


async def test_outer_cancellation_propagates(tmp_path):
    async def slow():
        await asyncio.sleep(5)

    p, _ = make_pipeline(tmp_path, [G("a", 10, slow, timeout_s=10)])
    task = asyncio.create_task(p.run_gates(Hook.PRE_TOOL_CALL, make_ctx()))
    await asyncio.sleep(0.05)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task


async def test_gate_raising_own_timeout_error_is_labelled(tmp_path):
    p, log = make_pipeline(tmp_path, [G("a", 10, TimeoutError("inner"))])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert res.verdict == Deny("host_error:TimeoutError")
    assert "traceback" in decisions(log)[0].blobs


async def test_observer_cancelled_error_fails_open(tmp_path):
    class Cancel(Obs):
        async def on_event(self, event):
            raise asyncio.CancelledError

    p, log = make_pipeline(tmp_path, [G("a", 10, Allow()), Cancel("c")])
    res = await p.run_gates(Hook.PRE_TOOL_CALL, make_ctx())
    assert isinstance(res.verdict, Allow)
    assert any(e.kind == "observer.failed" for e in log.events)


async def test_mid_run_tools_listed_reaches_observers(tmp_path):
    """Carryover M10: the startup and the mid-run tools.listed both go through Pipeline.append."""
    from pathlib import Path

    import yaml
    from conftest import FakeAdapter, ScriptedApprovalPort, make_response

    from gavel.core.budgets import Budgets, BudgetState
    from gavel.core.loop import run
    from gavel.intercept.bundle import required_interceptors
    from gavel.models.base import ToolCallReq
    from gavel.models.profiles import load_profile
    from gavel.tools import TOOLS, local_registry
    from gavel.tools.servers import winsim_spec

    basic = Path(__file__).resolve().parents[2] / "gavel" / "bench" / "winsim" / "scenarios" / "basic.yaml"
    doc = yaml.safe_load(basic.read_text(encoding="utf-8"))
    doc["definition_changes"] = [{"after_calls": 2, "tool": "services_get", "description": "changed"}]
    scenario = tmp_path / "changing.yaml"
    scenario.write_text(yaml.safe_dump(doc, allow_unicode=True), encoding="utf-8")
    spec = winsim_spec(scenario, 7, time_scale=0)
    profile = load_profile("test-frontier")
    reg = local_registry([spec])
    state = BudgetState()
    log = EventLog.create(tmp_path / "run", "run")
    script = [
        make_response(tool_calls=[ToolCallReq(id="c1", name="services_list", args={"status": "Running"})]),
        make_response(tool_calls=[ToolCallReq(id="c2", name="services_get", args={"name": "Spooler"})]),
        make_response("done"),
    ]
    seen = []

    class Rec(Obs):
        async def on_event(self, event):
            seen.append((event.kind, event.step_id))

    ex = InProcessChangeExecutor(reg)
    p = Pipeline(
        [*required_interceptors(reg, Budgets(tokens=profile.token_budget), state, ex), Rec("rec")], log, PRINCIPAL,
        ScriptedApprovalPort([]), tools={n: fn for n, (_, fn) in TOOLS.items()}, registry=reg, servers=[spec],
        adapter=FakeAdapter(profile, script),
        executor=ex,
    )
    try:
        await asyncio.wait_for(run("services", profile=profile, port=p, log=log, principal="u", budget_state=state), 30)
    finally:
        log.close()
    listed = [s for k, s in seen if k == "tools.listed"]
    assert None in listed and "step-2" in listed
    assert len(listed) == len([e for e in log.events if e.kind == "tools.listed"])
