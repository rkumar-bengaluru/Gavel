from __future__ import annotations

import json

import pytest
from conftest import FakeAdapter, make_response

from gavel.cli.main import main
from gavel.core.events import read_events, verify_log
from gavel.models.base import ToolCallReq
from gavel.models.ollama_native import OllamaNative
from gavel.models.profiles import load_profile


class RecordingAdapter:
    """Wraps a real OllamaNative: real build_payload, scripted complete."""

    def __init__(self, profile, script):
        self.profile = profile
        self._real = OllamaNative(profile)
        self.script = list(script)
        self.payloads = []

    def build_payload(self, req):
        return self._real.build_payload(req)

    async def complete(self, req):
        self.payloads.append(self.build_payload(req))
        return self.script.pop(0)


def test_prompt_show_matches_sent(tmp_path, monkeypatch, capsys):
    adapter = RecordingAdapter(load_profile("test-frontier"), [make_response("done")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "X"]) == 0
    capsys.readouterr()
    assert main(["prompt", "show", "--profile", "test-frontier", "--task", "X"]) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown == adapter.payloads[0]


def test_run_completed_and_replay_cli(tmp_path, monkeypatch, capsys):
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b"}, raw_args=None, parse_error=None)
    adapter = FakeAdapter(load_profile("test-frontier"), [make_response(tool_calls=[call]), make_response("two")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "count"]) == 0
    out = capsys.readouterr().out
    assert out.rstrip().endswith("two")
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    assert str(run_dir) in out
    assert main(["replay", "--exact", str(run_dir)]) == 0
    assert capsys.readouterr().out.startswith("fidelity: equal (")


def test_interrupt(tmp_path, monkeypatch):
    adapter = FakeAdapter(
        load_profile("test-frontier"),
        [
            make_response(
                tool_calls=[
                    ToolCallReq(id="c1", name="word_count", args={"text": "a"}, raw_args=None, parse_error=None)
                ]
            ),
            KeyboardInterrupt(),
        ],
    )
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "task"]) == 130
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    events, _ = read_events(run_dir / "events.jsonl")
    assert events[-1].kind == "run.finished"
    assert events[-1].payload["status"] == "interrupted"
    assert verify_log(run_dir / "events.jsonl").status == "intact"


# --- gavel run --impl winsim (Task 14) ------------------------------------------------------------------

WINSIM = ["--impl", "winsim"]
SERVER = "windows-admin-mcp"
PER_CALL_GATES = ("manifest_gate", "tool_pin", "arg_validate", "approval_gate")


def _call(cid, name, args):
    return ToolCallReq(id=cid, name=name, args=args, raw_args=None, parse_error=None)


def _winsim_run(tmp_path, monkeypatch, script, *extra):
    adapter = FakeAdapter(load_profile("test-frontier"), script)
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    code = main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), *WINSIM, *extra, "services"])
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    events, _ = read_events(run_dir / "events.jsonl")
    assert verify_log(run_dir / "events.jsonl").status == "intact"
    return code, events


def _decisions(events, call_id):
    """That call's pre_tool_call decisions: a decision carries the call's tool and args_hash, not its id."""
    (p,) = [e.payload for e in events if e.kind == "tool.proposed" and e.payload["call_id"] == call_id]
    return [
        e.payload for e in events
        if e.kind == "decision.made" and e.payload["hook"] == "pre_tool_call"
        and (e.payload["tool"], e.payload["args_hash"]) == (p["name"], p["args_hash"])
    ]


def _gates(events, call_id):
    return [d["interceptor"].split("@")[0] for d in _decisions(events, call_id)]


