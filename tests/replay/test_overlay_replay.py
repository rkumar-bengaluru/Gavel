"""A run whose profile has an overlay replays (M6 D14, F3b): config.port.overlay_profile is recorded, `prepare` reads it,
and both replay registries rebuild the overlay, so the first request (its tool names and descriptions) is the same.
A run whose profile has none records no such key (P2)."""

from __future__ import annotations

import pytest
import yaml
from conftest import FakeAdapter, edit_fingerprint, make_response
from fakes.overlays import overlay_yaml, tree

from gavel.cli.main import main
from gavel.core import kinds
from gavel.core.events import read_events
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.policies import shipped_lists
from gavel.replay.cut_point import replay_cut_point
from gavel.replay.exact import ReplayDivergence, ReplayRefused, replay_exact
from gavel.replay.source import prepare
from gavel.tools.policy import load_policy_bundle


def record(tmp_path, capsys, monkeypatch, *, overlay: bool):
    if overlay:
        yaml_text = overlay_yaml("count_words", "test-frontier")
        monkeypatch.setattr("gavel.tools.MANIFEST_ROOT", tree(tmp_path, a=("toy", "word_count", yaml_text)))
    name = "count_words" if overlay else "word_count"
    script = [make_response(tool_calls=[ToolCallReq(id="c1", name=name, args={"text": "a b c"})]), make_response("three")]
    adapter = FakeAdapter(load_profile("test-frontier"), script)
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: adapter)
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path / "runs"), "count"]) == 0
    capsys.readouterr()
    (run_dir,) = [p for p in (tmp_path / "runs").iterdir() if p.is_dir()]
    return run_dir, adapter


def test_overlay_run_replays_equal(tmp_path, monkeypatch, capsys):
    run_dir, adapter = record(tmp_path, capsys, monkeypatch, overlay=True)
    events = read_events(run_dir / "events.jsonl")[0]
    assert events[0].payload["fingerprint"]["config"]["port"]["overlay_profile"] == "test-frontier"
    assert prepare(run_dir).overlay_profile == "test-frontier"
    names = {t.name for t in adapter.requests[0].tools}
    assert "count_words" in names and "word_count" not in names
    [proposed] = [e.payload for e in events if e.kind == kinds.TOOL_PROPOSED]
    assert (proposed["name"], proposed["name_as_called"]) == ("word_count", "count_words")
    assert main(["replay", "--exact", str(run_dir)]) == 0
    assert capsys.readouterr().out.startswith("fidelity: equal (")
    root = tmp_path / "policy"
    root.mkdir()
    (root / "lists.yaml").write_text(yaml.safe_dump({k: list(v) for k, v in shipped_lists().lists.items()}),
                                     encoding="utf-8")
    r = replay_cut_point(run_dir, tmp_path / "cp", load_policy_bundle(root))
    assert r.divergence is None and r.calls == 1


def test_overlay_replay_without_the_recorded_profile_diverges(tmp_path, monkeypatch, capsys):
    """The key is what makes the replay equal: with it gone the replay shows plain tools and does not follow."""
    run_dir, _ = record(tmp_path, capsys, monkeypatch, overlay=True)
    edit_fingerprint(run_dir, lambda fp: fp["config"]["port"].pop("overlay_profile"))
    assert prepare(run_dir).overlay_profile is None
    with pytest.raises(ReplayDivergence) as info:
        replay_exact(run_dir, tmp_path / "out")
    first = read_events(run_dir / "events.jsonl")[0]
    recorded = next(e.payload["request_hash"] for e in first if e.kind == kinds.MODEL_REQUEST)
    # model call 1: the request differs (plain tool names), so its hash does not match the recorded one
    assert "model call 1" in str(info.value) and info.value.step == 1 and info.value.expected == recorded


def test_no_overlay_no_overlay_profile_key(tmp_path, monkeypatch, capsys):
    """P2: a run whose profile declares no overlay keeps its fingerprint as before M6."""
    run_dir, adapter = record(tmp_path, capsys, monkeypatch, overlay=False)
    port = read_events(run_dir / "events.jsonl")[0][0].payload["fingerprint"]["config"]["port"]
    assert "overlay_profile" not in port and prepare(run_dir).overlay_profile is None
    assert {"word_count"} <= {t.name for t in adapter.requests[0].tools}
    assert main(["replay", "--exact", str(run_dir)]) == 0


def test_overlay_profile_must_name_a_profile(tmp_path, monkeypatch, capsys):
    run_dir, _ = record(tmp_path, capsys, monkeypatch, overlay=True)
    edit_fingerprint(run_dir, lambda fp: fp["config"]["port"].update(overlay_profile=7))
    with pytest.raises(ReplayRefused, match="overlay_profile is not a profile name"):
        replay_exact(run_dir, tmp_path / "out")
