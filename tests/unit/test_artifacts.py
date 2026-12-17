"""The two artifact tools (M4a C10, §8.4): read_artifact and grep_artifact read a model-call result from the log."""

from __future__ import annotations

import json

from gavel.core.events import EventLog
from gavel.core.views import ResultView
from gavel.intercept.contract import TransportResult
from gavel.models.profiles import load_profile
from gavel.tools import local_registry
from gavel.tools.artifacts import ARTIFACT_SPECS, artifact_tools, resolve_handle
from gavel.tools.canary import CANARY_SPECS
from gavel.tools.core_tools import CORE_SPECS
from gavel.tools.host_mode import ARTIFACT_SERVER, ARTIFACT_TOOLS, host_allows
from gavel.tools.pins import load_pinned_definitions, load_pins
from gavel.tools.registry import ToolDefinition, pins_from_definitions

PROFILE = load_profile("test-frontier")


def _log(tmp_path, results):
    """Per result (step_id, call_id, name, text[, extra payload]) one tool.result."""
    log = EventLog.create(tmp_path)
    log.append("input.received", {"text": "t"}, actor="harness", on_behalf_of="user")
    for step, call_id, name, text, *extra in results:
        payload = {"call_id": call_id, "name": name, "text": text, "is_error": False, "origin": "dispatched",
                   "purpose": "model_call", **(extra[0] if extra else {})}
        log.append("tool.result", payload, actor="server:s", on_behalf_of="user", step_id=step)
    return log


def _tools(log, views=None):
    return artifact_tools(lambda: log.events, views or {})


def test_read_artifact_default_window(tmp_path):
    text = "\n".join(f"row {i}" for i in range(1, 301))
    log = _log(tmp_path, [("step-1", "call_0", "word_count", text)])
    out = _tools(log)["read_artifact"]({"handle": "art:step-1:call_0"})
    assert out == TransportResult("lines 1-50 of 300:\n" + "\n".join(f"row {i}" for i in range(1, 51)), False, {})
    out = _tools(log)["read_artifact"]({"handle": "art:step-1:call_0", "offset": 290, "limit": 50})
    assert out.text == "lines 291-300 of 300:\n" + "\n".join(f"row {i}" for i in range(291, 301))


def test_read_artifact_limit_capped_at_200_lines_and_16000_chars(tmp_path):
    text = "\n".join(f"{i:04d}" for i in range(1000))
    log = _log(tmp_path, [("step-1", "call_0", "word_count", text)])
    out = _tools(log)["read_artifact"]({"handle": "art:step-1:call_0", "offset": 10, "limit": 5000})
    body = out.text.split("\n")
    assert body[0] == "lines 11-210 of 1000:" and body[1:] == [f"{i:04d}" for i in range(10, 210)]
    wide = "\n".join("w" * 300 for _ in range(200))
    log = _log(tmp_path / "w", [("step-1", "call_0", "word_count", wide)])
    out = _tools(log)["read_artifact"]({"handle": "art:step-1:call_0", "limit": 200})
    header, body_text = out.text.split("\n", 1)
    assert len(body_text) <= 16_000 and body_text.endswith("…")
    shown = body_text.split("\n")
    assert header == "lines 1-54 of 200 (line 54 cut):" and len(shown) == 54  # 53 whole lines (15,952 chars) + a cut one
    one = "é" * 40_000
    log = _log(tmp_path / "one", [("step-1", "call_0", "word_count", one)])
    out = _tools(log)["read_artifact"]({"handle": "art:step-1:call_0"})
    assert out.text == "lines 1-1 of 1 (line 1 cut):\n" + "é" * 15_999 + "…"


def test_grep_is_literal_case_insensitive(tmp_path):
    text = "alpha\nA.*B literal\naxxb\nBETA a.*b again\ngamma"
    log = _log(tmp_path, [("step-1", "call_0", "word_count", text)])
    out = _tools(log)["grep_artifact"]({"handle": "art:step-1:call_0", "text": "a.*b"})
    assert out == TransportResult("2 matching lines (2 shown):\n2: A.*B literal\n4: BETA a.*b again", False, {})
    out = _tools(log)["grep_artifact"]({"handle": "art:step-1:call_0", "text": "nothing"})
    assert out.text == "0 matching lines (0 shown):"


