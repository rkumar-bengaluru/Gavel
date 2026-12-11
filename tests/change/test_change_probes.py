"""Probes and the template grammar of the ChangeExecutor seam (Task 10; design 5.3, 5.4)."""

from __future__ import annotations

import json

import pytest
from change_fixtures import WAM, live

from gavel.change.probes import McpProbes
from gavel.change.templates import derive_inverse, expand_effects, expand_resources, render_preview
from gavel.change.types import InverseAction, ProbeError, TemplateError
from gavel.intercept.contract import DispatchRefused, TransportResult
from gavel.tools.manifest import Effect, InverseStep


def _reader(answers: dict[str, TransportResult | Exception]):
    calls: list[tuple[tuple[str, str], dict]] = []

    async def read(key, args):
        calls.append((key, args))
        a = answers[key[1]]
        if isinstance(a, Exception):
            raise a
        return a

    return read, calls


def _ok(obj) -> TransportResult:
    return TransportResult(json.dumps(obj), False, {})


async def test_mcp_probes_parse_and_normalise():
    """PS 5.1 integers (M4's WAM) and WinSim's strings both come out as names."""
    read, calls = _reader({
        "sim_probe_svc_state": _ok({"name": "Spooler", "status": 4}),
        "sim_probe_svc_config": _ok({"name": "Spooler", "display_name": "P", "start_mode": 2, "depends_on": []}),
        "sim_probe_svc_dependents": _ok([{"name": "Fax", "status": 1}, {"name": "PrintNotify", "status": "Running"}]),
        "sim_probe_svc_recovery": _ok({"actions": [{"type": "restart", "delay_ms": 60000}], "reset_s": 86400,
                                       "non_crash_failures": False}),
        "sim_probe_svc_triggers": _ok([{"type": "network", "action": "start", "subtype": "ip"}]),
    })
    p = McpProbes(read)
    assert await p.svc_state("Spooler") == {"name": "Spooler", "status": "Running"}
    assert (await p.svc_config("Spooler"))["start_mode"] == "Automatic"
    assert await p.svc_dependents("Spooler") == [{"name": "Fax", "status": "Stopped"},
                                                {"name": "PrintNotify", "status": "Running"}]
    assert (await p.svc_recovery("Spooler"))["actions"][0]["delay_ms"] == 60000
    assert await p.svc_triggers("Spooler") == [{"type": "network", "action": "start", "subtype": "ip"}]
    assert calls[0] == ((WAM, "sim_probe_svc_state"), {"name": "Spooler"})
    assert [k[1] for k, _ in calls] == [f"sim_probe_svc_{p}" for p in
                                        ("state", "config", "dependents", "recovery", "triggers")]


async def test_mcp_probes_over_real_winsim(tmp_path):
    lv = await live(tmp_path)
    try:
        p = McpProbes(lv.executor._ports.read)
        assert await p.svc_state("spooler") == {"name": "Spooler", "status": "Running"}
        cfg = await p.svc_config("Fax")
        assert cfg["start_mode"] == "Manual" and cfg["depends_on"] == ["Spooler"]
        assert [d["name"] for d in await p.svc_dependents("Spooler")] == ["Fax", "PrintNotify"]
        reads = [e for e in lv.log.events if e.kind == "tool.dispatched" and e.payload.get("reason") == "probe"]
        assert len(reads) == 3 and all(e.payload["purpose"] == "harness_read" for e in reads)
    finally:
        await lv.pipeline.aclose()


@pytest.mark.parametrize(
    ("answer", "text"),
    [
        (TransportResult("not_found: Nope", True, {}), "not_found: Nope"),
        (TransportResult("not json", False, {}), "not json"),
        (TransportResult("", False, {}, "timeout"), ""),
        (_ok({"name": "Nope", "status": 9}), None),
        (_ok({"name": "Nope", "status": "Bogus"}), None),
        (_ok(["not", "a", "state"]), None),
        (_ok({"status": "Running"}), None),
        (DispatchRefused("not_a_harness_read"), "refused:not_a_harness_read"),
    ],
)
async def test_probe_error_is_probe_error(answer, text):
    read, _ = _reader({"sim_probe_svc_state": answer})
    with pytest.raises(ProbeError) as exc:
        await McpProbes(read).svc_state("Nope")
    assert exc.value.probe == "svc_state" and exc.value.name == "Nope"
    if text is not None:
        assert exc.value.text == text


async def test_probe_dependents_shape_checked():
    for bad in ({"name": "x"}, [{"status": "Running"}], [{"name": "Fax", "status": 0}], ["Fax"]):
        read, _ = _reader({"sim_probe_svc_dependents": _ok(bad)})
        with pytest.raises(ProbeError):
            await McpProbes(read).svc_dependents("Spooler")


# --- the template grammar --------------------------------------------------------------------------------

