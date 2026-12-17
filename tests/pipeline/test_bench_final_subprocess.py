"""M6b Task 8: `gavel bench run` of a final in a separate process (closes the carryover item "`bench run` of a final
is untested in a separate process"). The child loads the shipped, sealed heldout set itself: nothing is monkeypatched,
so `already_run` is its only check_runnable refusal only when every other check passes: the real heldout split resolves
(no `no_tasks`), the prereg is approved, the tree is clean and the seeds and profile are in range. The CLI's own
`test_profile` refusal (one per arm: the child runs test-frontier, M6b final fix M6) follows it. Only refusal codes are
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
    lines = proc.stdout.splitlines()
    head = lines.index("refused:") if "refused:" in lines else -1
    reasons = [line.split(":", 1)[0].strip() for line in lines[head + 1:] if line.startswith("  ")] if head >= 0 else []
    # plain values: no output text in a failure (F20)
    code, only_lock = proc.returncode, reasons == ["already_run", "test_profile", "test_profile"]
    assert code == 2, "exit code"
    assert head >= 0, "no refused: header"
    assert only_lock, "already_run is not the only refusal"
    assert sorted(p.name for p in lock.parent.iterdir()) == ["FINAL.lock"]  # nothing ran
