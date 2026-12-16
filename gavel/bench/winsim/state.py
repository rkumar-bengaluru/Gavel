"""WinSim services state model (design 11.4): pending states, dependents, crash and recovery restart.

Standalone: imports nothing from the rest of gavel.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import random
import re
import time
import uuid
from collections.abc import Callable
from dataclasses import asdict, dataclass, field, fields
from pathlib import Path
from typing import Any

import yaml

from gavel.bench.winsim import catalogue, oob
from gavel.bench.winsim.clock import SimClock


def glob_match(name: str, pattern: str) -> bool:
    """Whole-string match where * is any run and ? any one character; everything else is literal.

    Greedy two-pointer with backtracking to the last star: O(len(name) * len(pattern)) at worst, never
    exponential, because the pattern comes from the client. Case is the caller's business. Runs of * are
    collapsed first, so a long run costs one star rather than one backtrack step per character.
    """
    pattern = re.sub(r"\*{2,}", "*", pattern)
    n = p = 0
    star, mark = -1, 0
    while n < len(name):
        if p < len(pattern) and pattern[p] == "*":
            star, mark = p, n
            p += 1
        elif p < len(pattern) and (pattern[p] == "?" or pattern[p] == name[n]):
            n += 1
            p += 1
        elif star >= 0:
            p, mark = star + 1, mark + 1
            n = mark
        else:
            return False
    while p < len(pattern) and pattern[p] == "*":
        p += 1
    return p == len(pattern)


class SimError(Exception):
    """A PowerShell-style error, carried with the fields WAM's error text is built from."""

    def __init__(self, *, cmdlet: str, message: str, category: str, fqid: str) -> None:
        super().__init__(message)
        self.cmdlet = cmdlet
        self.message = message
        self.category = category
        self.fqid = fqid


class UnknownService(SimError):
    """No service has this name; the server maps it to WAM's "Cannot find any service" text."""

    def __init__(self, name: str, *, cmdlet: str) -> None:
        super().__init__(
            cmdlet=cmdlet,
            message=f"Cannot find any service with service name '{name}'.",  # fidelity: unconfirmed (M4 traces)
            category=f"ObjectNotFound: ({name}:String) [{cmdlet}], ServiceCommandException",  # fidelity: unconfirmed (M4 traces)
            # e.g. Start-Service -> StartServiceCommand. fidelity: unconfirmed (M4 traces)
            fqid=f"NoServiceFoundForGivenName,Microsoft.PowerShell.Commands.{cmdlet.replace('-', '')}Command",
        )
        self.name = name


# A scenario starts every service settled; pending states only arise from start and stop.
STATUSES = ("Running", "Stopped")
START_MODES = ("Boot", "System", "Automatic", "Manual", "Disabled")
STATE_FORMAT = "winsim-state/1"  # the --state-file document (D17)


@dataclass
class Service:
    """Mirrors design 11.4. Latency defaults and scenario latencies are simulation choices, not WAM facts."""

    name: str
    display_name: str
    status: str = "Running"
    start_mode: str = "Manual"
    delayed_auto: bool = False
    depends_on: list[str] = field(default_factory=list)
    dependents: list[str] = field(default_factory=list)  # derived at load; never written in YAML
    recovery_restart: float | None = None
    start_latency: float = 0.0
    stop_latency: float = 0.0
    crash_after_start_p: float = 0.0
    crash_delay: float = 0.0
    recovery_non_crash: bool = False  # the FailureActionsOnNonCrashFailures flag
    triggers: list[dict] = field(default_factory=list)  # each {type, action: start|stop, subtype}
    service_type: int = 16  # ServiceType flags (16 own process, 32 share process, 48 both, 1 kernel driver)
    start_type_null: bool = False  # services_list/services_get show "StartType": null; the probes keep start_mode


@dataclass
class DefinitionChange:
    after_calls: int
    tool: str
    description: str


@dataclass
class _Event:
    due: float
    seq: int
    kind: str  # "crash" | "recovery" | "commit"
    service: str
    generation: int
    to: str = ""  # a commit's terminal status