FACTS = {
    "name": "Spooler",
    "dependents": [{"name": "Fax", "status": "Running"}, {"name": "PrintNotify", "status": "Stopped"}],
    "running_dependents": ["Fax"],
    "depends_on": ["RpcSs"],
}


def test_expand_resources_fixed_forms():
    args = {"name": "spooler"}
    assert expand_resources(["service:{name}"], args, FACTS) == ["service:Spooler"]
    assert expand_resources(["service:{name}", "service:{d} for d in dependents"], args, FACTS) == [
        "service:Spooler", "service:Fax", "service:PrintNotify"]
    assert expand_resources(["service:{d} for d in running_dependents"], args, FACTS) == ["service:Fax"]
    assert expand_resources(["service:{d} for d in depends_on"], args, FACTS) == ["service:RpcSs"]


def test_templates_reject_unknown_forms():
    for t in ("service:{d} for d in everything", "{name.__class__}", "service:{name.__class__}",
              "service:{name} ", "process:{name}", "service:{d} for d in dependents if d.status == Running",
              "service:{0}", "service:{d}"):
        with pytest.raises(TemplateError):
            expand_resources([t], {"name": "Spooler"}, FACTS)
    for t in ("{name.__class__}", "{name!r}", "{name:>10}", "{0}", "{}", "{name", "{missing}", "{d.name}"):
        with pytest.raises(TemplateError):
            render_preview(t, {"name": "Spooler"})
    for spec in ("d in everything", "d in snapshot.dependents if d.status == Bogus", "x in snapshot.dependents",
                 "d in snapshot.dependents if d.name == Fax", "d in snapshot.running_dependents"):
        with pytest.raises(TemplateError):
            derive_inverse([InverseStep(tool="services_start", args={"name": "{d.name}"}, for_each=spec)],
                           {"name": "Spooler"}, {"service:Spooler": {"dependents": []}})
    for arg in ("{d.name}", "{name.__class__}", "{other}", "{name!s}"):  # {d.name} only under for_each
        with pytest.raises(TemplateError):
            derive_inverse([InverseStep(tool="services_start", args={"name": arg})], {"name": "Spooler"},
                           {"service:Spooler": {}})


def test_expand_resources_missing_fact_fails_closed():
    with pytest.raises(TemplateError):
        expand_resources(["service:{d} for d in dependents"], {"name": "Spooler"}, {"name": "Spooler"})
    with pytest.raises(TemplateError):
        expand_resources(["service:{name}"], {}, {})


def test_render_preview_plain_fields():
    assert render_preview("Stop {name} ({display_name}).", {"name": "A", "display_name": "B {x}"}) == "Stop A (B {x})."
    assert render_preview("no fields", {}) == "no fields"


def test_expand_effects_by_force():
    effects = [
        Effect(resource="service:{name}", field="status", equals="Stopped"),
        Effect(when="force", resource="service:{d} for d in running_dependents", field="status", equals="Stopped"),
        Effect(when="not force", resource="service:{d} for d in dependents", field="status", unchanged=True),
    ]
    forced = expand_effects(effects, {"name": "Spooler", "force": True}, FACTS)
    assert [(r, e.when) for r, e in forced] == [("service:Spooler", None), ("service:Fax", "force")]
    plain = expand_effects(effects, {"name": "Spooler"}, FACTS)
    assert [(r, e.when) for r, e in plain] == [
        ("service:Spooler", None), ("service:Fax", "not force"), ("service:PrintNotify", "not force")]
    with pytest.raises(TemplateError):
        expand_effects(effects, {"name": "Spooler", "force": "yes"}, FACTS)


def test_derive_inverse_for_each():
    scope = {
        "service:Spooler": {"name": "Spooler", "status": "Running", "dependents": FACTS["dependents"],
                            "depends_on": ["RpcSs"]},
        "service:RpcSs": {"name": "RpcSs", "status": "Running"},
    }
    steps = [
        InverseStep(tool="services_start", args={"name": "{name}"}),
        InverseStep(tool="services_start", args={"name": "{d.name}"},
                    for_each="d in snapshot.dependents if d.status == Running"),
        InverseStep(tool="services_stop", args={"name": "{d.name}"}, for_each="d in snapshot.depends_on"),
    ]
    assert derive_inverse(steps, {"name": "Spooler"}, scope) == (
        InverseAction("services_start", {"name": "Spooler"}),
        InverseAction("services_start", {"name": "Fax"}),
        InverseAction("services_stop", {"name": "RpcSs"}),
    )
    filtered = [InverseStep(tool="services_stop", args={"name": "{d.name}"},
                            for_each="d in snapshot.depends_on if d.status == Stopped")]
    assert derive_inverse(filtered, {"name": "Spooler"}, scope) == ()
    with pytest.raises(TemplateError):  # the target is not in scope
        derive_inverse(steps, {"name": "Other"}, scope)
