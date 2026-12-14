"""Crash inheritance and re-reconcile (M4b-1 D18, D19, F3): a mixin of InProcessChangeExecutor.

- The store context: what each ledger entry is upserted with in `<runs_dir>/ledger.sqlite` (D18).
- inherit(): at startup, after the startup gates, adopt every open store entry a dead run left on a server with an
  identical fingerprint whose machine persists (servers.persists), `ORDER BY run_id, intent_key`: requested and
  wam_pending expire; dispatched and unknown are verified once more with the current manifest (a changed manifest leaves them unknown); env_reverted ones are logged
  once and closed. Replay takes the same entries, and their snapshots, from the recording (ReplayChangeExecutor).
- reconcile_open(step_id): at each batch start, every unknown entry gets one more read (a one-poll settle).
- Every inherited or re-reconciled outcome escalates only (F3): the Pipeline takes the queued escalations
  (take_escalations) to the human on the post-execution card. Nothing here rolls back or mints a ticket.
"""

from __future__ import annotations

import json
from typing import TYPE_CHECKING, Any

from gavel.change import rows
from gavel.change.response import ESCALATING, plan_response
from gavel.change.settle import Stability, settle_and_verify
from gavel.change.templates import expand_effects
from gavel.change.types import InverseAction, ProbeError, SnapshotRef, TemplateError
from gavel.core.blobs import BlobCorrupt, BlobStore
from gavel.core.canon import sha256_hex
from gavel.core.ledger import OPEN
from gavel.core.owner_lock import OwnerLock
from gavel.intercept.contract import DispatchRefused, ToolCall, ToolOutcome
from gavel.tools.servers import machine_id, persists, server_fp

if TYPE_CHECKING:
    from gavel.change.probes import Probes
    from gavel.change.types import ExecutorPorts, SettleClock
    from gavel.core.ledger import Ledger, LedgerEntry
    from gavel.core.ledger_store import LedgerStore, StoredEntry
    from gavel.intercept.contract import Finding
    from gavel.tools.registry import ToolRegistry
    from gavel.tools.servers import ServerSpec

ONE_READ = Stability(0.0, "reconcile", {})  # D19: a one-poll settle, no stability window


def _snapshot(doc: Any, ref: str) -> SnapshotRef | None:
    """An inherited snapshot blob as a SnapshotRef, never reversible (an inherited entry is never rolled back, F3);
    None when the blob is not a snapshot."""
    if not isinstance(doc, dict) or not isinstance(doc.get("scope"), dict):
        return None
    inverse = tuple(InverseAction(a["tool"], dict(a["args"]), a.get("harness_action"))
                    for a in doc.get("inverse", []) if isinstance(a, dict) and "tool" in a and "args" in a)
    return SnapshotRef(ref=ref, scope=doc["scope"], inverse=inverse, reversible=False,
                       recovery=doc.get("recovery") or {}, triggers=doc.get("triggers") or [])