def test_cli_run_with_winsim_scripted_model(tmp_path, monkeypatch, capsys):
    script = [
        make_response(tool_calls=[_call("c1", "services_list", {"status": "Running"})]),
        make_response(tool_calls=[_call("c2", "services_get", {"name": "Spooler"})]),
        make_response("Spooler is running"),
    ]
    code, events = _winsim_run(tmp_path, monkeypatch, script)
    assert code == 0 and capsys.readouterr().out.rstrip().endswith("Spooler is running")
    assert events[-1].payload["status"] == "completed"
    dispatched = [e.payload for e in events if e.kind == "tool.dispatched"]
    assert [(d["purpose"], d["tool"]) for d in dispatched] == [
        ("harness_read", "config_get"), ("harness_read", "sim_probe_host_info"),  # D25: the target's elevation
        ("model_call", "services_list"),
        ("harness_read", "sim_probe_svc_inventory"),  # M6 D13: services_get's batch reads the inventory first (P21)
        ("model_call", "services_get"),
        ("harness_read", "sim_state_dump"),
    ]
    results = [e for e in events if e.kind == "tool.result" and e.payload["purpose"] == "model_call"]
    assert [r.payload["name"] for r in results] == ["services_list", "services_get"]
    for r in results:
        assert r.actor == f"server:{SERVER}" and r.payload["origin"] == "dispatched"
        assert r.payload["is_error"] is False
    assert '"Spooler"' in results[1].payload["text"]
    for cid in ("c1", "c2"):
        gates = _gates(events, cid)
        assert sorted(g for g in gates if g in PER_CALL_GATES) == sorted(PER_CALL_GATES), (cid, gates)
    (started,) = [e for e in events if e.kind == "run.started"]
    (server,) = started.payload["fingerprint"]["config"]["port"]["servers"]
    assert (server["name"], server["impl"], server["launch"]["seed"]) == (SERVER, "winsim", 7)


def test_cli_run_scenario_and_seed(tmp_path, monkeypatch):
    import hashlib
    from pathlib import Path

    scenario = Path(__file__).resolve().parents[2] / "gavel" / "bench" / "winsim" / "scenarios" / "basic.yaml"
    copy = tmp_path / "scn" / "copy.yaml"
    copy.parent.mkdir()
    copy.write_bytes(scenario.read_bytes() + b"\n# a different file\n")
    runs = tmp_path / "runs"
    runs.mkdir()
    code, events = _winsim_run(runs, monkeypatch, [make_response("ok")], "--scenario", str(copy), "--seed", "3")
    assert code == 0
    (started,) = [e for e in events if e.kind == "run.started"]
    (server,) = started.payload["fingerprint"]["config"]["port"]["servers"]
    assert server["launch"]["seed"] == 3
    assert server["launch"]["scenario_sha256"] == hashlib.sha256(copy.read_bytes()).hexdigest()


def test_winsim_invalid_args_denied_before_dispatch(tmp_path, monkeypatch):
    script = [make_response(tool_calls=[_call("c1", "services_get", {"name": 5})]), make_response("gave up")]
    code, events = _winsim_run(tmp_path, monkeypatch, script)
    assert code == 0
    deny = [d for d in _decisions(events, "c1") if d["effective"] == "Deny"]
    assert [(d["interceptor"].split("@")[0], d["reason"]) for d in deny] == [("arg_validate", "invalid_args")]
    (res,) = [e.payload for e in events if e.kind == "tool.result" and e.payload["purpose"] == "model_call"]
    assert res["origin"] == "harness" and res["is_error"] is True
    assert not [e for e in events if e.kind == "tool.dispatched" and e.payload["purpose"] == "model_call"]


def test_cli_run_interrupt_leaves_no_child(tmp_path, monkeypatch, capsys):
    import time

    from conftest import _alive, _descendants

    before = _descendants()
    seen: set[int] = set()

    class Watching(FakeAdapter):
        async def complete(self, req):
            seen.update(_descendants() - before)  # WinSim is running while the model is asked
            return await super().complete(req)

    adapter = Watching(
        load_profile("test-frontier"),
        [make_response(tool_calls=[_call("c1", "services_list", {})]), KeyboardInterrupt()],
    )
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    code = main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), *WINSIM, "services"])
    assert code == 130
    assert seen, "WinSim was not started as a child process"
    deadline = time.monotonic() + 5
    while _alive(seen) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert _alive(seen) == set()
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    events, _ = read_events(run_dir / "events.jsonl")
    assert events[-1].payload["status"] == "interrupted"
    assert [e.payload.get("tool") or e.payload["name"] for e in events if e.kind == "tool.result"] == [
        "config_get", "sim_probe_host_info", "services_list",
    ]


