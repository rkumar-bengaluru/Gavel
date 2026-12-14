"""WinSim's service probes and pending-state rule as pure functions over plain data (M4b-1 D21, F28, P13).

WinSim's sim_probe_svc_* handlers and its pending-state advance call these, and so does WinSimEnv's out-of-band
read of the state file (gavel/env/stub.py): one implementation, so a reader outside the process sees what WinSim
would report at the same simulated time, never a stale StopPending. `now` is always simulated time; a reader of a
state file converts wall time with gavel.bench.winsim.state.sim_now (P13).

A state view (`state`) is {"services": {<lower-case name>: <service>}}, each service a dict with the scenario's
fields (name, display_name, start_mode, delayed_auto, depends_on, dependents, recovery_restart, recovery_non_crash,
triggers), its stored status, its generation and its pending events (WinSimState.oob_view builds it).

Pure: imports nothing outside gavel.bench.winsim, and no MCP.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from gavel.bench.winsim.wam_text import js_round

PROBES = ("svc_state", "svc_config", "svc_dependents", "svc_recovery", "svc_triggers")


class ProbeNotFound(LookupError):
    """No such service, or a wildcard name (the probes take exact names only)."""

    def __init__(self, name: str) -> None:
        super().__init__(name)
        self.name = name


def settle(statuses: Mapping[str, str], generation: Mapping[str, int], events: list[dict], seq: int,
           recovery: Mapping[str, float | None], now: float) -> tuple[list[dict], list[dict], int]:
    """Apply the crashes, recovery restarts and late commits due at `now`, in (due, seq) order. Services are keyed
    by canonical name. Returns (moves, the events still pending, the next seq); each move is {t, service, from, to,
    cause}. An event of an older generation is dropped (something started or stopped the service since). A crash of
    a service with recovery_restart schedules its recovery restart. Pure: the arguments are not changed."""
    status = dict(statuses)
    pending = list(events)
    moves: list[dict] = []

    def move(ev: dict, to: str, cause: str) -> None:
        moves.append({"t": ev["due"], "service": ev["service"], "from": status[ev["service"]], "to": to,
                      "cause": cause})
        status[ev["service"]] = to

    while True:
        due = sorted((e for e in pending if e["due"] <= now), key=lambda e: (e["due"], e["seq"]))
        if not due:
            return moves, pending, seq
        ev = due[0]
        pending.remove(ev)
        name = ev["service"]
        if ev["generation"] != generation[name]:
            continue
        if ev["kind"] == "crash" and status[name] == "Running":
            move(ev, "Stopped", "crash")
            if recovery.get(name) is not None:
                seq += 1
                pending.append({"due": ev["due"] + recovery[name], "seq": seq, "kind": "recovery", "service": name,
                                "generation": ev["generation"], "to": ""})
        elif ev["kind"] == "commit":
            move(ev, ev["to"], "late_commit")
        elif ev["kind"] == "recovery" and status[name] == "Stopped":
            move(ev, "Running", "recovery")  # fidelity: unconfirmed (M4 traces): a recovered service never re-crashes


def status_at(service: dict, now: float) -> str:
    """The status `service` (a state view's service) has at simulated time `now`: its stored status with its
    pending events due by then applied, by the same rule WinSim's advance uses (settle)."""
    name = service["name"]
    pending = service["pending"]
    moves, _, _ = settle({name: service["status"]}, {name: service["generation"]}, pending,
                         max((e["seq"] for e in pending), default=0), {name: service["recovery_restart"]}, now)
    return moves[-1]["to"] if moves else service["status"]


def _target(state: dict, name: str) -> dict:
    if "*" in name or "?" in name:
        raise ProbeNotFound(name)
    svc = state["services"].get(name.lower())
    if svc is None:
        raise ProbeNotFound(name)
    return svc


def probe(state: dict, name: str, args: Mapping[str, str], *, now: float,
          read: Callable[[str], str] | None = None) -> Any:
    """Probe `name` (one of PROBES) for args["name"] over a state view at simulated time `now`. ProbeNotFound for a
    wildcard or an unknown service; ValueError for an unknown probe. `read(service)` is how a status is read: by
    default status_at; WinSim's own handlers pass WinSimState.read_status, whose masked reads (the delayed fault)
    live only in the running process and are never in a state file."""
    services = state["services"]

    def status(n: str) -> str:
        return read(n) if read is not None else status_at(services[n.lower()], now)

    if name not in PROBES:
        raise ValueError(f"unknown probe {name!r}; expected one of {list(PROBES)}")
    s = _target(state, args["name"])
    if name == "svc_state":
        return {"name": s["name"], "status": status(s["name"])}
    if name == "svc_config":
        return {
            "name": s["name"],
            "display_name": s["display_name"],
            "start_mode": s["start_mode"],
            "delayed_auto": s["delayed_auto"],
            "start_name": "LocalSystem",
            "path_name": None,
            # What services_start's scope, effects and inverse expand (B7). fidelity: M4 probe reads (Get-Service X).ServicesDependedOn
            "depends_on": [services[d.lower()]["name"] for d in s["depends_on"]],  # canonical case, as the loader matches
        }
    if name == "svc_dependents":
        # fidelity: differs from the real probe: .NET DependentServices (EnumDependentServices) is transitive,
        # direct and indirect dependents; this is the direct dependents only
        return [{"name": d, "status": status(d)} for d in s["dependents"]]
    if name == "svc_recovery":
        r = s["recovery_restart"]
        actions = [] if r is None else [{"type": "restart", "delay_ms": js_round(r * 1000)}]
        return {"actions": actions, "reset_s": 86400, "non_crash_failures": s["recovery_non_crash"]}
    return [{"type": t["type"], "action": t["action"], "subtype": t["subtype"]} for t in s["triggers"]]