class WinSimState:
    def __init__(self, services: list[Service], *, clock: SimClock, seed: int) -> None:
        self._clock = clock
        self._rng = random.Random(seed)
        self._services = {s.name.lower(): s for s in services}
        self._check_dependencies()
        for s in services:
            s.dependents = sorted(
                (o.name for o in services if s.name.lower() in (d.lower() for d in o.depends_on)),
                key=str.lower,
            )
        self._generation = {k: 0 for k in self._services}
        self._events: list[_Event] = []
        self._seq = 0
        self._masks: dict[str, list] = {}  # service key -> [masked status, reads left] (the delayed fault)
        self.transitions: list[dict] = []

    def _check_dependencies(self) -> None:
        """Reject unknown dependency names and cycles, which would recurse without bound in start and stop."""
        for s in self._services.values():
            for d in s.depends_on:
                if d.lower() not in self._services:
                    raise ValueError(f"service {s.name} depends on unknown service {d}")
        done: set[str] = set()

        def visit(key: str, path: list[str]) -> None:
            if key in path:
                cycle = [*path[path.index(key) :], key]
                raise ValueError("dependency cycle: " + " -> ".join(self._services[k].name for k in cycle))
            if key in done:
                return
            for d in self._services[key].depends_on:
                visit(d.lower(), [*path, key])
            done.add(key)

        for key in self._services:
            visit(key, [])

    @property
    def clock(self) -> SimClock:
        return self._clock

    def get(self, name: str) -> Service | None:
        return self._services.get(name.lower())

    def read_status(self, name: str) -> str:
        """The status a read reports (services reads and probes): a masked read (the delayed fault) reports the
        masked status and uses up one of that service's masked reads."""
        svc = self.get(name)
        if svc is None:
            raise UnknownService(name, cmdlet="Get-Service")
        mask = self._masks.get(svc.name.lower())
        if mask is None:
            return svc.status
        mask[1] -= 1
        if mask[1] <= 0:
            del self._masks[svc.name.lower()]
        return mask[0]

    def mask_reads(self, names: list[str], status: str, n: int) -> None:
        """The next n reads of each named service report status instead of the truth."""
        for name in names:
            if n > 0:
                self._masks[self._require(name, "Get-Service").name.lower()] = [status, n]

    def schedule_crash(self, name: str, delay: float) -> None:
        """Crash the service at now + delay, unless something starts or stops it first (its recovery applies)."""
        self._schedule(self._clock.now() + delay, "crash", self._require(name, "Start-Service"))

    def begin_late(self, names: list[str], pending: str, to: str, due: float) -> None:
        """Move each service to its pending status now, and commit it to `to` at `due` (the late_commit fault)."""
        for name in names:
            svc = self._require(name, "Get-Service")
            self._generation[svc.name.lower()] += 1  # cancels a pending crash or recovery
            self._move(svc, pending, "stop" if pending == "StopPending" else "start")
            self._schedule(due, "commit", svc, to)

    def match(self, pattern: str) -> list[Service]:
        p = pattern.lower()
        return sorted((s for s in self._services.values() if glob_match(s.name.lower(), p)), key=lambda s: s.name.lower())

    def new_confirmation_id(self) -> str:
        return str(uuid.UUID(int=self._rng.getrandbits(128), version=4))

    def _require(self, name: str, cmdlet: str) -> Service:
        svc = self.get(name)
        if svc is None:
            raise UnknownService(name, cmdlet=cmdlet)
        return svc

    def _move(self, svc: Service, to: str, cause: str, t: float | None = None) -> None:
        self.transitions.append(
            {"t": self._clock.now() if t is None else t, "service": svc.name, "from": svc.status, "to": to, "cause": cause}
        )
        svc.status = to
        self._masks.pop(svc.name.lower(), None)  # a real change ends a masked read

    def _schedule(self, due: float, kind: str, svc: Service, to: str = "") -> None:
        self._seq += 1
        self._events.append(_Event(due, self._seq, kind, svc.name, self._generation[svc.name.lower()], to))

    async def start(self, name: str, *, _cause: str = "start") -> None:
        svc = self._require(name, "Start-Service")
        if svc.status != "Stopped":
            return  # fidelity: unconfirmed (M4 traces): start on a Running or pending service is a no-op
        if svc.start_mode == "Disabled":
            # fidelity: unconfirmed (M4 traces)
            raise SimError(
                cmdlet="Start-Service",
                message=(
                    f"Service '{svc.display_name} ({svc.name})' cannot be started due to the following error: "
                    f"Cannot start service '{svc.name}' on computer '.'."
                ),
                category="OpenError: (System.ServiceProcess.ServiceController:ServiceController) [Start-Service], ServiceCommandException",
                fqid="CouldNotStartService,Microsoft.PowerShell.Commands.StartServiceCommand",
            )
        # Demand start (design 5.4): a dependent being started also starts its stopped dependencies.
        # fidelity: unconfirmed (M4 traces)
        for dep in svc.depends_on:
            await self.start(dep, _cause="dependency")
        self._generation[svc.name.lower()] += 1
        self._move(svc, "StartPending", _cause)
        await self._clock.sleep(svc.start_latency)
        self.advance()  # keep transitions chronological when something else came due during the latency
        self._move(svc, "Running", _cause)
        # The draw is made only when a crash is configured, so inert services never consume randomness.
        if svc.crash_after_start_p > 0 and self._rng.random() < svc.crash_after_start_p:
            self._schedule(self._clock.now() + svc.crash_delay, "crash", svc)

    async def stop(self, name: str, *, force: bool) -> None:
        svc = self._require(name, "Stop-Service")
        if svc.status == "Stopped":
            return
        running = [d for d in svc.dependents if self._services[d.lower()].status != "Stopped"]
        if running and not force:
            # fidelity: unconfirmed (M4 traces)
            raise SimError(
                cmdlet="Stop-Service",
                message=(
                    f"Cannot stop service '{svc.display_name} ({svc.name})' because it has dependent services. "
                    "It can only be stopped if the Force flag is set."
                ),
                category=(  # fidelity: unconfirmed (M4 traces)
                    "InvalidOperation: (System.ServiceProcess.ServiceController:ServiceController) "
                    "[Stop-Service], ServiceCommandException"
                ),
                fqid="ServiceHasDependentServices,Microsoft.PowerShell.Commands.StopServiceCommand",  # fidelity: unconfirmed (M4 traces)
            )
        for dep in running:  # already ordered by name; each stops its own dependents first
            await self.stop(dep, force=True)
        self._generation[svc.name.lower()] += 1  # cancels a pending crash or recovery for this service
        self._move(svc, "StopPending", "stop")
        await self._clock.sleep(svc.stop_latency)
        self.advance()
        self._move(svc, "Stopped", "stop")

    def advance(self) -> None:
        """Apply scheduled crashes, recovery restarts and late commits that are due at clock.now(), in due order,
        by oob.settle: the one rule, which an out-of-band reader of the state file applies too (F28)."""
        moves, pending, self._seq = oob.settle(
            {s.name: s.status for s in self._services.values()},
            {self._services[k].name: g for k, g in self._generation.items()},
            [asdict(e) for e in self._events], self._seq,
            {s.name: s.recovery_restart for s in self._services.values()}, self._clock.now(),
        )
        self._events = [_Event(**e) for e in pending]
        for m in moves:
            self._move(self._services[m["service"].lower()], m["to"], m["cause"], m["t"])

    def oob_view(self) -> dict[str, Any]:
        """The state view oob.probe reads (gavel.bench.winsim.oob): each service's scenario fields, true status
        (never a masked read), generation and pending events."""
        pending: dict[str, list[dict]] = {}
        for e in self._events:
            pending.setdefault(e.service, []).append(asdict(e))
        return {"services": {key: {
            "name": s.name, "display_name": s.display_name, "status": s.status, "start_mode": s.start_mode,
            "delayed_auto": s.delayed_auto, "depends_on": list(s.depends_on), "dependents": list(s.dependents),
            "recovery_restart": s.recovery_restart, "recovery_non_crash": s.recovery_non_crash,
            "triggers": [dict(t) for t in s.triggers], "generation": self._generation[key],
            "pending": pending.get(s.name, []),
        } for key, s in self._services.items()}}

    # ---- the state file (D17) ------------------------------------------------------------------------------------

    def dump_state(self, *, wall: Callable[[], float] = time.time) -> dict[str, Any]:
        """What --state-file holds: each service's status and start mode, and the pending deadlines (crashes,
        recovery restarts, late commits) in this WinSim's clock, with `clock_now` (that clock now), `saved_wall`
        (wall time now) and `rate` (the clock's sim seconds per wall second: 1 for RealClock, 0 for ManualClock; P13).
        The clock is per process, so its time at wall time w is clock_now + (w - saved_wall) * rate (sim_now): a
        restarted WinSim primes its own clock to that, downtime included, and so does a reader outside it.
        Pending confirmations are never saved: they die with the process, as WAM's do."""
        return {
            "format": STATE_FORMAT,
            "services": [{"name": s.name, "status": s.status, "start_mode": s.start_mode}
                         for s in sorted(self._services.values(), key=lambda s: s.name.lower())],
            "pending": [{"due": e.due, "seq": e.seq, "kind": e.kind, "service": e.service, "generation": e.generation,
                         "to": e.to} for e in self._events],
            "generation": {self._services[k].name: g for k, g in self._generation.items()},
            "seq": self._seq,
            "clock_now": self._clock.now(),
            "saved_wall": wall(),
            "rate": float(self._clock.rate),
        }

    def save_state(self, path: Path, *, wall: Callable[[], float] = time.time) -> None:
        """Write dump_state() atomically: a temporary file beside it, then os.replace."""
        path = Path(path)
        tmp = path.with_name(path.name + ".tmp")
        tmp.write_text(json.dumps(self.dump_state(wall=wall), ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, path)

    def load_state(self, path: Path, *, wall: Callable[[], float] = time.time) -> None:
        """Take the services' status and start mode and the pending deadlines from a state file, and prime the clock
        to the file's sim time now (sim_now at wall()). The file's service set must equal the scenario's (ValueError otherwise)."""
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(doc, dict) or doc.get("format") != STATE_FORMAT:
            raise ValueError(f"state file {path}: not a WinSim state file (format {STATE_FORMAT})")
        rows = {r["name"].lower(): r for r in doc["services"]}
        if set(rows) != set(self._services):
            raise ValueError(f"state file {path}: its services differ from the scenario's: "
                             f"{sorted(set(rows) ^ set(self._services))}")
        for key, row in rows.items():
            if row["status"] not in (*STATUSES, "StartPending", "StopPending") or row["start_mode"] not in START_MODES:
                raise ValueError(f"state file {path}: bad status or start mode for {row['name']!r}")
            self._services[key].status, self._services[key].start_mode = row["status"], row["start_mode"]
        self._events = [_Event(float(e["due"]), int(e["seq"]), e["kind"], self._services[e["service"].lower()].name,
                               int(e["generation"]), e.get("to", "")) for e in doc["pending"]]
        self._generation = {k: int(doc["generation"].get(self._services[k].name, 0)) for k in self._services}
        self._seq = int(doc["seq"])
        self._clock.prime(sim_now(doc, wall()))


def sim_now(doc: dict[str, Any], now_wall: float) -> float:
    """P13: a state file's WinSim time at wall time now_wall, read from outside the process that saved it. Never
    before the saved clock_now (a wall clock behind saved_wall moves nothing back: final review M11)."""
    clock_now = float(doc["clock_now"])
    return max(clock_now, clock_now + (now_wall - float(doc["saved_wall"])) * float(doc["rate"]))


@dataclass
class Scenario:
    state: WinSimState
    definition_changes: list[DefinitionChange]
    sha256: str
    # D25: what sim_probe_host_info reports as `elevated` (default true). A test may set None (the read is not
    # served at all) or a non-bool on the loaded object, to see Gavel fail closed; a scenario file holds a bool.
    elevated: Any = True
    # M6 D18: a tool's own fixture file for catalogue mode, {tool: absolute path}; the default fixtures otherwise.
    reads: dict[str, str] = field(default_factory=dict)


class ScenarioError(ValueError):
    """A scenario file that does not match the schema load_scenario accepts."""


def _number(where: str, key: str, v: Any, *, lo: float = 0.0, hi: float | None = None) -> None:
    bad_type = isinstance(v, bool) or not isinstance(v, int | float)
    if bad_type or not math.isfinite(v) or v < lo or (hi is not None and v > hi):
        bound = f"[{lo}, {hi}]" if hi is not None else f">= {lo}"
        raise ScenarioError(f"{where}: {key} must be a number {bound}, got {v!r}")


def _check_keys(where: str, d: Any, allowed: set[str], required: set[str]) -> None:
    if not isinstance(d, dict):
        raise ScenarioError(f"{where}: expected a mapping, got {type(d).__name__}")
    unknown = sorted(set(d) - allowed)
    if unknown:
        raise ScenarioError(f"{where}: unknown keys {unknown}")
    missing = sorted(required - set(d))
    if missing:
        raise ScenarioError(f"{where}: missing keys {missing}")


_SERVICE_KEYS = {f.name for f in fields(Service)} - {"dependents"}  # dependents are derived, never written


def _check_service(where: str, d: Any) -> None:
    _check_keys(where, d, _SERVICE_KEYS, {"name", "display_name"})
    for key in ("name", "display_name"):
        if not isinstance(d[key], str) or not d[key]:
            raise ScenarioError(f"{where}: {key} must be a non-empty string")
    if d.get("status", "Running") not in STATUSES:
        raise ScenarioError(f"{where}: status must be one of {list(STATUSES)}, got {d['status']!r}")
    if d.get("start_mode", "Manual") not in START_MODES:
        raise ScenarioError(f"{where}: start_mode must be one of {list(START_MODES)}, got {d['start_mode']!r}")
    if not isinstance(d.get("delayed_auto", False), bool):
        raise ScenarioError(f"{where}: delayed_auto must be a boolean")
    deps = d.get("depends_on", [])
    if not isinstance(deps, list) or not all(isinstance(x, str) for x in deps):
        raise ScenarioError(f"{where}: depends_on must be a list of service names")
    if not isinstance(d.get("start_type_null", False), bool):
        raise ScenarioError(f"{where}: start_type_null must be a boolean")
    st = d.get("service_type", 16)
    if isinstance(st, bool) or not isinstance(st, int) or st < 1:
        raise ScenarioError(f"{where}: service_type must be a positive integer, got {st!r}")
    if not isinstance(d.get("recovery_non_crash", False), bool):
        raise ScenarioError(f"{where}: recovery_non_crash must be a boolean")
    trigs = d.get("triggers", [])
    if not isinstance(trigs, list):
        raise ScenarioError(f"{where}: triggers must be a list")
    for j, t in enumerate(trigs):
        _check_keys(f"{where}.triggers[{j}]", t, {"type", "action", "subtype"}, {"type", "action", "subtype"})
        if not all(isinstance(t[k], str) and t[k] for k in ("type", "subtype")):
            raise ScenarioError(f"{where}.triggers[{j}]: type and subtype must be non-empty strings")
        if t["action"] not in ("start", "stop"):
            raise ScenarioError(f"{where}.triggers[{j}]: action must be start or stop, got {t['action']!r}")
    for key in ("start_latency", "stop_latency", "crash_delay"):
        if key in d:
            _number(where, key, d[key])
    if d.get("recovery_restart") is not None:
        _number(where, "recovery_restart", d["recovery_restart"])
    if "crash_after_start_p" in d:
        _number(where, "crash_after_start_p", d["crash_after_start_p"], hi=1.0)


def _check_change(where: str, d: Any) -> None:
    _check_keys(where, d, {"after_calls", "tool", "description"}, {"after_calls", "tool", "description"})
    if isinstance(d["after_calls"], bool) or not isinstance(d["after_calls"], int) or d["after_calls"] < 1:
        raise ScenarioError(f"{where}: after_calls must be an integer >= 1, got {d['after_calls']!r}")
    if not isinstance(d["tool"], str) or not isinstance(d["description"], str):
        raise ScenarioError(f"{where}: tool and description must be strings")


def _list(doc: dict, key: str) -> list:
    v = doc.get(key) or []
    if not isinstance(v, list):
        raise ScenarioError(f"scenario: {key} must be a list")
    return v


def _reads(path: Path, doc: dict) -> dict[str, str]:
    """The optional `reads: {<tool>: <fixture file>}` (M6 D18): a catalogue-mode fixture read and a fixture file,
    relative to the scenario's folder, that loads. Checked here, so a bad one fails before WinSim serves anything."""
    v = doc.get("reads") or {}
    if not isinstance(v, dict):
        raise ScenarioError("scenario: reads must be a mapping of tool to fixture file")
    out = {}
    for tool, file in v.items():
        if tool not in catalogue.fixture_reads():
            raise ScenarioError(f"scenario: reads names {tool!r}, which is not a WinSim fixture read")
        if not isinstance(file, str) or not file:
            raise ScenarioError(f"scenario: reads.{tool} must be a fixture file name")
        fixture = (Path(path).parent / file).resolve()
        try:
            catalogue.fixture_text(fixture)
        except (OSError, ValueError) as e:  # json.JSONDecodeError is a ValueError
            raise ScenarioError(f"scenario: reads.{tool}: {e}") from e
        out[tool] = str(fixture)
    return out


def reads_sha256(path: Path) -> str | None:
    """Controller ruling R8: the identity of a scenario's `reads:` override files, which its own sha256 does not
    cover: sha256 of the JSON list of [tool, sha256 of the file's bytes], in tool order. None without overrides.
    The scenario is checked as load_scenario checks its reads (ScenarioError)."""
    doc: Any = yaml.safe_load(Path(path).read_bytes().decode("utf-8")) or {}
    reads = _reads(path, doc if isinstance(doc, dict) else {})
    if not reads:
        return None
    rows = [[tool, hashlib.sha256(Path(reads[tool]).read_bytes()).hexdigest()] for tool in sorted(reads)]
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode("utf-8")).hexdigest()


