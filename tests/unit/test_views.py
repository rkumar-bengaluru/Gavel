"""Render policy v3 result views (M4a C9): enum names, list shape and the mojibake flag."""

from __future__ import annotations

import json
from pathlib import Path

from gavel.core.events import EventLog
from gavel.core.render import render
from gavel.core.views import MOJIBAKE_LINE, ResultView, apply_view, looks_mojibake
from gavel.models.profiles import load_profile
from gavel.tools import MANIFEST_ROOT, local_registry
from gavel.tools.display import ENUM_TABLES, views_for
from gavel.tools.manifest import load_manifests
from gavel.tools.registry import ToolDefinition, ToolRegistry
from gavel.tools.servers import WINSIM_SCENARIO, winsim_spec
from gavel.verify.normalise import START_TYPE_NAMES, STATUS_NAMES, TASK_STATE_NAMES

PROFILE = load_profile("claude-opus")
STATUS = {1: "Stopped", 4: "Running"}


def test_enum_ints_named():
    v = ResultView({"Status": STATUS}, as_list=True)
    assert json.loads(apply_view(v, '{"Name":"Spooler","Status":4}')) == [{"Name": "Spooler", "Status": "Running"}]


def test_view_output_is_indented():
    out = apply_view(ResultView({}, False), '{"a":1,"b":2}')
    assert out == '{\n  "a": 1,\n  "b": 2\n}'


def test_null_becomes_empty_list():
    assert apply_view(ResultView({}, True), "null") == "[]"


def test_list_stays_a_list_and_object_is_left_without_as_list():
    assert json.loads(apply_view(ResultView({}, True), '[{"a":1}]')) == [{"a": 1}]
    assert json.loads(apply_view(ResultView({}, False), '{"a":1}')) == {"a": 1}
    assert apply_view(ResultView({}, False), "null") == "null"
    assert apply_view(ResultView({}, True), "[]") == "[]"


def test_as_list_leaves_scalars():
    v = ResultView({}, as_list=True)
    assert apply_view(v, '"just text"') == '"just text"'
    assert apply_view(v, "42") == "42"
    assert apply_view(v, "1.5") == "1.5"


def test_enum_key_with_null_or_float_left():
    v = ResultView({"Status": STATUS}, as_list=False)
    assert json.loads(apply_view(v, '{"Status":null,"X":{"Status":4.0}}')) == {"Status": None, "X": {"Status": 4.0}}


def test_non_json_text_unchanged():
    v = ResultView({"Status": STATUS}, as_list=True)
    for text in ("Access denied", "", '{"Status": 4', "  {broken"):
        assert apply_view(v, text) == text
    assert apply_view(None, '{"Status":4}') == '{"Status":4}'  # no view: the raw text, not even re-laid-out


def test_enum_at_any_depth_and_unknown_int_kept():
    v = ResultView({"Status": STATUS}, as_list=False)
    text = json.dumps({"Name": "A", "Status": 1, "DependentServices": [
        {"Name": "B", "Status": 4, "DependentServices": [{"Name": "C", "Status": 9, "Other": {"Status": 1}}]}]})
    got = json.loads(apply_view(v, text))
    assert got["Status"] == "Stopped"
    b = got["DependentServices"][0]
    assert b["Status"] == "Running"
    assert b["DependentServices"][0]["Status"] == 9  # unknown int: left as it is
    assert b["DependentServices"][0]["Other"]["Status"] == "Stopped"


def test_enum_only_replaces_ints_under_its_key():
    v = ResultView({"Status": STATUS}, as_list=False)
    got = json.loads(apply_view(v, '{"Status":"Running","Code":4,"Flag":true,"Nested":{"Status":true},"X":[4]}'))
    assert got == {"Status": "Running", "Code": 4, "Flag": True, "Nested": {"Status": True}, "X": [4]}


def test_non_ascii_kept_unescaped():
    v = ResultView({}, as_list=True)
    assert apply_view(v, '{"Name":"服务 Ω"}') == '[\n  {\n    "Name": "服务 Ω"\n  }\n]'


