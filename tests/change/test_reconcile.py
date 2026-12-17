"""Crash inheritance and re-reconcile (M4b-1 Task 11; D18, D19, F3, P18).

In-process WinSim on a ManualClock shared with the executor, under the required bundle and a ScriptedApprovalPort
that approves every card. Each run's executor has the persisted ledger at <runs>/ledger.sqlite, and its WinSim spec
carries the launch facts of `winsim_spec(<scenario>, 7, state_file=<file>)`, so its server fingerprint (D18) is that
of a WinSim on that scenario and state file. A dead run's entries are seeded straight into the store (what a crashed
run leaves), or left by an earlier in-process run that took no owner lock (a dead owner). The killed-process
harness is tests/crash/.
"""

from __future__ import annotations

import random
import threading
from dataclasses import dataclass
from pathlib import Path

import pytest
from conftest import FakeAdapter, ScriptedApprovalPort

from gavel.approval.port import ApprovalDecision
from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.faults import FaultSpec
from gavel.bench.winsim.server import build_server
from gavel.bench.winsim.state import Scenario, load_scenario
from gavel.change.executor import InProcessChangeExecutor
from gavel.change.replay import ReplayChangeExecutor
from gavel.change.types import ExecutorPorts
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.ledger import LedgerEntry, intent_key
from gavel.core.ledger_store import LedgerStore
from gavel.core.owner_lock import OwnerLock
from gavel.core.ulid import new_ulid
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Principal, ReplayDivergence
from gavel.intercept.pipeline import Pipeline
from gavel.models.base import ToolCallReq
from gavel.models.profiles import load_profile
from gavel.replay.exact import ReplayApprovalPort, compare_events
from gavel.replay.recorded import recorded_token_clocks
from gavel.tools import local_registry
from gavel.tools.servers import WINSIM_SCENARIO, ServerSpec, machine_id, server_fp, winsim_spec

WAM = "windows-admin-mcp"
STOP = "services_stop"
STOP_ARGS = {"name": "Spooler", "force": True}
PRINCIPAL = Principal(user="tester", host="h", elevation="standard", session_id="s")
APPROVE = ApprovalDecision("approve", "human:p")
PROFILE = load_profile("test-frontier")


def _spec(server: object, scenario: Path = WINSIM_SCENARIO, state_file: Path | None = None,
          impl: str = "winsim") -> ServerSpec:
    launch = winsim_spec(scenario, 7, state_file=state_file).launch
    return ServerSpec(name=WAM, impl=impl, executable="", argv=(), package="gavel.bench.winsim", commit=None,
                      launch=launch, call_timeout_s=0.5, inproc=server)


class Run:
    """One live run: a Pipeline (required bundle) over an in-process WinSim on `scenario`, its executor on the
    scenario's ManualClock with the store at <runs>/ledger.sqlite, its log at <runs>/<run_id>."""

    def __init__(self, runs: Path, machine: Machine, *, state_file: Path, scenario_file: Path = WINSIM_SCENARIO,
                 fault: str | None = None, impl: str = "winsim") -> None:
        self.scenario = machine.scenario
        server = build_server(machine.scenario, fault=FaultSpec(fault) if fault else None)
        self.spec = _spec(server, scenario_file, state_file, impl)
        self.registry = local_registry([self.spec])
        self.run_id = new_ulid()
        self.owner = OwnerLock(runs / self.run_id).acquire()  # a live run owns its run dir (fix round 1)
        self.log = EventLog.create(runs / self.run_id, self.run_id)
        self.store = LedgerStore(runs / "ledger.sqlite")
        self.executor = InProcessChangeExecutor(self.registry, clock=machine.clock, servers=[self.spec],
                                                store=self.store)
        self.budgets, self.state = Budgets(tokens=10**9), BudgetState()
        self.approvals = ScriptedApprovalPort([APPROVE] * 20)
        self.pipeline = Pipeline(
            required_interceptors(self.registry, self.budgets, self.state, self.executor), self.log, PRINCIPAL,
            self.approvals, registry=self.registry, servers=[self.spec], executor=self.executor,
            adapter=FakeAdapter(PROFILE, []),
        )

    async def start(self) -> Run:
        await self.pipeline.append(kinds.RUN_STARTED, {"fingerprint": {"config": {"port": self.pipeline.fingerprint()}}})
        await self.pipeline.agent_startup()
        return self

    async def batch(self, *reqs: tuple[str, dict], step: str) -> list:
        calls = [ToolCallReq(id=f"c{n + 1}", name=name, args=dict(args)) for n, (name, args) in enumerate(reqs)]
        return await self.pipeline.tool_batch(calls, step_id=step)

    def events(self, kind: str) -> list:
        return [e for e in self.log.events if e.kind == kind]

    def inherited(self) -> list[dict]:
        return [e.payload for e in self.events(kinds.LEDGER_OPENED) if "inherited_from" in e.payload]

    def post_cards(self) -> list[dict]:
        return [e.payload for e in self.events(kinds.APPROVAL_REQUESTED) if e.payload.get("kind") == "post_execution"]

    async def close(self) -> None:
        try:
            await self.pipeline.aclose()
            self.log.close()
        finally:
            self.owner.release()  # from here the run is a dead owner


