"""The core tools of server `gavel` (M6 D5): what search_tools and list_category return, and what they never return."""

from __future__ import annotations

import json

import pytest
from conftest import FakeAdapter
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from gavel.change.executor import InProcessChangeExecutor
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.exposure import CORE_BLOCK, TERMINAL, CatalogueEntry
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.profiles import load_profile
from gavel.tools import local_registry
from gavel.tools.core_tools import CORE_SPECS, NOTED, core_handlers, summary_of
from gavel.tools.pins import load_pinned_definitions, load_pins

WAM = "windows-admin-mcp"


def _entry(name: str, category: str, description: str) -> CatalogueEntry:
    return CatalogueEntry(name, category, "read", (), summary_of(description), description)


# P6: a hand-built catalogue; the expected order below is computed by hand from D5's rule (-score, name).
CAT = (
    _entry("services_stop", "services", "Stop a Windows service. Gavel checks it stopped."),  # stop, service: 2
    _entry("services_start", "services", "Start a Windows service."),  # service: 1
    _entry("services_restart", "services", "Restart a Windows service."),  # service: 1
    _entry("diagnose_service", "diagnostics", "Diagnose why one fails."),  # service (a name part): 1
    _entry("processes_kill", "processes", "Stop a process by its id."),  # stop: 1
    _entry("scheduler_disable", "scheduler", "Stop a scheduled task from running."),  # stop: 1
    _entry("services_list", "services", "List the services."),  # "services" is not "service": 0
    _entry("events_query", "events", "Query an event log."),  # 0
)
# Score 1 ties by name: diagnose_service, processes_kill, scheduler_disable, services_restart, services_start (cut).
EXPECTED_BY_HAND = ["services_stop", "diagnose_service", "processes_kill", "scheduler_disable", "services_restart"]


def _call(name: str, args: dict, cat=CAT) -> object:
    return core_handlers(lambda: cat)[name](args)


def test_search_tools_ranks_and_caps():
    out = json.loads(_call("search_tools", {"query": "stop service"}))
    assert [t["name"] for t in out["tools"]] == EXPECTED_BY_HAND and len(out["tools"]) <= 5
    assert out["tools"][0] == {"name": "services_stop", "category": "services", "summary": "Stop a Windows service."}


def test_search_tools_tokens_are_lowercase_distinct_and_alphanumeric():
    same = _call("search_tools", {"query": "stop service"})
    assert _call("search_tools", {"query": "STOP, stop... Service!"}) == same
    assert json.loads(_call("search_tools", {"query": "zzz --- !!"})) == {"tools": []}
    assert json.loads(_call("search_tools", {"query": ""})) == {"tools": []}


def test_summary_is_the_first_sentence_cut_at_160():
    assert summary_of("Stop a service. Then check it.") == "Stop a service."
    assert summary_of("Read lines of art:1.2 output") == "Read lines of art:1.2 output"  # no sentence end: all
    assert summary_of("Is it up?  Yes.") == "Is it up?"
    assert summary_of("x" * 300) == "x" * 160
    assert summary_of("one\n  two. three") == "one two."


def test_list_category_lists_by_name():
    out = json.loads(_call("list_category", {"name": "services"}))
    assert [t["name"] for t in out["tools"]] == ["services_list", "services_restart", "services_start",
                                                 "services_stop"]


def test_list_category_unknown_is_error():
    with pytest.raises(ValueError, match=r"^no category 'disks'; the known categories are: diagnostics, events, "
                                         r"processes, scheduler, services$"):
        _call("list_category", {"name": "disks"})


def test_finish_and_escalate_note_and_check_their_argument():
    assert _call("finish", {"summary": "done"}) == NOTED == "Gavel: noted."
    assert _call("escalate", {"reason": "unclear"}) == NOTED
    for name, args in [("finish", {}), ("finish", {"summary": 3}), ("escalate", {"why": "x"}),
                       ("search_tools", {"query": ["a"]}), ("list_category", {})]:
        with pytest.raises(TypeError, match=f"^{name} takes"):
            _call(name, args)


def test_specs_are_the_core_tools():
    names = {s.name for s in CORE_SPECS}
    assert names == set(core_handlers(lambda: ()))
    assert TERMINAL <= names <= set(CORE_BLOCK)
    for s in CORE_SPECS:
        (arg,) = s.input_schema["required"]
        assert s.input_schema == {"type": "object", "properties": {arg: {"type": "string"}}, "required": [arg]}


