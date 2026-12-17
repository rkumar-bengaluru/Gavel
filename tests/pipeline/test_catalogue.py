"""The catalogue's closure column (M6 D6): visible members only, so closure never exposes a hidden tool."""

from __future__ import annotations

from conftest import FakeAdapter

from gavel.change.executor import InProcessChangeExecutor
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.profiles import load_profile
from gavel.tools import local_registry
from gavel.tools.pins import load_pinned_definitions, load_pins

WAM = "windows-admin-mcp"


def _pipeline(tmp_path, *, unpin=()):
    registry = local_registry(artifacts=True, core=True)
    registry.pins |= {k: h for k, h in load_pins(WAM, "winsim").items() if k[1] not in unpin}
    registry.set_definitions(WAM, list(load_pinned_definitions(WAM, "winsim").values()), impl="winsim")
    ex = InProcessChangeExecutor(registry)
    return Pipeline(required_interceptors(registry, Budgets(tokens=10**6), BudgetState(), ex),
                    EventLog.create(tmp_path / "run"), Principal("u", "h", "standard", "s"), None,
                    registry=registry, artifacts=True, executor=ex,
                    adapter=FakeAdapter(load_profile("test-frontier"), []))


def test_catalogue_fills_closure_with_visible_reads(tmp_path):
    by_name = {e.name: e for e in _pipeline(tmp_path).catalogue}
    assert by_name["services_stop"].closure == ("services_get",)
    assert by_name["services_get"].closure == ()
    assert all(c in by_name for e in by_name.values() for c in e.closure)


def test_catalogue_drops_invisible_closure_members(tmp_path):
    p = _pipeline(tmp_path, unpin=("services_get",))
    by_name = {e.name: e for e in p.catalogue}
    assert "services_get" not in by_name and by_name["services_stop"].closure == ()
    assert p.aliases == {}
