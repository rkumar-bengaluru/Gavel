"""Exact replay of MCP runs (Task 15): no server is launched, and the harness reads are served from the log."""

from __future__ import annotations

import asyncio
import json
import shutil
from pathlib import Path

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, make_response

from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.blobs import BlobStore
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import canonical, sha256_hex
from gavel.core.events import GENESIS, EventLog, read_events, verify_log
from gavel.core.loop import run
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import ReplayDivergence, ReplayRefused, replay_exact
from gavel.tools import TOOLS, local_registry
from gavel.tools.servers import WINSIM_SCENARIO, winsim_spec
from gavel.verify.normalise import START_TYPE_NAMES, STATUS_NAMES

SERVER = "windows-admin-mcp"
PROFILE = "test-frontier"
PRINCIPAL = Principal(user="u", host="h", elevation="standard", session_id="s1")
RUN_ID = "01JREC0000000000000000000M"


def _script() -> list:
    return [
        make_response(tool_calls=[ToolCallReq(id="c1", name="services_list", args={"status": "Running"})]),
        make_response(tool_calls=[ToolCallReq(id="c2", name="services_get", args={"name": "Spooler"})]),
        make_response("Spooler is running"),
    ]


def _record(root: Path) -> Path:
    """A scripted read-only run against a real (stdio) WinSim, recorded the way `gavel run` records it."""
    profile = load_profile(PROFILE)
    spec = winsim_spec(WINSIM_SCENARIO, 7, time_scale=0)
    reg = local_registry([spec])
    state = BudgetState()
    run_dir = root / RUN_ID
    log = EventLog.create(run_dir, RUN_ID)
    ex = InProcessChangeExecutor(reg)
    p = Pipeline(
        required_interceptors(reg, Budgets(tokens=profile.token_budget), state, ex), log, PRINCIPAL,
        ScriptedApprovalPort([]), tools={n: fn for n, (_, fn) in TOOLS.items()}, registry=reg, servers=[spec],
        adapter=FakeAdapter(profile, _script()),
        executor=ex,
    )
    try:
        result = asyncio.run(
            run("services", profile=profile, port=p, log=log, principal="u", budget_state=state,
                extra_fingerprint={"profile_name": PROFILE})
        )
    finally:
        log.close()
    assert result.status == "completed", log.events[-1].payload
    return run_dir


@pytest.fixture(scope="module")
def recorded(tmp_path_factory) -> Path:
    return _record(tmp_path_factory.mktemp("rec"))


def _copy(run_dir: Path, root: Path) -> Path:
    out = root / run_dir.name
    shutil.copytree(run_dir, out)
    return out


def _rewrite(run_dir: Path, edit) -> None:
    """Edit recorded events in place (edit(d) per event dict) and re-chain the log, so it is not refused."""
    path = run_dir / "events.jsonl"
    prev = GENESIS
    out = []
    for line in path.read_bytes().split(b"\n"):
        if not line:
            continue
        d = json.loads(line)
        edit(d)
        d["prev_hash"] = prev
        d["hash"] = sha256_hex({k: v for k, v in d.items() if k != "hash"})
        prev = d["hash"]
        out.append(canonical(d))
    path.write_bytes(b"\n".join(out) + b"\n")
    assert verify_log(path).status == "intact"


def _is_harness_read(d: dict) -> bool:
    return d["kind"] in (kinds.TOOL_DISPATCHED, kinds.TOOL_RESULT) and d["payload"].get("purpose") == "harness_read"


def _no_server(monkeypatch) -> None:
    from gavel.mcp.dispatch import McpTransport

    async def refuse(*args, **kwargs):
        raise AssertionError("replay must not reach an MCP server")

    def refuse_sync(*args, **kwargs):
        raise AssertionError("replay must not reach an MCP server")

    monkeypatch.setattr(McpTransport, "__init__", refuse_sync)  # no live transport is even built
    monkeypatch.setattr("gavel.mcp.dispatch.stdio_client", refuse_sync)  # nor a server process launched
    monkeypatch.setattr(McpTransport, "open", refuse)
    monkeypatch.setattr(McpTransport, "call", refuse)
    monkeypatch.setattr(McpTransport, "list", refuse)


