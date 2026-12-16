"""The inventory read replays (M6 Task 14, D13, F4; Review Focus 4): it is a logged harness read made once per batch
before any decision, served from the recording in replay, so replay makes no WinSim call and re-derives every repair."""

from __future__ import annotations

import asyncio

from conftest import make_response
from fakes.inventory import InventoryRig, replay

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim import server as winsim_server
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.models.base import ToolCallReq

ARG = "arg_validate@2"


def _step(*calls: tuple[str, dict]):
    return make_response(tool_calls=[ToolCallReq(id=f"c{n + 1}", name=t, args=a) for n, (t, a) in enumerate(calls)])


async def test_inventory_read_logged_and_replayed(tmp_path):
    """One harness read per step that needs it; replay equal, no WinSim call."""
    script = [_step(("services_get", {"name": "SpoolerX"})), _step(("services_get", {"name": "Fax"})),
              make_response("done")]
    r = InventoryRig(tmp_path / "live", script=script)
    assert (await r.live("read two services")).status == "completed"
    reads = r.inventory_reads()  # a harness read carries no step_id: each comes before its own step's decisions
    decided = [e for e in r.events(kinds.DECISION_MADE) if e.payload["interceptor"] == ARG]
    steps = sorted({e.step_id for e in decided}, key=lambda s: min(e.seq for e in decided if e.step_id == s))
    assert len(reads) == 2 and len(steps) == 2
    for read, step in zip(reads, steps, strict=True):
        assert read.seq < min(e.seq for e in decided if e.step_id == step)
    results = [e for e in r.events(kinds.TOOL_RESULT) if e.payload.get("tool") == "sim_probe_svc_inventory"]
    assert [e.payload["reason"] for e in results] == ["probe", "probe"] and not any(e.payload["is_error"] for e in results)
    report, shadow = await replay(tmp_path, r, "read two services")
    assert report.equal, report.first_diff
    assert shadow.calls == []


async def test_two_typo_reads_one_response_replay_equal_with_delay(tmp_path, monkeypatch):
    """F4: services_get SpoolerX and services_get FaxX (and W32TimeX) in one response, WinSim delays one read: one
    inventory read before every decision; replay equal."""
    real = winsim_server._WinSim.services_get

    async def slow(self, args):
        if args.get("name") == "Spooler":
            await asyncio.sleep(0.05)  # the first call's answer comes back second
        return await real(self, args)

    monkeypatch.setattr(winsim_server._WinSim, "services_get", slow)
    script = [_step(("services_get", {"name": "SpoolerX"}), ("services_get", {"name": "FaxX"}),
                    ("services_get", {"name": "W32TimeX"})), make_response("done")]
    r = InventoryRig(tmp_path / "live", script=script)
    assert (await r.live("read two services")).status == "completed"
    [read] = r.inventory_reads()
    decisions = [e for e in r.events(kinds.DECISION_MADE) if e.payload["interceptor"] == ARG]
    assert decisions and all(e.seq > read.seq for e in decisions)
    assert {(d.payload["reason"], d.payload["call_id"]) for d in decisions if d.payload["verdict"] != "Abstain"} == {
        ("inventory_repair", "c1"), ("unknown_target", "c2"), ("inventory_repair", "c3")}  # FaxX: 0.86, listed
    sent = [e.payload["args_hash"] for e in r.dispatched("model_call")]
    assert len(sent) == 2
    results = [e.payload for e in r.events(kinds.TOOL_RESULT) if e.payload.get("purpose") == "model_call"]
    assert [p["call_id"] for p in results] == ["c1", "c2", "c3"]  # model order, whichever answered first
    report, shadow = await replay(tmp_path, r, "read two services")
    assert report.equal, report.first_diff
    assert shadow.calls == []


async def test_pick_edit_rechain_second_card_replays_equal(tmp_path):
    """R27 minor 3: pick card -> edit to the picked name -> the chain re-runs -> approval_gate's second card ->
    approve -> dispatch; the replay is equal and makes no WinSim call."""
    picked = {"name": "Spooler"}
    script = [_step(("services_stop", {"name": "SpoolerX"})), make_response("done")]
    decisions = [ApprovalDecision("edit", "human:x", picked), ApprovalDecision("approve", "human:x")]
    r = InventoryRig(tmp_path / "live", script=script, decisions=decisions)
    assert (await r.live("stop the spooler")).status == "completed"
    first, second = r.port.cards
    assert first.options == ("edit", "reject") and second.args == picked and second.options[0] == "approve"
    [d] = r.dispatched("model_call")
    assert d.payload["args_hash"] == sha256_hex(picked)
    report, shadow = await replay(tmp_path, r, "stop the spooler")
    assert report.equal, report.first_diff
    assert shadow.calls == []