def test_grep_at_most_50_lines_each_cut(tmp_path):
    text = "\n".join(f"hit {i} " + "h" * 500 for i in range(120))
    log = _log(tmp_path, [("step-1", "call_0", "word_count", text)])
    out = _tools(log)["grep_artifact"]({"handle": "art:step-1:call_0", "text": "HIT"})
    header, body = out.text.split("\n", 1)
    shown = body.split("\n")
    m = len(shown)
    assert header == f"120 matching lines ({m} shown, line {m} cut):" and m <= 50  # every line is a hit
    assert len(body) <= 16_000 and shown[0].startswith("1: hit 0 ") and body.endswith("…")
    short = "\n".join(f"hit {i}" for i in range(120))
    log = _log(tmp_path / "s", [("step-1", "call_0", "word_count", short)])
    out = _tools(log)["grep_artifact"]({"handle": "art:step-1:call_0", "text": "hit"})
    lines = out.text.split("\n")
    assert lines[0] == "120 matching lines (50 shown):" and lines[1:] == [f"{i + 1}: hit {i}" for i in range(50)]


def test_unknown_handle_is_an_error(tmp_path):
    log = _log(tmp_path, [("step-1", "call_0", "word_count", "x")])
    for name, args in (("read_artifact", {"handle": "art:step-9:call_0"}),
                       ("grep_artifact", {"handle": "art:step-9:call_0", "text": "x"})):
        assert _tools(log)[name](args) == TransportResult("no artifact with handle art:step-9:call_0", True, {})


def test_bad_arguments_are_errors(tmp_path):
    log = _log(tmp_path, [("step-1", "call_0", "word_count", "x")])
    tools = _tools(log)
    for args in ({}, {"handle": 3}, {"handle": "art:step-1:call_0", "offset": -1},
                 {"handle": "art:step-1:call_0", "limit": 0}, {"handle": "art:step-1:call_0", "limit": True},
                 {"handle": "art:step-1:call_0", "offset": "1"}):
        assert tools["read_artifact"](args).is_error, args
    for args in ({"handle": "art:step-1:call_0"}, {"handle": "art:step-1:call_0", "text": 5}):
        assert tools["grep_artifact"](args).is_error, args


def test_handles_distinguish_steps_with_same_call_id(tmp_path):
    log = _log(tmp_path, [("step-1", "call_0", "word_count", "first"), ("step-2", "call_0", "word_count", "second")])
    assert resolve_handle(log.events, "art:step-1:call_0") == "first"
    assert resolve_handle(log.events, "art:step-2:call_0") == "second"
    assert resolve_handle(log.events, "art:step-3:call_0") is None
    assert resolve_handle(log.events, "step-1:call_0") is None


def test_resolve_handle_reads_viewed_text_of_model_calls_only(tmp_path):
    views = {"services_list": ResultView({"Status": {4: "Running"}}, as_list=True)}
    log = _log(tmp_path, [
        ("step-1", "call_0", "services_list", '{"Name":"a","Status":4}'),
        ("step-1", "call_1", "services_list", '{"Status":4}', {"is_error": True}),
        ("step-1", "call_2", "services_list", '{"Status":4}', {"origin": "substituted"}),
        ("step-1", "call_3", "services_list", '{"Status":4}', {"purpose": "harness_read"}),
    ])
    assert json.loads(resolve_handle(log.events, "art:step-1:call_0", views)) == [{"Name": "a", "Status": "Running"}]
    assert resolve_handle(log.events, "art:step-1:call_1", views) == '{"Status":4}'  # an error: raw
    assert resolve_handle(log.events, "art:step-1:call_2", views) == '{"Status":4}'  # substituted: raw
    assert resolve_handle(log.events, "art:step-1:call_3", views) is None  # not a model call
    out = _tools(log, views)["read_artifact"]({"handle": "art:step-1:call_0"})
    assert out.text.split("\n")[:3] == ["lines 1-6 of 6:", "[", "  {"]


def test_artifact_tools_read_the_log_when_called(tmp_path):
    log = _log(tmp_path, [])
    read = _tools(log)["read_artifact"]
    assert read({"handle": "art:step-1:call_0"}).is_error
    log.append("tool.result", {"call_id": "call_0", "name": "x", "text": "late", "is_error": False,
                               "purpose": "model_call"}, actor="server:s", on_behalf_of="user", step_id="step-1")
    assert read({"handle": "art:step-1:call_0"}).text == "lines 1-1 of 1:\nlate"