def test_replay_equal_over_mcp(recorded, tmp_path):
    report = replay_exact(recorded, tmp_path / "replay")
    assert report.equal, report.first_diff
    events, _ = read_events(tmp_path / "replay" / "events.jsonl")
    assert [(e.payload["purpose"], e.payload["tool"]) for e in events if e.kind == kinds.TOOL_DISPATCHED] == [
        ("harness_read", "config_get"), ("harness_read", "sim_probe_host_info"),  # D25: the target's elevation
        ("model_call", "services_list"),
        ("harness_read", "sim_probe_svc_inventory"),  # M6 D13: services_get's batch reads the inventory first (P21)
        ("model_call", "services_get"),
        ("harness_read", "sim_state_dump"),  # agent_shutdown's state dump
    ]
    assert events[-1].payload["status"] == "completed"


def test_v4_winsim_run_replays_equal(recorded, tmp_path):
    """C9: a WinSim run records the render policy (v4 since M6), its model saw the viewed text (services_list as a list, enum
    names for WinSim's PowerShell 5.1 ints) while the log kept the raw text, and it replays equal."""
    events, _ = read_events(recorded / "events.jsonl")
    assert events[0].payload["fingerprint"]["config"]["render_policy"] == "v4"
    [raw] = [e.payload["text"] for e in events
             if e.kind == kinds.TOOL_RESULT and e.payload.get("name") == "services_list"]
    rendered = [e for e in events if e.kind == kinds.CONTEXT_RENDERED]
    assert len(rendered) == 3 and all(e.payload["render_policy"] == "v4" for e in rendered)
    requested = [e for e in events if e.kind == kinds.MODEL_REQUEST]
    request = BlobStore(recorded / "blobs").get_json(requested[1].blobs["request"])
    [seen] = [m["text"] for m in request["messages"] if m["role"] == "tool"]
    shown = json.loads(seen)
    assert isinstance(shown, list) and shown and all(isinstance(s["Status"], str) for s in shown)
    assert seen == json.dumps(shown, ensure_ascii=False, indent=2)
    raw_obj = json.loads(raw)  # the log keeps WAM's raw ints (as PowerShell 5.1 reports them); the model saw names
    raw_list = raw_obj if isinstance(raw_obj, list) else [raw_obj]
    assert raw_list[0]["Status"] == 4 and shown[0]["Status"] == "Running"
    assert shown == [{**r, "Status": STATUS_NAMES[r["Status"] - 1], "StartType": START_TYPE_NAMES[r["StartType"]]}
                     for r in raw_list]
    report = replay_exact(recorded, tmp_path / "replay")
    assert report.equal, report.first_diff


def test_replay_launches_no_server(recorded, tmp_path, monkeypatch):
    _no_server(monkeypatch)
    report = replay_exact(recorded, tmp_path / "replay")
    assert report.equal, report.first_diff


def test_replay_harness_read_mismatch_diverges(recorded, tmp_path):
    """Rulings C19: the recorded harness read names another tool; the RecordedTransport cannot serve it. The
    replay's read (config_get, the only one the Dispatcher allows) is matched against the recorded
    tool.dispatched at its own seq (Task 2b), which names pending_actions."""
    run_dir = _copy(recorded, tmp_path / "copy")

    def edit(d):
        if _is_harness_read(d) and d["payload"].get("tool") == "config_get":
            d["payload"]["tool"] = "pending_actions"

    _rewrite(run_dir, edit)
    with pytest.raises(ReplayDivergence) as div:
        replay_exact(run_dir, tmp_path / "replay")
    assert div.value.step == 0  # at agent_startup's harness read, before any model call
    h = sha256_hex({})
    assert div.value.expected == (SERVER, "pending_actions", "harness_read", h)
    assert div.value.got == (SERVER, "config_get", "harness_read", h)