def test_cli_run_refuses_when_confirmation_off(tmp_path, monkeypatch, capsys):
    """Rulings C15: a WAM with confirmation off is never run against; the CLI says so and exits 1."""
    from functools import partial

    from gavel.tools.servers import IMPLS, winsim_spec

    monkeypatch.setitem(IMPLS, "winsim", (SERVER, partial(winsim_spec, require_confirmation=False)))
    code, events = _winsim_run(tmp_path, monkeypatch, [make_response("never")])
    assert code == 1
    assert "refused to start: wam_confirmation_off" in capsys.readouterr().out.splitlines()
    assert events[-1].payload == {"status": "halted", "steps": 0, "reason": "wam_confirmation_off"}


def test_cli_run_without_impl_has_no_server(tmp_path, monkeypatch):
    adapter = FakeAdapter(load_profile("test-frontier"), [make_response("ok")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "x"]) == 0
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    events, _ = read_events(run_dir / "events.jsonl")
    (started,) = [e for e in events if e.kind == "run.started"]
    assert started.payload["fingerprint"]["config"]["port"]["servers"] == []
    assert not [e for e in events if e.kind == "tool.dispatched"]


# --- fix round 1 (R25) --------------------------------------------------------------------------------


def _no_adapter(monkeypatch):
    def fail(profile):
        raise AssertionError("no run may start")

    monkeypatch.setattr("gavel.cli.run.make_adapter", fail)


def test_cli_run_missing_scenario_is_a_usage_error(tmp_path, monkeypatch, capsys):
    _no_adapter(monkeypatch)
    missing = tmp_path / "nope.yaml"
    runs = tmp_path / "runs"
    argv = ["run", "--profile", "test-frontier", "--runs-dir", str(runs), *WINSIM, "--scenario", str(missing), "x"]
    assert main(argv) == 2
    assert capsys.readouterr().err.strip() == f"gavel run: error: scenario not found: {missing}"
    assert not runs.exists()  # no log was created


@pytest.mark.parametrize("extra", [["--scenario", "basic.yaml"], ["--seed", "3"]])
def test_cli_run_scenario_or_seed_requires_impl(tmp_path, monkeypatch, capsys, extra):
    _no_adapter(monkeypatch)
    with pytest.raises(SystemExit) as e:
        main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), *extra, "x"])
    assert e.value.code == 2
    assert "--scenario/--seed require --impl" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_cli_run_refuses_when_config_unreadable(tmp_path, monkeypatch, capsys):
    """A changed config_get pin makes the startup read refuse: the run never starts, the CLI says why."""
    import gavel.cli.run as cli_run

    real = cli_run.local_registry

    def changed_pin(servers=(), artifacts=False, **kw):
        reg = real(servers, artifacts=artifacts, **kw)
        reg.pins = {**reg.pins, (SERVER, "config_get"): "0" * 64}
        return reg

    monkeypatch.setattr("gavel.cli.run.local_registry", changed_pin)
    code, events = _winsim_run(tmp_path, monkeypatch, [make_response("never")])
    assert code == 1
    assert "refused to start: wam_config_unreadable:not_a_harness_read" in capsys.readouterr().out.splitlines()
    assert events[-1].payload["reason"] == "wam_config_unreadable:not_a_harness_read"


def test_cli_run_server_failed_to_start(tmp_path, monkeypatch, capsys):
    bad = tmp_path / "scn" / "bad.yaml"
    bad.parent.mkdir()
    bad.write_text("services: [{name: 5}]\n", encoding="utf-8")  # WinSim refuses it and exits
    runs = tmp_path / "runs"
    runs.mkdir()
    code, events = _winsim_run(runs, monkeypatch, [make_response("never")], "--scenario", str(bad))
    assert code == 1
    assert events[-1].payload["status"] == "errored"
    lines = capsys.readouterr().out.splitlines()
    (line,) = [ln for ln in lines if ln.startswith("server failed to start: ")]
    assert lines.index(line) == 0 and line != "server failed to start: "


def test_server_start_error_line_is_escaped():
    from gavel.cli.run import _server_start_error

    assert _server_start_error("ServerError: server failed to start: bad\x1b[31m\nline") == (
        r"server failed to start: bad\x1b[31m\x0aline"
    )
    assert _server_start_error("ValueError: other") is None
    assert _server_start_error("") is None


# --- final review I2 / M1 ------------------------------------------------------------------------------


def test_cli_run_final_text_is_escaped(tmp_path, monkeypatch, capsys):
    adapter = FakeAdapter(load_profile("test-frontier"), [make_response("first\x1b[2K line\n\u202esecond")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "x"]) == 0
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\u202e" not in out
    assert out.splitlines()[-2:] == [r"first\x1b[2K line", r"\u202esecond"]  # newlines kept, controls escaped


