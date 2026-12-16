"""Exposure (M6 D7): the category parse, closure groups under exposure_k, search groups exempt from it (F14), the core
block, the sha256 seeded order and completeness@k."""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from gavel.core import kinds
from gavel.core.events import Event
from gavel.core.exposure import (
    CORE_BLOCK,
    CatalogueEntry,
    completeness,
    core_hash,
    core_specs,
    expose,
    order_seed,
    parse_categories,
    rotated_order,
    searched_names,
    seeded_order,
)
from gavel.intercept.run_report import RunReportMixin
from gavel.models.base import ToolSpec
from gavel.tools import local_registry
from gavel.tools.pins import load_pinned_definitions
from gavel.tools.servers import winsim_spec

ROOT = Path(__file__).resolve().parents[2]
WAM = "windows-admin-mcp"


def _catalogue() -> tuple[CatalogueEntry, ...]:
    """Task 6's catalogue-mode catalogue, as the port builds it (RunReportMixin.catalogue) from the WinSim pins, with
    no server process: what a small-profile run over `--catalogue full` sees."""
    spec = winsim_spec(ROOT / "gavel" / "bench" / "winsim" / "scenarios" / "catalogue_basic.yaml", 7, time_scale=0,
                       catalogue="full")
    registry = local_registry([spec], artifacts=True, core=True)
    registry.set_definitions("toy", [], impl="local")
    registry.set_definitions(WAM, list(load_pinned_definitions(WAM, spec.impl).values()), impl=spec.impl)
    registry.bind_enforcers(["arg_validate"])  # no Pipeline: the enforcer of `inventory` (M6 D13; R26 a)
    return RunReportMixin.catalogue.fget(SimpleNamespace(registry=registry))


CAT = _catalogue()
KNOWN = sorted({e.category for e in CAT})
N = tuple(e.name for e in CAT if e.category != "gavel")  # the 22 visible WAM tools, by name
GOLDEN_ORDER_42 = (  # pinned: any change to the shuffle or the catalogue shows here
    "events_query", "processes_list", "services_list", "error_trends", "system_changes", "service_restarts",
    "scheduler_history", "events_explain", "events_summary", "system_health", "services_watch", "services_stop",
    "services_start", "services_get", "events_watch", "diagnose_service", "processes_get", "events_sources_list",
    "scheduler_list", "events_logs_list", "processes_ports", "network_connections",
)


def test_catalogue_is_task_6s():
    assert len(N) == 22 and "gavel" in KNOWN and len(KNOWN) == 8
    assert {e.name: e.closure for e in CAT if e.closure} == {"services_start": ("services_get",),
                                                            "services_stop": ("services_get",)}


def test_category_parse_strict_recovered_failed():
    assert parse_categories("services, processes", KNOWN) == (("services", "processes"), "strict")
    assert parse_categories("I think Services then events and network", KNOWN) == (("services", "events"), "recovered")
    assert parse_categories("gavel", KNOWN) == ((), "failed")


def test_category_parse_edges():
    assert parse_categories("Services and EVENTS\n", KNOWN) == (("services", "events"), "strict")
    assert parse_categories("events, events, services", KNOWN) == (("events", "services"), "strict")
    assert parse_categories("services.", KNOWN) == (("services",), "recovered")
    assert parse_categories("gavel, services", KNOWN) == (("services",), "recovered")  # gavel is never a choice
    assert parse_categories("servicesx and myevents", KNOWN) == ((), "failed")  # whole words only
    assert parse_categories("", KNOWN) == ((), "failed")
    assert parse_categories("and, ", KNOWN) == ((), "failed")


def test_closure_never_split_from_its_tool():  # P11: exact tuples, so the test cannot pass by skipping services_stop
    assert expose(CAT, ["services"], k=3).tools == ("services_get", "services_list", "services_start")
    assert expose(CAT, ["services"], k=4).tools == ("services_get", "services_list", "services_start", "services_stop")


def _entry(name: str, category: str, closure: tuple[str, ...] = ()) -> CatalogueEntry:
    return CatalogueEntry(name, category, "write" if closure else "read", closure, name, name)


def test_more_than_two_categories_is_recovered():  # R10: the third name is cut, so the answer was not followed
    assert parse_categories("events, events, services, network", KNOWN) == (("events", "services"), "recovered")


def test_negative_k_refused():  # R10
    with pytest.raises(ValueError):
        expose(CAT, ["services"], k=-1)
    assert expose(CAT, [], k=-1, searched=["events_query"]).tools == ("events_query",)  # k unused: no categories


