"""InProcessChangeExecutor (design 4.11): the safe-change loop inside Gavel, over the probes (M3b: WinSim).

Task 10 lands preview (design 6.2) and snapshot (6.3), Task 11 verify (6.5); dispatch (Task 12b), rollback and
receipt (Task 13b) follow. Every probe runs in order, one at a time, so a replay's harness reads land at the
recorded seqs. Per-call state is keyed by (step_id, call.id) (C7) and every event carries step_id.
"""

from __future__ import annotations

import functools
from typing import TYPE_CHECKING, Any, Literal

from gavel.change.probes import McpProbes, Probes
from gavel.change.settle import derive_stability, settle_and_verify
from gavel.change.templates import derive_inverse, expand_effects, expand_resources, render_preview
from gavel.change.types import (
    DispatchResult,
    ExecutorPorts,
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

if TYPE_CHECKING:
    from collections.abc import Callable

    from gavel.intercept.contract import ApprovalToken, Finding, ToolCall
    from gavel.tools.registry import ToolRegistry

# What the scope row of a resource holds: each probe's fields, merged (svc_dependents under "dependents").
_ROW_PROBES = ("svc_state", "svc_config", "svc_dependents")


def _joined(names: list[str]) -> str:
    return ", ".join(names) if names else "none"


class InProcessChangeExecutor:
    authority: Literal["gavel", "broker"] = "gavel"

    def __init__(
        self,
        registry: ToolRegistry,
        *,
        clock: SettleClock | None = None,
        probes_factory: Callable[..., Probes] = McpProbes,
    ) -> None:
        self.registry = registry
        self.clock: SettleClock = clock if clock is not None else MonotonicClock()
        self._probes_factory = probes_factory
        self._ports: ExecutorPorts | None = None
        self._probes: Probes | None = None
        self._previews: dict[tuple[str | None, str, str], Preview] = {}

    def bind(self, ports: ExecutorPorts) -> None:
        if self._ports is not None:
            raise RuntimeError("executor is already bound")
        self._ports = ports
        self._probes = self._probes_factory(ports.read)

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
        return SnapshotRef(ref=ref, scope=scope, inverse=inverse, reversible=reversible, recovery=recovery,
                           triggers=triggers)

    # --- later tasks ----------------------------------------------------------------------------------

    async def dispatch(
        self, call: ToolCall, token: ApprovalToken | None, snap: SnapshotRef | None, send: Any, *,
        step_id: str | None, shadow: bool = False,
    ) -> DispatchResult:
        if shadow:
            raise ShadowWrite("dispatch")
        raise NotImplementedError("ChangeExecutor.dispatch lands in M3b Task 12b")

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
        self, call: ToolCall, dispatched: DispatchResult, snap: SnapshotRef | None, *, step_id: str | None
    ) -> Finding:
        """Settle then verify (design 6.5), whatever the transport result said: an error result can hide a slow
        success or a late commit. Reads the snapshot scope (plus the expected resources) with the verifier's
        probes and the snapshot's; with no snapshot (Task 13a), the expected effects only, without collateral."""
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

        return await settle_and_verify(
            call, m.settle, effects, invariants, snap, read_scope, self.clock,
            functools.partial(ports.append, step_id=step_id), stability,
        )

    async def rollback(
        self, call: ToolCall, finding: Finding, snap: SnapshotRef | None, *, step_id: str | None, shadow: bool = False
    ) -> RollbackResult:
        if shadow:
            raise ShadowWrite("rollback")
        raise NotImplementedError("ChangeExecutor.rollback lands in M3b Task 13b")

    async def receipt(
        self, call: ToolCall, finding: Finding, rb: RollbackResult | None, *, step_id: str | None
    ) -> Receipt:
        raise NotImplementedError("ChangeExecutor.receipt lands in M3b Task 13b")