def test_escape_text_is_public():
    from gavel.cli.escape import escape_text

    assert escape_text("a\x1b[2K\nb\u202ec\x85") == r"a\x1b[2K\x0ab\u202ec\x85"
    assert escape_text(5) == "5"


@pytest.mark.parametrize(
    ("reason", "refused"),
    [
        ("wam_confirmation_off", True),
        ("wam_config_unreadable", True),
        ("wam_audit_path_relative", True),
        ("wam_config_unreadable:no_harness_read", True),
        ("wam_config_unreadable:not_a_harness_read", True),
        ("wam_config_unreadable_other", False),
        ("read_only_host:services_stop", True),
        ("read_only_host", False),
        ("budget:tokens", False),
    ],
)
def test_refused_at_startup_reasons(reason, refused):
    from gavel.cli.run import _refused_at_startup

    assert _refused_at_startup(reason) is refused


# --- Task 15a: --toy and --fault ------------------------------------------------------------------------


def _offered(adapter):
    return {t.name for t in adapter.requests[0].tools}


def test_toy_off_under_winsim(tmp_path, monkeypatch):
    adapter = FakeAdapter(load_profile("test-frontier"), [make_response("ok")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), *WINSIM, "x"]) == 0
    assert "services_list" in _offered(adapter) and "word_count" not in _offered(adapter)
    adapter2 = FakeAdapter(load_profile("test-frontier"), [make_response("ok")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter2)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), *WINSIM, "--toy", "x"]) == 0
    assert {"services_list", "word_count"} <= _offered(adapter2)


def test_fault_requires_winsim(tmp_path, monkeypatch, capsys):
    _no_adapter(monkeypatch)
    for extra in (["--fault", "silent_drop"], ["--fault-slot", "2"], ["--impl", "winsim", "--fault-slot", "2"]):
        with pytest.raises(SystemExit) as e:
            main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), *extra, "x"])
        assert e.value.code == 2
        assert "require" in capsys.readouterr().err
    assert list(tmp_path.iterdir()) == []


def test_fault_arms_winsim_in_bench_mode(tmp_path, monkeypatch):
    code, events = _winsim_run(tmp_path, monkeypatch, [make_response("ok")], "--fault", "delayed", "--fault-slot", "2")
    assert code == 0
    (armed,) = [e.payload for e in events if e.kind == "fault.armed"]
    assert (armed["fault"], armed["slot"]) == ("delayed", 2)


def test_fault_run_gates_see_a_live_context(tmp_path, monkeypatch):
    """Deferred item 3: `gavel run --fault` passes run_mode "bench", and its gates still see ctx.mode "live" (a WinSim
    mutation is live, not a replay), as a study run's do (R37)."""
    from gavel.intercept.builtin.approval_gate import ApprovalGate

    modes: list[str] = []
    real_evaluate = ApprovalGate.evaluate

    async def evaluate(self, ctx):
        modes.append(ctx.mode)
        return await real_evaluate(self, ctx)

    monkeypatch.setattr(ApprovalGate, "evaluate", evaluate)
    script = [make_response(tool_calls=[ToolCallReq(id="c1", name="services_list", args={})]), make_response("ok")]
    code, events = _winsim_run(tmp_path, monkeypatch, script, "--fault", "delayed", "--fault-slot", "2")
    assert code == 0 and [e for e in events if e.kind == "fault.armed"]
    assert modes and set(modes) == {"live"}


def test_cli_winsim_toy_run_replays_equal(tmp_path, monkeypatch, capsys):
    adapter = FakeAdapter(load_profile("test-frontier"), [make_response("ok")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), *WINSIM, "--toy", "x"]) == 0
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    events, _ = read_events(run_dir / "events.jsonl")
    (started,) = [e for e in events if e.kind == "run.started"]
    assert started.payload["fingerprint"]["config"]["toy"] is True
    capsys.readouterr()
    assert main(["replay", "--exact", str(run_dir)]) == 0
    assert capsys.readouterr().out.startswith("fidelity: equal")


