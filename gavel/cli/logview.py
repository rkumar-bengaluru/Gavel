"""Formatting and commands for `gavel log verify` and `gavel log show` (design §3.7)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from gavel.core.events import Event, read_events, verify_log

_BIDI = frozenset(
    [*range(0x200B, 0x2010), *range(0x202A, 0x202F), *range(0x2066, 0x206A), 0xFEFF]
)


def _escape(text: str, *, c0: bool) -> str:
    """Escape what could drive a terminal. c0=False leaves C0 to json.dumps."""
    out = []
    for ch in text:
        o = ord(ch)
        if o in _BIDI:
            out.append(f"\\u{o:04x}")
        elif o == 0x7F or 0x80 <= o <= 0x9F or (c0 and o < 0x20):
            out.append(f"\\x{o:02x}")
        else:
            out.append(ch)
    return "".join(out)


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
    return f"{e.seq:>5} {e.ts[11:23]} {e.kind:<22} {_escape(e.actor, c0=True):<28} {summary(e)}"


def _log_path(run_dir: str) -> Path | None:
    path = Path(run_dir) / "events.jsonl"
    if not path.is_file():
        print(f"error: no events.jsonl in {run_dir}", file=sys.stderr)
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
    print(f"broken at seq {r.first_bad_seq}: {r.reason}")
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
        print(f"warning: log broken at seq {r.first_bad_seq}: {r.reason}")
        return 1
    if r.status == "truncated":
        print(f"warning: log truncated after {r.valid_events} valid events")
        return 2
    return 0
