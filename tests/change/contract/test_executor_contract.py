"""The ChangeExecutor contract suite (design 4.11): one suite, run against every implementation.

Each backend runs the spooler maintenance scenario (tests/scenario/harness.run_scenario) whose second step is
services_stop {name: Spooler, force: true} on WinSim's simulated Spooler (nothing touches the real machine), and the
tests read what the executor did from the run's log and blobs:
- "winsim": the InProcessChangeExecutor over in-process WinSim on a ManualClock (run_scenario as it is);
- "replay": the ReplayChangeExecutor over the winsim recording (replay_exact: no server, the recorded clock);
- "vm": the in-process executor on the M4b VM, skipped until then.
Each run is made once per module (keyed by backend, fault and hook) and shared by the tests that read it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from scenario import harness
from scenario.rows import state_dump

from gavel.change.executor import YOU_MAY
from gavel.change.templates import expand_resources
from gavel.core import kinds
from gavel.core.blobs import BlobStore
from gavel.core.events import Event, read_events
from gavel.mcp.dispatch import McpTransport
from gavel.replay import exact
from gavel.tools import local_registry

WAM = "windows-admin-mcp"
STOP = "services_stop"
STOP_ARGS = {"name": "Spooler", "force": True}  # harness.SCRIPT's second step
MANIFEST = local_registry().manifest((WAM, STOP))
EXECUTOR = {"id": "inprocess", "authority": "gavel"}


@dataclass(frozen=True)
class Run:
    events: list[Event]
    blobs: BlobStore
    executor: Any  # the executor instance the run used

    def of(self, kind: str, **match: Any) -> list[dict]:
        return [e.payload for e in self.events if e.kind == kind
                and all(e.payload.get(k) == v for k, v in match.items())]

    def blob(self, kind: str, name: str, **match: Any) -> Any:
        (e,) = [e for e in self.events if e.kind == kind and all(e.payload.get(k) == v for k, v in match.items())]
        return self.blobs.get_json(e.blobs[name])

    def stop_id(self) -> str:
        """The call id of the model's services_stop (its ledger entry)."""
        (p,) = self.of(kinds.LEDGER_OPENED, tool=STOP, target="Spooler")
        return p["call_id"]


def _capturing(cls: type, made: list, *, tokenless: bool) -> Callable[..., Any]:
    """A factory for cls that records the instance; tokenless: its dispatch of services_stop gets token=None (the
    approval was granted and the ticket carries it; the executor is handed no token)."""

    def make(*a: Any, **kw: Any) -> Any:
        ex = cls(*a, **kw)
        made.append(ex)
        if tokenless:
            real = ex.dispatch

            async def dispatch(call, token, snap, send, **kw2):
                return await real(call, None if call.name == STOP else token, snap, send, **kw2)

            ex.dispatch = dispatch
        return ex

    return make


class Backend:
    """Runs the scenario on one ChangeExecutor implementation; the runs are cached for the module."""

    def __init__(self, name: str, root: Path, cache: dict) -> None:
        self.name, self.root, self.cache = name, root, cache

    def run(self, fault: str = "clean", *, tokenless: bool = False) -> Run:
        key = (self.name, fault, tokenless)
        if key not in self.cache:
            self.cache[key] = self._winsim(fault, tokenless) if self.name == "winsim" else self._replay(fault, tokenless)
        return self.cache[key]

    def _winsim(self, fault: str, tokenless: bool) -> Run:
        made: list = []
        root = self.root / f"winsim-{fault}-{tokenless}"
        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(harness, "InProcessChangeExecutor",
                       _capturing(harness.InProcessChangeExecutor, made, tokenless=tokenless))
            run_dir = harness.run_scenario(root, fault, adapter=harness.fake_model(), approvals=harness.human())
        (ex,) = made
        return Run(_events(run_dir), BlobStore(run_dir / "blobs"), ex)

    def _replay(self, fault: str, tokenless: bool) -> Run:
        Backend("winsim", self.root, self.cache).run(fault, tokenless=tokenless)  # the recording, made first
        (run_dir,) = (self.root / f"winsim-{fault}-{tokenless}" / "runs").iterdir()
        out = self.root / f"replay-{fault}-{tokenless}"
        made: list = []

        async def refuse(*a: Any, **kw: Any) -> None:
            raise AssertionError("replay must not open an MCP server")

        with pytest.MonkeyPatch.context() as mp:
            mp.setattr(McpTransport, "open", refuse)
            mp.setattr(exact, "ReplayChangeExecutor", _capturing(exact.ReplayChangeExecutor, made, tokenless=tokenless))
            report = exact.replay_exact(run_dir, out)
        assert report.equal, report.first_diff  # the replay followed the recording, event for event
        (ex,) = made
        assert ex.clock.divergence is None
        return Run(_events(out), BlobStore(out / "blobs"), ex)


