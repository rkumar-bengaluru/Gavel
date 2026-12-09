import json
import subprocess
import sys
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from gavel.core.canon import canonical, sha256_hex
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


# ---- targeted verify_log branches -------------------------------------------------


def _make(tmp_path, n=4, finish=False):
    log = EventLog.create(tmp_path)
    for i in range(n):
        log.append("budget.tick", {"i": i}, actor="harness", on_behalf_of="user:t")
    if finish:
        log.append("run.finished", {"status": "ok"}, actor="harness", on_behalf_of="user:t")
    log.close()
    p = tmp_path / "events.jsonl"
    return p, p.read_bytes().split(b"\n")[:-1]


def _write(p, lines):
    p.write_bytes(b"\n".join(lines) + b"\n")


def _mutated(line, fn, rehash=False):
    d = json.loads(line)
    fn(d)
    if rehash:
        d["hash"] = sha256_hex({k: v for k, v in d.items() if k != "hash"})
    return canonical(d)


def _assert_broken(p, seq, reason_part):
    r = verify_log(p)
    assert r.status == "broken" and r.first_bad_seq == seq and reason_part in r.reason
    assert r.valid_events == seq and not r.sealed


def test_deleted_middle_line(tmp_path):
    p, ls = _make(tmp_path)
    _write(p, [ls[0], ls[2], ls[3]])
    _assert_broken(p, 1, "seq gap")


def test_reordered_lines(tmp_path):
    p, ls = _make(tmp_path)
    _write(p, [ls[0], ls[2], ls[1], ls[3]])
    _assert_broken(p, 1, "seq gap")


def test_duplicated_line(tmp_path):
    p, ls = _make(tmp_path)
    _write(p, [ls[0], ls[1], ls[1], ls[2], ls[3]])
    _assert_broken(p, 2, "seq gap")


def test_edit_with_own_hash_recomputed(tmp_path):
    p, ls = _make(tmp_path)
    ls[1] = _mutated(ls[1], lambda d: d["payload"].update(i=99), rehash=True)
    _write(p, ls)
    _assert_broken(p, 2, "prev_hash mismatch")


def test_edit_without_rehash(tmp_path):
    p, ls = _make(tmp_path)
    ls[1] = _mutated(ls[1], lambda d: d["payload"].update(i=99))
    _write(p, ls)
    _assert_broken(p, 1, "hash mismatch")


def test_changed_run_id(tmp_path):
    p, ls = _make(tmp_path)
    ls[2] = _mutated(ls[2], lambda d: d.update(run_id="OTHER"), rehash=True)
    _write(p, ls)
    _assert_broken(p, 2, "run_id changed")


def test_missing_field(tmp_path):
    p, ls = _make(tmp_path)
    ls[1] = _mutated(ls[1], lambda d: d.pop("actor"))
    _write(p, ls)
    _assert_broken(p, 1, "missing=['actor']")


def test_extra_field(tmp_path):
    p, ls = _make(tmp_path)
    ls[1] = _mutated(ls[1], lambda d: d.update(bogus=1))
    _write(p, ls)
    _assert_broken(p, 1, "extra=['bogus']")


def test_wrongly_typed_field(tmp_path):
    p, ls = _make(tmp_path)
    ls[1] = _mutated(ls[1], lambda d: d.update(seq="1"))
    _write(p, ls)
    _assert_broken(p, 1, "field seq has wrong type")


def test_bad_json_line(tmp_path):
    p, ls = _make(tmp_path)
    ls[1] = b"{not json"
    _write(p, ls)
    _assert_broken(p, 1, "unreadable")


def test_invalid_utf8_line(tmp_path):
    p, ls = _make(tmp_path)
    ls[1] = b"\xff\xfe\xfd"
    _write(p, ls)
    _assert_broken(p, 1, "unreadable")


def test_empty_file_is_truncated(tmp_path):
    p = tmp_path / "events.jsonl"
    p.write_bytes(b"")
    r = verify_log(p)
    assert (r.status, r.valid_events, r.first_bad_seq, r.reason, r.sealed) == (
        "truncated", 0, None, "empty log", False,
    )


def test_sealed_only_when_run_finished_last(tmp_path):
    p, _ = _make(tmp_path)
    r = verify_log(p)
    assert r.status == "intact" and r.sealed is False
    d = tmp_path / "sealed"
    p2, _ = _make(d, finish=True)
    assert verify_log(p2).sealed is True


# --- final review cheap items: payload copy and a single seal ------------------------------------


def test_append_deep_copies_payload(tmp_path):
    log = EventLog.create(tmp_path / "r")
    payload = {"args": {"text": "a"}, "list": [1, {"x": 2}]}
    ev = log.append("input.received", payload, actor="harness", on_behalf_of="u")
    payload["args"]["text"] = "mutated"
    payload["list"][1]["x"] = 99
    log.close()
    assert ev.payload == {"args": {"text": "a"}, "list": [1, {"x": 2}]}
    on_disk, _ = read_events(tmp_path / "r" / "events.jsonl")
    assert on_disk[0].payload == log.events[0].payload


def test_second_run_finished_refused(tmp_path):
    log = EventLog.create(tmp_path / "r")
    log.append("run.finished", {"status": "completed"}, actor="harness", on_behalf_of="u")
    with pytest.raises(ValueError, match="already sealed"):
        log.append("run.finished", {"status": "errored"}, actor="harness", on_behalf_of="u")
    log.close()
    assert [e.kind for e in log.events] == ["run.finished"]
    assert verify_log(tmp_path / "r" / "events.jsonl").status == "intact"