@dataclass
class Machine:
    """One simulated machine: a WinSim scenario on its ManualClock, shared by the runs that use it."""

    scenario: Scenario
    clock: ManualClock


def _scenario() -> Machine:
    clock = ManualClock()
    return Machine(load_scenario(WINSIM_SCENARIO, clock=clock, seed=7), clock)


def _seed(store: LedgerStore, runs: Path, run_id: str, *, state: str, name: str = "Spooler", fp: str,
          manifest_hash: str | None = None, call_id: str = "c1", phase: str | None = None,
          args_hash: str | None = None, tool: str = STOP, machine: str | None = None) -> str:
    """What a crashed run leaves in the store: one open services_stop entry."""
    args = {**STOP_ARGS, "name": name}
    key = intent_key(run_id, tool, args, f"appr-{run_id}-{name}")
    if manifest_hash is None:
        manifest_hash = local_registry().manifest((WAM, STOP)).hash()
    store.upsert(LedgerEntry(key, call_id, WAM, tool, args_hash or sha256_hex(args), name, state,  # type: ignore[arg-type]
                             phase),
                 run_id=run_id, run_dir=runs / run_id, step_id="step-1", args=args, server_fp=fp,
                 manifest_hash=manifest_hash, snapshot_ref=None, machine_id=machine)
    return key


def _mid(state_file: Path) -> str:
    """The machine id of a WinSim on `state_file` (what an environment revert invalidates by, final review I3)."""
    mid = machine_id(_spec(None, WINSIM_SCENARIO, state_file))
    assert mid is not None
    return mid


def _fp(state_file: Path, scenario_file: Path = WINSIM_SCENARIO) -> str:
    return server_fp(_spec(None, scenario_file, state_file))


def _ports(append, run_id: str, tmp_path: Path) -> ExecutorPorts:
    """Ports for an executor tested on its own: nothing it reads or writes reaches a server."""
    return ExecutorPorts(read=None, act=None, append=append, put_blob=lambda o: "b",  # type: ignore[arg-type]
                         put_bytes=lambda b: "b", origin_run_id=run_id, run_dir=tmp_path / run_id)


async def _replay_equal(live: Run, tmp_path: Path) -> None:
    """Exact replay of a live Run: it opens no store and takes the inherited entries from the recording."""
    recorded = live.log.events
    registry = local_registry([live.spec])
    executor = ReplayChangeExecutor(registry, recorded, servers=[live.spec], recorded_blobs=live.log.blobs)
    approvals = ReplayApprovalPort(recorded)
    mint, check = recorded_token_clocks(recorded)
    log = EventLog.create(tmp_path / "replay")
    budgets, state = Budgets(tokens=10**9), BudgetState()
    p = Pipeline(
        required_interceptors(registry, budgets, state, executor), log, PRINCIPAL, approvals, "replay", clock=mint,
        dispatch_clock=check, registry=registry, servers=[live.spec], recorded=recorded, recorded_blobs=live.log.blobs,
        origin_run_id=live.log.run_id, executor=executor, id_source=approvals.next_id,
    )
    await p.append(kinds.RUN_STARTED, recorded[0].payload)
    await p.agent_startup()
    await p.aclose()
    log.close()
    assert p.replay_divergence is None, p.replay_divergence
    n = len(log.events)
    report = compare_events(recorded[:n], log.events)
    assert report.equal, report.first_diff
    assert [e.payload for e in log.events if e.kind == kinds.LEDGER_OPENED] == live.inherited()


