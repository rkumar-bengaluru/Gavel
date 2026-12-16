"""WinSim's sim_probe_svc_inventory (M6 Task 14, D13): every service's name, display name and status, as strings."""

from __future__ import annotations

import json

from test_server import _call, _connect, _make

from gavel.bench.winsim.wam_text import dump


async def test_inventory_lists_every_service():
    _, sc, server = _make()
    async with _connect(server) as s:
        listed = [t.name for t in (await s.list_tools()).tools]
        text, err = await _call(s, "sim_probe_svc_inventory", {})
    assert "sim_probe_svc_inventory" in listed and not err
    rows = json.loads(text)
    want = [{"name": x.name, "display_name": x.display_name, "status": x.status} for x in sc.state.match("*")]
    assert rows == want and text == dump(want)
    assert all(list(r) == ["name", "display_name", "status"] and isinstance(r["status"], str) for r in rows)


async def test_inventory_reports_the_true_status_and_uses_no_masked_read():
    """The delayed fault's masked reads belong to the model's reads; the harness's inventory never uses one up."""
    _, sc, server = _make()
    sc.state.mask_reads(["Spooler"], "Stopped", 1)
    async with _connect(server) as s:
        text, _ = await _call(s, "sim_probe_svc_inventory", {})
        state, _ = await _call(s, "sim_probe_svc_state", {"name": "Spooler"})
    [spooler] = [r for r in json.loads(text) if r["name"] == "Spooler"]
    assert spooler["status"] == "Running" and json.loads(state)["status"] == "Stopped"  # the mask is still there

