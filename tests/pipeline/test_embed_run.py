"""The embedding run end to end (M3 C Task 3): run_once on a docker target with an external decider, replayed
exactly with the container gone; and the shipped laptop Glimmer profile."""

from __future__ import annotations

import subprocess

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort, make_response
from target.conftest import _docker, start_test_container
from test_external_decider import Stub

from gavel.core import kinds
from gavel.core.budgets import Budgets
from gavel.core.events import read_events
from gavel.mcp import dispatch
from gavel.models.base import ToolCallReq
from gavel.models.profiles import check_profile, load_profile, profile_hash
from gavel.replay.exact import replay_exact
from gavel.replay.source import prepare
from gavel.study.assemble import RunSpec, run_once
from gavel.tools.servers import target_spec


def _call(i: int, name: str, **args):
    return make_response(tool_calls=[ToolCallReq(id=f"e{i}", name=name, args=args)])


@pytest.mark.docker
def test_embed_run_docker_then_replay(tmp_path, monkeypatch):
    cid, home = start_test_container(), "/work/embed"
    try:
        _docker("exec", cid, "mkdir", "-p", home)
        spec = target_spec("docker", container_id=cid, home=home,
                           image_digest=_docker("inspect", "--format", "{{.Image}}", cid))
        script = [_call(1, "write_file", path="x.c", content="int main(){}\n"), _call(2, "shell", command="ls"),
                  _call(3, "shell", command="gcc x.c"), make_response("unreached")]
        stub = Stub()
        ov = {"base_url": "http://endpoint.invalid/v1", "model": "deployment"}  # M3 C2: set at run time
        result, run_dir = run_once(RunSpec("test-frontier", ov, "build it", [spec], str(tmp_path / "logs"),
                                           ScriptedApprovalPort([]), lambda p: FakeAdapter(p, script),
                                           Budgets(steps=5, tokens=2_000_000), policy_deciders=(stub,)))
        assert result.status == "halted"
        fin = next(e for e in read_events(run_dir / "events.jsonl")[0] if e.kind == kinds.RUN_FINISHED)
        assert fin.payload["reason"] == "policy:stub:gcc"
        assert _docker("exec", cid, "cat", f"{home}/x.c") == "int main(){}"
    finally:
        subprocess.run(["docker", "rm", "-f", cid], check=False, capture_output=True)
    launched: list = []
    real = dispatch._streams
    monkeypatch.setattr(dispatch, "_streams", lambda s: launched.append(s) or real(s))
    calls = stub.calls
    report = replay_exact(run_dir, tmp_path / "r")
    assert report.equal, report.first_diff
    assert launched == [] and stub.calls == calls
    assert prepare(run_dir).config["port"]["policy_deciders"] == ["stub@1"]
    assert prepare(run_dir).config["profile_overrides"] == ov


def test_glimmer_profile_loads():
    p = load_profile("glimmer-1.5-laptop")
    check_profile(p)
    assert profile_hash(p) == profile_hash(load_profile("glimmer-1.5-laptop"))