class ReconcileMixin:
    # Provided by InProcessChangeExecutor.
    registry: ToolRegistry
    clock: SettleClock
    _servers: tuple[ServerSpec, ...]
    _step_of: dict[str, str | None]
    ledger: Ledger
    _bound: Any
    _effect_facts: Any
    _read: Any

    def _init_reconcile(self, store: LedgerStore | None) -> None:
        self._store = store  # None: nothing persisted, nothing inherited (replay never opens the store, D18)
        self._calls: dict[str, tuple[ToolCall, SnapshotRef | None]] = {}  # per intent key: the call, its snapshot
        self._adopted: dict[str, StoredEntry] = {}  # per intent key: the store row it was inherited from
        self._escalations: list[tuple[ToolCall, ToolOutcome]] = []

    def _check_store(self, ports: ExecutorPorts) -> None:
        """Fix round 1: a store is written only by the run that owns its run dir (its OwnerLock entered here)."""
        if self._store is not None and (ports.run_dir is None or not OwnerLock.held_here(ports.run_dir)):
            raise ValueError("a ledger store needs this process to hold the run dir's owner lock (D19)")

    def _spec(self, server: str) -> ServerSpec | None:
        return next((s for s in self._servers if s.name == server), None)

    def _store_context(self, entry: LedgerEntry) -> dict[str, Any] | None:
        """LedgerStore.upsert's keywords for `entry` (D18); an inherited entry keeps its stored args, fingerprint,
        machine and manifest hash, and is owned by this run from its adoption on. None (not stored at all) for an
        entry on a server whose machine does not outlive the run (servers.persists: final review I1)."""
        ports: ExecutorPorts = self._bound()[0]
        call, snap = self._calls.get(entry.intent_key, (None, None))
        s = self._adopted.get(entry.intent_key)
        ref = snap.ref if snap is not None else None
        if s is not None:  # the stored snapshot ref too: the copy has the same sha256, and None never overwrites it
            args, fp, manifest_hash, ref = json.loads(s.args_json), s.server_fp, s.manifest_hash, s.snapshot_ref
            machine = s.machine_id
        else:
            spec = self._spec(entry.server)
            if spec is not None and not persists(spec):
                return None
            args = call.args if call is not None else {}
            fp = server_fp(spec) if spec is not None else ""
            machine = machine_id(spec) if spec is not None else None
            manifest_hash = call.manifest.hash() if call is not None else None
        return {"run_id": ports.origin_run_id, "run_dir": str(ports.run_dir or ""),
                "step_id": self._step_of.get(entry.intent_key), "args": args, "server_fp": fp,
                "manifest_hash": manifest_hash, "snapshot_ref": ref, "machine_id": machine}

    def held_snapshot(self, call: ToolCall) -> tuple[bool, SnapshotRef | None]:
        """(True, its snapshot) when `call` is one this executor holds for a later reconcile (an inherited or
        re-reconciled escalation's call is), else (False, None): the escalation card fills compensate from it, never
        from whatever call of the current step happens to share its call id (final review M2)."""
        return next(((True, snap) for c, snap in self._calls.values() if c is call), (False, None))

    def take_escalations(self) -> list[tuple[ToolCall, ToolOutcome]]:
        """The escalations inherit() and reconcile_open() queued (F3: escalate only), oldest first; emptied."""
        out, self._escalations = self._escalations, []
        return out

    def _escalate(self, call: ToolCall | None, outcome: str, finding: Finding | None) -> None:
        if call is None:  # no manifest to show: the entry stays open, so LedgerGate and the output gate still hold
            return
        m = call.manifest
        certainty = finding.certainty if finding is not None else "exact"
        response = plan_response(m.risk, m.reversibility, outcome, certainty, inherited=True)
        if response in ESCALATING:
            self._escalations.append((call, ToolOutcome(status=outcome, finding=finding, response=response)))  # type: ignore[arg-type]

    # --- inheritance at startup (D19) -------------------------------------------------------------------------

    def _inheritable(self) -> list[StoredEntry]:
        """The open entries of dead owners on a configured server's exact fingerprint, in (run_id, intent_key)
        order. Replay overrides it: the recording's inherited entries."""
        if self._store is None:
            return []
        fps = frozenset(server_fp(s) for s in self._servers if persists(s))  # a fresh machine inherits nothing (I1)
        return self._store.open_entries(exclude_run=self._bound()[0].origin_run_id, server_fps=fps)

    def _old_blob(self, stored: StoredEntry, ref: str) -> bytes | None:
        """The dead run's blob `ref` (its snapshot), or None when it is gone or corrupt."""
        if self._store is None:
            return None
        try:
            return BlobStore(self._store.run_dir_of(stored) / "blobs").get(ref)
        except (OSError, BlobCorrupt):
            return None

    async def inherit(self) -> None:
        """D19: adopt every inheritable entry, in order (see the module docstring). Called once, by agent_startup
        after the startup gates; never on a restart."""
        for stored in self._inheritable():
            await self._adopt(stored)

    async def _adopt(self, s: StoredEntry) -> None:
        ports: ExecutorPorts = self._bound()[0]
        server = next((x.name for x in self._servers if server_fp(x) == s.server_fp), s.server)
        try:
            args: dict | None = s.args
        except (ValueError, TypeError):
            args = None
        manifest = self.registry.manifest((server, s.tool))
        call = None if manifest is None or args is None else ToolCall(
            id=s.call_id, server=server, name=s.tool, args=args, args_hash=s.args_hash, manifest=manifest)
        # The blobs are copied into this run's blob store before the claim moves the entry's run_dir here, so a
        # crash between the two still leaves the snapshot where the next inheritor looks (final review I2a).
        blobs = {"args": ports.put_blob(args)} if args is not None else {}
        snap = None
        data = self._old_blob(s, s.snapshot_ref) if s.snapshot_ref else None
        if data is not None:  # attached as blob `snapshot`
            blobs["snapshot"] = ref = ports.put_bytes(data)
            try:
                snap = _snapshot(json.loads(data), ref)
            except (ValueError, KeyError, TypeError):
                snap = None
        if self._store is not None and not self._store.claim(s.intent_key, from_run=s.run_id,
                                                             run_id=ports.origin_run_id, run_dir=ports.run_dir or ""):
            return  # F3: another run claimed it first (atomically, before anything is logged)
        key = s.intent_key
        self._step_of[key], self._adopted[key] = None, s
        # Only a call whose manifest and args are the ones the entry was opened with is ever verified again (here or
        # by reconcile_open): a changed manifest's verifier is not trusted, so such an entry stays unknown for the run
        # and only the owner's `gavel ledger close` resolves it.
        trusted = call is not None and manifest is not None and manifest.hash() == s.manifest_hash \
            and sha256_hex(call.args) == s.args_hash
        if trusted and call is not None:
            self._calls[key] = (call, snap)
        entry = await self.ledger.adopt(s, server=server, blobs=blobs, carded=call is not None)
        if s.failure_phase == "env_reverted":  # P18: logged once, escalated as an inherited unknown, then closed
            self._escalate(call, "unknown", None)
            if self._store is not None:
                self._store.close(key, by="env_reverted")
            return
        if entry.state in ("requested", "wam_pending"):  # WAM's confirmation ids died with it: nothing ran
            await self.ledger.advance(key, "expired")
            return
        finding = None
        if trusted and call is not None:
            finding = await self._reconcile_entry(key, call, snap, step_id=None)
        elif entry.state == "dispatched":  # the manifest or args changed: the old verifier cannot be trusted
            await self.ledger.close(key, "unknown")
        self._escalate(call, finding.outcome if finding is not None else "unknown", finding)

    # --- re-reconcile (D19) -----------------------------------------------------------------------------------

    async def reconcile_open(self, step_id: str | None) -> None:
        """At a batch start: every unknown entry is verified once more with one read. A late match closes it
        verified (late); a mismatch closes it and escalates (never a rollback); otherwise it stays unknown."""
        for e in self.ledger.report()["unknown"]:
            key = e["intent_key"]
            if e["state"] != "unknown" or key not in self._calls:
                continue
            call, snap = self._calls[key]
            finding = await self._reconcile_entry(key, call, snap, step_id=step_id, facts_step=self._step_of.get(key))
            if finding is not None and finding.outcome == "mismatch":
                self._escalate(call, "mismatch", finding)

    async def _reconcile_entry(self, key: str, call: ToolCall, snap: SnapshotRef | None, *,
                               step_id: str | None, facts_step: str | None = None) -> Finding | None:
        """One read of the entry's call and close it with the finding: verified (late) or mismatch; unknown only
        moves a dispatched entry. None when the read could not be made (the entry stays as it is, or unknown).
        Events land in `step_id`; the call's preview facts are looked up under `facts_step`, the step that opened
        the entry (final review M1)."""
        try:
            finding: Finding | None = await self._one_read(call, snap, step_id, facts_step)
        except (ProbeError, TemplateError, DispatchRefused):
            finding = None
        entry = self.ledger.entry(key)
        if entry is None or entry.state not in OPEN:
            return finding
        outcome = finding.outcome if finding is not None else "unknown"
        if outcome != "unknown" or entry.state == "dispatched":
            await self.ledger.close(key, outcome, late=outcome == "verified")  # type: ignore[arg-type]
        return finding

    async def _one_read(self, call: ToolCall, snap: SnapshotRef | None, step_id: str | None,
                        facts_step: str | None) -> Finding:
        """The verifier with the current manifest, as verify() runs it, but a one-poll settle: deadline 0 and no
        stability window. Its settle.polled and verification.completed carry `reconcile: true`."""
        ports, probes = self._bound()
        probes_: Probes = probes
        m = call.manifest
        if m.settle is None:
            raise TemplateError(f"{call.name} has no settle spec")
        plan = list(dict.fromkeys([*(m.verifier.probes if m.verifier else []),
                                   *(m.snapshot.probes if m.snapshot else [])]))
        facts = await self._effect_facts(call, snap, probes_, plan, facts_step)
        effects = expand_effects(list(m.expected_effect), call.args, facts)
        invariants = expand_effects(list(m.invariants), call.args, facts) if snap is not None else []
        resources = list(dict.fromkeys([*(snap.scope if snap else []), *(r for r, _ in effects)]))

        async def read_scope() -> dict[str, dict]:
            return {res: rows.verified_row(res, await self._read(probes_, plan, res)) for res in resources}

        async def append(kind: str, payload: dict, **kw: Any) -> Any:
            return await ports.append(kind, {**payload, "reconcile": True}, step_id=step_id, **kw)

        once = m.settle.model_copy(update={"deadline_s": 0.0})
        return await settle_and_verify(call, once, effects, invariants, rows.verified_snap(snap), read_scope,
                                       self.clock, append, ONE_READ)
