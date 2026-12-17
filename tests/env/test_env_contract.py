"""The EnvController contract (M4b-1 Task 12; D20, D21, F28, P13), parametrized over its backends.

M4b-1 has one backend, `winsim`: WinSimEnv over WinSim's state file, its server launched as
`python -m gavel.bench.winsim --state-file` (time scale 0) by a real Pipeline on env.server_specs(). M4b-2 adds
`hyperv` (HyperVEnv) to BACKENDS. Nothing here runs PowerShell, SSH, Hyper-V or an elevated command, and nothing
touches this machine's services: WinSim only, over the packaged scenario.
"""

from __future__ import annotations

import ast
import json
import socket
import subprocess
import sys
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import replace
from pathlib import Path

import anyio
import pytest
from conftest import FakeAdapter, ScriptedApprovalPort
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.faults import FaultSpec
from gavel.bench.winsim.server import build_server, init_options
from gavel.bench.winsim.state import load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.ledger import LedgerEntry, intent_key
from gavel.core.ledger_store import LedgerStore
from gavel.core.owner_lock import OwnerLock
from gavel.core.ulid import new_ulid
from gavel.env import EnvError, EnvReady, check_ready
from gavel.env.stub import CHECKPOINT, WinSimEnv
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.tools import local_registry
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec, machine_id, server_fp, winsim_spec
from gavel.tools.wam import WAM_PIN

ROOT = Path(__file__).resolve().parents[2]
BACKENDS = ["winsim"]  # M4b-2 adds "hyperv" (R1, R5)
WAM = "windows-admin-mcp"
STOP_ARGS = {"name": "Spooler", "force": True}
APPROVE = ApprovalDecision("approve", "human:env-test")
PROFILE = load_profile("test-frontier")
SEED = 7


@pytest.fixture(params=BACKENDS)
def backend(request) -> str:
    return request.param


def _env(backend: str, tmp_path: Path, *, store: LedgerStore | None = None,
         wall: Callable[[], float] | None = None) -> WinSimEnv:
    assert backend == "winsim"
    kw = {} if wall is None else {"wall": wall}
    return WinSimEnv(WINSIM_SCENARIO, SEED, tmp_path / "state.json", store=store, time_scale=0, **kw)


class Run:
    """One live run on env.server_specs(): the required bundle, every card approved, its owner lock held."""

    def __init__(self, tmp_path: Path, specs: list[ServerSpec], store: LedgerStore | None = None) -> None:
        self.registry = local_registry(specs)
        run_id = new_ulid()
        run_dir = tmp_path / "runs" / run_id
        self.owner = OwnerLock(run_dir).acquire()
        self.log = EventLog.create(run_dir, run_id)
        executor = InProcessChangeExecutor(self.registry, servers=specs, store=store)
        self.pipeline = Pipeline(
            required_interceptors(self.registry, Budgets(tokens=10**9), BudgetState(), executor), self.log,
            Principal(user="user:env", host=socket.gethostname(), session_id=run_id, elevation="standard"),
            ScriptedApprovalPort([APPROVE] * 20), registry=self.registry, servers=specs, executor=executor,
            adapter=FakeAdapter(PROFILE, []),
        )

    async def start(self) -> Run:
        await self.pipeline.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": self.pipeline.fingerprint()}}})
        await self.pipeline.agent_startup()
        return self

    async def stop_spooler(self) -> None:
        await self.pipeline.tool_batch([ToolCallReq(id="c1", name="services_stop", args=dict(STOP_ARGS))],
                                       step_id="step-1")

    async def close(self) -> None:
        try:
            await self.pipeline.aclose()
            self.log.close()
        finally:
            self.owner.release()


async def _stopped_through_a_pipeline(env: WinSimEnv, tmp_path: Path) -> Run:
    r = await Run(tmp_path, env.server_specs()).start()
    try:
        await r.stop_spooler()
    finally:
        await r.close()
    return r


async def test_revert_restores_clean_state(backend, tmp_path):
    env = _env(backend, tmp_path)
    await env.revert(CHECKPOINT)
    await env.start()
    check_ready(await env.wait_ready(60))
    r = await _stopped_through_a_pipeline(env, tmp_path)
    (done,) = [e.payload for e in r.log.events if e.kind == kinds.VERIFICATION_COMPLETED]
    assert done["outcome"] == "verified"
    assert (await env.oob_probe("svc_state", {"name": "Spooler"}))["status"] == "Stopped"
    await env.revert(CHECKPOINT)
    assert (await env.oob_probe("svc_state", {"name": "Spooler"}))["status"] == "Running"
    with pytest.raises(EnvError) as e:
        await env.revert("no-such-checkpoint")
    assert e.value.code == "unknown_checkpoint"