# --- re-reconcile in a later batch -----------------------------------------------------------------------------


async def test_unknown_reconciled_in_later_batch(tmp_path):
    """late_commit: the stop is still moving at the settle deadline, so step 1 leaves the entry unknown (and
    escalates); past the commit, step 2's batch start reads it once more and closes it verified (late)."""
    sc = _scenario()
    r = await Run(tmp_path, sc, state_file=tmp_path / "x.json", fault="late_commit").start()
    try:
        (res,) = await r.batch((STOP, STOP_ARGS), step="step-1")
        assert res.verification == "unknown" and res.response == "ledger_escalate"
        (opened,) = r.events(kinds.LEDGER_OPENED)
        key = opened.payload["intent_key"]
        assert r.executor.ledger.entry(key).state == "unknown"
        sc.clock.advance(200.0)  # past the late commit (150 s after the confirm)
        await r.batch(("services_get", {"name": "Spooler"}), step="step-2")
        entry = r.executor.ledger.entry(key)
        assert (entry.state, entry.late) == ("verified", True)
        rec = r.events(kinds.LEDGER_RECONCILED)[-1]
        assert rec.payload["outcome"] == "verified" and rec.payload["late"] is True
        polls = [e for e in r.events(kinds.SETTLE_POLLED) if e.payload.get("reconcile")]
        assert [(e.step_id, e.payload["attempt"]) for e in polls] == [("step-2", 1)]  # one read
        assert polls[0].seq < rec.seq < r.events(kinds.TOOL_DISPATCHED)[-1].seq  # before the batch's own call
        # The store follows the ledger: closed verified, nothing left to inherit.
        assert r.store.get(key).state == "verified"
    finally:
        await r.close()


# --- inheritance (D19, F3) --------------------------------------------------------------------------------------


async def test_identical_intent_denied_across_runs(tmp_path):
    """Run 1 leaves services_stop Spooler unknown (late_commit) and dies. Run 2, on the same machine and server
    fingerprint, inherits it (still unknown: escalated) and LedgerGate denies the identical services_stop."""
    sc, sf = _scenario(), tmp_path / "x.json"
    r1 = await Run(tmp_path, sc, state_file=sf, fault="late_commit").start()
    (res,) = await r1.batch((STOP, STOP_ARGS), step="step-1")
    assert res.verification == "unknown"
    key = r1.events(kinds.LEDGER_OPENED)[0].payload["intent_key"]
    await r1.close()  # it took no owner lock: a dead owner
    r2 = await Run(tmp_path, sc, state_file=sf).start()
    try:
        (opened,) = r2.inherited()
        assert opened["inherited_from"] == {"run_id": r1.run_id, "intent_key": key}
        assert opened["state"] == "unknown" and r2.executor.ledger.entry(key).state == "unknown"
        assert r2.post_cards()[0]["response"] == "escalate"  # the inherited unknown escalates (approved: go on)
        (denied,) = await r2.batch((STOP, STOP_ARGS), step="step-1")
        assert denied.origin == "harness" and "has not been confirmed" in denied.text
        deny = [e.payload for e in r2.events(kinds.DECISION_MADE) if e.payload.get("reason") == "unknown_outcome_open"]
        assert deny and deny[0]["interceptor"].startswith("ledger")
        assert not [e for e in r2.events(kinds.TOOL_DISPATCHED) if e.payload.get("purpose") == "model_call"]
        assert r2.store.get(key).run_id == r2.run_id  # this run owns it now
    finally:
        await r2.close()


