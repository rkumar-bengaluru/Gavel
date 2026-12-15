"""`gavel tools lint` and `gavel tools failures` (M6 D14): exit codes, and that model-supplied text is escaped."""

from __future__ import annotations

import pytest
from conftest import FakeAdapter, make_response
from fakes.overlays import overlay_yaml, tree

from gavel.cli.main import main
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools.lint import failures


def record(tmp_path, monkeypatch, capsys, name: str, args: dict) -> str:
    calls = [make_response(tool_calls=[ToolCallReq(id="c1", name=name, args=args)]), make_response("done")]
    monkeypatch.setattr("gavel.cli.run.make_adapter", lambda profile: FakeAdapter(load_profile("qwen3-8b"), calls))
    assert main(["run", "--profile", "qwen3-8b", "--runs-dir", str(tmp_path / "runs"), "go"]) == 0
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
    yaml = ("\ndescription_overlays:\n  qwen3-8b:\n    description: \"Count words.\\nPrivilege: read.\"\n"
            "    returns: {words: a number, lines: a number}\n")
    monkeypatch.setattr("gavel.tools.MANIFEST_ROOT", tree(tmp_path, a=("toy", "word_count", yaml)))
    run = record(tmp_path, monkeypatch, capsys, "word_count", {"text": "a b"})
    assert main(["tools", "lint", "--runs", run]) == 1
    out = capsys.readouterr().out
    assert "'lines'" in out and "'words'" not in out
