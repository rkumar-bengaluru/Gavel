"""F5: replay serves ArgValidate's recorded timeout through _served_timeout and, after the same fail-closed
conversion, writes the same decision.made and runs the same approval flow as live."""

import asyncio
import itertools

from conftest import RecordingTransport, ScriptedApprovalPort, registry_of

from gavel.approval.port import ApprovalDecision
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.types import Preview
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.replay.source import recorded_timeouts
from gavel.tools import MANIFEST_ROOT
from gavel.tools.manifest import load_manifests

PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
STOP = load_manifests(MANIFEST_ROOT)[("windows-admin-mcp", "services_stop")].model_copy(
    update={"model_visible": True, "exposure_closure": []})


async def _run(tmp_path, run_mode, port, **kw):
    reg = registry_of([STOP])
    log = EventLog.create(tmp_path)
    ex = InProcessChangeExecutor(reg)

    async def preview(call, *, step_id):
        return Preview(facts={"name": "Spooler", "running_dependents": []}, text="", undo=(), hash="h")

    ex.preview = preview
    items = required_interceptors(reg, Budgets(tokens=1000), BudgetState(), ex)
    ids = itertools.count(1)
    p = Pipeline(items, log, PRINCIPAL, port, run_mode, transport=RecordingTransport(), registry=reg, executor=ex,
                 id_source=lambda: f"a{next(ids)}", **kw)
    await p.tool_batch([ToolCallReq(id="c1", name="services_stop", args={"name": "Spooler"})], step_id="st")
    return p, log


def _view(log):
    """decision.made payloads without latency, and the approval flow, in order."""
    out = []
    for e in log.events:
        if e.kind == "decision.made":
            out.append({k: v for k, v in e.payload.items() if k != "latency_ms"})
        elif e.kind in ("approval.requested", "approval.resolved"):
            out.append((e.kind, e.payload))
    return out


async def test_argvalidate_timeout_on_destructive_replays_equal(tmp_path, monkeypatch):
    async def slow(self, ctx):
        await asyncio.sleep(1)

    with monkeypatch.context() as m:
        m.setattr(ArgValidate, "evaluate", slow)
        m.setattr(ArgValidate, "timeout_s", 0.05)
        live_port = ScriptedApprovalPort([ApprovalDecision("reject", "human:x")])
        _, live = await _run(tmp_path / "live", "live", live_port)
    recorded = list(live.events)
    served = recorded_timeouts(recorded)
    assert any(k[3] == "arg_validate@2" for k in served)

    async def must_not_run(self, ctx):
        raise AssertionError("replay awaited the recorded timeout")

    with monkeypatch.context() as m:
        m.setattr(ArgValidate, "evaluate", must_not_run)
        replay_port = ScriptedApprovalPort([ApprovalDecision("reject", "human:x")])
        p, replayed = await _run(tmp_path / "replay", "replay", replay_port, recorded_timeouts=served,
                                 recorded=recorded, recorded_blobs=live.blobs)
    assert p.served_timeouts == 1
    assert _view(replayed) == _view(live)
    assert [c.reasons for c in replay_port.cards] == [c.reasons for c in live_port.cards]
    assert any(d["verdict"] == "Escalate" and d["interceptor_fault"] for d in _view(live) if isinstance(d, dict))