def test_lone_surrogate_or_deep_json_left_raw():
    v = ResultView({}, as_list=True)
    assert apply_view(v, '{"a":"\\ud800"}') == '{"a":"\\ud800"}'  # would not encode as UTF-8
    deep = "[" * 100_000 + "]" * 100_000
    assert apply_view(v, deep) == deep


def test_mojibake_detector():
    assert looks_mojibake("SpÃ¶oler")
    for bad in ("Â\xa0x", "â€™", "a�b"):
        assert looks_mojibake(bad)
    for good in ("Spooler", "Spööler", "Ünïcødé ✓ 服务 Ω", "Ã", "â"):
        assert not looks_mojibake(good)
    assert MOJIBAKE_LINE == ("[Gavel: this output contains character sequences that look mis-decoded; names in it "
                             "may be garbled.]")


def _log(tmp_path, text, name="services_list", is_error=False, purpose=None, origin=None):
    log = EventLog.create(tmp_path)
    log.append("input.received", {"text": "t"}, actor="harness", on_behalf_of="user")
    blob = log.blobs.put_json({"provider_blocks": None})
    log.append("model.response", {
        "provider": "ollama", "model": "m", "stop_reason": "tool_use",
        "usage": {"input": 1, "output": 1, "cached_input": 0}, "latency_ms": 1, "text": "",
        "tool_calls": [{"id": "c1", "name": name, "args": {}, "raw_args": None, "parse_error": None}],
    }, actor="model:m", on_behalf_of="user", blobs={"response": blob})
    payload = {"call_id": "c1", "name": name, "text": text, "is_error": is_error}
    if purpose:
        payload["purpose"] = purpose
    if origin:
        payload["origin"] = origin
    log.append("tool.result", payload, actor="server:s", on_behalf_of="user")
    return log


def _tool_texts(log, views):
    return [m.text for m in render(log.events, PROFILE, [], log.blobs, views=views).request.messages
            if m.role == "tool"]


def test_mojibake_line_appended(tmp_path):
    log = _log(tmp_path / "a", '{"Name":"SpÃ¶oler"}')
    assert _tool_texts(log, {}) == ['{"Name":"SpÃ¶oler"}\n' + MOJIBAKE_LINE]
    log = _log(tmp_path / "b", '{"Name":"Spooler"}')
    assert _tool_texts(log, {}) == ['{"Name":"Spooler"}']


def test_render_applies_view_by_tool_name_then_mojibake(tmp_path):
    views = {"services_list": ResultView({"Status": STATUS}, as_list=True)}
    log = _log(tmp_path / "a", '{"Name":"SpÃ¶oler","Status":4}')
    [text] = _tool_texts(log, views)
    body, flag = text.rsplit("\n", 1)
    assert json.loads(body) == [{"Name": "SpÃ¶oler", "Status": "Running"}] and flag == MOJIBAKE_LINE
    other = _log(tmp_path / "b", '{"Status":4}', name="services_get")
    assert _tool_texts(other, views) == ['{"Status":4}']  # another tool's view does not apply


def test_render_leaves_error_results_unviewed(tmp_path):
    views = {"services_list": ResultView({"Status": STATUS}, as_list=True)}
    log = _log(tmp_path, '{"error":"x","Status":4}', is_error=True)
    assert _tool_texts(log, views) == ['{"error":"x","Status":4}']


def test_render_leaves_substituted_results_unviewed_but_flags_mojibake(tmp_path):
    views = {"services_list": ResultView({"Status": STATUS}, as_list=True)}
    log = _log(tmp_path / "a", '{"Status":4}', origin="substituted")
    assert _tool_texts(log, views) == ['{"Status":4}']
    log = _log(tmp_path / "b", '{"Status":4}', origin="dispatched")
    assert json.loads(_tool_texts(log, views)[0]) == [{"Status": "Running"}]
    log = _log(tmp_path / "c", "SpÃ¶oler", origin="substituted")
    assert _tool_texts(log, views) == ["SpÃ¶oler\n" + MOJIBAKE_LINE]


def test_render_views_default_is_none(tmp_path):
    log = _log(tmp_path, '{"Status":4}')
    assert [m.text for m in render(log.events, PROFILE, [], log.blobs).request.messages if m.role == "tool"] == [
        '{"Status":4}']