def _winsim_pipeline(tmp_path) -> Pipeline:
    """The shipped manifests over WinSim's pinned definitions, with the required bundle (so D26 binds what it binds
    in a run). Hidden: processes_kill and scheduler_delete (awaiting VM proof), services_get (its pin removed: unpinned),
    every sim_probe_* (model_visible false)."""
    unproven = {(WAM, "processes_kill"), (WAM, "scheduler_delete")}  # WinSim lists neither: taken from real WAM's pins
    defs = load_pinned_definitions(WAM, "winsim") | {k: d for k, d in load_pinned_definitions(WAM, "wam").items()
                                                     if k in unproven}
    pins = load_pins(WAM, "winsim") | {k: h for k, h in load_pins(WAM, "wam").items() if k in unproven}
    registry = local_registry(artifacts=True, core=True)
    registry.pins |= {k: h for k, h in pins.items() if k != (WAM, "services_get")}
    registry.set_definitions(WAM, list(defs.values()), impl="winsim")
    ex = InProcessChangeExecutor(registry)
    return Pipeline(required_interceptors(registry, Budgets(tokens=10**6), BudgetState(), ex),
                    EventLog.create(tmp_path / "run"), Principal("u", "h", "standard", "s"), None,
                    registry=registry, artifacts=True, executor=ex,
                    adapter=FakeAdapter(load_profile("test-frontier"), []))


def test_search_tools_never_returns_hidden_unpinned_or_unavailable(tmp_path):
    """Review Focus 1: the escape hatch reads the catalogue, which holds only what the model is offered."""
    p = _winsim_pipeline(tmp_path)
    defined = {n for s, n in p.registry.definitions if s == WAM}
    never = {"processes_kill", "scheduler_delete", "services_get"} | {n for n in defined if n.startswith("sim_")}
    assert {"processes_kill", "scheduler_delete", "services_get", "sim_probe_svc_state"} <= never <= defined
    shown = {e.name for e in p.catalogue}
    assert shown == set(p.registry.visible()) == {s.name for s in p.specs}
    assert not shown & never and {"services_stop", "finish", "search_tools", "read_artifact"} <= shown
    handlers = core_handlers(lambda: p.catalogue)
    words = sorted({w for d in p.registry.definitions.values() for w in (d.name.replace("_", " ") + " "
                                                                           + d.description).lower().split()})

    @settings(max_examples=50, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture])
    @given(st.lists(st.sampled_from(words), min_size=1, max_size=4))
    def check(query):
        found = {t["name"] for t in json.loads(handlers["search_tools"]({"query": " ".join(query)}))["tools"]}
        assert found <= shown and not found & never

    check()
    for hidden in sorted(never):  # by its own name and description: still never shown
        d = p.registry.definitions[(WAM, hidden)]
        found = json.loads(handlers["search_tools"]({"query": f"{hidden} {d.description}"}))["tools"]
        assert not {t["name"] for t in found} & never
    for category in sorted({e.category for e in p.catalogue}):
        listed = {t["name"] for t in json.loads(handlers["list_category"]({"name": category}))["tools"]}
        assert listed <= shown and not listed & never


# local_registry().bundle_hash() without the core manifests; re-pinned in Task 5 (exposure_closure on four manifests)
# and in Task 14 (ruling R26: `inventory` on four services manifests and the two svc_inventory probe manifests).
FRONTIER_BUNDLE_HASH = "d822c040399d88b567da5f1ffc34064f014da112bb71a90201b2f7c7fc52da58"
# pins_hash at c2e15f4: local_registry() and local_registry(artifacts=True), as `gavel run` builds it (ruling R6).
FRONTIER_PINS_HASH = "831f37cbecb28283ab3cad2649190fe88bfc3b87599919f5979b434f9e6c83a0"
FRONTIER_ARTIFACTS_PINS_HASH = "6c125272cb4586615d9f3ac0d4299f67816124d3e40431617f1a8736ccf2ed93"


def test_frontier_bundle_hash_unchanged():
    """F9, P2: without the core tools their manifests are not loaded, listed or hashed."""
    core = {("gavel", s.name) for s in CORE_SPECS}
    for registry in (local_registry(), local_registry(artifacts=True)):
        assert registry.bundle_hash() == FRONTIER_BUNDLE_HASH
        assert not core & set(registry.manifests)
    assert local_registry().pins_hash() == FRONTIER_PINS_HASH
    assert local_registry(artifacts=True).pins_hash() == FRONTIER_ARTIFACTS_PINS_HASH
    on = local_registry(artifacts=True, core=True)
    assert core <= set(on.manifests) and on.bundle_hash() != FRONTIER_BUNDLE_HASH
    assert on.pins_hash() != FRONTIER_ARTIFACTS_PINS_HASH
