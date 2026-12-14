"""F20: a non-ASCII display name survives the views and the approval card, and replays exactly (M4b-1 Task 6)."""

from __future__ import annotations

import json
import unicodedata
from pathlib import Path

from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.state import load_scenario
from gavel.core import kinds
from gavel.core.events import read_events
from gavel.replay.exact import replay_exact
from scenario.harness import fake_model, human, run_scenario

NONASCII = Path(__file__).resolve().parents[2] / "gavel" / "bench" / "winsim" / "scenarios" / "nonascii_display.yaml"
NAME = "Gavel Ünïcødé ✓ 服务"
STEPS = [
    [("services_list", {"namePattern": "GavelTestSvc"})],
    [("services_get", {"name": "GavelTestSvc"})],
    [("services_stop", {"name": "GavelTestSvc"})],
    "done",
]


def test_scenario_name_is_nfc_and_loads():
    assert unicodedata.is_normalized("NFC", NAME)
    sc = load_scenario(NONASCII, clock=ManualClock(), seed=1)
    assert sc.state.get("GavelTestSvc").display_name == NAME


def test_nonascii_display_name_renders(tmp_path):
    adapter = fake_model(STEPS)
    approvals = human()
    run_dir = run_scenario(tmp_path, "clean", adapter=adapter, approvals=approvals, scenario_file=NONASCII)
    # The model is shown the name exactly, in the services_list and services_get views (the last request holds both).
    shown = [m.text for m in adapter.requests[-1].messages if m.role == "tool"]
    assert len(shown) >= 2
    for text in shown[:2]:
        assert NAME in text
        assert "Ã" not in text and "â€" not in text and "�" not in text and "Gavel note" not in text
        assert "..." not in text and "…" not in text  # no spill cut: the result is small and whole
    assert json.loads(shown[0])[0]["DisplayName"] == NAME
    assert json.loads(shown[1])["DisplayName"] == NAME
    # The approval card shows it, whole.
    (card, *_) = [c for c in approvals.cards if c.kind == "pre_execution"]
    assert card.tool == "services_stop" and NAME in json.dumps(card.evidence, ensure_ascii=False)
    # Exact replay of the run is equal.
    events, _ = read_events(run_dir / "events.jsonl")
    assert any(e.kind == kinds.TOOL_RESULT and NAME in e.payload.get("text", "") for e in events)
    report = replay_exact(run_dir, tmp_path / "replay")
    assert report.equal, report.first_diff