async def test_winsim_entry_not_inherited_by_other_fingerprint(tmp_path):
    """F3: an entry opened on WinSim (scenario A, state file X) is not inherited by a run on scenario B, on another
    state file, or on impl wam; a run on A and X inherits it."""
    store = LedgerStore(tmp_path / "ledger.sqlite")
    x = tmp_path / "x.json"
    key = _seed(store, tmp_path, "RUN0", state="wam_pending", fp=_fp(x))
    scenario_b = tmp_path / "b.yaml"
    scenario_b.write_bytes(WINSIM_SCENARIO.read_bytes() + b"\n# scenario B\n")
    for kw in ({"scenario_file": scenario_b, "state_file": x}, {"state_file": tmp_path / "y.json"},
               {"state_file": x, "impl": "wam"}):
        other = _spec(None, kw.get("scenario_file", WINSIM_SCENARIO), kw["state_file"], kw.get("impl", "winsim"))
        executor = InProcessChangeExecutor(local_registry(), servers=[other], store=store)
        events: list = []

        async def append(kind: str, payload: dict, _events: list = events, **_: object) -> None:
            _events.append((kind, payload))

        with OwnerLock(tmp_path / "RUNX"):
            executor.bind(_ports(append, "RUNX", tmp_path))
            await executor.inherit()
        assert events == [] and len(executor.ledger) == 0, kw
    assert store.get(key).state == "wam_pending" and store.get(key).run_id == "RUN0"
    r = await Run(tmp_path, _scenario(), state_file=x).start()
    try:
        (opened,) = r.inherited()
        assert opened["intent_key"] == key and r.executor.ledger.entry(key).state == "expired"
    finally:
        await r.close()


async def test_live_owner_not_inherited(tmp_path):
    """F3: the first run's OwnerLock is still held (by a thread of this process): its open entry is neither adopted
    nor expired."""
    x = tmp_path / "x.json"
    store = LedgerStore(tmp_path / "ledger.sqlite")
    key = _seed(store, tmp_path, "RUN0", state="wam_pending", fp=_fp(x))
    taken, done = threading.Event(), threading.Event()

    def owner() -> None:
        with OwnerLock(tmp_path / "RUN0"):
            taken.set()
            done.wait(60)

    t = threading.Thread(target=owner)
    t.start()
    try:
        assert taken.wait(60)
        r = await Run(tmp_path, _scenario(), state_file=x).start()
        try:
            assert r.inherited() == [] and len(r.executor.ledger) == 0
        finally:
            await r.close()
        row = store.get(key)
        assert (row.state, row.run_id, row.closed_by) == ("wam_pending", "RUN0", None)
    finally:
        done.set()
        t.join()
    r = await Run(tmp_path, _scenario(), state_file=x).start()  # the owner is gone now: adopted, then expired
    try:
        assert [p["intent_key"] for p in r.inherited()] == [key] and store.get(key).state == "expired"
    finally:
        await r.close()


async def test_inherited_mismatch_escalates_never_rolls_back(tmp_path):
    """F3: an inherited dispatched services_stop whose re-verify finds Spooler Running is a mismatch: the response
    is escalate (never rollback_then_escalate), no rollback ticket is minted, no rollback is dispatched. Exact
    replay takes the inherited entry from the recording."""
    x = tmp_path / "x.json"
    store = LedgerStore(tmp_path / "ledger.sqlite")
    key = _seed(store, tmp_path, "RUN0", state="dispatched", fp=_fp(x))
    r = await Run(tmp_path, _scenario(), state_file=x).start()
    try:
        (opened,) = r.inherited()
        assert opened["state"] == "dispatched" and opened["inherited_from"]["run_id"] == "RUN0"
        (rec,) = r.events(kinds.LEDGER_RECONCILED)
        assert (rec.payload["intent_key"], rec.payload["outcome"]) == (key, "mismatch")
        (card,) = r.post_cards()
        assert card["response"] == "escalate" and card["tool"] == STOP
        assert not r.events(kinds.ROLLBACK_STARTED)
        assert not [e for e in r.events(kinds.TOOL_DISPATCHED) if e.payload.get("purpose") == "rollback"]
        assert r.scenario.state.get("Spooler").status == "Running"  # nothing was sent to the machine
        assert r.pipeline.halted is None  # the human said continue
    finally:
        await r.close()
    assert store.get(key).state == "mismatch"
    await _replay_equal(r, tmp_path)


