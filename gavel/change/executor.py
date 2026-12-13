"""InProcessChangeExecutor (design 4.11): the safe-change loop inside Gavel, over the probes (M3b: WinSim).

Task 10 lands preview (design 6.2) and snapshot (6.3), Task 11 verify (6.5), Task 12b dispatch and the ledger
(6.8), Task 13b rollback and the receipt (6.6, 6.7). Every probe runs in order, one at a time, so a replay's harness
reads land at the recorded seqs. Per-call state is keyed by (step_id, call.id) (C7) and every event carries
step_id (a ledger event, the step of the call that opened its entry).
"""

from __future__ import annotations

import contextlib
import json
import traceback
from typing import TYPE_CHECKING, Any, Literal

from gavel.change.probes import McpProbes, Probes
from gavel.change.settle import derive_stability, settle_and_verify
from gavel.change.templates import derive_inverse, expand_effects, expand_resources, render_preview
from gavel.change.types import (
    DispatchResult,
    ExecutorPorts,
    InverseAction,
    MonotonicClock,
    Preview,
    ProbeError,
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
from gavel.tools.manifest import Effect

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Sequence

    from gavel.core.ledger import LedgerHook
    from gavel.intercept.contract import ApprovalToken, Finding, TransportResult
    from gavel.tools.manifest import Settle
    from gavel.tools.registry import ToolRegistry
    from gavel.tools.servers import ServerSpec

# What the scope row of a resource holds: each probe's fields, merged (svc_dependents under "dependents").
_ROW_PROBES = ("svc_state", "svc_config", "svc_dependents")


YOU_MAY = "stop and call escalate(reason) if you cannot make progress"


def _joined(names: list[str]) -> str:
    return ", ".join(names) if names else "none"


def _shown(v: Any) -> str:
    """A receipt value: a string as it is, anything else as JSON."""
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def _scope_row(snap: SnapshotRef, name: Any) -> dict | None:
    if not isinstance(name, str):
        return None
    key = f"service:{name}".lower()
    return next((r for k, r in snap.scope.items() if k.lower() == key), None)


class InProcessChangeExecutor:
    authority: Literal["gavel", "broker"] = "gavel"

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        clock: SettleClock | None = None,
        probes_factory: Callable[..., Probes] = McpProbes,
        servers: Sequence[ServerSpec] = (),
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

    def bind(self, ports: ExecutorPorts) -> None:
        if self._ports is not None:
            raise RuntimeError("executor is already bound")
        self._ports = ports
        default = self._probes_factory is McpProbes
        self._probes = McpProbes.for_servers(ports.read, self._servers) if default else self._probes_factory(ports.read)
        self._ledger = Ledger(self._ledger_append)  # the executor owns the run's ledger (design 4.11)

    @property
    def ledger(self) -> Ledger:
        if self._ledger is None:
            raise RuntimeError("executor is not bound to a pipeline")
        return self._ledger

    async def _ledger_append(self, kind: str, payload: dict) -> Any:
        """A ledger event, under the step of the call that opened its entry."""
        ports, _ = self._bound()
        return await ports.append(kind, payload, step_id=self._step_of.get(payload.get("intent_key", "")))

    def fingerprint(self) -> dict:
        return {"id": "inprocess", "authority": "gavel"}

    def _bound(self) -> tuple[ExecutorPorts, Probes]:
        if self._ports is None or self._probes is None:
            raise RuntimeError("executor is not bound to a pipeline")
        return self._ports, self._probes

    # --- probing --------------------------------------------------------------------------------------

    async def _row(self, probes: Probes, plan: list[str], name: str) -> dict[str, Any]:
        """One resource's fields from the plan's row probes, in plan order; the reported names must agree."""
        row: dict[str, Any] = {}
        for probe in (p for p in plan if p in _ROW_PROBES):
            value = await getattr(probes, probe)(name)
            if probe == "svc_dependents":
                row["dependents"] = value
                continue
            if "name" in row and value["name"] != row["name"]:
                raise ProbeError(probe, name, f"reported {value['name']!r}, not {row['name']!r}")
            row |= value
        if "name" not in row:
            raise TemplateError("the plan has no probe that reports the service name")
        if name.lower() != row["name"].lower():
            raise ProbeError(plan[0], name, f"reported another service: {row['name']!r}")
        return row

    # --- preview (design 6.2) -------------------------------------------------------------------------

    async def preview(self, call: ToolCall, *, step_id: str | None) -> Preview:
        """The state-derived preview from manifest.preview's probes (svc_dependents always), logged as
        preview.generated with the Preview as blob `preview`, and cached for SnapshotWrap."""
        ports, probes = self._bound()
        plan = call.manifest.preview
        if plan is None or plan.render is None:
            raise TemplateError(f"{call.name} has no preview template")
        name = call.args.get("name")
        if not isinstance(name, str):
            raise TemplateError("the call has no service name")
        probe_list = [*plan.probes, *([] if "svc_dependents" in plan.probes else ["svc_dependents"])]
        row = await self._row(probes, probe_list, name)
        dependents = [{"name": d["name"], "status": d["status"]} for d in row["dependents"]]
        force = call.args.get("force", False)
        if not isinstance(force, bool):
            raise TemplateError(f"force must be a boolean, got {force!r}")
        facts: dict[str, Any] = {k: row[k] for k in ("name", "display_name", "status", "start_mode") if k in row}
        facts |= {
            "dependents": dependents,
            "running_dependents": [d["name"] for d in dependents if d["status"] == "Running"],
            "force": force,
        }
        running = _joined(facts["running_dependents"])
        values = {k: str(v) for k, v in facts.items() if isinstance(v, str | bool | int | float)}
        values |= {
            "dependents": _joined([d["name"] for d in dependents]),
            "running_dependents": running,
            "force_note": f"-Force will also stop: {running}" if force else "Will fail if running dependents exist.",
        }
        text = render_preview(plan.render, values).rstrip("\n")
        scope = {f"service:{facts['name']}": {**row, "dependents": dependents}}
        undo = derive_inverse(call.manifest.inverse or [], {**call.args, "name": facts["name"]}, scope)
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
        name = call.args.get("name")
        if not isinstance(name, str):
            raise TemplateError("the call has no service name")
        target = await self._row(probes, list(m.snapshot.probes), name)
        resources = expand_resources(list(m.snapshot.scope), call.args, target)
        target_key = f"service:{target['name']}"
        scope: dict[str, dict] = {}
        for res in resources:  # every expanded resource is service:<name> (templates.py)
            if res == target_key:
                scope[res] = target
            else:
                scope[res] = await self._row(probes, list(m.snapshot.probes), res.removeprefix("service:"))
        if target_key not in scope:
            raise TemplateError(f"the snapshot scope does not include the target {target_key}")
        recovery: dict = {}
        triggers: list = []
        if m.settle is not None and m.settle.stability == "derived":
            recovery = await probes.svc_recovery(target["name"])
            triggers = await probes.svc_triggers(target["name"])
        inverse = derive_inverse(m.inverse or [], {**call.args, "name": target["name"]}, scope)
        reversible = m.reversibility == "inverse_op" and bool(inverse)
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
            self._step_of[key] = step_id
            await ledger.open(key, call)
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
        ports, _ = self._bound()
        old = self.ledger.entry(key)
        reason = "unknown_outcome_open" if old is not None and old.state in OPEN else None
        target = call.args.get("name")
        if reason is None and isinstance(target, str):
            others = [e for e in self.ledger.open_on_target(call.server, target) if e.intent_key != key]
            if others and (not approved or any(self._step_of.get(e.intent_key) == step_id for e in others)):
                reason = "open_ledger_same_resource"
        if reason is None:
            return
        await ports.append(kinds.DECISION_MADE, {
            "interceptor": "ledger@1", "hook": Hook.WRAP_TOOL.value, "verdict": "Deny", "reason": reason,
            "latency_ms": 0, "mode": "enforce", "effective": "Deny", "args_hash": call.args_hash, "tool": call.name,
            "call_id": call.id,
        }, step_id=step_id)
        raise DispatchRefused(reason)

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
        preview's facts, else a read now), with running_dependents."""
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
            return {res: await self._row(probes, plan, res.removeprefix("service:")) for res in resources}

        async def append(kind: str, payload: dict, **kw: Any) -> Any:
            if kind == kinds.VERIFICATION_COMPLETED:
                self._elapsed[(step_id, call.id)] = payload["elapsed_s"]  # the receipt's "over <s> s" (6.6)
                if shadow:  # an observation only: it closes nothing
                    payload = {**payload, "shadow": True, "also_changed": []}
            return await ports.append(kind, payload, step_id=step_id, **kw)

        finding = await settle_and_verify(
            call, m.settle, effects, invariants, snap, read_scope, self.clock, append, stability,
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
            name = a.args.get("name")
            before = _scope_row(snap, name)
            if not isinstance(name, str) or before is None:
                raise TemplateError(f"the inverse action {a.to_json()} names no resource in the snapshot scope")
            if (await self._row(probes, plan, name)).get("status") != before.get("status"):
                out.append(a)
        return out

    def _restore_settle(self, call: ToolCall, actions: list[InverseAction], snap: SnapshotRef) -> tuple[Settle, str]:
        """What the restore settles on: the inverse tool's settle spec (the first action's, else the first inverse
        step's), with every pending and terminal status of the original call's, and the longer deadline."""
        m = call.manifest
        tool = (actions or list(snap.inverse))[0].tool if (actions or snap.inverse) else call.name
        inv = self.registry.manifest((call.server, tool))
        base = inv.settle if inv is not None and inv.settle is not None else m.settle
        if base is None or m.settle is None:
            raise TemplateError(f"no settle spec to verify the restore of {call.name}")
        return base.model_copy(update={
            "pending": list(dict.fromkeys([*base.pending, *m.settle.pending])),
            "terminal": list(dict.fromkeys([*base.terminal, *m.settle.terminal])),
            "deadline_s": max(base.deadline_s, m.settle.deadline_s),
        }), tool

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
            manifest = self.registry.manifest((call.server, a.tool))
            if manifest is None:
                raise TemplateError(f"the inverse tool {a.tool} has no manifest")
            action = ToolCall(id=f"{call.id}:rollback:{n}", server=call.server, name=a.tool, args=args,
                              args_hash=sha256_hex(args), manifest=manifest)
            # Refused or failed: its entry is already honest (cancelled or unknown); the restore's read-back decides.
            with contextlib.suppress(Exception):
                await ports.act(action, step_id=step_id, rollback_of=call)
        settle, tool = self._restore_settle(call, actions, snap)
        effects = [(res, Effect(resource=res, field="status", equals=row.get("status")))
                   for res, row in snap.scope.items()]
        plan = list(call.manifest.snapshot.probes) if call.manifest.snapshot is not None else list(_ROW_PROBES)

        async def read_scope() -> dict[str, dict]:
            return {res: await self._row(probes, plan, res.removeprefix("service:")) for res in snap.scope}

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
