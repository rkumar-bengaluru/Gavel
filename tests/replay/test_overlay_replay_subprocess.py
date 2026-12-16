"""An overlay arm's run replays equal in a separate process (M6b Task 4, F6): no environment variable or other runtime
override of the manifest root exists, so the child points `gavel.tools.MANIFEST_ROOT` at the overlay tree in code,
the way a committed overlay is simply in the shipped tree. Closes the carryover "an alias run replays only in
process" for overlays committed in the tree."""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

from fakes import arm_overrides
from fakes.overlays import OVTEST, overlay_manifest_root
from fakes.study import committed_prereg, fake_factory, prereg_doc

from gavel.core.events import read_events
from gavel.study.prereg import load_prereg
from gavel.study.runner import run_prereg

ROOT = Path(__file__).resolve().parents[2]


def test_overlay_run_replays_in_a_separate_process(tmp_path, monkeypatch):
    root = overlay_manifest_root(tmp_path, {"services_get": "find_service"})
    monkeypatch.setattr("gavel.tools.MANIFEST_ROOT", root)
    doc = prereg_doc(id="t4-subproc", arms={"A": arm_overrides("A"), "B": {**arm_overrides("A"), "overlay": OVTEST}},
                     tasks=["abstain_starttype"], k=1, primary_contrast="B-A")
    results = run_prereg(load_prereg(committed_prereg(tmp_path / "repo", doc)), adapter_factory=fake_factory(),
                         runs_root=tmp_path / "runs")
    (run,) = [p.parent for p in (results / "B").rglob("events.jsonl")]
    assert read_events(run / "events.jsonl")[0][0].payload["fingerprint"]["config"]["port"]["overlay_profile"] == OVTEST
    code = ("import sys; from pathlib import Path; import gavel.tools; "
            f"gavel.tools.MANIFEST_ROOT = Path({str(root)!r}); "
            "from gavel.cli.main import main; "
            f"sys.exit(main(['replay', '--exact', {str(run)!r}]))")
    out = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True, timeout=300,
                         cwd=ROOT)
    assert out.returncode == 0, out.stdout + out.stderr
    assert "equal" in out.stdout
    shipped = f"import sys; from gavel.cli.main import main; sys.exit(main(['replay', '--exact', {str(run)!r}]))"
    plain = subprocess.run([sys.executable, "-c", shipped],
                           check=False, capture_output=True, text=True, timeout=300, cwd=ROOT)
    assert plain.returncode != 0  # the shipped tree declares no m6-ovtest: the replay cannot follow