def test_views_for_reads_manifest_display():
    reg = local_registry([winsim_spec(WINSIM_SCENARIO, 7, time_scale=0)])
    views = views_for(reg)
    status = {i + 1: n for i, n in enumerate(STATUS_NAMES)}
    start = dict(enumerate(START_TYPE_NAMES))
    state = dict(enumerate(TASK_STATE_NAMES))
    assert views["services_get"] == ResultView({"Status": status, "StartType": start}, as_list=False)
    assert views["services_list"].as_list and views["services_list"].enums["Status"] == status
    assert views["scheduler_list"].enums["State"] == state
    assert views["events_summary"] == ResultView({}, as_list=True)
    assert "processes_ports" not in views or "State" not in views["processes_ports"].enums  # a TCP state
    assert "word_count" not in views  # no display, no view
    for m in reg.manifests.values():
        assert (m.tool in views) == (m.display is not None)


# ---- M4b-1 Task 6 -----------------------------------------------------------------------------------------------

ROOT = Path(__file__).resolve().parents[2]


def _manifests():
    return {t: m for (_, t), m in load_manifests(MANIFEST_ROOT).items()}


def test_view_leaves_null_start_type():
    """A service whose StartType the server reports as null (M4a) stays null; the view never crashes on it."""
    v = ResultView({"StartType": dict(enumerate(START_TYPE_NAMES)), "Status": STATUS}, as_list=True)
    got = json.loads(apply_view(v, '{"Name":"Odd","Status":4,"StartType":null}'))
    assert got == [{"Name": "Odd", "Status": "Running", "StartType": None}]


def test_priority_class_view():
    table = ENUM_TABLES["process_priority"]
    assert table == {16384: "BelowNormal", 32768: "AboveNormal", 32: "Normal", 64: "Idle", 128: "High", 256: "RealTime"}
    v = ResultView({"PriorityClass": table}, as_list=False)
    assert json.loads(apply_view(v, '{"Name":"x","PriorityClass":32}'))["PriorityClass"] == "Normal"
    assert json.loads(apply_view(v, '{"PriorityClass":5}'))["PriorityClass"] == 5  # unknown int stays
    assert _manifests()["processes_get"].display.enums == {"PriorityClass": "process_priority"}
    reg = local_registry([winsim_spec(WINSIM_SCENARIO, 7)], artifacts=False)
    assert json.loads(apply_view(views_for(reg)["processes_get"], '{"PriorityClass":128}'))["PriorityClass"] == "High"


def test_scheduler_get_hidden():
    m = _manifests()["scheduler_get"]
    assert m.model_visible is False
    # Even with a definition and a pin it is never offered: the manifest hides it.
    reg = ToolRegistry({("windows-admin-mcp", "scheduler_get"): m}, {})
    reg.set_definitions("windows-admin-mcp", [ToolDefinition("windows-admin-mcp", "scheduler_get", "d", {"type": "object"}, None)],
                        impl="local")
    assert "scheduler_get" not in reg.visible()
    for spec in (winsim_spec(WINSIM_SCENARIO, 7),):
        assert "scheduler_get" not in local_registry([spec], artifacts=False).visible()


def test_scheduler_get_not_a_recovery_tool():
    m = _manifests()["scheduler_delete"]
    assert "scheduler_get" not in m.recovery_tools and "scheduler_list" in m.recovery_tools


def test_empty_rows_fixture_passes_through_views():
    """Real WAM in shape, with the `[{}]` rows verbatim (a PowerShell empty-object row), but scrubbed and partly
    synthetic: the view keeps the empty object."""
    rows = json.loads((ROOT / "tests" / "winsim" / "fixtures" / "real_wam" / "empty_rows.json").read_text("utf-8"))
    assert json.loads(rows["service_restarts"])["servicesWithFrequentRestarts"] == [{}]
    assert json.loads(rows["system_health"])["recentErrors"] == [{}]
    v = ResultView({"Status": STATUS}, as_list=False)
    got = json.loads(apply_view(v, rows["system_health"]))
    assert got["recentErrors"] == [{}] and got["stoppedAutoServices"][0]["Status"] == "Stopped"
