from __future__ import annotations

import pytest
from conftest import FakeAdapter, edit_fingerprint, make_response

from gavel.cli.main import main
from gavel.core.events import read_events
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import replay_exact
from gavel.replay.source import PreRunDivergence


def _record(tmp_path, monkeypatch, capsys, *extra):
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b"}, raw_args=None, parse_error=None)
    adapter = FakeAdapter(load_profile("test-frontier"), [make_response(tool_calls=[call]), make_response("two")])
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), *extra, "count"]) == 0
    capsys.readouterr()
    (run_dir,) = [p for p in tmp_path.iterdir() if p.is_dir()]
    return run_dir


def test_overrides_recorded_and_replayed(tmp_path, monkeypatch, capsys):
    run_dir = _record(tmp_path, monkeypatch, capsys, "--arm", "A", "--set", "seed=11", "--set", "thinking=off")
    fp = read_events(run_dir / "events.jsonl")[0][0].payload["fingerprint"]
    assert fp["config"]["profile_overrides"] == {
        "exposure": "all", "seed": 11, "thinking": "off", "tool_format": "native"}
    assert main(["replay", "--exact", str(run_dir)]) == 0
    assert capsys.readouterr().out.startswith("fidelity: equal (")


def test_edited_overrides_diverge_at_profile_hash(tmp_path, monkeypatch, capsys):
    run_dir = _record(tmp_path, monkeypatch, capsys, "--set", "seed=11")
    edit_fingerprint(run_dir, lambda fp: fp["config"]["profile_overrides"].update(seed=12))
    with pytest.raises(PreRunDivergence):
        replay_exact(run_dir, tmp_path / "out")


def test_no_overrides_no_fingerprint_key(tmp_path, monkeypatch, capsys):
    run_dir = _record(tmp_path, monkeypatch, capsys)
    fp = read_events(run_dir / "events.jsonl")[0][0].payload["fingerprint"]
    assert "profile_overrides" not in fp["config"]


def test_refused_override_makes_no_log(tmp_path, monkeypatch, capsys):
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path), "--set", "bogus=1", "x"]) == 2
    assert "bogus" in capsys.readouterr().out
    assert not [p for p in tmp_path.iterdir() if p.is_dir()]