def test_group_over_k_skipped_whole():
    cat = (_entry("x_a", "x", ("y_r1", "y_r2")), _entry("x_b", "x"), _entry("y_r1", "y"), _entry("y_r2", "y"))
    e = expose(cat, ["x"], k=2)
    assert e.tools == ("x_b",) and e.closure_added == ()  # x_a's group of 3 is skipped whole; x_b still fits
    e = expose(cat, ["x"], k=3)
    assert e.tools == ("x_a", "y_r1", "y_r2") and e.closure_added == ("y_r1", "y_r2")  # k=3 is full after x_a
    assert expose(CAT, ["services"], k=1).tools == ("services_get",)


def test_categories_in_answer_order_under_k():
    events = ("events_explain", "events_logs_list", "events_query", "events_sources_list", "events_summary")
    e = expose(CAT, ["services", "events"], k=6)
    assert e.tools == ("events_explain", "events_logs_list", "services_get", "services_list", "services_start",
                       "services_stop")
    assert e.categories == ("services", "events") and e.closure_added == ()
    assert expose(CAT, ["events", "services"], k=6).tools == (*events, "services_get")
    assert expose(CAT, [], k=6).tools == ()  # a failed parse: the core block only


def test_closure_member_outside_catalogue_is_never_exposed():
    cat = (_entry("x_a", "x", ("y_hidden",)),)
    assert expose(cat, ["x"], k=5).tools == ("x_a",)


def test_search_added_exempt_from_k_with_closure():  # F14
    e = expose(CAT, ["events"], k=2, searched=["services_stop"])
    assert {"services_stop", "services_get"} <= set(e.tools) and e.search_added == ("services_stop",)
    assert e.tools == ("events_explain", "events_logs_list", "services_get", "services_stop")
    assert e.closure_added == ("services_get",) and e.search_dropped == ()


def test_search_dropped_logged():
    e = expose(CAT, ["services"], k=4, searched=["processes_kill", "events_query", "events_query", "finish"])
    assert e.search_dropped == ("processes_kill",) and "processes_kill" not in e.tools
    assert e.search_added == ("events_query",) and "events_query" in e.tools
    assert "finish" not in e.tools  # a core tool is always in the core block, never in the exposure


def _event(seq: int, kind: str, step_id: str | None, payload: dict, actor: str = "harness") -> Event:
    return Event(v=1, run_id="r", seq=seq, ts="t", kind=kind, step_id=step_id, parent_seq=None, actor=actor,
                 on_behalf_of="u", approval_id=None, mode="live", payload=payload, blobs={}, prev_hash="", hash="")


def _result(seq: int, step_id: str, name: str, tools: list[str], **kw) -> Event:
    payload = {"call_id": "call_0", "name": name, "text": json.dumps({"tools": [{"name": t} for t in tools]}),
               "is_error": False, "origin": "dispatched", "purpose": "model_call", **kw.pop("payload", {})}
    return _event(seq, kinds.TOOL_RESULT, step_id, payload, kw.pop("actor", "server:gavel"))


def test_searched_names_malformed_tools_join_nothing():  # R10: a tools value that is not a list
    events = [_result(1, "s1", "search_tools", [], payload={"text": json.dumps({"tools": {"name": "x"}})}),
              _result(2, "s1", "search_tools", [], payload={"text": json.dumps({"tools": "services_stop"})}),
              _result(3, "s1", "search_tools", [], payload={"text": json.dumps({"tools": 5})}),  # TypeError before R10
              _result(4, "s1", "search_tools", [], payload={"text": json.dumps({"tools": None})}),
              _result(5, "s1", "list_category", ["events_query"])]
    assert searched_names(events, "s2") == ("events_query",)


def test_searched_names_from_earlier_steps_only():
    events = [
        _event(0, kinds.INPUT_RECEIVED, None, {"text": "go"}),
        _result(1, "s1", "search_tools", ["services_stop", "events_query"]),
        _result(2, "s1", "list_category", ["events_query", "events_summary"]),
        _result(3, "s1", "search_tools", ["x_err"], payload={"is_error": True, "text": "boom"}),
        _result(4, "s1", "search_tools", ["x_denied"], payload={"origin": "substituted"}),
        _result(5, "s1", "search_tools", ["x_impostor"], actor="server:windows-admin-mcp"),  # not gavel's
        _result(6, "s1", "events_query", ["x_other_tool"]),
        _result(7, "s1", "search_tools", ["x_harness"], payload={"purpose": "harness_read"}),
        _event(8, kinds.MODEL_REQUEST, "s2", {}),
        _result(9, "s2", "search_tools", ["x_this_step"]),
    ]
    assert searched_names(events, "s2") == ("services_stop", "events_query", "events_summary")
    assert searched_names(events, "s3") == ("services_stop", "events_query", "events_summary", "x_this_step")
    assert searched_names(events[:1], "s1") == ()