async def test_adoption_order_is_deterministic(tmp_path):
    """F3: three entries from two dead runs, inserted in shuffled order: adopted in (run_id, intent_key) order."""
    x = tmp_path / "x.json"
    store = LedgerStore(tmp_path / "ledger.sqlite")
    rows = [("RUNB", "Dhcp"), ("RUNA", "Spooler"), ("RUNB", "BITS")]
    random.Random(4).shuffle(rows)
    keys = {(run, name): _seed(store, tmp_path, run, state="wam_pending", name=name, fp=_fp(x)) for run, name in rows}
    r = await Run(tmp_path, _scenario(), state_file=x).start()
    try:
        got = [(p["inherited_from"]["run_id"], p["inherited_from"]["intent_key"]) for p in r.inherited()]
    finally:
        await r.close()
    assert got == sorted((run, k) for (run, _), k in keys.items())


async def test_env_revert_invalidates_and_closes(tmp_path):
    """F3, P18: invalidate(machine_id) marks the open entries unknown/env_reverted; the next run logs each once as
    ledger.opened{state: unknown, failure_phase: env_reverted, inherited_from} plus the inherited-unknown escalation
    (no new kind), keeps none open, and the store shows closed_by env_reverted; a third run sees none."""
    x = tmp_path / "x.json"
    store = LedgerStore(tmp_path / "ledger.sqlite")
    k1 = _seed(store, tmp_path, "RUN0", state="dispatched", fp=_fp(x), machine=_mid(x))
    k2 = _seed(store, tmp_path, "RUN0", state="wam_pending", name="Dhcp", fp=_fp(x), machine=_mid(x))
    assert store.invalidate(machine_id=_mid(x), reason="env_reverted") == 2
    r = await Run(tmp_path, _scenario(), state_file=x).start()
    try:
        opened = r.inherited()
        assert sorted(p["intent_key"] for p in opened) == sorted([k1, k2])
        assert all((p["state"], p["failure_phase"]) == ("unknown", "env_reverted") for p in opened)
        assert [c["response"] for c in r.post_cards()] == ["escalate", "escalate"]
        assert not r.events(kinds.LEDGER_RECONCILED) and not r.events(kinds.SETTLE_POLLED)  # never re-verified
        assert r.executor.ledger.report()["unknown"] == []
        assert {e.kind for e in r.log.events} <= kinds.ALL_KINDS
    finally:
        await r.close()
    assert store.get(k1).closed_by == store.get(k2).closed_by == "env_reverted"
    r3 = await Run(tmp_path, _scenario(), state_file=x).start()
    try:
        assert r3.inherited() == []
    finally:
        await r3.close()


@pytest.mark.parametrize("changed", ["manifest", "args"])
async def test_manifest_changed_entry_stays_unknown(tmp_path, changed):
    """An inherited dispatched entry recorded under another manifest (or whose stored args no longer hash to its
    args_hash) is never verified again in this run (the old verifier cannot be trusted): it closes unknown,
    escalates, and the next batch start does not read it either (fix round 1). Spooler is Running, so a re-read
    would close it mismatch and release the gates."""
    x = tmp_path / "x.json"
    store = LedgerStore(tmp_path / "ledger.sqlite")
    kw = {"manifest_hash": "0" * 64} if changed == "manifest" else {"args_hash": "1" * 64}
    key = _seed(store, tmp_path, "RUN0", state="dispatched", fp=_fp(x), **kw)
    r = await Run(tmp_path, _scenario(), state_file=x).start()
    try:
        (opened,) = r.inherited()
        assert opened["manifest_hash"] == kw.get("manifest_hash", local_registry().manifest((WAM, STOP)).hash())
        (rec,) = r.events(kinds.LEDGER_RECONCILED)
        assert (rec.payload["intent_key"], rec.payload["outcome"]) == (key, "unknown")
        assert r.post_cards()[0]["response"] == "escalate"
        await r.batch(("services_get", {"name": "Spooler"}), step="step-1")
        await r.batch(("services_get", {"name": "Spooler"}), step="step-2")
        assert not [e for e in r.events(kinds.SETTLE_POLLED) if e.payload.get("reconcile")]  # never re-read
        assert not r.events(kinds.VERIFICATION_COMPLETED)
        assert len(r.events(kinds.LEDGER_RECONCILED)) == 1 and r.executor.ledger.entry(key).state == "unknown"
        assert r.executor.ledger.report()["unknown"][0]["intent_key"] == key  # the gates still hold
    finally:
        await r.close()
    assert store.get(key).state == "unknown" and store.get(key).closed_by is None


