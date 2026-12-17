"""A run with the core tools replays (M6 D5, F3b): config.port.core_tools is recorded, and both replay registries
define the core tools from it, so the recorded search_tools and finish are served and the run ends the same way."""

from __future__ import annotations

import json

import pytest
import yaml
from conftest import FakeAdapter, edit_fingerprint, make_response

from gavel.cli.main import main
from gavel.core import kinds
from gavel.core.events import read_events
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.policies import shipped_lists
from gavel.replay.cut_point import replay_cut_point
from gavel.replay.exact import ReplayRefused, replay_exact
from gavel.replay.source import prepare
from gavel.tools import local_registry
from gavel.tools.policy import load_policy_bundle

SMALL_ARGS = ["--set", "size_class=small", "--set", "thinking=off"]  # tests/fakes.SMALL_TEST on the command line


def _record(tmp_path, monkeypatch, capsys):
    calls = [ToolCallReq(id="c1", name="search_tools", args={"query": "count words"}, raw_args=None, parse_error=None),
             ToolCallReq(id="c1", name="finish", args={"summary": "Found word_count."}, raw_args=None,
                         parse_error=None)]
    adapter = FakeAdapter(load_profile("test-frontier"), [make_response(tool_calls=[c]) for c in calls])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path / "runs"), *SMALL_ARGS, "count"]) == 0
    assert capsys.readouterr().out.endswith("\nFound word_count.\n")
    (run_dir,) = [p for p in (tmp_path / "runs").iterdir() if p.is_dir()]
    return run_dir


def test_core_tools_run_replays_equal_exact_and_cut_point(tmp_path, monkeypatch, capsys):
    run_dir = _record(tmp_path, monkeypatch, capsys)
    events = read_events(run_dir / "events.jsonl")[0]
    assert events[0].payload["fingerprint"]["config"]["port"]["core_tools"] is True
    assert prepare(run_dir).core_tools is True
    search = next(e.payload for e in events if e.kind == kinds.TOOL_RESULT)
    assert json.loads(search["text"])["tools"][0]["name"] == "word_count"
    assert events[-1].payload["status"] == "completed"
    assert main(["replay", "--exact", str(run_dir)]) == 0
    assert capsys.readouterr().out.startswith("fidelity: equal (")
    root = tmp_path / "policy"
    root.mkdir()
    (root / "lists.yaml").write_text(yaml.safe_dump({k: list(v) for k, v in shipped_lists().lists.items()}),
                                     encoding="utf-8")
    r = replay_cut_point(run_dir, tmp_path / "cp", load_policy_bundle(root))
    assert r.divergence is None and r.calls == 2


def test_small_profile_run_lists_and_hashes_core_manifests(tmp_path, monkeypatch, capsys):
    """With the core tools on, their manifests are listed in manifest.loaded and counted in the bundle hash, so a
    replay checks them (controller ruling, Task 4)."""
    events = read_events(_record(tmp_path, monkeypatch, capsys) / "events.jsonl")[0]
    loaded = next(e.payload for e in events if e.kind == kinds.MANIFEST_LOADED)
    assert {("gavel", n) for n in ("escalate", "finish", "list_category", "search_tools")} <= {
        tuple(t) for t in loaded["tools"]}
    assert loaded["bundle_hash"] == events[0].payload["fingerprint"]["config"]["port"]["manifest_bundle_hash"]
    assert loaded["bundle_hash"] == local_registry(core=True).bundle_hash() != local_registry().bundle_hash()


def test_core_tools_flag_must_be_true_when_present(tmp_path, monkeypatch, capsys):
    run_dir = _record(tmp_path, monkeypatch, capsys)
    edit_fingerprint(run_dir, lambda fp: fp["config"]["port"].update(core_tools=False))
    with pytest.raises(ReplayRefused, match="core_tools is not true"):
        replay_exact(run_dir, tmp_path / "out")
