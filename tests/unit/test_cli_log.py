from __future__ import annotations

from pathlib import Path

from gavel.cli.main import main
from gavel.core.events import EventLog


def _build(run_dir: Path, n: int = 4, seal: bool = True) -> Path:
    log = EventLog.create(run_dir)
    log.append("run.started", {}, actor="harness", on_behalf_of="user:t")
    log.append("input.received", {"text": "café 日本"}, actor="human:t", on_behalf_of="user:t")
    for i in range(n - 3):
        log.append("budget.tick", {"i": i}, actor="harness", on_behalf_of="user:t")
    if seal:
        log.append("run.finished", {"status": "ok"}, actor="harness", on_behalf_of="user:t")
    log.close()
    return run_dir / "events.jsonl"


def test_verify_exit_codes(tmp_path, capsys):
    good = tmp_path / "good"
    _build(good)
    assert main(["log", "verify", str(good)]) == 0
    assert capsys.readouterr().out.strip() == "intact: 4 events, sealed"

    trunc = tmp_path / "trunc"
    p = _build(trunc)
    p.write_bytes(p.read_bytes()[:-1])
    assert main(["log", "verify", str(trunc)]) == 2
    assert capsys.readouterr().out.strip() == "truncated: 3 valid events"

    broken = tmp_path / "broken"
    p = _build(broken)
    data = bytearray(p.read_bytes())
    data[len(data) // 2] ^= 0x01
    p.write_bytes(bytes(data))
    assert main(["log", "verify", str(broken)]) == 1
    assert capsys.readouterr().out.startswith("broken at seq ")


def test_missing_log(tmp_path, capsys):
    assert main(["log", "verify", str(tmp_path)]) == 1
    assert "error: no events.jsonl in" in capsys.readouterr().err


def test_show_lists_every_event(tmp_path, capsys):
    _build(tmp_path)
    assert main(["log", "show", str(tmp_path)]) == 0
    out = capsys.readouterr().out
    assert len(out.strip().splitlines()) == 4
    assert "café 日本" in out


def test_show_on_broken_log(tmp_path, capsys):
    p = _build(tmp_path)
    lines = p.read_bytes().split(b"\n")
    lines[2] = lines[2].replace(b"budget.tick", b"budget.tock")
    p.write_bytes(b"\n".join(lines))
    assert main(["log", "show", str(tmp_path)]) == 1
    out = capsys.readouterr().out.strip().splitlines()
    assert len(out) == 3
    assert out[-1].startswith("warning: log broken at seq")


def test_show_on_truncated_log(tmp_path, capsys):
    p = _build(tmp_path)
    p.write_bytes(p.read_bytes()[:-1])
    assert main(["log", "show", str(tmp_path)]) == 2
    assert capsys.readouterr().out.strip().splitlines()[-1] == "warning: log truncated after 3 valid events"


def test_decision_line(tmp_path, capsys):
    log = EventLog.create(tmp_path)
    log.append(
        "decision.made",
        {"interceptor": "policy_gate@1", "verdict": "Escalate", "reason": "destructive tool"},
        actor="interceptor:policy_gate@1",
        on_behalf_of="user:t",
    )
    log.close()
    assert main(["log", "show", str(tmp_path)]) == 0
    assert "policy_gate@1: Escalate - destructive tool" in capsys.readouterr().out