async def test_two_runs_adopt_one_entry_exactly_once(tmp_path):
    """F3: two live runs that both found the same dead entry: the store's atomic claim lets exactly one adopt it;
    the other logs nothing about it."""
    x = tmp_path / "x.json"
    store = LedgerStore(tmp_path / "ledger.sqlite")
    key = _seed(store, tmp_path, "RUN0", state="wam_pending", fp=_fp(x))
    logs: dict[str, list] = {"RUNA": [], "RUNB": []}
    executors = {}
    with OwnerLock(tmp_path / "RUNA"), OwnerLock(tmp_path / "RUNB"):
        for run_id, run_log in logs.items():
            ex = InProcessChangeExecutor(local_registry(), servers=[_spec(None, WINSIM_SCENARIO, x)],
                                         store=LedgerStore(tmp_path / "ledger.sqlite"))

            async def append(kind: str, payload: dict, _log: list = run_log, **_: object) -> None:
                _log.append((kind, payload))

            ex.bind(_ports(append, run_id, tmp_path))
            executors[run_id] = ex
        stale = {run_id: ex._inheritable() for run_id, ex in executors.items()}  # both see it, before either adopts
        assert [[s.intent_key for s in v] for v in stale.values()] == [[key], [key]]
        for run_id, ex in executors.items():
            for s in stale[run_id]:
                await ex._adopt(s)
    assert [k for k, _ in logs["RUNA"]] == [kinds.LEDGER_OPENED, kinds.LEDGER_ADVANCED] and logs["RUNB"] == []
    assert len(executors["RUNA"].ledger) == 1 and len(executors["RUNB"].ledger) == 0
    assert (store.get(key).run_id, store.get(key).state) == ("RUNA", "expired")


def test_store_needs_the_owner_lock(tmp_path):
    """Fix round 1: an executor with a store refuses to bind unless this process holds the run dir's owner lock."""
    ex = InProcessChangeExecutor(local_registry(), store=LedgerStore(tmp_path / "ledger.sqlite"))

    async def append(kind: str, payload: dict, **_: object) -> None: ...

    with pytest.raises(ValueError, match="owner lock"):
        ex.bind(_ports(append, "RUNA", tmp_path))
    with OwnerLock(tmp_path / "RUNA"):
        ex.bind(_ports(append, "RUNA", tmp_path))


async def test_env_reverted_without_a_card_is_reported(tmp_path):
    """Minor 1: an env_reverted entry no card can show (its tool has no manifest here) is still logged, listed in
    the run's final report as env_reverted (carded false), and then closed in the store."""
    x = tmp_path / "x.json"
    store = LedgerStore(tmp_path / "ledger.sqlite")
    key = _seed(store, tmp_path, "RUN0", state="dispatched", fp=_fp(x), tool="services_frobnicate", machine=_mid(x))
    store.invalidate(machine_id=_mid(x), reason="env_reverted")
    r = await Run(tmp_path, _scenario(), state_file=x).start()
    try:
        (opened,) = r.inherited()
        assert (opened["intent_key"], opened["failure_phase"]) == (key, "env_reverted") and r.post_cards() == []
        (listed,) = r.pipeline.final_report()["ledger"]["env_reverted"]
        assert (listed["intent_key"], listed["tool"], listed["carded"]) == (key, "services_frobnicate", False)
        assert r.executor.ledger.report()["unknown"] == []
    finally:
        await r.close()
    assert store.get(key).closed_by == "env_reverted"