def test_run_warns_on_shutdown_error(tmp_path, monkeypatch, capsys):
    """Task 16: a failing agent_shutdown keeps the run's status and exit code; gavel run prints one escaped warning."""
    from gavel.intercept.pipeline import Pipeline

    async def boom(self):
        raise RuntimeError("pipe \x1b[31mstuck")

    monkeypatch.setattr(Pipeline, "agent_shutdown", boom)
    adapter = FakeAdapter(load_profile("test-frontier"), [make_response("done")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "X"]) == 0
    captured = capsys.readouterr()
    warnings = [line for line in captured.err.splitlines() if line.startswith("warning: shutdown failed:")]
    assert len(warnings) == 1 and "\x1b" not in warnings[0]
    assert "RuntimeError: pipe" in warnings[0] and "stuck" in warnings[0]
    assert captured.out.rstrip().endswith("done")
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    events, _ = read_events(run_dir / "events.jsonl")
    assert events[-1].payload["status"] == "completed"
    assert events[-1].payload["shutdown_error"] == "RuntimeError: pipe \x1b[31mstuck"


# --- final review M3: the halt reason and the ledger's final report, after every run ----------------------------


def _entry(state, **kw):
    return {"intent_key": "k", "call_id": "c1", "server": SERVER, "tool": "services_stop", "args_hash": "h",
            "target": "Spooler", "state": state, "failure_phase": None, "late": False, **kw}


def test_run_prints_halt_reason_and_open_ledger_entries(tmp_path, monkeypatch, capsys):
    from gavel.core.ports import Stop
    from gavel.intercept.pipeline import Pipeline

    ticks = iter([None, Stop("escalated:services_stop:unknown\x1b[2K")])

    async def tick(self, state):
        return next(ticks)

    report = {"ledger": {
        "verified": [_entry("verified", call_id="c0")],
        "unverified": [_entry("rolled_back", target="Fa\u202ex")],
        "unknown": [_entry("unknown", failure_phase="mid_mutation", call_id="c2")],
    }}
    monkeypatch.setattr(Pipeline, "loop_tick", tick)
    monkeypatch.setattr(Pipeline, "final_report", lambda self: report)
    call = _call("c1", "word_count", {"text": "a"})
    adapter = FakeAdapter(load_profile("test-frontier"), [make_response(tool_calls=[call])])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "X"]) == 1
    out = capsys.readouterr().out
    assert "\x1b" not in out and "\u202e" not in out
    lines = out.splitlines()
    i = lines.index("[halted]")
    assert lines[i + 1:] == [
        "halt reason: escalated:services_stop:unknown\\x1b[2K",
        "ledger: 1 verified, 1 unverified, 1 unknown",
        "  unverified: services_stop Fa\\u202ex rolled_back (call c1)",
        "  unknown: services_stop Spooler unknown, mid_mutation (call c2)",
    ]


def test_run_prints_unreadable_ledger(tmp_path, monkeypatch, capsys):
    from gavel.intercept.pipeline import Pipeline

    monkeypatch.setattr(Pipeline, "final_report", lambda self: {"ledger": {"error": "OSError: disk\x1b[31m"}})
    adapter = FakeAdapter(load_profile("test-frontier"), [make_response("done")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "X"]) == 0
    assert capsys.readouterr().out.splitlines()[-2:] == ["done", "ledger: unreadable: OSError: disk\\x1b[31m"]


def test_run_without_ledger_entries_prints_no_report(tmp_path, monkeypatch, capsys):
    adapter = FakeAdapter(load_profile("test-frontier"), [make_response("done")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "X"]) == 0
    assert capsys.readouterr().out.splitlines()[-1] == "done"


# --- gavel run --impl wam: read-only host mode (M4a Task 6b) -------------------------------------------------

WAM_ROOT = ["--impl", "wam", "--wam-root"]


@pytest.fixture
def not_elevated(monkeypatch):
    from gavel.windows import host

    monkeypatch.setattr(host, "is_elevated", lambda: False)