async def test_oob_agrees_with_executor(backend, tmp_path):
    """The final scope statuses read out of band equal what the verification observed (its last settle read)."""
    env = _env(backend, tmp_path)
    await env.revert(CHECKPOINT)
    r = await _stopped_through_a_pipeline(env, tmp_path)
    observed = [e.payload["observed"] for e in r.log.events if e.kind == kinds.SETTLE_POLLED][-1]
    assert sorted(observed) == ["service:Fax", "service:PrintNotify", "service:Spooler"]
    for res, obs in observed.items():
        name = res.removeprefix("service:")
        oob = {**await env.oob_probe("svc_state", {"name": name}), **await env.oob_probe("svc_config", {"name": name}),
               "dependents": await env.oob_probe("svc_dependents", {"name": name})}
        assert obs["status"] == oob["status"] == "Stopped"
        assert {k: oob[k] for k in obs} == obs, res  # every field the verification read, out of band the same


class _RateOne(ManualClock):
    """A ManualClock its state file records as moving with wall time (RealClock's rate), for P13's conversion."""

    rate = 1.0


@asynccontextmanager
async def _connect(server):
    async with create_client_server_memory_streams() as (client, srv), anyio.create_task_group() as tg:
        tg.start_soon(lambda: server.run(srv[0], srv[1], init_options(server)))
        async with ClientSession(client[0], client[1]) as s:
            await s.initialize()
            yield s
        tg.cancel_scope.cancel()


async def _winsim_reports(state_file: Path, wall: float, probe: str, name: str) -> object:
    """What WinSim itself reports for `probe` at wall time `wall`: a WinSim restarted on the state file then (its
    clock primed by P13's rule, its pending state advanced as each call begins)."""
    sc = load_scenario(WINSIM_SCENARIO, clock=ManualClock(), seed=SEED)
    sc.state.load_state(state_file, wall=lambda: wall)
    async with _connect(build_server(sc)) as s:
        res = await s.call_tool(f"sim_probe_{probe}", {"name": name})
    assert not res.is_error
    return json.loads(res.content[0].text)


async def _stop_under(fault: str, state_file: Path, saved_wall: float) -> None:
    """In WinSim at sim 100: services_stop Spooler (forced) under `fault`, then its state saved at `saved_wall`."""
    clock = _RateOne(100.0)
    sc = load_scenario(WINSIM_SCENARIO, clock=clock, seed=SEED)
    server = build_server(sc, require_confirmation=False, fault=FaultSpec(fault))
    async with _connect(server) as s:
        with anyio.move_on_after(0.5):  # a late commit never answers (the call hangs past every Gavel deadline)
            await s.call_tool("services_stop", dict(STOP_ARGS))
    sc.state.save_state(state_file, wall=lambda: saved_wall)


async def test_oob_sees_settled_pending_state(backend, tmp_path):
    """F28, P13: Spooler stopped under a fault that leaves it pending with a deadline (late_commit: its commit due at
    sim 250), saved at wall 5000 and sim 100 by a clock of rate 1. Out of band at wall 5100 (sim 200) it is
    StopPending; at wall 5151 (sim 251, past the deadline) Stopped, never a stale StopPending: the values WinSim
    itself reports at those times. (The brief names the delayed fault, but that one has no deadline: see below.)"""
    state_file = tmp_path / "state.json"
    await _stop_under("late_commit", state_file, 5000.0)
    doc = json.loads(state_file.read_text(encoding="utf-8"))
    assert {r["name"]: r["status"] for r in doc["services"]}["Spooler"] == "StopPending"  # stored stale
    for wall, want in ((5100.0, "StopPending"), (5149.0, "StopPending"), (5151.0, "Stopped"), (15000.0, "Stopped")):
        env = _env(backend, tmp_path, wall=lambda w=wall: w)
        for probe in ("svc_state", "svc_dependents"):
            assert await env.oob_probe(probe, {"name": "Spooler"}) == await _winsim_reports(state_file, wall, probe,
                                                                                            "Spooler")
        assert (await env.oob_probe("svc_state", {"name": "Spooler"}))["status"] == want
        assert [d["status"] for d in await env.oob_probe("svc_dependents", {"name": "Spooler"})] == [want, want]
    # The delayed fault masks a few reads inside the running WinSim only; a state file holds the truth, so the
    # out-of-band read (like a WinSim restarted on the file) reports Stopped at once.
    await _stop_under("delayed", state_file, 5000.0)
    env = _env(backend, tmp_path, wall=lambda: 5000.0)
    assert (await env.oob_probe("svc_state", {"name": "Spooler"}))["status"] == "Stopped"
    assert await _winsim_reports(state_file, 5000.0, "svc_state", "Spooler") == {"name": "Spooler", "status": "Stopped"}


