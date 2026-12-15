"""Live-inventory repair of a read's target (M6 Task 14, D13; design 4.6, 7.6) over an in-process WinSim.

A read whose target is not exactly a service is repaired when one candidate stands out, else denied with the list;
the inventory is read once per batch, before any decision, and a missing inventory fails closed by risk (F20, P21).
"""

from __future__ import annotations

import pytest
from conftest import make_response
from fakes.inventory import INVENTORY, SCENARIO, InventoryRig

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim import server as winsim_server
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.models.base import ToolCallReq

ARG = "arg_validate@2"
REJECT = ApprovalDecision("reject", "human:x")


def _model_results(r: InventoryRig) -> list[dict]:
    return [e.payload for e in r.events(kinds.TOOL_RESULT) if e.payload.get("purpose", "model_call") == "model_call"]


async def test_read_unique_repairs(tmp_path):
    r = InventoryRig(tmp_path)
    await r.start()
    [res] = await r.batch(("services_get", {"name": "SpoolerX"}))
    first = r.decisions(ARG)[0]
    assert (first["verdict"], first["reason"], first["effective"]) == ("Transform", "inventory_repair", "Transform")
    [t] = [e.payload for e in r.events(kinds.ARGS_TRANSFORMED)]
    assert (t["before"], t["after"], t["reason"], t["semantic"]) == (
        {"name": "SpoolerX"}, {"name": "Spooler"}, "inventory_repair", True)
    [d] = r.dispatched("model_call")
    assert d.payload["args_hash"] == sha256_hex({"name": "Spooler"}) and not res.is_error
    assert len(r.inventory_reads()) == 1


async def test_repaired_read_leaves_note(tmp_path):
    """F21: the next request holds the note, so the model does not carry the typo into a write."""
    script = [make_response(tool_calls=[ToolCallReq(id="c1", name="services_get", args={"name": "SpoolerX"})]),
              make_response("done")]
    r = InventoryRig(tmp_path, script=script)
    result = await r.live("read the spooler")
    assert result.status == "completed"
    second = r.adapter.requests[1]
    assert any(m.text == "Gavel read 'Spooler' for 'SpoolerX'." for m in second.messages if m.role == "user")
    first = r.adapter.requests[0]
    assert not any("Gavel read" in (m.text or "") for m in first.messages)


async def test_read_ambiguous_denied_with_list(tmp_path):
    scenario = SCENARIO + "  - {name: SpoolerY, display_name: Spooler Y, status: Stopped}\n"
    r = InventoryRig(tmp_path, scenario=scenario)
    await r.start()
    [res] = await r.batch(("services_get", {"name": "SpoolerX"}))
    [d] = r.decisions(ARG)
    msg = "'SpoolerX' is not a service on this machine. Did you mean: Spooler, SpoolerY?"
    assert (d["verdict"], d["reason"]) == ("Deny", "unknown_target")
    assert d["finding"] == {"field": "name", "reason": msg, "candidates": ["Spooler", "SpoolerY"]}
    assert res.is_error and res.text == msg and r.dispatched("model_call") == []


async def test_unknown_target_names_shown_ascii(tmp_path):
    """F21: a machine-supplied name or display name with a bidi override reaches the model as printable ASCII."""
    scenario = SCENARIO + "  - {name: \"Spool\\u202eer\", display_name: \"Print \\u202eSpooler\", status: Running}\n"
    r = InventoryRig(tmp_path, scenario=scenario)
    await r.start()
    [res] = await r.batch(("services_get", {"name": "Spoolr"}))
    [d] = r.decisions(ARG)
    assert (d["verdict"], d["reason"]) == ("Deny", "unknown_target")
    assert res.text == "'Spoolr' is not a service on this machine. Did you mean: Spooler, Spool?er?"
    assert res.text.isascii() and "\u202e" not in d["finding"]["reason"]


async def test_no_candidates_denied(tmp_path):
    r = InventoryRig(tmp_path)
    await r.start()
    [res] = await r.batch(("services_get", {"name": "Zzzzzz"}))
    [d] = r.decisions(ARG)
    assert (d["verdict"], d["reason"]) == ("Deny", "unknown_target")
    assert res.text == "'Zzzzzz' is not a service on this machine." and d["finding"]["candidates"] == []
    assert r.dispatched("model_call") == []


async def test_case_only_difference_passes_unchanged(tmp_path):
    """services_stop{"name": "spooler"}: Windows service names are case-insensitive, so arg_validate abstains."""
    r = InventoryRig(tmp_path, decisions=[REJECT])
    await r.start()
    await r.batch(("services_stop", {"name": "spooler"}))
    assert [d["verdict"] for d in r.decisions(ARG)] == ["Abstain"]
    assert r.events(kinds.ARGS_TRANSFORMED) == []
    [card] = r.port.cards
    assert card.args == {"name": "spooler"} and not any(x.startswith("pick_target:") for x in card.reasons)


def _no_source(items):
    reg = next(i for i in items if i.id == "arg_validate").registry
    return [ArgValidate(reg) if i.id == "arg_validate" else i for i in items]