async def test_pre_task11_recording_diverges_rather_than_drifts(tmp_path, monkeypatch):
    """Minor 7: a recording made without the batch-start reconcile (built honestly: the same run recorded with
    reconcile_open switched off, as before Task 11) carries an unknown entry into step 2. Its exact replay asks the
    recording for the reconcile read it never made, and reports a divergence instead of drifting."""
    sc = _scenario()
    with monkeypatch.context() as m:
        async def no_reconcile(self, step_id):  # what a pre-Task-11 executor did at a batch start: nothing
            return None

        m.setattr(InProcessChangeExecutor, "reconcile_open", no_reconcile)
        live = await Run(tmp_path, sc, state_file=tmp_path / "x.json", fault="late_commit").start()
        try:
            (res,) = await live.batch((STOP, STOP_ARGS), step="step-1")
            assert res.verification == "unknown"
            sc.clock.advance(200.0)
            await live.batch(("services_get", {"name": "Spooler"}), step="step-2")
            assert not [e for e in live.events(kinds.SETTLE_POLLED) if e.payload.get("reconcile")]
        finally:
            await live.close()
    recorded = live.log.events
    registry = local_registry([live.spec])
    executor = ReplayChangeExecutor(registry, recorded, servers=[live.spec], recorded_blobs=live.log.blobs)
    approvals = ReplayApprovalPort(recorded)
    mint, check = recorded_token_clocks(recorded)
    log = EventLog.create(tmp_path / "replay")
    budgets, state = Budgets(tokens=10**9), BudgetState()
    p = Pipeline(
        required_interceptors(registry, budgets, state, executor), log, PRINCIPAL, approvals, "replay", clock=mint,
        dispatch_clock=check, registry=registry, servers=[live.spec], recorded=recorded, recorded_blobs=live.log.blobs,
        origin_run_id=live.log.run_id, executor=executor, id_source=approvals.next_id,
    )
    raised = None
    try:
        await p.append(kinds.RUN_STARTED, recorded[0].payload)
        await p.agent_startup()
        for step, req in (("step-1", (STOP, STOP_ARGS)), ("step-2", ("services_get", {"name": "Spooler"}))):
            await p.tool_batch([ToolCallReq(id="c1", name=req[0], args=dict(req[1]))], step_id=step)
    except ReplayDivergence as exc:
        raised = exc
    finally:
        await p.aclose()
        log.close()
    assert raised is not None or p.replay_divergence is not None or executor.clock.divergence is not None
    assert not compare_events(recorded, log.events).equal


# --- final review fixes ------------------------------------------------------------------------------------------


async def test_no_state_file_machine_stores_and_inherits_nothing(tmp_path):
    """Final review I1: a WinSim with no state file is a fresh machine every launch (same fingerprint each time).
    A run that leaves an unknown entry on it stores nothing, and the next identical run inherits nothing, not even
    a row some older build left in the store."""
    r = await Run(tmp_path, _scenario(), state_file=None, fault="late_commit").start()  # type: ignore[arg-type]
    try:
        (res,) = await r.batch((STOP, STOP_ARGS), step="step-1")
        assert res.verification == "unknown"
        (opened,) = r.events(kinds.LEDGER_OPENED)
        key = opened.payload["intent_key"]
        assert r.executor.ledger.entry(key).state == "unknown"
    finally:
        await r.close()
    assert r.store.get(key) is None and r.store.all_open() == []
    old = _seed(r.store, tmp_path, "RUN0", state="dispatched", fp=server_fp(_spec(None)))
    r2 = await Run(tmp_path, _scenario(), state_file=None).start()  # type: ignore[arg-type]
    try:
        assert r2.inherited() == [] and len(r2.executor.ledger) == 0
    finally:
        await r2.close()
    assert r2.store.get(old).run_id == "RUN0"


