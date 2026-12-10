from __future__ import annotations

from gavel.cli.main import main
from gavel.core.events import EventLog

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
