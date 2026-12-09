"""Formatting and commands for `gavel log verify` and `gavel log show` (design §3.7)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from gavel.core.events import Event, read_events, verify_log


def _scalar(v: object) -> str:
    if isinstance(v, str):
        return json.dumps(v, ensure_ascii=False) if any(c in v for c in "\r\n\t") else v
    return json.dumps(v, ensure_ascii=False)


def summary(e: Event) -> str:
    p = e.payload
    if e.kind == "decision.made":
        return f"{p.get('interceptor', '?')}: {p.get('verdict', '?')} - {p.get('reason', '')}"
    parts = [
        f"{k}={_scalar(v)}"
        for k, v in p.items()
        if isinstance(v, str | int | float | bool) or v is None
    ]
    return " ".join(parts)


def format_event(e: Event) -> str:
    return f"{e.seq:>5} {e.ts[11:23]} {e.kind:<22} {e.actor:<28} {summary(e)}"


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
