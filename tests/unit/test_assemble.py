"""Task 18: `run_once`, the one run assembly `gavel run` and the bench share (F23, F29, P23)."""

from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest
from conftest import FakeAdapter, make_response
from rich.console import Console

from gavel.approval.cli import CLIApprovalPort
from gavel.cli.main import main
from gavel.core.budgets import Budgets
from gavel.core.events import read_events, verify_log
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = Path(__file__).parent / "fixtures" / "run_once_reference.json"
_ULID = re.compile(r"[0-9A-HJKMNP-TV-Z]{26}")
_VOLATILE = {"elapsed_ms", "latency_ms", "environment", "fingerprint_hash", "intent_key"}


def _script():
    call = ToolCallReq(id="c1", name="word_count", args={"text": "a b c"}, raw_args=None, parse_error=None)
    return [make_response(tool_calls=[call]), make_response("done")]


def _strip(o):
    if isinstance(o, dict):
        return {k: _strip(v) for k, v in o.items() if k not in _VOLATILE}
    return [_strip(v) for v in o] if isinstance(o, list) else o


def normalized(run_dir: Path) -> list[dict]:
    """The run's events with ids, times, hashes of the machine and the user and host names masked."""
    events, _ = read_events(run_dir / "events.jsonl")
    rows = [{"kind": e.kind, "mode": e.mode, "actor": e.actor, "on_behalf_of": e.on_behalf_of, "seq": e.seq,
             "blobs": sorted(e.blobs), "payload": _strip(e.payload)} for e in events]
    for row in rows:  # the principal is masked by field, not by a text replace of this machine's names
        row["on_behalf_of"] = "user:<USER>" if str(row["on_behalf_of"]).startswith("user:") else row["on_behalf_of"]
    return json.loads(_ULID.sub("<ULID>", json.dumps(rows, sort_keys=True)))


def _only_run(runs: Path) -> Path:
    (run_dir,) = [p for p in runs.iterdir() if p.is_dir()]
    return run_dir


def _spec(runs, **kw):
    from gavel.study.assemble import RunSpec

    profile = load_profile("test-frontier")
    base = {
        "profile_name": "test-frontier", "overrides": {}, "task_text": "count words", "servers": [], "toy": True,
        "runs_dir": str(runs), "approval_port": CLIApprovalPort(Console()),
        "adapter_factory": lambda p: FakeAdapter(p, _script()), "budgets": Budgets(tokens=profile.token_budget),
    }
    return RunSpec(**{**base, **kw})


def test_cmd_run_behaviour_unchanged_after_extraction(tmp_path, monkeypatch, capsys):
    """REFERENCE was recorded from `gavel run` before the extraction; both entries must still produce it."""
    from gavel.study.assemble import run_once

    ref = json.loads(REFERENCE.read_text(encoding="utf-8"))
    result, run_dir = run_once(_spec(tmp_path / "once"))
    assert result.status == "completed" and run_dir.parent == tmp_path / "once"
    assert verify_log(run_dir / "events.jsonl").status == "intact"
    assert normalized(run_dir) == ref

    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda p: FakeAdapter(p, _script()))
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path / "cli"), "count words"]) == 0
    cli_run = normalized(_only_run(tmp_path / "cli"))
    assert cli_run == ref and cli_run == normalized(run_dir)  # equivalence holds even if the fixture is regenerated
    assert capsys.readouterr().out.splitlines()[-1] == "done"


def test_run_once_records_budgets_and_overrides(tmp_path):
    from gavel.study.assemble import run_once

    budgets = Budgets(tokens=load_profile("test-frontier").token_budget, steps=7)
    result, run_dir = run_once(_spec(tmp_path, overrides={"seed": 11}, budgets=budgets, run_id="01TESTRUNID0000000000000A"))
    assert run_dir == tmp_path / "01TESTRUNID0000000000000A" and result.status == "completed"
    fp = read_events(run_dir / "events.jsonl")[0][0].payload["fingerprint"]
    assert fp["config"]["profile_overrides"] == {"seed": 11}
    assert fp["config"]["budgets"] == {"steps": 7, "tokens": budgets.tokens, "parse_failures": 3}


def test_study_does_not_import_cli():
    files = sorted((ROOT / "gavel" / "study").rglob("*.py"))
    assert any(f.name == "assemble.py" for f in files)
    for f in files:
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            names = ([a.name for a in node.names] if isinstance(node, ast.Import)
                     else [node.module or ""] if isinstance(node, ast.ImportFrom) and node.level == 0 else [])
            assert not any(n == "gavel.cli" or n.startswith("gavel.cli.") for n in names), f


def test_run_once_refuses_a_profile_of_another_name(tmp_path):
    """Task 18 review: the loaded profile must be the named one, so the recorded profile_name never lies."""
    from gavel.study.assemble import run_once

    with pytest.raises(ValueError, match="profile"):
        run_once(_spec(tmp_path, profile=load_profile("claude-opus")))
    assert not tmp_path.exists() or not any(tmp_path.iterdir())


def test_run_once_refuses_an_unknown_run_mode(tmp_path):
    from gavel.study.assemble import run_once

    for mode in ("replay", "shadow", "Live"):
        with pytest.raises(ValueError, match="run_mode"):
            run_once(_spec(tmp_path, run_mode=mode))
    assert not tmp_path.exists() or not any(tmp_path.iterdir())


def test_runspec_qualify_is_keyword_only():
    """R40: `qualify` cannot be set by position (a static test pins that only qualify.py writes the literal)."""
    import dataclasses

    from gavel.study.assemble import RunSpec

    (f,) = [f for f in dataclasses.fields(RunSpec) if f.name == "qualify"]
    assert f.kw_only and f.default is False
    positional = [f.name for f in dataclasses.fields(RunSpec) if f.init and not f.kw_only]
    assert "qualify" not in positional
    with pytest.raises(TypeError):
        RunSpec(*([None] * (len(positional) + 1)))  # one more positional than the positional fields