def test_specs_names_and_pins():
    assert {s.name for s in ARTIFACT_SPECS} == ARTIFACT_TOOLS
    # the artifact, core (M6 D5, P7) and canary (M6 D16, P24) specs: the whole gavel.local.json, no more, no less
    defs = [ToolDefinition.from_spec(ARTIFACT_SERVER, s) for s in (*ARTIFACT_SPECS, *CORE_SPECS, *CANARY_SPECS)]
    assert load_pins(ARTIFACT_SERVER, "local") == pins_from_definitions(defs)
    assert load_pinned_definitions(ARTIFACT_SERVER, "local") == {(d.server, d.name): d for d in defs}


def test_local_registry_loads_artifact_tools_only_when_asked():
    off = local_registry()
    assert "read_artifact" not in off.visible() and not any(k[0] == "gavel" for k in off.pins)
    on = local_registry(artifacts=True)
    assert on.visible()["read_artifact"] == ("gavel", "read_artifact")
    assert on.visible()["grep_artifact"] == ("gavel", "grep_artifact")
    assert on.impls["gavel"] == "local"
    for name in ARTIFACT_TOOLS:
        m = on.manifest(("gavel", name))
        assert (m.risk, m.category, m.model_visible, m.native_gate, m.inverse) == ("read", "gavel", True, "none", None)
        assert host_allows(("gavel", name), m)


def test_shipped_artifact_tools_pass_the_read_only_host_floor():
    """C2: in read-only host mode the shipped artifact tools stay visible, and Lock 5 does not apply to them (they
    never reach PowerShell; tests/pipeline/test_floor.py pins that every other tool still gets Lock 5)."""
    from gavel.core.canon import sha256_hex
    from gavel.intercept.contract import ToolCall
    from gavel.intercept.floor import floor_refusal
    from gavel.tools.host_mode import read_only_violations

    reg = local_registry(artifacts=True)
    reg.mark_read_only_host()
    assert read_only_violations(reg) == []
    assert {"read_artifact", "grep_artifact"} <= set(reg.visible()) and "word_count" not in reg.visible()
    args = {"handle": "art:step-1:call_0", "text": "caf\u00e9 '$x'"}
    call = ToolCall("c1", "gavel", "grep_artifact", args, sha256_hex(args), reg.manifest(("gavel", "grep_artifact")))
    assert floor_refusal(call, reg) is None


def test_offset_past_the_end_says_so(tmp_path):
    text = "\n".join(f"row {i}" for i in range(300))
    log = _log(tmp_path, [("step-1", "call_0", "word_count", text)])
    read = _tools(log)["read_artifact"]
    assert read({"handle": "art:step-1:call_0", "offset": 300}) == TransportResult(
        "no lines at offset 300 of 300", False, {})
    assert read({"handle": "art:step-1:call_0", "offset": 299}).text == "lines 300-300 of 300:\nrow 299"


def test_grep_cut_header_names_the_source_line(tmp_path):
    text = "\n".join(["miss"] * 9 + ["HIT " + "h" * 20_000])
    log = _log(tmp_path, [("step-1", "call_0", "word_count", text)])
    out = _tools(log)["grep_artifact"]({"handle": "art:step-1:call_0", "text": "hit"})
    header, body = out.text.split("\n", 1)
    assert header == "1 matching lines (1 shown, line 10 cut):" and len(body) == 16_000 and body.endswith("…")


def test_pipeline_artifacts_flag_must_match_the_registry(tmp_path):
    import pytest

    from gavel.core.events import EventLog
    from gavel.intercept.contract import Principal
    from gavel.intercept.pipeline import Pipeline
    from gavel.mcp.dispatch import LocalToolTransport

    principal = Principal(user="u", host="h", elevation="standard", session_id="s")
    for n, (reg, on) in enumerate([(local_registry(), True), (local_registry(artifacts=True), False)]):
        with pytest.raises(ValueError, match="artifact tools"):
            Pipeline([], EventLog.create(tmp_path / f"a{n}"), principal, None, registry=reg, artifacts=on)
    with pytest.raises(ValueError, match="transport="):
        Pipeline([], EventLog.create(tmp_path / "t"), principal, None, registry=local_registry(artifacts=True),
                 artifacts=True, transport=LocalToolTransport({}))
    p = Pipeline([], EventLog.create(tmp_path / "ok"), principal, None, registry=local_registry(artifacts=True),
                 artifacts=True)
    assert p.fingerprint()["artifacts"] is True