async def test_oob_probes_match_winsim(backend, tmp_path):
    """Every service probe, out of band, equals WinSim's own answer over the same state; unknown and wildcard
    names are refused as WinSim refuses them."""
    env = _env(backend, tmp_path, wall=lambda: 5000.0)
    await env.revert(CHECKPOINT)
    for probe in ("svc_state", "svc_config", "svc_dependents", "svc_recovery", "svc_triggers"):
        for name in ("Spooler", "w32time", "GavelTestSvc"):
            assert await env.oob_probe(probe, {"name": name}) == await _winsim_reports(
                tmp_path / "state.json", 5000.0, probe, name)
        for bad in ("NoSuchSvc", "Sp*"):
            with pytest.raises(EnvError) as e:
                await env.oob_probe(probe, {"name": bad})
            assert e.value.code == "not_found"
    with pytest.raises(EnvError) as e:
        await env.oob_probe("svc_nope", {"name": "Spooler"})
    assert e.value.code == "unknown_probe"


async def test_revert_refused_while_server_runs(backend, tmp_path):
    """F28: while a Pipeline holds the WinSim server open (its state-file lock held), revert refuses servers_open
    and leaves the state file untouched; once the Pipeline closes, revert goes ahead."""
    env = _env(backend, tmp_path)
    await env.revert(CHECKPOINT)
    r = await Run(tmp_path, env.server_specs()).start()
    try:
        await r.stop_spooler()
        before = (tmp_path / "state.json").read_bytes()
        with pytest.raises(EnvError) as e:
            await env.revert(CHECKPOINT)
        assert e.value.code == "servers_open"
        assert (tmp_path / "state.json").read_bytes() == before
    finally:
        await r.close()
    await env.revert(CHECKPOINT)
    assert (await env.oob_probe("svc_state", {"name": "Spooler"}))["status"] == "Running"


def _seed(store: LedgerStore, runs: Path, run_id: str, spec: ServerSpec, name: str = "Spooler",
          state: str = "dispatched") -> str:
    """What a run on `spec` leaves in the store: its fingerprint and its machine id, as the executor upserts them."""
    args = {**STOP_ARGS, "name": name}
    key = intent_key(run_id, "services_stop", args, f"appr-{run_id}-{name}")
    store.upsert(LedgerEntry(key, "c1", WAM, "services_stop", sha256_hex(args), name, state),
                 run_id=run_id, run_dir=runs / run_id, step_id="step-1", args=args, server_fp=server_fp(spec),
                 manifest_hash=local_registry().manifest((WAM, "services_stop")).hash(), snapshot_ref=None,
                 machine_id=machine_id(spec))
    return key


async def test_revert_invalidates_store_entries(backend, tmp_path):
    """D19: an open entry on this environment's server fingerprint becomes unknown, failure_phase env_reverted; an
    entry on another fingerprint is untouched; a refused revert invalidates nothing."""
    runs = tmp_path / "runs"
    store = LedgerStore(runs / "ledger.sqlite")
    env = _env(backend, tmp_path, store=store)
    mine = _seed(store, runs, "RUN0", env.server_specs()[0])
    pending = _seed(store, runs, "RUN0", env.server_specs()[0], name="Dhcp", state="wam_pending")
    other_env = WinSimEnv(WINSIM_SCENARIO, SEED, tmp_path / "other.json", time_scale=0)
    other = _seed(store, runs, "RUN0", other_env.server_specs()[0], name="Fax")
    r = await Run(tmp_path, env.server_specs()).start()  # no store: this run inherits nothing
    try:
        with pytest.raises(EnvError):
            await env.revert(CHECKPOINT)
        assert store.get(mine).state == "dispatched" and store.get(mine).failure_phase is None
    finally:
        await r.close()
    await env.revert(CHECKPOINT)
    for key in (mine, pending):
        row = store.get(key)
        assert (row.state, row.failure_phase, row.closed_by) == ("unknown", "env_reverted", None)
    assert (store.get(other).state, store.get(other).failure_phase) == ("dispatched", None)


async def test_revert_invalidates_by_machine_not_fingerprint(backend, tmp_path):
    """Final review I3: an entry a run with other launch facts (a fault, another seed) left on the same state file
    is on the same machine, so the revert invalidates it too; an entry on another state file is untouched."""
    runs = tmp_path / "runs"
    store = LedgerStore(runs / "ledger.sqlite")
    env = _env(backend, tmp_path, store=store)
    faulted = winsim_spec(WINSIM_SCENARIO, SEED + 1, 0, fault="late_commit", state_file=env.state_file)
    assert server_fp(faulted) != server_fp(env.server_specs()[0])
    key = _seed(store, runs, "RUN0", faulted)
    elsewhere = _seed(store, runs, "RUN0", winsim_spec(WINSIM_SCENARIO, SEED, 0, state_file=tmp_path / "o.json"),
                      name="Fax")
    await env.revert(CHECKPOINT)
    assert (store.get(key).state, store.get(key).failure_phase) == ("unknown", "env_reverted")
    assert (store.get(elsewhere).state, store.get(elsewhere).failure_phase) == ("dispatched", None)


