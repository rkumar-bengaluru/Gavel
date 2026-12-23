"""InProcessChangeExecutor (design 4.11): the safe-change loop inside Gavel, over the probes (M3b: WinSim).

Task 10 lands preview (design 6.2) and snapshot (6.3), Task 11 verify (6.5), Task 12b dispatch and the ledger
(6.8), Task 13b rollback and the receipt (6.6, 6.7). Every probe runs in order, one at a time, so a replay's harness
reads land at the recorded seqs. Per-call state is keyed by (step_id, call.id) (C7) and every event carries
step_id (a ledger event, the step of the call that opened its entry).
"""

from __future__ import annotations

import contextlib
import traceback
from typing import TYPE_CHECKING, Any, Literal

from gavel.change import actions as harness  # not `actions`: that names a rollback's own list below
from gavel.change import rows
from gavel.change.inventory import (
    InventoryMixin,  # M6 D13: inventory (the batch's prefetch), cached_inventory
)
from gavel.change.probes import McpProbes, Probes
from gavel.change.reconcile import ReconcileMixin  # D18, D19: the store context, inherit, reconcile_open
from gavel.change.rows import ROW_PROBES as _ROW_PROBES
from gavel.change.rows import restore_settle, service_preview, service_row
from gavel.change.rows import scope_row as _scope_row
from gavel.change.rows import shown as _shown
from gavel.change.settle import derive_stability, settle_and_verify
from gavel.change.templates import derive_inverse, expand_effects, expand_resources, render_preview
from gavel.change.types import (
    DispatchResult,
    ExecutorPorts,
    InverseAction,
    MonotonicClock,
    Preview,
    Receipt,
    RollbackResult,
    SettleClock,
    ShadowWrite,
    SnapshotRef,
    TemplateError,
)
from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.ledger import OPEN, Ledger, intent_key
from gavel.intercept.contract import DispatchRefused, Hook, ToolCall
from gavel.tools.servers import PROBES_SERVER_NAME, writable_target

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Mapping, Sequence

    from gavel.core.ledger import LedgerHook
    from gavel.core.ledger_store import LedgerStore
    from gavel.intercept.contract import ApprovalToken, Finding, TransportResult
    from gavel.tools.registry import ToolRegistry
    from gavel.tools.servers import ServerSpec

YOU_MAY = "stop and call escalate(reason) if you cannot make progress"