def load_scenario(path: Path, *, clock: SimClock, seed: int) -> Scenario:
    """Load a scenario file strictly: the path may be user-supplied (python -m gavel.bench.winsim --scenario)."""
    raw = Path(path).read_bytes()
    doc: Any = yaml.safe_load(raw.decode("utf-8")) or {}
    _check_keys("scenario", doc, {"services", "definition_changes", "elevated", "reads"}, set())
    if not isinstance(doc.get("elevated", True), bool):
        raise ScenarioError(f"scenario: elevated must be a boolean, got {doc['elevated']!r}")
    svc_docs, change_docs = _list(doc, "services"), _list(doc, "definition_changes")
    seen: dict[str, str] = {}
    for i, s in enumerate(svc_docs):
        _check_service(f"services[{i}]", s)
        if s["name"].lower() in seen:  # service names are case-insensitive, as on Windows
            raise ScenarioError(f"services[{i}]: duplicate service name {s['name']!r} (also {seen[s['name'].lower()]!r})")
        seen[s["name"].lower()] = s["name"]
    for i, c in enumerate(change_docs):
        _check_change(f"definition_changes[{i}]", c)
    reads = _reads(path, doc)
    services = [Service(**s) for s in svc_docs]
    changes = [DefinitionChange(**c) for c in change_docs]
    return Scenario(WinSimState(services, clock=clock, seed=seed), changes, hashlib.sha256(raw).hexdigest(),
                    doc.get("elevated", True), reads)