def test_replay_edited_harness_text_differs(recorded, tmp_path):
    """The served text is the recorded one: flipping requireConfirmation halts the replay at startup."""
    run_dir = _copy(recorded, tmp_path / "copy")

    def edit(d):
        if _is_harness_read(d) and d["kind"] == kinds.TOOL_RESULT:
            doc = json.loads(d["payload"]["text"])
            if "safety" not in doc:  # the shutdown state dump is a harness read too
                return
            doc["safety"]["requireConfirmation"] = False
            d["payload"]["text"] = json.dumps(doc, indent=2)

    _rewrite(run_dir, edit)
    # The halted run still makes its shutdown state dump, which the recording (a completed run) has no call for
    # at that seq: the replay is reported as diverged, after the halt it is being tested for.
    with pytest.raises(ReplayDivergence):
        replay_exact(run_dir, tmp_path / "replay")
    events, _ = read_events(tmp_path / "replay" / "events.jsonl")
    halt = [e for e in events if e.kind == kinds.DECISION_MADE and e.payload.get("verdict") not in ("Abstain", "Allow")]
    assert halt and halt[0].payload.get("reason") == "wam_confirmation_off", [(e.kind, e.payload) for e in events]


def test_replay_refuses_unknown_server_impl(recorded, tmp_path):
    run_dir = _copy(recorded, tmp_path / "copy")

    def edit(d):
        if d["kind"] == kinds.RUN_STARTED:
            d["payload"]["fingerprint"]["config"]["port"]["servers"][0]["impl"] = "bogus"

    _rewrite(run_dir, edit)
    with pytest.raises(ReplayRefused, match="unknown server impl 'bogus'"):
        replay_exact(run_dir, tmp_path / "replay")


def test_cli_winsim_run_replays_equal(tmp_path, monkeypatch, capsys):
    """Carry 2: a plain `gavel run --impl winsim` read-only run replays equal, and replay starts no server."""
    from gavel.cli.main import main

    adapter = FakeAdapter(load_profile(PROFILE), _script())
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    runs = tmp_path / "runs"
    assert main(["run", "--profile", PROFILE, "--runs-dir", str(runs), "--impl", "winsim", "services"]) == 0
    (run_dir,) = [p for p in runs.iterdir() if p.is_dir()]
    capsys.readouterr()
    _no_server(monkeypatch)
    assert main(["replay", "--exact", str(run_dir)]) == 0
    assert capsys.readouterr().out.startswith("fidelity: equal (")


def test_replay_note_escaped(recorded, tmp_path, capsys):
    """Recording-supplied text in a replay note goes through escape_text."""
    from gavel.cli.main import main

    run_dir = _copy(recorded, tmp_path / "copy")

    def edit(d):
        if d["kind"] == kinds.RUN_STARTED:
            d["payload"]["fingerprint"]["environment"]["os_build"] = "x\x1b[31m"

    _rewrite(run_dir, edit)
    capsys.readouterr()
    assert main(["replay", "--exact", str(run_dir)]) == 0
    out = capsys.readouterr().out
    assert "note: environment differs: os_build x\\x1b[31m -> " in out
    assert "\x1b" not in out


def test_replay_raises_executor_clock_divergence(recorded, tmp_path, monkeypatch):
    """Task 13b fix: a settle (or restore) clock read the recording cannot serve is a divergence replay_exact
    raises, never only a host_error inside a wrap and a "different" report."""
    from gavel.change.replay import ReplayChangeExecutor
    from gavel.replay import exact

    class Diverged(ReplayChangeExecutor):
        def __init__(self, *a, **kw) -> None:
            super().__init__(*a, **kw)
            self.clock.divergence = ReplayDivergence(1, "a recorded clock read", "none left")

    monkeypatch.setattr(exact, "ReplayChangeExecutor", Diverged)
    with pytest.raises(ReplayDivergence, match="a recorded clock read"):
        replay_exact(recorded, tmp_path / "replay")