class InProcessChangeExecutor(ReconcileMixin, InventoryMixin):
    authority: Literal["gavel", "broker"] = "gavel"

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        clock: SettleClock | None = None,
        probes_factory: Callable[..., Probes] = McpProbes,
        servers: Sequence[ServerSpec] = (),
        store: LedgerStore | None = None,  # D18: <runs_dir>/ledger.sqlite (live runs only; replay never opens it)
    ) -> None:
        self.registry = registry
        self.clock: SettleClock = clock if clock is not None else MonotonicClock()
        self._probes_factory = probes_factory
        self._servers = tuple(servers)  # the default factory picks the probe server from them (M4a Task 3)
        self._ports: ExecutorPorts | None = None
        self._probes: Probes | None = None
        self._previews: dict[tuple[str | None, str, str], Preview] = {}
        self._ledger: Ledger | None = None
        # Per call, keyed by (step_id, call.id) (C7): the snapshot awaiting its dispatch, the entry's intent key,
        # and the DispatchResult (SettleVerifyWrap reads it, Task 13a). _step_of: each intent key's step_id.
        self._snaps: dict[tuple[str | None, str], SnapshotRef] = {}
        self._keys: dict[tuple[str | None, str], str] = {}
        self._dispatched: dict[tuple[str | None, str], DispatchResult] = {}
        self._step_of: dict[str, str | None] = {}
        self._elapsed: dict[tuple[str | None, str], float] = {}  # each verification's elapsed_s, for its receipt
        self._host: dict[str, dict] = {}  # D25: each server's recorded startup host_info facts (set_host_facts)
        self._init_reconcile(store)

    def bind(self, ports: ExecutorPorts) -> None:
        if self._ports is not None:
            raise RuntimeError("executor is already bound")
        self._check_store(ports)
        self._ports = ports
        default = self._probes_factory is McpProbes
        self._probes = McpProbes.for_servers(ports.read, self._servers) if default else self._probes_factory(ports.read)
        self._ledger = Ledger(self._ledger_append, self._store, self._store_context if self._store else None)

    @property
    def ledger(self) -> Ledger:
        if self._ledger is None:
            raise RuntimeError("executor is not bound to a pipeline")
        return self._ledger

    async def _ledger_append(self, kind: str, payload: dict, **kw: Any) -> Any:
        """A ledger event, under the step of the call that opened its entry."""
        ports, _ = self._bound()
        return await ports.append(kind, payload, step_id=self._step_of.get(payload.get("intent_key", "")), **kw)

    def fingerprint(self) -> dict:
        return {"id": "inprocess", "authority": "gavel"}

    def set_host_facts(self, server: str, facts: Mapping[str, Any]) -> None:
        """A server's startup host_info read (D25; the Pipeline hands over the recorded reads, so replay agrees)."""
        self._host[server] = dict(facts)

    def host_elevated(self, server: str) -> bool | None:
        """D25: the target's own host_info read, else gavel-probes'. No read, a failed read or a non-bool is None: not
        elevated (fail closed). An impl `local` server (Gavel's own in-process tools) has no target machine: True.
        So is a writable target (M3 C): a disposable target runs unelevated; its writes are governed by its class
        (design 4.5), not by elevation."""
        if self.registry.impls.get(server) == "local" or self._writable(server):
            return True
        value = self._host.get(server, self._host.get(PROBES_SERVER_NAME, {})).get("elevated")
        return value if isinstance(value, bool) else None

    def _writable(self, server: str) -> bool:
        return any(s.name == server and writable_target(s) for s in self._servers)

    async def close_by_class(self, call: ToolCall, d: DispatchResult, *, step_id: str | None) -> bool:
        """M3 C: a returned call on a writable target closes verified by its class, not by a verify; False (nothing
        closed) on any other server."""
        if not self._writable(call.server):
            return False
        basis = "target_class:disposable" + (":error_result" if d.transport.is_error else "")
        await self.ledger.close(d.intent_key, "verified", basis=basis)
        return True

    async def on_server_restarted(self, server: str) -> None:
        """D16: the server was restarted, so its confirmation ids died with it and nothing they held ran: its
        requested and wam_pending entries expire. dispatched and unknown ones never do (C8). Its host facts went too
        (the Pipeline reads them again)."""
        self._host.pop(server, None)
        for e in self.ledger.report()["unknown"]:  # every open entry, oldest first
            if e["server"] == server and e["state"] in ("requested", "wam_pending"):
                await self.ledger.advance(e["intent_key"], "expired")

    async def resolve_processes(self, target: str, *, step_id: str | None) -> list[dict]:
        """One proc_snapshot harness read, `name:<n>` or `pid:<p>` (TargetResolve, D7); a failure raises. step_id
        is unused: the Dispatcher logs a harness read under the call being gated."""
        return await self._bound()[1].process(target)

    async def _refuse(self, call: ToolCall, step_id: str | None, by: str, reason: str, text: str | None = None) -> None:
        """A refusal before anything is opened or sent, logged as a decision.made of `by`, then DispatchRefused."""
        ports, _ = self._bound()
        await ports.append(kinds.DECISION_MADE, {
            "interceptor": by, "hook": Hook.WRAP_TOOL.value, "verdict": "Deny", "reason": reason,
            "latency_ms": 0, "mode": "enforce", "effective": "Deny", "args_hash": call.args_hash, "tool": call.name,
            "call_id": call.id,
        }, step_id=step_id)
        raise DispatchRefused(reason, model_message=text)

    def _bound(self) -> tuple[ExecutorPorts, Probes]:
        if self._ports is None or self._probes is None:
            raise RuntimeError("executor is not bound to a pipeline")
        return self._ports, self._probes

    # --- probing --------------------------------------------------------------------------------------

    _row = staticmethod(service_row)  # a method, so a test can arm a fault on it

    async def _read(self, probes: Probes, plan: list[str], res: str) -> dict:
        """One scope resource's row now: a service through _row, a task or a process by its kind (D9)."""
        if res.startswith("service:"):
            return await self._row(probes, plan, res.removeprefix("service:"))
        return await rows.read_resource(probes, res)

    # --- preview (design 6.2) -------------------------------------------------------------------------

    async def preview(self, call: ToolCall, *, step_id: str | None) -> Preview:
        """The state-derived preview from manifest.preview's probes (svc_dependents always), logged as
        preview.generated with the Preview as blob `preview`, and cached for SnapshotWrap."""
        ports, probes = self._bound()
        plan = call.manifest.preview
        if plan is None or plan.render is None:
            raise TemplateError(f"{call.name} has no preview template")
        kind = rows.kind_of(call.manifest)
        probe_list = [*plan.probes, *([] if "svc_dependents" in plan.probes else ["svc_dependents"])]
        key, row = await rows.read_target(call, probes, probe_list, self._row)
        if kind == "service":
            facts, values = service_preview(row, call.args)
            scope = {key: {**row, "dependents": facts["dependents"]}}
            undo = derive_inverse(call.manifest.inverse or [], {**call.args, "name": facts["name"]}, scope)
        else:  # D9-D11: a task or a process; its inverse is a harness action (Task 9) or none
            (facts, values), undo = rows.resource_preview(kind, row), ()
        text = render_preview(plan.render, values).rstrip("\n")
        pv = Preview(
            facts=facts, text=text, undo=tuple(" ".join([a.tool, *map(str, a.args.values())]) for a in undo),
            hash=sha256_hex(facts),
        )
        await ports.append(
            kinds.PREVIEW_GENERATED,
            {"call_id": call.id, "tool": call.name, "args_hash": call.args_hash, "preview_hash": pv.hash},
            step_id=step_id,
            blobs={"preview": ports.put_blob(pv.to_json())},
        )
        self._previews[(step_id, call.id, call.args_hash)] = pv
        return pv

    def cached_preview(self, step_id: str | None, call_id: str, args_hash: str) -> Preview | None:
        return self._previews.get((step_id, call_id, args_hash))

    def settle_elapsed(self, step_id: str | None, call_id: str) -> float | None:
        """The call's own verification elapsed_s (the receipt's "over <s> s"); None when it was not verified."""
        return self._elapsed.get((step_id, call_id))

    # --- snapshot (design 6.3) ------------------------------------------------------------------------

    async def snapshot(
        self, call: ToolCall, preview: Preview | None, *, step_id: str | None, shadow: bool = False
    ) -> SnapshotRef:
        """Probe every expanded scope resource (the target first, which the scope expands from), plus the
        target's svc_recovery and svc_triggers when settle.stability is derived; derive the inverse; log
        snapshot.taken with blob `snapshot`. preview is not used for state: the snapshot is its own capture."""
        if shadow:
            raise ShadowWrite("snapshot")
        ports, probes = self._bound()
        m = call.manifest
        if m.snapshot is None:
            raise TemplateError(f"{call.name} has no snapshot plan")
        target_key, target = await rows.read_target(call, probes, list(m.snapshot.probes), self._row)
        approved = self.cached_preview(step_id, call.id, call.args_hash)  # identity only (D8, F1): the human's view
        if rows.identity_change(rows.kind_of(m), approved.facts if approved else None, target) is not None:
            await self._refuse(call, step_id, "precheck@1", "target_changed", rows.TARGET_CHANGED)
        resources = expand_resources(list(m.snapshot.scope), call.args, target)
        scope: dict[str, dict] = {}
        for res in resources:  # service:<name>, task:<path><name> or process:<pid>@<start_time> (templates.py)
            scope[res] = target if res == target_key else await self._read(probes, list(m.snapshot.probes), res)
        if target_key not in scope:
            raise TemplateError(f"the snapshot scope does not include the target {target_key}")
        recovery: dict = {}
        triggers: list = []
        if m.settle is not None and m.settle.stability == "derived":
            recovery = await probes.svc_recovery(target["name"])
            triggers = await probes.svc_triggers(target["name"])
        inverse = derive_inverse(m.inverse, {**call.args, "name": target["name"]}, scope) if m.inverse else ()
        reversible = harness.reversible(m, inverse, self._servers)  # D13: needs a key and to fit (F9, F30)
        inv_json = [a.to_json() for a in inverse]
        ref = ports.put_blob(
            {"scope": scope, "inverse": inv_json, "reversible": reversible, "recovery": recovery, "triggers": triggers}
        )
        await ports.append(
            kinds.SNAPSHOT_TAKEN,
            {"call_id": call.id, "scope": list(scope), "reversible": reversible, "inverse": inv_json},
            step_id=step_id,
            blobs={"snapshot": ref},
        )
        if m.reversibility == "snapshot_restore" and not reversible:  # D13: no restore, so no change (refused)
            await self._refuse(call, step_id, "snapshot@1", "not_reversible", harness.NOT_REVERSIBLE)
        snap = SnapshotRef(ref=ref, scope=scope, inverse=inverse, reversible=reversible, recovery=recovery,
                           triggers=triggers)
        self._snaps[(step_id, call.id)] = snap
        return snap

    def snapshot_for(self, step_id: str | None, call_id: str) -> SnapshotRef | None:
        """The snapshot taken for this call and not yet dispatched (dropped once its dispatch returns)."""
        return self._snaps.get((step_id, call_id))

    # --- dispatch and the ledger (design 6.8) ---------------------------------------------------------

    async def dispatch(
        self, call: ToolCall, token: ApprovalToken | None, snap: SnapshotRef | None,
        send: Callable[[LedgerHook], Awaitable[tuple[TransportResult, int]]], *,
        step_id: str | None, shadow: bool = False,
    ) -> DispatchResult:
        """Open the call's ledger entry (requested) and send it through `send(hook)` (the Pipeline's closure over
        the Dispatcher, which advances the entry). Every exit closes or keeps the entry honestly (C8): a raise
        before the Dispatcher began its first tool.dispatched (a refusal, a re-check: nothing sent) cancels it
        pre_dispatch; a raise after that (something may be on the wire, whatever the entry's state) leaves it
        unknown (mid_mutation); a CancelledError re-raises with no transition (the final report lists the entry as
        unknown). snap may be None (a shadowed SnapshotWrap); it is kept on the DispatchResult for verify and
        rollback, and dropped from snapshot_for once the call has gone."""
        if shadow:
            raise ShadowWrite("dispatch")
        ports, _ = self._bound()
        ledger, slot = self.ledger, (step_id, call.id)
        key = intent_key(ports.origin_run_id, call.name, call.args, token.approval_id if token is not None else None)
        try:
            await self._backstop(call, key, step_id, approved=token is not None)
            refusal = await rows.run_precheck(call, snap, self._bound()[1], elevated=self.host_elevated(call.server),
                                              lists=self.registry.lists)  # D8, D25: nothing opened or sent yet
            if refusal is not None:
                await self._refuse(call, step_id, "precheck@1", *refusal)
            self._step_of[key], self._calls[key] = step_id, (call, snap)  # D19: what a later reconcile reads
            pv = self.cached_preview(step_id, call.id, call.args_hash)
            await ledger.open(key, call, target=rows.resource_target(call, snap, pv))  # F7: the scope key, else name
            self._keys[slot] = key
            try:
                tr, seq = await send(ledger.hook(key))
            except Exception:
                entry = ledger.entry(key)
                if entry is not None and entry.state in OPEN:
                    if not ledger.was_sent(key) and entry.state == "requested":
                        await ledger.advance(key, "cancelled", failure_phase="pre_dispatch")
                    elif entry.state != "unknown":
                        await ledger.advance(key, "unknown", failure_phase="mid_mutation")
                raise
        finally:
            self._snaps.pop(slot, None)
        entry = ledger.entry(key)
        result = DispatchResult(tr, seq, key, entry.state if entry is not None else "unknown", snap)
        self._dispatched[slot] = result
        return result

    async def _backstop(self, call: ToolCall, key: str, step_id: str | None, *, approved: bool) -> None:
        """LedgerGate's backstop, before anything is opened or sent, logged as a ledger@1 decision.made:
        - an identical intent still open is never sent again (unknown_outcome_open);
        - another open entry on the same resource is refused (open_ledger_same_resource) when any such entry
          was opened in this same step (a sibling of this batch, which the gate could not see: a batch gates
          every call before it dispatches any; 9.5), or when the call carries no approval. An enforcing gate
          escalates every cross-step one, so only a call the human approved passes; a shadowed gate does not."""
        old = self.ledger.entry(key)
        reason = "unknown_outcome_open" if old is not None and old.state in OPEN else None
        others = [e["intent_key"] for e in self.ledger.report()["unknown"] if e["server"] == call.server
                  and e["intent_key"] != key and rows.same_resource(call, e["target"])]  # P2: by the resource
        if reason is None and others and (not approved or any(self._step_of.get(k) == step_id for k in others)):
            reason = "open_ledger_same_resource"
        if reason is not None:
            await self._refuse(call, step_id, "ledger@1", reason)

    def sent_intent(self, step_id: str | None, call_id: str) -> str | None:
        """The intent key of this call's entry if it is open and its tool.dispatched was begun (it may have run)."""
        key = self._keys.get((step_id, call_id))
        entry = self.ledger.entry(key) if key is not None else None
        if key is None or entry is None or entry.state not in OPEN or not self.ledger.was_sent(key):
            return None
        return key

    def dispatched_for(self, step_id: str | None, call_id: str) -> DispatchResult | None:
        return self._dispatched.get((step_id, call_id))

    async def abandon(self, step_id: str | None, call_id: str) -> None:
        """A wrap failed after the call was dispatched: its open entry becomes unknown (never verified)."""
        key = self._keys.get((step_id, call_id))
        entry = self.ledger.entry(key) if key is not None else None
        if key is not None and entry is not None and entry.state in OPEN and entry.state != "unknown":
            await self.ledger.advance(key, "unknown", failure_phase="mid_mutation")

    async def _close(self, dispatched: DispatchResult, finding: Finding) -> None:
        """Reconcile the dispatch's entry with the finding, if it is still open (never one that is not)."""
        entry = self.ledger.entry(dispatched.intent_key)
        if entry is None or entry.state not in OPEN or entry.state == finding.outcome == "unknown":
            return
        late = finding.outcome == "verified" and dispatched.transport.outcome != "returned"
        await self.ledger.close(dispatched.intent_key, finding.outcome, late=late)

    # --- verify (design 6.5) --------------------------------------------------------------------------

    async def _effect_facts(self, call: ToolCall, snap: SnapshotRef | None, probes: Probes, plan: list[str],
                            step_id: str | None) -> dict[str, Any]:
        """What the effect templates expand from: the target's pre-change row (the snapshot's, else the cached
        preview's facts, else a read now), with running_dependents. A task or process: target_facts (D9)."""
        if rows.kind_of(call.manifest) != "service":
            return rows.target_facts(call, snap, self.cached_preview(step_id, call.id, call.args_hash))
        name = call.args.get("name")
        if not isinstance(name, str):
            raise TemplateError("the call has no service name")
        key = f"service:{name}".lower()
        if snap is not None:
            row = next((r for k, r in snap.scope.items() if k.lower() == key), None)
            if row is None:
                raise TemplateError(f"the snapshot scope does not include service:{name}")
        else:
            pv = self.cached_preview(step_id, call.id, call.args_hash)
            row = dict(pv.facts) if pv is not None else await self._row(probes, plan, name)
        deps = row.get("dependents", [])
        return {**row, "running_dependents": [d["name"] for d in deps if d.get("status") == "Running"]}

    async def verify(
        self, call: ToolCall, dispatched: DispatchResult, snap: SnapshotRef | None, *, step_id: str | None,
        shadow: bool = False,
    ) -> Finding:
        """Settle then verify (design 6.5), whatever the transport result said: an error result can hide a slow
        success or a late commit. Reads the snapshot scope (plus the expected resources) with the verifier's
        probes and the snapshot's; with no snapshot (Task 13a), the expected effects only, without collateral.
        Shadow (a shadowed SettleVerifyWrap) only observes: the ledger entry is not closed (it stays open)."""
        if dispatched.ledger_state in ("cancelled", "expired"):  # nothing executed: never verify (or roll back) it
            raise ValueError(f"the call was not executed (ledger {dispatched.ledger_state}): nothing to verify")
        ports, probes = self._bound()
        m = call.manifest
        if m.settle is None:
            raise TemplateError(f"{call.name} has no settle spec")
        plan = list(dict.fromkeys([*(m.verifier.probes if m.verifier else []), *(m.snapshot.probes if m.snapshot
                                                                                   else [])]))
        facts = await self._effect_facts(call, snap, probes, plan, step_id)
        recovery, triggers = (snap.recovery, snap.triggers) if snap is not None else ({}, [])
        if snap is None and m.settle.stability == "derived":  # never a silent base window: read what can restart it
            recovery = await probes.svc_recovery(facts["name"])
            triggers = await probes.svc_triggers(facts["name"])
        stability = derive_stability(call.name, m.settle, recovery, triggers)
        effects = expand_effects(list(m.expected_effect), call.args, facts)
        invariants = expand_effects(list(m.invariants), call.args, facts) if snap is not None else []
        resources = list(dict.fromkeys([*(snap.scope if snap else []), *(r for r, _ in effects)]))

        async def read_scope() -> dict[str, dict]:
            return {res: rows.verified_row(res, await self._read(probes, plan, res)) for res in resources}

        async def append(kind: str, payload: dict, **kw: Any) -> Any:
            if kind == kinds.VERIFICATION_COMPLETED:
                self._elapsed[(step_id, call.id)] = payload["elapsed_s"]  # the receipt's "over <s> s" (6.6)
                if shadow:  # an observation only: it closes nothing
                    payload = {**payload, "shadow": True, "also_changed": []}
            return await ports.append(kind, payload, step_id=step_id, **kw)

        final = m.settle.consistency == "strong" and dispatched.transport.outcome == "returned"  # else a late commit
        finding = await settle_and_verify(
            call, m.settle, effects, invariants, rows.verified_snap(snap), read_scope, self.clock, append, stability,
            final_read=final,
        )
        if not shadow:
            await self._close(dispatched, finding)
        return finding

    # --- rollback and the receipt (design 6.6, 6.7) ---------------------------------------------------------

    async def _changed(self, call: ToolCall, snap: SnapshotRef, probes: Probes) -> list[InverseAction]:
        """The inverse actions whose resource's status now differs from the snapshot (read now, in order)."""
        plan = list(call.manifest.snapshot.probes) if call.manifest.snapshot is not None else list(_ROW_PROBES)
        out = []
        for a in snap.inverse:
            if a.harness_action is not None:  # a task restore: only when the task is gone (D13)
                if (await self._read(probes, plan, harness.restore_target(a))).get("exists") is not True:
                    out.append(a)
                continue
            name = a.args.get("name")
            before = _scope_row(snap, name)
            if not isinstance(name, str) or before is None:
                raise TemplateError(f"the inverse action {a.to_json()} names no resource in the snapshot scope")
            if (await self._row(probes, plan, name)).get("status") != before.get("status"):
                out.append(a)
        return out

    async def rollback(
        self, call: ToolCall, finding: Finding, snap: SnapshotRef | None, *, step_id: str | None, shadow: bool = False
    ) -> RollbackResult:
        """Restore the snapshot (design 6.7): rollback.started with only the inverse actions whose resource now
        differs, each sent as a harness action (ports.act: a rollback ticket, its own ledger entry), then
        settle-and-verify the whole scope against the snapshot's statuses and rollback.completed. Each action's
        entry closes with the restore finding (B6); a verified restore closes the original entry rolled_back; then
        rollback.completed. Any failure after rollback.started (a close included) writes rollback.completed
        (verified false, error) instead, before it raises."""
        if shadow:
            raise ShadowWrite("rollback")
        if snap is None or not snap.reversible:
            raise ValueError(f"{call.name} has no reversible snapshot: nothing to roll back to")
        ports, probes = self._bound()
        actions = await self._changed(call, snap, probes)
        await ports.append(kinds.ROLLBACK_STARTED, {"call_id": call.id, "actions": [a.to_json() for a in actions]},
                           step_id=step_id)
        try:
            restore = await self._restore(call, actions, snap, ports, probes, step_id)
            verified = restore.outcome == "verified"
            # The entries first, rollback.completed last: a close that fails never follows a "verified" record.
            for n in range(len(actions)):  # B6: never leave a successful rollback's own entries open
                d = self._dispatched.get((step_id, f"{call.id}:rollback:{n}"))
                if d is not None:
                    await self._close(d, restore)
            original = self.dispatched_for(step_id, call.id)
            entry = self.ledger.entry(original.intent_key) if original is not None else None
            if verified and original is not None and entry is not None and entry.state == "mismatch":
                await self.ledger.close(original.intent_key, "rolled_back")
        except Exception as exc:
            await ports.append(kinds.ROLLBACK_COMPLETED, {"call_id": call.id, "verified": False, "diff": [],
                                                          "error": f"{type(exc).__name__}: {exc}"}, step_id=step_id)
            raise
        await ports.append(kinds.ROLLBACK_COMPLETED,
                           {"call_id": call.id, "verified": verified, "diff": restore.diff}, step_id=step_id)
        return RollbackResult(actions=tuple(actions), verified=verified, finding=restore)

    async def _restore(self, call: ToolCall, actions: list[InverseAction], snap: SnapshotRef, ports: ExecutorPorts,
                       probes: Probes, step_id: str | None) -> Finding:
        for n, a in enumerate(actions):
            args = dict(a.args)
            h = a.harness_action  # D12: a harness action goes to its key here (gavel-actions, or sim_action_*)
            key = harness.harness_action_key(h, self._servers) if h is not None else (call.server, a.tool)
            manifest = self.registry.manifest(key) if key is not None else None
            if key is None or manifest is None:
                raise TemplateError(f"the inverse {a.tool} has no manifest here")
            action = ToolCall(id=f"{call.id}:rollback:{n}", server=key[0], name=key[1], args=args,
                              args_hash=sha256_hex(args), manifest=manifest)
            # Refused or failed: its entry is already honest (cancelled or unknown); the restore's read-back decides.
            with contextlib.suppress(Exception):
                await ports.act(action, step_id=step_id, rollback_of=call)
        settle, tool = restore_settle(self.registry, call, actions, snap)
        effects = harness.restore_effects(snap.scope)  # a task: exists again with the snapshot's xml_core_hash (D12)
        plan = list(call.manifest.snapshot.probes) if call.manifest.snapshot is not None else list(_ROW_PROBES)

        async def read_scope() -> dict[str, dict]:
            return {res: await self._read(probes, plan, res) for res in snap.scope}

        async def append(kind: str, payload: dict, **kw: Any) -> Any:
            return await ports.append(kind, {**payload, "rollback": True}, step_id=step_id, **kw)

        stability = derive_stability(tool, settle, snap.recovery, snap.triggers)
        return await settle_and_verify(call, settle, effects, [], None, read_scope, self.clock, append, stability)

    async def record_failure(self, call: ToolCall, stage: str, exc: BaseException, *, step_id: str | None) -> None:
        """Best effort: a rollback or receipt failure RollbackWrap absorbed (it escalates instead) as a rollback@1
        decision.made host_error Deny with the traceback blob, as other wrap failures are logged. If this write
        fails too, nothing more is tried: the escalation stands without it."""
        with contextlib.suppress(Exception):
            ports, _ = self._bound()
            tb = "".join(traceback.format_exception(exc))
            await ports.append(kinds.DECISION_MADE, {
                "interceptor": "rollback@1", "hook": Hook.WRAP_TOOL.value, "verdict": "Deny",
                "reason": f"host_error:{type(exc).__name__}", "latency_ms": 0, "mode": "enforce", "effective": "Deny",
                "args_hash": call.args_hash, "tool": call.name, "call_id": call.id, "stage": stage,
                "error": f"{type(exc).__name__}: {exc}",
            }, step_id=step_id, blobs={"traceback": ports.put_bytes(tb.encode("utf-8"))})

    async def receipt(
        self, call: ToolCall, finding: Finding, rb: RollbackResult | None, *, step_id: str | None
    ) -> Receipt:
        """The receipt to the model (design 6.6), written as receipt.emitted{call_id, receipt}: state-oriented
        (expected versus observed, from the finding's diff and the logged clock readings), what the harness did,
        the manifest's recovery tools and explicit permission to stop or escalate."""
        ports, _ = self._bound()
        polls, secs = finding.settle_attempts, self._elapsed.get((step_id, call.id), 0.0)
        checks = [
            f"expected {d.get('path')} = {_shown(d.get('expected', 'readable'))}; observed "
            f"{_shown(d.get('observed'))} after {polls} polls over {secs:.1f} s"
            for d in finding.diff
        ] or [f"no difference recorded after {polls} polls over {secs:.1f} s"]
        if rb is not None:
            action = "rolled back to snapshot; rollback verified" if rb.verified else \
                "rollback attempted; rollback NOT verified"
        else:
            action = "none (outcome unknown; not rolled back)" if finding.outcome == "unknown" else "none"
        receipt = Receipt(
            call=f"{call.name}#{call.id}", outcome=finding.outcome, certainty=finding.certainty,
            state_check="; ".join(checks), harness_action=action, recovery_tools=tuple(call.manifest.recovery_tools),
            you_may=YOU_MAY,
        )
        await ports.append(kinds.RECEIPT_EMITTED, {"call_id": call.id, "receipt": receipt.to_json()}, step_id=step_id)
        return receipt