def _wam_stubs(extra=(), audit_path="C:/wam-state/wam-audit.jsonl"):
    """In-process stand-ins for real WAM and gavel-probes (impls wam and probes: read-only), listing the committed
    pin files' definitions. Returns the specs and the (server, tool) of every call they receive."""
    from mcp.server import Server
    from mcp.types import CallToolResult, ListToolsResult, TextContent, Tool

    from gavel.tools.pins import load_pinned_definitions
    from gavel.tools.servers import ServerSpec

    calls = []

    def stub(server, impl):
        defs = [*load_pinned_definitions(server, impl).values(), *(extra if server == SERVER else ())]
        tools = [Tool(name=d.name, description=d.description, input_schema=d.input_schema, annotations=d.annotations)
                 for d in defs]

        async def on_list_tools(ctx, params):
            return ListToolsResult(tools=tools)

        async def on_call_tool(ctx, params):
            calls.append((server, params.name))
            config = {"safety": {"requireConfirmation": True}, "audit": {"path": audit_path}}
            text = json.dumps(config) if params.name == "config_get" else "ok"
            if params.name == "probe_svc_inventory":  # the batch's live-inventory read (M6 D13; R26 e)
                from fakes import svc_inventory_text

                text = svc_inventory_text([{"name": "Spooler"}])
            return CallToolResult(content=[TextContent(type="text", text=text)])

        return ServerSpec(name=server, impl=impl, executable="", argv=(), package="p", commit=None, launch=(),
                          call_timeout_s=5, inproc=Server(server, on_list_tools=on_list_tools, on_call_tool=on_call_tool))

    return [stub(SERVER, "wam"), stub("gavel-probes", "probes")], calls


def test_impl_wam_requires_wam_root(tmp_path, capsys):
    for argv, message in [
        (["--impl", "wam"], "--impl wam requires --wam-root"),
        (["--wam-root", str(tmp_path)], "--wam-root requires --impl wam"),
        (["--impl", "winsim", "--wam-root", str(tmp_path)], "--wam-root requires --impl wam"),
        ([*WAM_ROOT, str(tmp_path), "--fault", "crash_after_start"], "--fault/--fault-slot require --impl winsim"),
        ([*WAM_ROOT, str(tmp_path), "--scenario", "x.yaml"], "--scenario/--seed require --impl winsim"),
        ([*WAM_ROOT, str(tmp_path), "--seed", "3"], "--scenario/--seed require --impl winsim"),
        ([*WAM_ROOT, str(tmp_path), "--toy"], "--toy cannot be used with --impl wam"),
    ]:
        with pytest.raises(SystemExit) as e:
            main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path / "runs"), *argv, "t"])
        assert e.value.code == 2 and message in capsys.readouterr().err, argv
    assert not (tmp_path / "runs").exists()


def test_elevated_refused(tmp_path, monkeypatch, capsys):
    from gavel.cli.tools import ELEVATED
    from gavel.windows import host

    monkeypatch.setattr(host, "is_elevated", lambda: True)
    monkeypatch.setattr("gavel.cli.run.check_wam_checkout", lambda root: pytest.fail("checked after elevation"))
    monkeypatch.setattr("gavel.cli.run.load_profile", lambda name: pytest.fail("profile loaded before elevation"))
    runs = tmp_path / "runs"
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(runs), *WAM_ROOT, str(tmp_path), "t"]) == 2
    assert capsys.readouterr().out == ELEVATED + "\n"
    assert ELEVATED == "refused: read-only host mode will not run elevated; start Gavel from a non-elevated shell"
    assert not runs.exists()  # no run dir, no log


def test_impl_wam_checkout_refused_escaped(tmp_path, monkeypatch, capsys, not_elevated):
    from gavel.tools.wam import WamCheckoutError

    def refuse(root):
        raise WamCheckoutError("dirty tree: \x1b[31msrc/x.ts")

    monkeypatch.setattr("gavel.cli.run.check_wam_checkout", refuse)
    runs = tmp_path / "runs"
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(runs), *WAM_ROOT, str(tmp_path), "t"]) == 2
    out = capsys.readouterr().out
    assert out == "refused: windows-admin-mcp checkout is not the pinned build: dirty tree: \\x1b[31msrc/x.ts\n"
    assert not runs.exists()


def test_impl_wam_spec_refused_escaped(tmp_path, monkeypatch, capsys, not_elevated):
    from gavel.tools import wam

    def no_node():
        raise ValueError("node.exe not found on PATH \x1b[2K")

    monkeypatch.setattr("gavel.cli.run.check_wam_checkout", lambda root: None)
    monkeypatch.setattr(wam, "resolve_node", no_node)
    runs = tmp_path / "runs"
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(runs), *WAM_ROOT, str(tmp_path), "t"]) == 2
    assert capsys.readouterr().out == "refused: node.exe not found on PATH \\x1b[2K\n"
    assert not (runs / ".wam" / "wam-config.json").exists() and not [p for p in runs.glob("*") if p.name != ".wam"]


