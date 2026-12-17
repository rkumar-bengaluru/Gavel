"""WamConfigGate v2 (M4a C13): an absolute audit.path for a real WAM, keyed on "WAM configured"."""

from __future__ import annotations

import json

import pytest
from conftest import make_response
from test_harness_read import _ctx, _loop, _registry, _spec

from gavel.intercept.builtin.wam_config import READ_KEY, WamConfigGate
from gavel.intercept.contract import Halt
from gavel.tools.registry import ToolRegistry

SERVER = "windows-admin-mcp"


def _read(audit_path: object) -> dict:
    config = {"safety": {"requireConfirmation": True}, "audit": {"enabled": True, "path": audit_path}}
    return {READ_KEY: {"text": json.dumps(config), "is_error": False}}


async def _verdict(reads, servers):
    ctx = _ctx(reads)
    ctx.attrs["servers"] = servers
    return await WamConfigGate().evaluate(ctx)


def test_gate_is_version_two():
    assert WamConfigGate().version == "2"


@pytest.mark.parametrize("path", [
    "./windows-admin-mcp-audit.jsonl", "audit.jsonl", "C:audit.jsonl", "\\rooted\\no\\drive.jsonl", "/rooted.jsonl",
    "", None, 5, ["C:\\a"],
    # device prefixes, bare roots and drive/share roots with no file are not file paths (fix round 1)
    "\\\\", "\\\\?\\", "\\\\.\\", "//?/", "//./", "\\\\?\\x", "\\\\.\\pipe\\x", "\\\\host\\share", "\\\\?\\C:",
    "C:\\", "C:/", "\\\\host\\share\\", "\\\\?\\C:\\", "\\\\.\\C:\\a.jsonl", "\\\\?\\GLOBALROOT\\a",
    "\\\\?\\UNC\\host\\share",
])
async def test_relative_audit_path_halts_for_real_wam(path):
    assert await _verdict(_read(path), {SERVER: "wam"}) == Halt("wam_audit_path_relative")


async def test_missing_audit_section_halts_for_real_wam():
    text = json.dumps({"safety": {"requireConfirmation": True}})
    read = {READ_KEY: {"text": text, "is_error": False}}
    assert await _verdict(read, {SERVER: "wam"}) == Halt("wam_audit_path_relative")


@pytest.mark.parametrize("path", [
    "C:\\state\\wam-audit.jsonl", "D:/state/a.jsonl", "\\\\host\\share\\a.jsonl", "//host/share/a.jsonl",
    "\\\\?\\C:\\state\\a.jsonl", "\\\\?\\UNC\\host\\share\\a.jsonl",
])
async def test_absolute_audit_path_passes_for_real_wam(path):
    assert await _verdict(_read(path), {SERVER: "wam"}) is None


async def test_relative_audit_path_allowed_on_winsim():
    assert await _verdict(_read("./windows-admin-mcp-audit.jsonl"), {SERVER: "winsim"}) is None
    assert await _verdict(_read("./windows-admin-mcp-audit.jsonl"), {}) is None  # no servers attr: unchanged


async def test_confirmation_off_is_checked_before_the_audit_path():
    config = {"safety": {"requireConfirmation": False}, "audit": {"path": "rel"}}
    read = {READ_KEY: {"text": json.dumps(config), "is_error": False}}
    assert await _verdict(read, {SERVER: "wam"}) == Halt("wam_confirmation_off")


async def test_no_read_halts_only_when_wam_is_configured():
    assert await _verdict({}, {SERVER: "wam"}) == Halt("wam_config_unreadable:no_harness_read")
    assert await _verdict({}, {SERVER: "winsim"}) == Halt("wam_config_unreadable:no_harness_read")
    assert await _verdict({}, {"other": "x"}) is None
    assert await _verdict({}, {}) is None


async def test_missing_config_get_manifest_read_halts(tmp_path):
    """A manifest overlay drops harness_read from config_get: the startup read never happens, and the run halts."""
    spec = _spec()
    reg = await _registry(spec)
    ms = dict(reg.manifests)
    key = (SERVER, "config_get")
    ms[key] = ms[key].model_validate({**ms[key].model_dump(), "harness_read": None})
    out = ToolRegistry(ms, reg.pins)
    for server in {k[0] for k in reg.definitions}:
        out.set_definitions(server, [d for k, d in reg.definitions.items() if k[0] == server], impl=reg.impls[server])
    assert key not in out.harness_reads("startup")
    result, log, adapter, _ = await _loop(tmp_path, spec, [make_response("never")], registry=out)
    assert result.status == "halted"
    assert log.events[-1].payload == {"status": "halted", "steps": 0, "reason": "wam_config_unreadable:no_harness_read"}
    assert adapter.requests == []


def test_winsim_scenario_replays_equal_with_v2_gate(tmp_path, monkeypatch, capsys):
    from conftest import FakeAdapter

    from gavel.cli.main import main
    from gavel.core.events import read_events
    from gavel.models.profiles import load_profile

    adapter = FakeAdapter(load_profile("test-frontier"), [make_response("ok")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    argv = ["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "--impl", "winsim", "x"]
    assert main(argv) == 0
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    events, _ = read_events(run_dir / "events.jsonl")
    gate = next(e for e in events if e.kind == "decision.made" and e.payload["interceptor"] == "wam_config@2")
    assert gate.payload["verdict"] == "Abstain"
    capsys.readouterr()
    assert main(["replay", "--exact", str(run_dir)]) == 0
    assert capsys.readouterr().out.startswith("fidelity: equal")
