"""Approval and escalation cards (design 4.7, 6.2, 9.6): evidence from probed facts and the manifest, never prose.

The model's own text reaches a card only as agent_says, which the CLI prints as "(unverified)".
"""

from __future__ import annotations

import copy
from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from gavel.change.rows import kind_of
from gavel.intercept.contract import (
    APPROVAL_LABEL,
    PICK_PREFIXES,
    ApprovalCard,
    Escalate,
    ToolCall,
    ToolOutcome,
)

if TYPE_CHECKING:
    from gavel.change.types import Preview
    from gavel.tools.manifest import ToolManifest

PROVENANCE = "not checked (taint gate: M8)"
DOT = " · "
COMPENSATE_LABEL = "Offered to you (Gavel will not do this): "


def _label(field: str) -> str:
    """start_mode -> StartMode, as Windows names the property."""
    return "".join(part.capitalize() for part in field.split("_"))


def _change(manifest: ToolManifest, facts: dict) -> str:
    """The target's unconditional expected effects, from the manifest, against the probed current values."""
    target = f"service:{facts.get('name')}"
    rows = [
        f"{_label(e.field)} {facts.get(e.field, '?')} -> {e.equals}"
        for e in manifest.expected_effect
        if e.when is None and e.equals is not None and e.resource.replace("{name}", str(facts.get("name"))) == target
    ]
    return DOT.join(rows) or "none declared"


def _resource_evidence(kind: str, f: dict, preview: Preview) -> dict[str, str]:
    """A task or process card (M4b-1 D10, D11): the target from the facts, the change as the preview's D17 text."""
    if kind == "task":
        target = f'task "{f.get("path")}{f.get("name")}"'
        now = DOT.join([f"State {f.get('state')}", f"NextRun {f.get('next_run')}",
                        f"RunningInstances {f.get('running_instances')}"])
    else:
        target = f'process {f.get("pid")} "{f.get("name")}" ({f.get("path")})'
        now = DOT.join([f"StartTime {f.get('start_time')}", f"Owner {f.get('owner')}"])
    undo = "; ".join(preview.undo) + " (derived before execution)" if preview.undo else "none derived"
    return {"target": target, "now": now, "change": DOT.join(preview.text.splitlines()),
            "collateral": "not assessed",  # no dependents probe for a task or a process: never claim "none"
            "undo": undo, "provenance": PROVENANCE}


def evidence(call: ToolCall, preview: Preview) -> dict[str, str]:
    """The pre-execution card's evidence (design 6.2) from the preview's facts and the manifest."""
    f = preview.facts
    if (kind := kind_of(call.manifest)) != "service":
        return _resource_evidence(kind, f, preview)
    name = f.get("name", call.args.get("name"))
    target = f'service "{name}"' + (f" ({f['display_name']})" if f.get("display_name") else "")
    running = [str(d) for d in f.get("running_dependents") or []]
    force = f.get("force") is True
    collateral = f"running dependents: {', '.join(running) or 'none'}"
    if "force" in call.manifest.args_policy or "force" in call.args:  # only a tool that has a force argument
        collateral = f"-Force={'true' if force else 'false'}{DOT}{collateral}"
    if force and running:
        collateral += " (will also stop)"
    undo = "; ".join(preview.undo) + " (derived before execution)" if preview.undo else "none derived"
    return {
        "target": target,
        "now": DOT.join(f"{_label(k)} {f[k]}" for k in ("status", "start_mode") if k in f),
        "change": _change(call.manifest, f),
        "collateral": collateral,
        "undo": undo,
        "provenance": PROVENANCE,
    }


# The plain words for a pick or clarification code, for display only (R27, R28): card.reasons keep the codes.
PICK_TEXT = {"pick_target:": "'{field}' does not name exactly one service: pick the target.",
             "clarify:": "'{field}' is ambiguous: clarify the target."}


def _reason_text(reason: str) -> str:
    """A host_error:* escalation is ArgValidate's own fault (fail closed by risk, 7.6): say validation did not run."""
    if reason.startswith("host_error:"):
        return f"Validation did not run (Gavel's argument check failed: {reason}). Check the arguments yourself."
    return reason