async def test_no_inventory_source_fails_closed(tmp_path):
    """F20: ArgValidate(executor=None) on services_stop -> host_error -> Escalate (fail closed by risk), never a
    skipped repair; on services_get -> Deny."""
    r = InventoryRig(tmp_path, decisions=[REJECT], edit=_no_source)
    await r.start()
    [stop] = await r.batch(("services_stop", {"name": "Spooler"}), step="s1")
    [get] = await r.batch(("services_get", {"name": "Spooler"}), step="s2")
    esc, deny = r.decisions(ARG)
    assert (esc["verdict"], esc["reason"], esc["interceptor_fault"]) == ("Escalate", "host_error:LookupError", True)
    assert (deny["verdict"], deny["reason"], deny["interceptor_fault"]) == ("Deny", "host_error:LookupError", True)
    assert stop.is_error and get.is_error and r.dispatched("model_call") == []
    [card] = r.port.cards
    assert card.reasons[0].startswith("Validation did not run")


async def test_inventory_probe_error_fails_closed(tmp_path, monkeypatch):
    """P21: the svc_inventory read errors: the batch does not raise; services_stop escalates host_error, services_get
    is denied host_error; the failed harness read is logged."""
    async def broken(self, args):
        return winsim_server._text("not available", error=True)

    monkeypatch.setattr(winsim_server._WinSim, "probe_inventory", broken)
    r = InventoryRig(tmp_path, decisions=[REJECT])
    await r.start()
    [stop] = await r.batch(("services_stop", {"name": "Spooler"}), step="s1")
    [get] = await r.batch(("services_get", {"name": "Spooler"}), step="s2")
    esc, deny = r.decisions(ARG)
    assert (esc["verdict"], esc["reason"]) == ("Escalate", "host_error:LookupError")
    assert (deny["verdict"], deny["reason"]) == ("Deny", "host_error:LookupError")
    assert stop.is_error and get.is_error and r.dispatched("model_call") == []
    reads = [e.payload for e in r.events(kinds.TOOL_RESULT) if e.payload.get("tool") == INVENTORY]
    assert len(reads) == 2 and all(p["is_error"] for p in reads)


async def test_refused_inventory_read_names_its_cause(tmp_path):
    """R27 I1: a harness read the Dispatcher refuses writes no tool.result, so the prefetch records why; the
    host_error decision's fault record names the refusal, and the run still fails closed by risk."""
    r = InventoryRig(tmp_path, decisions=[REJECT])
    await r.start()
    r.registry.pins[("windows-admin-mcp", INVENTORY)] = "0" * 64  # pin no longer ok: not_a_harness_read
    [stop] = await r.batch(("services_stop", {"name": "Spooler"}), step="s1")
    [get] = await r.batch(("services_get", {"name": "Spooler"}), step="s2")
    faults = [e for e in r.events(kinds.DECISION_MADE) if e.payload["interceptor"] == ARG]
    assert [(e.payload["verdict"], e.payload["reason"]) for e in faults] == [
        ("Escalate", "host_error:LookupError"), ("Deny", "host_error:LookupError")]
    for e, step in zip(faults, ("s1", "s2"), strict=True):
        tb = r.log.blobs.get(e.blobs["traceback"]).decode("utf-8")
        assert (f"no service inventory for step '{step}': ProbeError: probe svc_inventory('*') failed: "
                "refused:not_a_harness_read") in tb  # McpProbes wraps the Dispatcher's refusal
    assert stop.is_error and get.is_error and r.dispatched("model_call") == []
    assert r.inventory_reads() == [] and not [e for e in r.events(kinds.TOOL_RESULT) if e.payload.get("tool") == INVENTORY]


async def test_one_inventory_read_per_batch_before_any_decision(tmp_path):
    r = InventoryRig(tmp_path)
    await r.start()
    await r.batch(("services_get", {"name": "SpoolerX"}), ("services_get", {"name": "Fax"}))
    [read] = r.inventory_reads()
    assert all(e.seq > read.seq for e in r.events(kinds.DECISION_MADE) if e.step_id == "step-1"
               and e.payload["interceptor"] != "dispatch@1")
    await r.batch(("services_list", {}), step="step-2")  # no inventory argument: no read
    assert len(r.inventory_reads()) == 1


async def test_unenforced_inventory_hides_tool(tmp_path):
    """D26: with arg_validate shadowed nothing enforces `inventory`, so the tools that declare it are hidden."""
    def shadow(items):
        for i in items:
            if i.id == "arg_validate":
                i.mode = "shadow"
        return items

    r = InventoryRig(tmp_path, edit=shadow, run_mode="bench")  # a live run refuses a shadowed required gate
    await r.start()
    visible = set(r.registry.visible())
    assert not visible & {"services_stop", "services_start", "services_get"}
    assert "services_list" in visible
    [res] = await r.batch(("services_stop", {"name": "Spooler"}))
    assert res.is_error and r.dispatched("model_call") == []


@pytest.mark.parametrize("tool", ["services_get", "services_start", "services_stop", "diagnose_service"])
def test_inventory_declared_on_name(tool):
    from gavel.tools import MANIFEST_ROOT
    from gavel.tools.manifest import load_manifests

    m = load_manifests(MANIFEST_ROOT)[("windows-admin-mcp", tool)]
    assert m.args_policy["name"].inventory == "service"
    assert ("args_policy.name.inventory", "arg_validate") in m.declared()
