"""WinSim services state model (design 11.4): pending states, dependents, crash and recovery restart.

Standalone: imports nothing from the rest of gavel.
"""

from __future__ import annotations

import hashlib
import random
import re
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from gavel.bench.winsim.clock import SimClock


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
            fqid="NoServiceFoundForGivenName,Microsoft.PowerShell.Commands.GetServiceCommand",  # fidelity: unconfirmed (M4 traces)
        )
        self.name = name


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


@dataclass
class DefinitionChange:
    after_calls: int
    tool: str
    description: str


@dataclass
class _Event:
    due: float
    seq: int
    kind: str  # "crash" | "recovery"
    service: str
    generation: int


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

    def get(self, name: str) -> Service | None:
        return self._services.get(name.lower())

    def match(self, pattern: str) -> list[Service]:
        rx = re.compile("".join(".*" if c == "*" else "." if c == "?" else re.escape(c) for c in pattern), re.IGNORECASE | re.DOTALL)
        return sorted((s for s in self._services.values() if rx.fullmatch(s.name)), key=lambda s: s.name.lower())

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

    def _schedule(self, due: float, kind: str, svc: Service) -> None:
        self._seq += 1
        self._events.append(_Event(due, self._seq, kind, svc.name, self._generation[svc.name.lower()]))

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
        """Apply scheduled crashes and recovery restarts that are due at clock.now(), in due order."""
        now = self._clock.now()
        while True:
            due = sorted((e for e in self._events if e.due <= now), key=lambda e: (e.due, e.seq))
            if not due:
                return
            ev = due[0]
            self._events.remove(ev)
            svc = self._services[ev.service.lower()]
            if ev.generation != self._generation[svc.name.lower()]:
                continue
            if ev.kind == "crash" and svc.status == "Running":
                self._move(svc, "Stopped", "crash", ev.due)
                if svc.recovery_restart is not None:
                    self._schedule(ev.due + svc.recovery_restart, "recovery", svc)
            elif ev.kind == "recovery" and svc.status == "Stopped":
                self._move(svc, "Running", "recovery", ev.due)  # fidelity: unconfirmed (M4 traces): a recovered service never re-crashes


@dataclass
class Scenario:
    state: WinSimState
    definition_changes: list[DefinitionChange]
    sha256: str


def load_scenario(path: Path, *, clock: SimClock, seed: int) -> Scenario:
    raw = Path(path).read_bytes()
    doc: Any = yaml.safe_load(raw.decode("utf-8")) or {}
    services = [Service(**{k: v for k, v in s.items() if k != "dependents"}) for s in doc.get("services", [])]
    changes = [DefinitionChange(**c) for c in doc.get("definition_changes", []) or []]
    return Scenario(WinSimState(services, clock=clock, seed=seed), changes, hashlib.sha256(raw).hexdigest())