async def test_revert_write_failure_is_distinct_and_invalidates_nothing(backend, tmp_path, monkeypatch):
    """Final review I3: a write that fails is EnvError write_failed (not servers_open), and nothing is invalidated."""
    runs = tmp_path / "runs"
    store = LedgerStore(runs / "ledger.sqlite")
    env = _env(backend, tmp_path, store=store)
    key = _seed(store, runs, "RUN0", env.server_specs()[0])

    def fail(*a, **kw):
        raise OSError("disk full")

    from gavel.bench.winsim.state import WinSimState

    monkeypatch.setattr(WinSimState, "save_state", fail)
    with pytest.raises(EnvError) as e:
        await env.revert(CHECKPOINT)
    assert e.value.code == "write_failed"
    assert (store.get(key).state, store.get(key).failure_phase) == ("dispatched", None)


async def test_collect_logs(backend, tmp_path):
    env = _env(backend, tmp_path)
    await env.revert(CHECKPOINT)
    dest = tmp_path / "logs"
    got = await env.collect_logs(dest)
    assert got and all(p.is_file() and p.resolve().is_relative_to(dest.resolve()) for p in got)
    assert (dest / "state.json").read_bytes() == (tmp_path / "state.json").read_bytes()
    empty = _env(backend, tmp_path / "fresh")
    assert await empty.collect_logs(tmp_path / "logs2") == []  # nothing written yet: nothing to collect


READY = EnvReady(os_build="26100", ps_version="5.1.26100.1", pwsh_version="7.5.2", elevated=True,
                 wam_dist_sha256=WAM_PIN.dist_sha256, ssh_ok=True)
NOT_ELEVATED = replace(READY, elevated=False)
BAD_PIN = replace(READY, wam_dist_sha256="0" * 64)
PWSH_74 = replace(READY, pwsh_version="7.4.6")
NO_SSH = replace(READY, ssh_ok=False)


@pytest.mark.parametrize("ready,err", [(NOT_ELEVATED, "guest_not_elevated"), (BAD_PIN, "wam_pin_mismatch"),
                                       (PWSH_74, "pwsh_too_old"), (NO_SSH, "ssh_unreachable")])
def test_check_ready_refusals(ready, err):
    with pytest.raises(EnvError) as e:
        check_ready(ready)
    assert e.value.code == err


@pytest.mark.parametrize("pwsh", ["7.5", "7.5.0", "7.10.1", "8.0.0"])
def test_check_ready_accepts(pwsh):
    assert check_ready(replace(READY, pwsh_version=pwsh)) == replace(READY, pwsh_version=pwsh)


@pytest.mark.parametrize("ready", [replace(READY, pwsh_version=v) for v in ("", "seven", "7", "6.2.7", "7.x")]
                         + [replace(READY, elevated=1), replace(READY, ssh_ok="yes")])  # type: ignore[arg-type]
def test_check_ready_fails_closed(ready):
    with pytest.raises(EnvError):
        check_ready(ready)


async def test_winsim_ready_passes_check(backend, tmp_path):
    ready = check_ready(await _env(backend, tmp_path).wait_ready(60))
    assert (ready.os_build, ready.elevated) == ("winsim", True)


def _imports(path: Path) -> list[str]:
    out = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module:
            out.append(node.module)
    return out


def test_oob_probe_uses_no_dispatcher():
    """gavel/env and WinSim's oob.py import no gavel.mcp, no gavel.intercept and no MCP SDK (directly), and
    importing gavel.env pulls in no gavel.mcp (gavel.mcp.* included), no MCP SDK and no pipeline or batch module at
    all: out of band means no dispatcher."""
    files = sorted((ROOT / "gavel" / "env").glob("*.py")) + [ROOT / "gavel" / "bench" / "winsim" / "oob.py"]
    assert len(files) >= 3
    banned = ("gavel.mcp", "gavel.intercept", "mcp", "mcp_types")
    bad = [f"{p.name}: {m}" for p in files for m in _imports(p) if any(m == b or m.startswith(b + ".") for b in banned)]
    assert bad == []
    code = ("import sys, gavel.env, gavel.env.stub; "
            "print(sorted(m for m in sys.modules if m.split('.')[0] in ('mcp', 'mcp_types') "
            "or m == 'gavel.mcp' or m.startswith('gavel.mcp.') "
            "or m in ('gavel.intercept.pipeline', 'gavel.intercept.batch')))")
    out = subprocess.run([sys.executable, "-c", code], check=False, capture_output=True, text=True, timeout=120, cwd=ROOT)
    assert out.returncode == 0, out.stderr
    assert out.stdout.strip() == "[]"
