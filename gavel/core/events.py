"""Hash-chained, append-only event log (design §3.2)."""

from __future__ import annotations

import copy
import json
import os
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal

from gavel.core.blobs import BlobStore
from gavel.core.canon import canonical, sha256_hex
from gavel.core.kinds import ALL_KINDS, RUN_FINISHED
from gavel.core.ulid import new_ulid

GENESIS = "0" * 64
SCHEMA_VERSION = 1

# field name -> (accepted types, nullable)
_FIELDS: dict[str, tuple[type, bool]] = {
    "v": (int, False),
    "run_id": (str, False),
    "seq": (int, False),
    "ts": (str, False),
    "kind": (str, False),
    "step_id": (str, True),
    "parent_seq": (int, True),
    "actor": (str, False),
    "on_behalf_of": (str, False),
    "approval_id": (str, True),
    "mode": (str, False),
    "payload": (dict, False),
    "blobs": (dict, False),
    "prev_hash": (str, False),
    "hash": (str, False),
}


@dataclass(frozen=True)
class Event:
    v: int
    run_id: str
    seq: int
    ts: str
    kind: str
    step_id: str | None
    parent_seq: int | None
    actor: str
    on_behalf_of: str
    approval_id: str | None
    mode: str
    payload: dict[str, Any]
    blobs: dict[str, str]
    prev_hash: str
    hash: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    def to_json_line(self) -> bytes:
        return canonical(self.to_dict()) + b"\n"

    @classmethod
    def from_dict(cls, d: Any) -> Event:
        """Build an Event, raising ValueError if fields are missing, extra or mistyped."""
        if not isinstance(d, dict):
            raise ValueError("event is not a JSON object")  # noqa: TRY004
        missing = set(_FIELDS) - set(d)
        extra = set(d) - set(_FIELDS)
        if missing or extra:
            raise ValueError(f"envelope fields wrong (missing={sorted(missing)}, extra={sorted(extra)})")
        for name, (typ, nullable) in _FIELDS.items():
            val = d[name]
            if val is None:
                if nullable:
                    continue
                raise ValueError(f"field {name} must not be null")
            if not isinstance(val, typ) or (typ is int and isinstance(val, bool)):
                raise ValueError(f"field {name} has wrong type")
        if not all(isinstance(k, str) and isinstance(v, str) for k, v in d["blobs"].items()):
            raise ValueError("field blobs must map str to str")
        return cls(**d)


def _body_hash(d: dict[str, Any]) -> str:
    return sha256_hex({k: v for k, v in d.items() if k != "hash"})


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


@dataclass
class VerifyReport:
    status: Literal["intact", "truncated", "broken"]
    valid_events: int
    first_bad_seq: int | None = None
    reason: str | None = None
    sealed: bool = field(default=False)


def _scan(path: Path) -> tuple[list[Event], VerifyReport]:
    """Walk the log, returning the valid prefix and a report. Never raises on bad content."""
    events: list[Event] = []
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        return events, VerifyReport("broken", 0, 0, f"cannot read log: {exc}")
    if not raw:
        return events, VerifyReport("truncated", 0, None, "empty log")
    lines = raw.split(b"\n")
    tail = lines.pop()  # bytes after the last newline (b"" when the file ends cleanly)

    def broken(reason: str) -> tuple[list[Event], VerifyReport]:
        return events, VerifyReport("broken", len(events), len(events), reason)

    prev = GENESIS
    for line in lines:
        seq = len(events)
        try:
            d = json.loads(line.decode("utf-8"))
            ev = Event.from_dict(d)
        except (UnicodeDecodeError, ValueError, RecursionError) as exc:
            return broken(f"line {seq} unreadable: {exc}")
        try:
            canon_line = canonical(d)
        except ValueError as exc:
            return broken(f"line {seq} not canonical: {exc}")
        if canon_line != line:
            return broken(f"line {seq} is not canonical JSON")
        if ev.v != SCHEMA_VERSION:
            return broken(f"unsupported schema version {ev.v}")
        if events and ev.run_id != events[0].run_id:
            return broken("run_id changed mid-log")
        if ev.seq != seq:
            return broken(f"seq gap: expected {seq}, found {ev.seq}")
        if ev.prev_hash != prev:
            return broken("prev_hash mismatch")
        if _body_hash(d) != ev.hash:
            return broken("hash mismatch")
        events.append(ev)
        prev = ev.hash

    sealed = bool(events) and events[-1].kind == RUN_FINISHED
    if tail:
        return events, VerifyReport(
            "truncated", len(events), None, "final line has no trailing newline", sealed
        )
    return events, VerifyReport("intact", len(events), None, None, sealed)


def verify_log(path: Path) -> VerifyReport:
    return _scan(path)[1]


def read_events(path: Path) -> tuple[list[Event], str | None]:
    """Return the valid events (stopping at the first bad line) and a warning or None."""
    events, report = _scan(path)
    return events, report.reason if report.status != "intact" else None


class EventLog:
    def __init__(self, run_dir: Path, run_id: str, fh: Any) -> None:
        self.run_dir = run_dir
        self.run_id = run_id
        self.blobs = BlobStore(run_dir / "blobs")
        self.events: list[Event] = []
        self._fh = fh

    @classmethod
    def create(cls, run_dir: Path, run_id: str | None = None) -> EventLog:
        run_dir = Path(run_dir)
        run_dir.mkdir(parents=True, exist_ok=True)
        # Exclusive create, unbuffered: each event is one write() and we never seek.
        fh = open(run_dir / "events.jsonl", "xb", buffering=0)  # noqa: SIM115
        return cls(run_dir, run_id or new_ulid(), fh)

    @property
    def last(self) -> Event | None:
        return self.events[-1] if self.events else None

    def append(
        self,
        kind: str,
        payload: dict[str, Any],
        *,
        actor: str,
        on_behalf_of: str,
        step_id: str | None = None,
        parent_seq: int | None = None,
        approval_id: str | None = None,
        mode: str = "live",
        blobs: dict[str, str] | None = None,
    ) -> Event:
        if kind not in ALL_KINDS:
            raise ValueError(f"unknown event kind: {kind!r}")
        if kind == RUN_FINISHED and any(e.kind == RUN_FINISHED for e in self.events):
            raise ValueError("log already sealed by run.finished")
        body: dict[str, Any] = {
            "v": SCHEMA_VERSION,
            "run_id": self.run_id,
            "seq": len(self.events),
            "ts": _now(),
            "kind": kind,
            "step_id": step_id,
            "parent_seq": parent_seq,
            "actor": actor,
            "on_behalf_of": on_behalf_of,
            "approval_id": approval_id,
            "mode": mode,
            "payload": copy.deepcopy(payload),  # a caller mutating its dict later must not desync memory and disk
            "blobs": dict(blobs or {}),
            "prev_hash": self.last.hash if self.last else GENESIS,
        }
        body["hash"] = sha256_hex(body)
        ev = Event.from_dict(body)
        self._fh.write(ev.to_json_line())
        self.events.append(ev)
        return ev

    def sync(self) -> None:
        self._fh.flush()
        os.fsync(self._fh.fileno())

    def close(self) -> None:
        if not self._fh.closed:
            self.sync()
            self._fh.close()
