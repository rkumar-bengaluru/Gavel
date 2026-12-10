"""Formatting and commands for `gavel log verify` and `gavel log show` (design §3.7)."""

from __future__ import annotations

import json
import sys
from pathlib import Path

from gavel.cli.escape import escape as _escape
from gavel.cli.escape import escape_text
from gavel.core.events import Event, read_events, verify_log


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
        f"{escape_text(e.seq):>5} {escape_text(str(e.ts)[11:23])} {escape_text(e.kind):<22}"
        f" {escape_text(e.actor):<28} {summary(e)}"
    )


def _log_path(run_dir: str) -> Path | None:
    path = Path(run_dir) / "events.jsonl"
    if not path.is_file():
        print(f"error: no events.jsonl in {escape_text(run_dir)}", file=sys.stderr)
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
    print(f"broken at seq {escape_text(r.first_bad_seq)}: {escape_text(r.reason)}")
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
        print(f"warning: log broken at seq {escape_text(r.first_bad_seq)}: {escape_text(r.reason)}")
        return 1
    if r.status == "truncated":
        print(f"warning: log truncated after {r.valid_events} valid events")
        return 2
    return 0