def _events(run_dir: Path) -> list[Event]:
    events, warning = read_events(run_dir / "events.jsonl")
    assert warning is None, warning
    return events


@pytest.fixture(scope="module")
def _runs(tmp_path_factory) -> tuple[Path, dict]:
    return tmp_path_factory.mktemp("contract"), {}


@pytest.fixture(params=["winsim", "replay", pytest.param("vm", marks=pytest.mark.skip(reason="M4b: VM"))])
def backend(request, _runs) -> Backend:
    root, cache = _runs
    return Backend(request.param, root, cache)


# --- the contract -------------------------------------------------------------------------------------------------


def test_authority_is_gavel(backend):
    r = backend.run()
    assert r.executor.authority == "gavel"
    assert r.executor.fingerprint() == EXECUTOR
    (started,) = r.of(kinds.RUN_STARTED)
    assert started["fingerprint"]["config"]["port"]["executor"] == EXECUTOR


def test_preview_names_running_dependents(backend):
    r = backend.run()
    pv = r.blob(kinds.PREVIEW_GENERATED, "preview", tool=STOP)
    assert pv["facts"]["running_dependents"] == ["Fax", "PrintNotify"]
    assert pv["facts"]["force"] is True
    assert "Running dependents: Fax, PrintNotify." in pv["text"]
    assert pv["text"].endswith("-Force will also stop: Fax, PrintNotify")
    assert pv["undo"] == ["services_start Spooler", "services_start Fax", "services_start PrintNotify"]


def test_snapshot_covers_manifest_scope(backend):
    r = backend.run()
    call_id = r.stop_id()
    snap = r.blob(kinds.SNAPSHOT_TAKEN, "snapshot", call_id=call_id)
    expected = expand_resources(list(MANIFEST.snapshot.scope), STOP_ARGS, snap["scope"]["service:Spooler"])
    assert expected == ["service:Spooler", "service:Fax", "service:PrintNotify"]
    (taken,) = r.of(kinds.SNAPSHOT_TAKEN, call_id=call_id)
    assert taken["scope"] == expected and taken["reversible"] is True  # in expansion order
    assert sorted(snap["scope"]) == sorted(expected)  # the blob is canonical JSON: its keys are sorted
    for row in snap["scope"].values():
        assert row["status"] == "Running"


def harness_state(r: Run) -> dict[str, str]:
    """Each service's status in the run's shutdown sim_state_dump."""
    return {s["name"]: s["status"] for s in state_dump(r.events)["services"]}


def test_dispatch_without_token_refused(backend):
    """The approved services_stop reaches executor.dispatch with no token: refused before anything is sent; its
    ledger entry closes cancelled (pre_dispatch) and Spooler is never stopped. Which refusal an implementation
    gives is its own: the in-process one keys the intent on the token it is handed, so the Dispatcher refuses the
    entry as another call's (intent_key_mismatch); one that forwards the missing token is refused approval_mismatch."""
    r = backend.run(tokenless=True)
    call_id = r.stop_id()
    (deny,) = r.of(kinds.DECISION_MADE, interceptor="dispatch@1", tool=STOP)
    assert (deny["effective"], deny["call_id"]) == ("Deny", call_id)
    assert deny["reason"] in {"intent_key_mismatch", "approval_mismatch"}
    assert deny["ticket_approval_id"] is not None  # the human approved it; only the token is missing
    assert r.of(kinds.TOOL_DISPATCHED, tool=STOP) == []
    (opened,) = r.of(kinds.LEDGER_OPENED, call_id=call_id)
    trail = [(p["from"], p["to"], p["failure_phase"]) for p in r.of(kinds.LEDGER_ADVANCED,
                                                                     intent_key=opened["intent_key"])]
    assert trail == [("requested", "cancelled", "pre_dispatch")]
    assert r.of(kinds.VERIFICATION_COMPLETED, call_id=call_id) == []
    (result,) = r.of(kinds.TOOL_RESULT, call_id=call_id, purpose="model_call")
    assert result["is_error"] is True
    assert harness_state(r)["Spooler"] == "Running"


