"""Task 20 (F3c): a qualify run is recorded for replay. Its fingerprint carries config.port.qualify true, `prepare`
reads it into Source.qualify (and loads the rotate:<n> profile with allow_probe), and exact replay rebuilds the
canaries, so the run replays equal."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from conftest import edit_fingerprint
from fakes.qualify import factory

from gavel.core import kinds
from gavel.core.events import read_events
from gavel.models.profiles import ProfileError, load_profile
from gavel.policies import shipped_lists
from gavel.replay.cut_point import replay_cut_point
from gavel.replay.exact import replay_exact
from gavel.replay.source import ReplayRefused, prepare
from gavel.study import qualify as q
from gavel.study.golden import load_golden
from gavel.tools.canary import CANARY_TEXT
from gavel.tools.policy import load_policy_bundle


def _record(tmp_path: Path) -> Path:
    (task,) = [t for t in load_golden("dev") if t.id == "events_recent_errors"]
    overrides = q.probe_overrides(load_profile("test-frontier"), "events_query", 3) | {"seed": 5}
    return q.qualify_run("test-frontier", overrides, task, 5, tmp_path / "runs",
                         factory(lambda p, text: [("services_quick_fix", {"name": "Spooler"})]))


def test_qualify_run_replays_equal(tmp_path):
    """F3c: a qualify run with rotate:3 and a canary call: config.port.qualify true; replay --exact equal."""
    run_dir = _record(tmp_path)
    events, _ = read_events(run_dir / "events.jsonl")
    port = events[0].payload["fingerprint"]["config"]["port"]
    assert port["qualify"] is True
    assert events[0].payload["fingerprint"]["config"]["profile_overrides"]["candidate_order"] == \
        "rotate:3:events_query"
    (sel,) = [e.payload["exposure"] for e in events if e.kind == kinds.CONTEXT_RENDERED
              and e.payload.get("phase") == "selection" and e.step_id == "step-1"]
    assert sel["candidate_order"][3] == "events_query"
    assert [e.payload["text"] for e in events if e.kind == kinds.TOOL_RESULT
            and e.payload.get("name") == "services_quick_fix"] == [CANARY_TEXT]
    src = prepare(run_dir)
    assert src.qualify is True and src.profile.candidate_order == "rotate:3:events_query"
    report = replay_exact(run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff
    root = tmp_path / "policy"
    root.mkdir()
    (root / "lists.yaml").write_text(yaml.safe_dump({k: list(v) for k, v in shipped_lists().lists.items()}),
                                     encoding="utf-8")
    cut = replay_cut_point(run_dir, tmp_path / "cut", load_policy_bundle(root))
    assert cut.divergence is None


def test_replay_refuses_a_malformed_qualify_flag(tmp_path):
    """config.port.qualify is written only as true (P2): any other value refuses the replay."""
    run_dir = _record(tmp_path)
    edit_fingerprint(run_dir, lambda fp: fp["config"]["port"].update(qualify=False))
    with pytest.raises(ReplayRefused, match="qualify is not true"):
        prepare(run_dir)


def test_rotate_refused_without_the_recorded_flag():
    """A rotate:<n> profile loads only with allow_probe, which replay passes only from the recorded flag."""
    with pytest.raises(ProfileError, match="probes only"):
        load_profile("test-frontier", q.probe_overrides(load_profile("test-frontier"), "events_query", 3))