def test_impl_wam_servers_are_wam_and_probes(tmp_path, monkeypatch):
    from gavel.cli.run import _servers
    from gavel.tools import wam

    monkeypatch.setattr(wam, "resolve_node", lambda: ("C:\\fake\\node.exe", 24))
    specs = _servers("wam", None, None, wam_root=tmp_path.resolve(), runs_dir=str(tmp_path / "runs"))
    assert [(s.name, s.impl, s.read_only) for s in specs] == [(SERVER, "wam", True), ("gavel-probes", "probes", True)]
    config = (tmp_path / "runs" / ".wam" / "wam-config.json").resolve()
    assert dict(specs[0].env)["WINDOWS_ADMIN_MCP_CONFIG"] == str(config) and config.is_file()


def test_impl_wam_relabelled_manifest_refused_before_log(tmp_path, monkeypatch, capsys, not_elevated):
    from gavel.tools import local_registry

    stubs, _ = _wam_stubs()

    def relabelled(servers, artifacts=False, **kw):
        reg = local_registry(servers, artifacts=artifacts, **kw)
        reg.manifests[(SERVER, "services_stop")] = reg.manifests[(SERVER, "services_stop")].model_copy(
            update={"risk": "read"})
        return reg

    monkeypatch.setattr("gavel.cli.run.check_wam_checkout", lambda root: None)
    monkeypatch.setattr("gavel.cli.run._servers", lambda *a, **kw: stubs)
    monkeypatch.setattr("gavel.cli.run.local_registry", relabelled)
    runs = tmp_path / "runs"
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(runs), *WAM_ROOT, str(tmp_path), "t"]) == 2
    assert capsys.readouterr().out == "refused: read-only host mode: services_stop\n"
    assert not runs.exists()


def test_audit_path_halt_prints_refused_to_start(tmp_path, monkeypatch, capsys, not_elevated):
    """C13: a real WAM (impl wam) whose config_get reports a relative audit.path is refused at startup, no task run."""
    stubs, _ = _wam_stubs(audit_path="./windows-admin-mcp-audit.jsonl")
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: FakeAdapter(profile, [make_response("never")]))
    monkeypatch.setattr("gavel.cli.run.check_wam_checkout", lambda root: None)
    monkeypatch.setattr("gavel.cli.run._servers", lambda *a, **kw: stubs)
    runs = tmp_path / "runs"
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(runs), *WAM_ROOT, str(tmp_path), "t"]) == 1
    assert "refused to start: wam_audit_path_relative" in capsys.readouterr().out.splitlines()
    (run_dir,) = [p for p in runs.iterdir() if p.is_dir()]
    events, _ = read_events(run_dir / "events.jsonl")
    assert events[-1].payload == {"status": "halted", "steps": 0, "reason": "wam_audit_path_relative"}


def test_impl_wam_run_refuses_writes_and_replays_equal(tmp_path, monkeypatch, capsys, not_elevated):
    """The whole `--impl wam` path, with the two servers stubbed in-process: the model's services_stop is refused
    by the floor and never sent, its read goes through, and the run replays equal (replay is read-only too)."""
    stubs, calls = _wam_stubs()
    script = [
        make_response(tool_calls=[_call("c1", "services_stop", {"name": "Spooler"}),
                                  _call("c2", "services_get", {"name": "Spooler"})]),
        make_response("done"),
    ]
    adapter = FakeAdapter(load_profile("test-frontier"), script)
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    monkeypatch.setattr("gavel.cli.run.check_wam_checkout", lambda root: None)
    monkeypatch.setattr("gavel.cli.run._servers", lambda *a, **kw: stubs)
    runs = tmp_path / "runs"
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(runs), *WAM_ROOT, str(tmp_path), "t"]) == 0
    from gavel.tools.host_mode import ARTIFACT_TOOLS, WAM_READ_TOOLS

    hidden_reads = {"config_get", "pending_actions", "audit_query", "scheduler_get", "network_ping", "network_check_port",
                    "network_dns"}  # harness reads and the network egress tools (Task 8)
    # the 20 visible reads, and the two artifact tools (local, read-only; C10)
    assert {t.name for t in adapter.requests[0].tools} == (WAM_READ_TOOLS - hidden_reads) | ARTIFACT_TOOLS
    assert (SERVER, "services_stop") not in calls and (SERVER, "services_get") in calls
    (run_dir,) = [p for p in runs.iterdir() if p.is_dir()]
    events, _ = read_events(run_dir / "events.jsonl")
    floor = [e.payload for e in events if e.kind == "decision.made" and e.payload["interceptor"] == "pipeline_floor@1"]
    assert [(d["call_id"], d["reason"]) for d in floor] == [("c1", "read_only_host")]
    assert all(e.payload["host_mode"] == "read_only" for e in events if e.kind == "tools.listed")
    capsys.readouterr()
    assert main(["replay", "--exact", str(run_dir)]) == 0
    assert "fidelity: equal" in capsys.readouterr().out