async def test_live_owner_seen_from_another_cwd_is_not_adopted(tmp_path, monkeypatch):
    """Final review I2: the first run recorded its run dir relative to its cwd; a second run started from another
    cwd while the first is alive still finds its owner lock, and adopts nothing."""
    x = tmp_path / "x.json"
    (tmp_path / "elsewhere").mkdir()
    monkeypatch.chdir(tmp_path)
    store = LedgerStore(Path("runs") / "ledger.sqlite")
    key = _seed(store, Path("runs"), "RUN0", state="wam_pending", fp=_fp(x))
    with OwnerLock(Path("runs") / "RUN0"):
        monkeypatch.chdir(tmp_path / "elsewhere")
        r = await Run(tmp_path / "runs", _scenario(), state_file=x).start()
        try:
            assert r.inherited() == [] and len(r.executor.ledger) == 0
        finally:
            await r.close()
    assert (store.get(key).run_id, store.get(key).state) == ("RUN0", "wam_pending")


async def test_claim_never_strands_the_snapshot_blob(tmp_path, monkeypatch):
    """Final review I2a: the dead run's snapshot blob is copied into the adopting run's blob store before the claim
    moves the entry's run_dir there, so a crash right after the claim still leaves the blob where the next
    inheritor looks."""
    from gavel.core.blobs import BlobStore

    x = tmp_path / "x.json"
    store = LedgerStore(tmp_path / "ledger.sqlite")
    key = _seed(store, tmp_path, "RUN0", state="dispatched", fp=_fp(x))
    ref = BlobStore(tmp_path / "RUN0" / "blobs").put(b'{"scope": {}}')
    row = store.get(key)
    store.upsert(LedgerEntry(key, row.call_id, WAM, STOP, row.args_hash, row.target, "dispatched"),  # type: ignore[arg-type]
                 run_id="RUN0", run_dir=tmp_path / "RUN0", step_id="step-1", args=row.args, server_fp=row.server_fp,
                 manifest_hash=row.manifest_hash, snapshot_ref=ref)
    real_claim = LedgerStore.claim

    def claim_then_crash(self, *a, **kw):  # the claim lands, then the process dies
        real_claim(self, *a, **kw)
        raise RuntimeError("crashed after the claim")

    monkeypatch.setattr(LedgerStore, "claim", claim_then_crash)
    new_blobs = BlobStore(tmp_path / "RUNA" / "blobs")
    ex = InProcessChangeExecutor(local_registry(), servers=[_spec(None, WINSIM_SCENARIO, x)], store=store)

    async def append(kind: str, payload: dict, **_: object) -> None: ...

    with OwnerLock(tmp_path / "RUNA"):
        ex.bind(ExecutorPorts(read=None, act=None, append=append, put_blob=lambda o: "b",  # type: ignore[arg-type]
                              put_bytes=new_blobs.put, origin_run_id="RUNA", run_dir=tmp_path / "RUNA"))
        with pytest.raises(RuntimeError, match="crashed"):
            await ex.inherit()
    moved = store.get(key)
    assert moved.run_id == "RUNA"
    assert BlobStore(store.run_dir_of(moved) / "blobs").get(ref) == b'{"scope": {}}'


async def test_reconcile_open_reads_facts_under_the_entry_step(tmp_path):
    """Final review M1: the batch-start re-read of an unknown entry looks its preview facts up under the step that
    opened it (step-1), not the current batch's step (where the same call id may be another call); its events
    still land in the current step."""
    sc = _scenario()
    r = await Run(tmp_path, sc, state_file=tmp_path / "x.json", fault="late_commit").start()
    try:
        (res,) = await r.batch((STOP, STOP_ARGS), step="step-1")
        assert res.verification == "unknown"
        seen: list[str | None] = []
        real = r.executor._effect_facts

        async def spy(call, snap, probes, plan, step_id):
            seen.append(step_id)
            return await real(call, snap, probes, plan, step_id)

        r.executor._effect_facts = spy  # type: ignore[method-assign]
        sc.clock.advance(200.0)
        await r.batch(("services_get", {"name": "Spooler"}), step="step-2")
        assert seen == ["step-1"]
        polls = [e for e in r.events(kinds.SETTLE_POLLED) if e.payload.get("reconcile")]
        assert [e.step_id for e in polls] == ["step-2"]
    finally:
        await r.close()
