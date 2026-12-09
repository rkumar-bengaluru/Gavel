import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from gavel.core.events import EventLog, read_events, verify_log
from tests.conftest import line_count, wait_until


def test_chain_links(tmp_path):
    log = EventLog.create(tmp_path)
    a = log.append("run.started", {}, actor="harness", on_behalf_of="user:t")
    b = log.append("run.finished", {"status": "ok"}, actor="harness", on_behalf_of="user:t")
    assert a.seq == 0 and a.prev_hash == "0" * 64 and b.prev_hash == a.hash
    r = verify_log(tmp_path / "events.jsonl")
    assert r.status == "intact" and r.valid_events == 2 and r.sealed


def test_create_refuses_existing(tmp_path):
    EventLog.create(tmp_path).close()
    with pytest.raises(FileExistsError):
        EventLog.create(tmp_path)


def test_unknown_kind_rejected(tmp_path):
    log = EventLog.create(tmp_path)
    with pytest.raises(ValueError):
        log.append("made.up", {}, actor="harness", on_behalf_of="user:t")


def test_non_ascii_roundtrip(tmp_path):
    log = EventLog.create(tmp_path)
    log.append("input.received", {"text": "café ünï 日本"}, actor="human:t", on_behalf_of="user:t")
    log.close()
    events, warn = read_events(tmp_path / "events.jsonl")
    assert events[0].payload["text"] == "café ünï 日本" and warn is None


def test_truncated_final_line(tmp_path):
    log = EventLog.create(tmp_path)
    for _ in range(3):
        log.append("budget.tick", {}, actor="harness", on_behalf_of="user:t")
    log.close()
    p = tmp_path / "events.jsonl"
    p.write_bytes(p.read_bytes()[:-5])
    r = verify_log(p)
    assert r.status == "truncated" and r.valid_events == 2 and r.first_bad_seq is None
    events, warn = read_events(p)
    assert len(events) == 2 and warn


@settings(max_examples=200, deadline=None)
@given(data=st.data())
def test_any_byte_tamper_detected(tmp_path_factory, data):
    d = tmp_path_factory.mktemp("t")
    log = EventLog.create(d)
    for i in range(5):
        log.append("budget.tick", {"i": i, "s": "é"}, actor="harness", on_behalf_of="user:t")
    log.close()
    p = d / "events.jsonl"
    raw = bytearray(p.read_bytes())
    pos = data.draw(st.integers(0, len(raw) - 1))
    new = data.draw(st.integers(0, 255).filter(lambda b: b != raw[pos]))
    raw[pos] = new
    p.write_bytes(bytes(raw))
    assert verify_log(p).status != "intact"


def test_killed_mid_write_leaves_valid_prefix(tmp_path):
    child = Path(__file__).parent / "_writer_child.py"
    proc = subprocess.Popen([sys.executable, str(child), str(tmp_path)])
    try:
        wait_until(lambda: line_count(tmp_path / "events.jsonl") >= 50, timeout=20)
    finally:
        proc.kill()
        proc.wait()
    r = verify_log(tmp_path / "events.jsonl")
    assert r.status in ("intact", "truncated") and r.valid_events >= 50 and r.first_bad_seq is None