def reason_display(reason: str) -> str:
    """How a card reason is shown: a pick_target:/clarify: code becomes its plain sentence; anything else as is."""
    for prefix, text in PICK_TEXT.items():
        if reason.startswith(prefix):
            return text.format(field=reason[len(prefix):])
    return reason


def pick_field(card: ApprovalCard) -> str | None:
    """The argument a pick card asks about, from its structured pick_target:<field> or clarify:<field> code (the
    first colon splits it; never from display text). None: the card carries no pick code."""
    for reason in card.reasons:
        if reason.startswith(PICK_PREFIXES) and (field := reason.split(":", 1)[1]):
            return field
    return None


def build_card(
    call: ToolCall, escalations: Sequence[Escalate], *, preview: Preview | None = None,
    agent_says: str | None = None, used: int = 0, limit: int = 0,
) -> ApprovalCard:
    sem = next((e.card.preview for e in escalations if e.card is not None and e.card.preview), None)
    # D13 (P21): a pick's candidates come from its Escalate's card stub, as a semantic transform's preview does; a card
    # that asks which target offers only edit and reject (F2).
    picked = next((e.card.candidates for e in escalations if e.card is not None and e.card.candidates), ())
    pick = any(e.reason.startswith(PICK_PREFIXES) for e in escalations)
    return ApprovalCard(
        tool=call.name,
        args=copy.deepcopy(call.args),
        args_hash=call.args_hash,
        reasons=tuple(_reason_text(e.reason) for e in escalations),
        label=APPROVAL_LABEL,
        preview=copy.deepcopy(sem) if sem else None,
        risk=call.manifest.risk,
        reversibility=call.manifest.reversibility,
        evidence=evidence(call, preview) if preview is not None else None,
        agent_says=agent_says,
        escalations=(used, limit),
        options=("edit", "reject") if pick else ("approve", "edit", "reject"),
        candidates=copy.deepcopy(picked),
    )


def _at(observed: dict, path: str) -> Any:
    res, _, field = path.rpartition(".")
    row = observed.get(res)
    return row.get(field) if isinstance(row, dict) else None


def _rollback(outcome: ToolOutcome) -> str:
    if outcome.rollback_verified is None:
        return "not run"
    if outcome.rolled_back:
        return "ran, verified" if outcome.rollback_verified else "ran, NOT verified"
    return "attempted, NOT verified"  # the rollback raised part-way: some actions may have run


def build_escalation_card(
    call: ToolCall, outcome: ToolOutcome, open_entries: list[dict], used: int, limit: int, *,
    elapsed_s: float | None = None, compensate: str | None = None,
) -> ApprovalCard:
    """The post-execution escalation card (design 9.6): the finding's expected-versus-observed diff, the settle
    history, whether the rollback ran and verified, and the open ledger entries. Two options: continue or halt.
    `compensate` (D14) is the manifest's offer to the human, filled from the snapshot: shown, never executed."""
    f = outcome.finding
    expected = dict(f.expected) if f is not None else {}
    observed = {p: _at(f.observed, p) for p in expected} if f is not None else {}
    if f is None:
        settle = "no settle (no finding)"
    else:
        polls = f"{f.settle_attempts} poll{'' if f.settle_attempts == 1 else 's'}"
        span = f" over {elapsed_s:.1f} s" if elapsed_s is not None else ""  # as the receipt (6.6)
        settle = f"{polls}{span}; last {next(iter(observed.values()), None)}"
    finding = {
        "outcome": outcome.status,
        "certainty": f.certainty if f is not None else "no finding",
        "response": outcome.response,
        "expected": copy.deepcopy(expected),
        "observed": copy.deepcopy(observed),
        "diff": copy.deepcopy(f.diff) if f is not None else [],
        "settle": settle,
        "rollback": _rollback(outcome),
        "open_ledger": copy.deepcopy(open_entries),
    }
    if compensate is not None:
        finding["compensate"] = f"{COMPENSATE_LABEL}{compensate}"
    return ApprovalCard(
        tool=call.name,
        args=copy.deepcopy(call.args),
        args_hash=call.args_hash,
        reasons=(f"6.7 response {outcome.response}",),
        label=APPROVAL_LABEL,
        kind="post_execution",
        risk=call.manifest.risk,
        reversibility=call.manifest.reversibility,
        escalations=(used, limit),
        finding=finding,
        options=("approve", "reject"),
    )