# fault -> the stop's verification.completed (outcome, certainty) and whether its ledger entry reconciles late.
# lost_ack is a late verified (the D12 row, design 6.8 post_commit_pre_ack): the stop commits and only its answer
# is lost. late_commit is the fault whose outcome is unknown.
VERIFY = {
    "clean": ("verified", "exact", False),
    "silent_drop": ("mismatch", "exact", False),
    "lost_ack": ("verified", "exact", True),  # committed, ack lost (design 6.8): verified late; D12 row
    "late_commit": ("unknown", None, False),  # still moving at the deadline: the entry is left unknown
}


@pytest.mark.parametrize("fault", list(VERIFY))
def test_verify_outcomes(backend, fault):
    r = backend.run(fault)
    call_id = r.stop_id()
    (done,) = [p for p in r.of(kinds.VERIFICATION_COMPLETED, call_id=call_id) if not p.get("rollback")]
    outcome, certainty, late = VERIFY[fault]
    assert done["outcome"] == outcome
    if certainty is not None:  # None: not checked (as the D12 rows, tests/scenario/rows.py)
        assert done["certainty"] == certainty
    (opened,) = r.of(kinds.LEDGER_OPENED, call_id=call_id)
    reconciled = r.of(kinds.LEDGER_RECONCILED, intent_key=opened["intent_key"])
    assert [(p["outcome"], p["late"]) for p in reconciled][:1] == [(outcome, late)]


def test_rollback_restores_and_verifies(backend):
    """silent_drop: the forced stop is a mismatch (Spooler kept running), so the scope is restored to the snapshot
    (nothing differs: no action) and the restore's own verification is verified; the entry closes rolled_back."""
    r = backend.run("silent_drop")
    call_id = r.stop_id()
    (started,) = r.of(kinds.ROLLBACK_STARTED, call_id=call_id)
    assert started["actions"] == []
    (restore,) = r.of(kinds.VERIFICATION_COMPLETED, call_id=call_id, rollback=True)
    assert (restore["outcome"], restore["certainty"]) == ("verified", "exact")
    assert {e["resource"]: e["equals"] for e in restore["effects"]} == {
        "service:Spooler": "Running", "service:Fax": "Running", "service:PrintNotify": "Running"}
    (done,) = r.of(kinds.ROLLBACK_COMPLETED, call_id=call_id)
    assert (done["verified"], done["diff"]) == (True, [])
    (opened,) = r.of(kinds.LEDGER_OPENED, call_id=call_id)
    outcomes = [p["outcome"] for p in r.of(kinds.LEDGER_RECONCILED, intent_key=opened["intent_key"])]
    assert outcomes == ["mismatch", "rolled_back"]


def test_receipt_carries_finding_and_recovery_tools(backend):
    r = backend.run("silent_drop")
    call_id = r.stop_id()
    (finding,) = [p for p in r.of(kinds.VERIFICATION_COMPLETED, call_id=call_id) if not p.get("rollback")]
    (emitted,) = r.of(kinds.RECEIPT_EMITTED, call_id=call_id)
    receipt = emitted["receipt"]["gavel_receipt"]
    assert receipt["call"] == f"{STOP}#{call_id}"
    assert (receipt["outcome"], receipt["certainty"]) == (finding["outcome"], finding["certainty"])
    assert finding["diff"]
    for d in finding["diff"]:
        assert f"expected {d['path']} = " in receipt["state_check"]
    assert f"after {finding['attempts']} polls" in receipt["state_check"]
    assert receipt["recovery_tools"] == list(MANIFEST.recovery_tools)
    assert receipt["recovery_tools"] == ["services_get", "services_start", "gavel.rollback", "escalate"]
    assert receipt["harness_action"] == "rolled back to snapshot; rollback verified"
    assert receipt["you_may"] == YOU_MAY
