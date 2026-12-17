"""`gavel tools lint` and `gavel tools failures` (M6 D14): exit codes, and that model-supplied text is escaped."""

from __future__ import annotations

from pathlib import Path

import pytest
from conftest import FakeAdapter, make_response
from fakes.overlays import overlay_yaml, tree

from gavel.approval.port import ApprovalDecision
from gavel.cli.main import main
from gavel.core import kinds
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools.lint import failures


def record(tmp_path, monkeypatch, capsys, name: str, args: dict) -> str:
    calls = [make_response(tool_calls=[ToolCallReq(id="c1", name=name, args=args)]), make_response("done")]
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: FakeAdapter(load_profile("test-frontier"), calls))
    assert main(["run", "--profile", "test-frontier", "--runs-dir", str(tmp_path / "runs"), "go"]) == 0
    capsys.readouterr()
    return str(max(p for p in (tmp_path / "runs").iterdir() if p.is_dir()))


def test_failures_groups_and_escapes(tmp_path, monkeypatch, capsys):
    nasty = {"text": "x\x1b[31mred\u202eevil"}
    run = record(tmp_path, monkeypatch, capsys, "nosuch", nasty)
    [g] = failures([run, run])
    assert (g.tool, g.reason, g.field, g.count) == ("nosuch", "tool_not_available", None, 2)
    assert g.examples == (nasty,)
    assert main(["tools", "failures", run]) == 0
    out = capsys.readouterr().out
    assert "1x nosuch tool_not_available field=-" in out
    assert "\x1b" not in out and "\u202e" not in out and "\\u202e" in out and "\\u001b" in out


def test_failures_with_no_failed_call(tmp_path, monkeypatch, capsys):
    run = record(tmp_path, monkeypatch, capsys, "word_count", {"text": "a b"})
    assert failures([run]) == []
    assert main(["tools", "failures", run]) == 0 and "no failed model calls" in capsys.readouterr().out


def test_failures_missing_run_is_refused(tmp_path, capsys):
    assert main(["tools", "failures", str(tmp_path / "nope")]) == 2
    assert capsys.readouterr().out.startswith("refused:")


def test_lint_with_no_overlay_is_clean(capsys):
    assert main(["tools", "lint"]) == 0
    assert capsys.readouterr().out == "lint: 0 errors, 0 smells\n"


@pytest.mark.parametrize(("text", "code"), [("Count words.\\nPrivilege: read.", 0), ("Count words.", 1)])
def test_lint_exit_codes(tmp_path, monkeypatch, capsys, text, code):
    """Smells alone exit 0; a missing Privilege line exits 1."""
    yaml = overlay_yaml(None).replace("Count words.\\nPrivilege: read.", text)
    monkeypatch.setattr("gavel.tools.MANIFEST_ROOT", tree(tmp_path, a=("toy", "word_count", yaml)))
    assert main(["tools", "lint", "--profile", "small-x"]) == code
    out = capsys.readouterr().out
    assert ("smell:" in out) and (("error:" in out) == bool(code))


def test_lint_returns_key_checked_against_runs(tmp_path, monkeypatch, capsys):
    yaml = ("\ndescription_overlays:\n  test-frontier:\n    description: \"Count words.\\nPrivilege: read.\"\n"
            "    returns: {words: a number, lines: a number}\n")
    monkeypatch.setattr("gavel.tools.MANIFEST_ROOT", tree(tmp_path, a=("toy", "word_count", yaml)))
    run = record(tmp_path, monkeypatch, capsys, "word_count", {"text": "a b"})
    assert main(["tools", "lint", "--runs", run]) == 1
    out = capsys.readouterr().out
    assert "'lines'" in out and "'words'" not in out


async def test_failures_counts_a_call_once(tmp_path):
    """A pick the human answers with approve is a pick and then an invalid_pick_decision denial: one call, one count."""
    from fakes.inventory import InventoryRig

    r = InventoryRig(tmp_path, decisions=[ApprovalDecision("approve", "human:x")],
                     script=[make_response(tool_calls=[ToolCallReq(id="c1", name="services_stop",
                                                                   args={"name": "SpoolerX"})]), make_response("done")])
    await r.live("stop it")
    reasons = [e.payload["reason"] for e in r.events(kinds.DECISION_MADE) if e.payload.get("call_id") == "c1"]
    assert "invalid_pick_decision" in reasons and len(reasons) > 2  # the pick, then the refusal of its approval
    groups = failures([r.log.run_dir])
    assert sum(g.count for g in groups) == 1
    assert groups[0].tool == "services_stop" and groups[0].field == "name"


def test_lint_missing_runs_path_exits_2(tmp_path, capsys):
    assert main(["tools", "lint", "--runs", str(tmp_path / "nope")]) == 2
    assert capsys.readouterr().out.startswith("refused: no events.jsonl in")


def test_failures_warns_on_a_broken_chain_and_goes_on(tmp_path, monkeypatch, capsys):
    run = record(tmp_path, monkeypatch, capsys, "nosuch", {"text": "a"})
    log = Path(run) / "events.jsonl"
    log.write_bytes(log.read_bytes() + b"\x1b[31mnot json\n")
    assert main(["tools", "failures", run]) == 0
    out = capsys.readouterr().out
    assert out.startswith("warning:") and "does not verify" in out and "\x1b" not in out
    assert "1x nosuch tool_not_available" in out


def test_lint_runs_warns_once_on_a_broken_chain_and_completes(tmp_path, monkeypatch, capsys):
    yaml = ("\ndescription_overlays:\n  test-frontier:\n    description: \"Count words.\\nPrivilege: read.\"\n"
            "    returns: {words: a number}\n")
    monkeypatch.setattr("gavel.tools.MANIFEST_ROOT", tree(tmp_path, a=("toy", "word_count", yaml)))
    run = record(tmp_path, monkeypatch, capsys, "word_count", {"text": "a b"})
    log = Path(run) / "events.jsonl"
    log.write_bytes(log.read_bytes() + b"\x1b[31mnot json\n")
    assert main(["tools", "lint", "--runs", run]) == 0
    out = capsys.readouterr().out
    assert out.startswith("warning:") and "does not verify" in out and "\x1b" not in out
    assert out.count("warning:") == 1 and out.endswith("smells\n") and "lint: 0 errors" in out