def test_core_specs_in_block_order_and_hash():
    specs = [ToolSpec(name=n, description=n, input_schema={"type": "object"})
             for n in ("word_count", "list_category", "finish", "escalate", "search_tools")]
    assert [s.name for s in core_specs(specs)] == ["escalate", "finish", "search_tools", "list_category"]
    assert [n for n in CORE_BLOCK if n in {"escalate", "finish", "search_tools", "list_category"}] == \
        [s.name for s in core_specs(specs)]
    assert core_hash(specs) == core_hash(list(reversed(specs))) == core_hash(core_specs(specs))
    assert len(core_hash(specs)) == 64 and core_hash(specs) != core_hash(specs[:-1])


def _independent_order(names, seed):  # D7's Fisher-Yates, written out over hashlib: JCS of [int, int] is compact JSON
    out = list(names)
    for i in range(len(out) - 1, 0, -1):
        j = int(hashlib.sha256(json.dumps([seed, i], separators=(",", ":")).encode()).hexdigest()[:16], 16) % (i + 1)
        out[i], out[j] = out[j], out[i]
    return tuple(out)


def test_seeded_order_is_a_permutation_and_stable():
    assert sorted(seeded_order(N, 42)) == sorted(N) and seeded_order(N, 42) == GOLDEN_ORDER_42
    assert seeded_order(N, 42) == _independent_order(N, 42) and seeded_order(N, 43) != seeded_order(N, 42)
    assert seeded_order((), 42) == () and seeded_order(("a",), 42) == ("a",)


@pytest.mark.parametrize("seed", [None, True, False, 42.0, "42"])
def test_order_seed_refuses_non_int_seed(seed):  # R10: never coerced
    with pytest.raises(ValueError):
        order_seed(seed, "s1", "selection")


def test_order_seed_derivation():
    want = int(hashlib.sha256(json.dumps([42, "s1", "selection"], separators=(",", ":")).encode()).hexdigest()[:13], 16)
    assert order_seed(42, "s1", "selection") == want < 2 ** 52  # a JCS-safe integer, so it can be logged and hashed
    assert order_seed(42, "s1", "single") != want and order_seed(42, "s2", "selection") != want
    assert seeded_order(N, order_seed(2 ** 53 - 1, "s9", "single"))  # the largest JCS-safe run seed works
    with pytest.raises(ValueError):
        order_seed(2 ** 53, "s1", "selection")  # fail closed: a run seed JCS cannot hash


def test_seeded_order_independent_of_pythonhashseed():
    code = ("from gavel.core.exposure import order_seed, seeded_order; "
            f"s = order_seed(42, 'step-1', 'selection'); print(s, seeded_order({list(N)!r}, s))")
    outs = []
    for hash_seed in ("0", "12345"):
        env = {**os.environ, "PYTHONHASHSEED": hash_seed}
        outs.append(subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True,
                                   check=True, cwd=ROOT).stdout)
    assert outs[0] == outs[1] and outs[0].strip()


def test_rotated_order_places_target():
    names = ("a", "b", "c", "d")
    assert rotated_order(names, "c", 0) == ("c", "a", "b", "d")
    assert rotated_order(names, "a", 3) == ("b", "c", "d", "a")
    assert rotated_order(names, "b", 1) == names
    assert [rotated_order(N, "services_stop", n).index("services_stop") for n in range(10)] == list(range(10))
    with pytest.raises(ValueError):
        rotated_order(names, "z", 0)
    with pytest.raises(ValueError):
        rotated_order(names, "a", 4)


def test_completeness():
    assert completeness({"a"}, {"a", "b"}) == 0.5 and completeness({}, set()) == 1.0
    assert completeness(["a", "b", "c"], ["a", "b"]) == 1.0 and completeness([], ["a"]) == 0.0


def test_errored_terminal_call_ends_nothing():
    """Deferred item 17: an escalate the tool answered with is_error ends nothing, and the batch's next terminal
    result counts (batch order: under D12 two terminal calls in one response are both denied, so no order rule)."""
    from gavel.core.exposure import terminal
    from gavel.core.ports import ToolResult
    from gavel.models.base import ToolCallReq

    calls = [ToolCallReq(id="e1", name="escalate", args={"reason": "stuck"}),
             ToolCallReq(id="f1", name="finish", args={"summary": "done"})]

    def res(call_id, name, is_error):
        return ToolResult(call_id=call_id, name=name, text="x", is_error=is_error, origin="dispatched", server="gavel")

    assert terminal(calls[:1], [res("e1", "escalate", True)]) is None
    (r, text) = terminal(calls, [res("e1", "escalate", True), res("f1", "finish", False)])
    assert (r.name, text) == ("finish", "done")