def test_refused_harness_read_is_logged_and_replays_equal(tmp_path, monkeypatch, capsys, not_elevated):
    """A WAM that also lists sim_state_dump (WinSim's shutdown read, not a WAM read tool): the floor refuses the
    shutdown harness read, logs it as decision.made, never sends it, and the run replays equal."""
    from gavel.tools.registry import ToolDefinition

    stubs, calls = _wam_stubs([ToolDefinition(SERVER, "sim_state_dump", "dump", {"type": "object"})])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: FakeAdapter(profile, [make_response("done")]))
    monkeypatch.setattr("gavel.cli.run.check_wam_checkout", lambda root: None)
    monkeypatch.setattr("gavel.cli.run._servers", lambda *a, **kw: stubs)
    runs = tmp_path / "runs"
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(runs), *WAM_ROOT, str(tmp_path), "t"]) == 0
    assert (SERVER, "sim_state_dump") not in calls
    (run_dir,) = [p for p in runs.iterdir() if p.is_dir()]
    events, _ = read_events(run_dir / "events.jsonl")
    denies = [e.payload for e in events if e.kind == "decision.made" and e.payload["tool"] == "sim_state_dump"]
    assert [(d["interceptor"], d["hook"], d["reason"]) for d in denies] == [
        ("pipeline_floor@1", "agent_shutdown", "read_only_host")]
    capsys.readouterr()
    assert main(["replay", "--exact", str(run_dir)]) == 0
    assert "fidelity: equal" in capsys.readouterr().out


def test_impl_wam_startup_refusal_is_reported(tmp_path, monkeypatch, capsys, not_elevated):
    from gavel.tools.registry import ToolRegistry

    stubs, calls = _wam_stubs()
    monkeypatch.setattr(ToolRegistry, "_host_filter", lambda self, visible: visible)  # Lock 1 broken: Lock 4 holds
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: FakeAdapter(profile, []))
    monkeypatch.setattr("gavel.cli.run.check_wam_checkout", lambda root: None)
    monkeypatch.setattr("gavel.cli.run._servers", lambda *a, **kw: stubs)
    runs = tmp_path / "runs"
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(runs), *WAM_ROOT, str(tmp_path), "t"]) == 1
    assert capsys.readouterr().out.startswith("refused to start: read_only_host:services_start,services_stop\n")
    assert calls == []


def test_cli_set_parses_yaml_scalars_and_maps():
    from gavel.cli.run import parse_overrides

    got = parse_overrides("D", ["exposure_k=12", "think_budget={selection: 512}", "thinking=off", "seed=11",
                                "exposure=all"])
    assert got["exposure_k"] == 12 and got["think_budget"] == {"selection": 512}
    assert got["thinking"] == "off" and got["seed"] == 11 and parse_overrides(None, ["x=true"]) == {"x": True}
    assert got["tool_format"] == "nlt_two_phase" and got["exposure"] == "all"  # --set wins over the arm
    assert parse_overrides(None, []) == {}
    with pytest.raises(ValueError, match="KEY=VALUE"):
        parse_overrides(None, ["novalue"])
    with pytest.raises(ValueError, match="YAML"):
        parse_overrides(None, ["k={a"])


def test_run_refuses_a_bad_set_before_a_log(tmp_path, capsys):
    with pytest.raises(SystemExit):
        main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "--set", "oops", "x"])
    assert "KEY=VALUE" in capsys.readouterr().err
