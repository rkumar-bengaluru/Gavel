"""M6b Task 8: `gavel bench run` of a final in a separate process (closes the carryover item "`bench run` of a final
is untested in a separate process"). The child loads the shipped, sealed heldout set itself: nothing is monkeypatched,
so it reaches the lock check only when the real heldout split resolves (no `no_tasks`). Only refusal codes are
asserted; no heldout text is read or printed (F20)."""

from __future__ import annotations

import subprocess
import sys

from fakes.study import committed_prereg, prereg_doc

CHILD = "import sys; from gavel.cli.main import main; sys.exit(main(sys.argv[1:]))"  # the CLI has no __main__


def test_go_no_go_reaches_the_lock_path(tmp_path):
    repo, runs = tmp_path / "repo", tmp_path / "runs"
    doc = prereg_doc(id="t8-final", experiment="go_no_go", split="heldout", tasks=None, seed_base=1_000_000, k=1)
    path = committed_prereg(repo, doc)
    lock = runs / "study" / "t8-final" / "FINAL.lock"
    lock.parent.mkdir(parents=True)
    lock.write_text("", encoding="utf-8")
    argv = ["bench", "run", str(path), "--runs-dir", str(runs), "--repo", str(repo)]
    proc = subprocess.run([sys.executable, "-c", CHILD, *argv], capture_output=True, text=True, encoding="utf-8",
                          timeout=300, check=False)
    out = proc.stdout + proc.stderr
    code, locked, no_tasks = proc.returncode, "already_run" in out, "no_tasks" in out
    assert code == 2, "exit code"
    assert locked, "already_run missing"
    assert not no_tasks, "no_tasks present"
    assert sorted(p.name for p in lock.parent.iterdir()) == ["FINAL.lock"]  # nothing ran
