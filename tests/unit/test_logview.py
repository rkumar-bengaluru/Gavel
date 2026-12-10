from __future__ import annotations

import dataclasses

import pytest

from gavel.cli import logview
from gavel.cli.main import main
from gavel.core.events import EventLog, VerifyReport

BS = chr(92)  # a single backslash, spelled so no editor layer can halve it
ESC = chr(0x1B)
BEL = chr(7)
RLO = chr(0x202E)
BOM = chr(0xFEFF)
CSI = chr(0x9B)


def _show(tmp_path, capsys, kind, payload) -> str:
    log = EventLog.create(tmp_path)
    log.append(kind, payload, actor="harness", on_behalf_of="user:t")
    log.close()
    assert main(["log", "show", str(tmp_path)]) == 0
    return capsys.readouterr().out


def _result(tmp_path, capsys, text) -> str:
    return _show(tmp_path, capsys, "tool.result", {"text": text})


def test_show_prints_nested_args(tmp_path, capsys):
    out = _show(tmp_path, capsys, "tool.proposed", {"args": {"name": "Spooler", "force": True}})
    assert 'args={"force":true,"name":"Spooler"}' in out


def test_show_escapes_ansi_and_controls(tmp_path, capsys):
    out = _result(tmp_path, capsys, ESC + "[31mred" + BEL + "\r\n")
    assert BS + "x1b[31mred" + BS + "x07" + BS + "x0d" + BS + "x0a" in out
    assert ESC not in out
    assert BEL not in out
    assert "\r" not in out


def test_show_keeps_non_ascii(tmp_path, capsys):
    text = "café 日本"
    assert text in _result(tmp_path, capsys, text)


def test_show_keeps_non_ascii_umlaut(tmp_path, capsys):
    text = "Druckwarteschlange für café"
    assert text in _result(tmp_path, capsys, text)


def test_show_backslash_unambiguous(tmp_path, capsys):
    out = _result(tmp_path, capsys, BS + "x1b")
    assert "text=" + BS + BS + "x1b" in out


def test_show_nested_backslash_not_doubled(tmp_path, capsys):
    out = _show(tmp_path, capsys, "tool.proposed", {"args": {"p": "a" + BS + "b"}})
    assert 'args={"p":"a' + BS + BS + 'b"}' in out


def test_show_escapes_bidi_controls(tmp_path, capsys):
    out = _result(tmp_path, capsys, "abc" + RLO + "def")
    assert "abc" + BS + "u202edef" in out
    assert RLO not in out


def test_show_escapes_bidi_inside_json(tmp_path, capsys):
    out = _show(tmp_path, capsys, "tool.proposed", {"args": {"t": "a" + RLO + "b" + BOM}})
    assert BS + "u202e" in out and BS + "ufeff" in out
    assert RLO not in out and BOM not in out


def test_show_escapes_c1_inside_json(tmp_path, capsys):
    out = _show(tmp_path, capsys, "tool.proposed", {"args": {"t": CSI + "31m"}})
    assert BS + "x9b" in out
    assert CSI not in out


# --- fix round 1: forged envelope fields, warnings, widened format controls ---


def _forge(tmp_path, monkeypatch, **fields):
    log = EventLog.create(tmp_path)
    log.append("budget.tick", {}, actor="harness", on_behalf_of="user:t")
    log.close()
    real = logview.read_events

    def fake(path):
        events, rest = real(path)
        return [dataclasses.replace(e, **fields) for e in events], rest

    monkeypatch.setattr(logview, "read_events", fake)


def test_show_escapes_forged_kind(tmp_path, capsys, monkeypatch):
    _forge(tmp_path, monkeypatch, kind="a" + ESC + "[31mK")
    main(["log", "show", str(tmp_path)])
    out = capsys.readouterr().out
    assert ESC not in out
    assert "a" + BS + "x1b[31mK" in out


def test_show_escapes_forged_ts_and_seq(tmp_path, capsys, monkeypatch):
    _forge(tmp_path, monkeypatch, ts="2026-01-01T" + ESC + "[2J" + "0123456789", seq="x" + ESC)
    main(["log", "show", str(tmp_path)])
    out = capsys.readouterr().out
    assert ESC not in out
    assert BS + "x1b" in out


@pytest.mark.parametrize("status", ["broken", "truncated"])
def test_show_escapes_warning_reason(tmp_path, capsys, monkeypatch, status):
    _forge(tmp_path, monkeypatch)
    rep = VerifyReport(status, 1, first_bad_seq=1, reason="bad" + ESC + "[31m")
    monkeypatch.setattr(logview, "verify_log", lambda p: rep)
    main(["log", "show", str(tmp_path)])
    assert ESC not in capsys.readouterr().out


def test_verify_escapes_reason(tmp_path, capsys, monkeypatch):
    _forge(tmp_path, monkeypatch)
    rep = VerifyReport("broken", 1, first_bad_seq=1, reason="bad" + ESC + "[31m")
    monkeypatch.setattr(logview, "verify_log", lambda p: rep)
    main(["log", "verify", str(tmp_path)])
    out = capsys.readouterr().out
    assert ESC not in out
    assert "bad" + BS + "x1b[31m" in out


# one code point per listed Cf/Zl/Zp range
_FORMAT_CPS = [
    0x00AD, 0x061C, 0x180E, 0x200B, 0x200F, 0x2028, 0x2029, 0x202A, 0x202E,
    0x2060, 0x2064, 0x2066, 0x2069, 0x206A, 0x206F, 0xFEFF, 0xFFF9, 0xFFFB,
    0xE0001, 0xE0020, 0xE007F,
]  # fmt: skip


@pytest.mark.parametrize("cp", _FORMAT_CPS)
def test_show_escapes_format_chars_everywhere(tmp_path, capsys, cp):
    ch = chr(cp)
    out = _show(
        tmp_path,
        capsys,
        "tool.proposed",
        {"s": "a" + ch + "b", "args": {"k" + ch: "v" + ch}},
    )
    assert ch not in out
    esc = BS + (f"u{cp:04x}" if cp <= 0xFFFF else f"U{cp:08x}")
    assert out.count(esc) == 3
