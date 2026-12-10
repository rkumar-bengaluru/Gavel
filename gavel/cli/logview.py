"""Formatting and commands for `gavel log verify` and `gavel log show` (design §3.7)."""

from __future__ import annotations

import json
import sys
import unicodedata
from pathlib import Path

from gavel.core.events import Event, read_events, verify_log

_FORMAT_CATEGORIES = frozenset({"Cf", "Zl", "Zp"})


def _escape(text: str, *, c0: bool) -> str:
    """Escape what could drive a terminal. c0=False leaves C0 to json.dumps."""
    out = []
    for ch in text:
        o = ord(ch)
        if unicodedata.category(ch) in _FORMAT_CATEGORIES:
            out.append(f"\\u{o:04x}" if o <= 0xFFFF else f"\\U{o:08x}")
        elif o == 0x7F or 0x80 <= o <= 0x9F or (c0 and o < 0x20):
            out.append(f"\\x{o:02x}")
        else:
            out.append(ch)
    return "".join(out)


def _text(v: object) -> str:
    """Escape an envelope field or message that is not a payload value (no backslash doubling)."""
    return _escape(v if isinstance(v, str) else str(v), c0=True)


def format_value(v: object) -> str:
    """The one formatter for payload values: full, single-line, never raw controls."""
    if isinstance(v, str):
        return _escape(v.replace("\\", "\\\\"), c0=True)
    if isinstance(v, dict | list):
        return _escape(json.dumps(v, separators=(",", ":"), ensure_ascii=False), c0=False)
    return json.dumps(v, ensure_ascii=False)


def summary(e: Event) -> str:
    p = e.payload
    if e.kind == "decision.made":
        return (
            f"{format_value(p.get('interceptor', '?'))}: {format_value(p.get('verdict', '?'))}"
            f" - {format_value(p.get('reason', ''))}"
        )
    return " ".join(f"{format_value(k)}={format_value(v)}" for k, v in p.items())


def format_event(e: Event) -> str:
    return (
        f"{_text(e.seq):>5} {_text(str(e.ts)[11:23])} {_text(e.kind):<22} {_text(e.actor):<28} {summary(e)}"
    )


def _log_path(run_dir: str) -> Path | None:
    path = Path(run_dir) / "events.jsonl"
    if not path.is_file():
        print(f"error: no events.jsonl in {_text(run_dir)}", file=sys.stderr)
        return None
    return path


def cmd_verify(run_dir: str) -> int:
    path = _log_path(run_dir)
    if path is None:
        return 1
    r = verify_log(path)
    if r.status == "intact":
        print(f"intact: {r.valid_events} events" + (", sealed" if r.sealed else ""))
        return 0
    if r.status == "truncated":
        print(f"truncated: {r.valid_events} valid events")
        return 2
    print(f"broken at seq {_text(r.first_bad_seq)}: {_text(r.reason)}")
    return 1


def cmd_show(run_dir: str) -> int:
    path = _log_path(run_dir)
    if path is None:
        return 1
    events, _ = read_events(path)
    for e in events:
        print(format_event(e))
    r = verify_log(path)
    if r.status == "broken":
        print(f"warning: log broken at seq {_text(r.first_bad_seq)}: {_text(r.reason)}")
        return 1
    if r.status == "truncated":
        print(f"warning: log truncated after {r.valid_events} valid events")
        return 2
    return 0
