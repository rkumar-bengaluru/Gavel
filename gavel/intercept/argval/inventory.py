"""Live-inventory repair and the human pick (design 4.6, 7.6; M6 D13): ArgValidate's last check.

The target argument (the one whose policy declares `inventory`) is matched against the inventory the batch
prefetched. A value equal to a row's name under casefold is exact: Windows service names are case-insensitive, so the
call passes unchanged. Otherwise a read is repaired when one candidate stands out (a semantic Transform; the render
leaves a note), else denied with the list. A write or destructive call is never transformed: any candidate makes it a
pick (an Escalate that ends the chain and that only edit or reject may answer); none denies it. Services only in M6:
7.6 step 1's path normalisation and step 2's task paths and process names are deferred (F26).

Every machine-supplied name, and the value as given, reaches the model through the floor's shown_ascii (F21).
"""

from __future__ import annotations

import copy
from collections.abc import Sequence
from difflib import SequenceMatcher

from gavel.change.inventory import InventoryRow
from gavel.intercept.argval.finding import ArgFinding
from gavel.intercept.contract import (
    APPROVAL_LABEL,
    ApprovalCard,
    Deny,
    Escalate,
    ToolCall,
    Transform,
    Verdict,
)
from gavel.intercept.floor import shown_ascii

REPAIR = 0.9  # a read is repaired to the one candidate at or above this ...
RIVAL = 0.8  # ... when no other candidate reaches this
LISTED = 0.75  # a row is a candidate at or above this
MAX_CANDIDATES = 5


def _n(s: str) -> str:
    """Casefolded, with every character that is not a letter or a digit removed."""
    return "".join(c for c in s.casefold() if c.isalnum())


def score(value: str, row: InventoryRow) -> float:
    """1.0 when n(value) equals n(name) or n(display_name), else the better SequenceMatcher ratio of the two. An
    empty n(value) (or an empty normalised name) never matches."""
    v = _n(value)
    names = [n for n in (_n(row.name), _n(row.display_name)) if n]
    if not v or not names:
        return 0.0
    if v in names:
        return 1.0
    return max(SequenceMatcher(None, v, n).ratio() for n in names)


def candidates(value: str, rows: Sequence[InventoryRow]) -> tuple[tuple[InventoryRow, float], ...]:
    """The rows scoring at least LISTED, best first, then by name; at most MAX_CANDIDATES."""
    scored = [(r, s) for r in rows if (s := score(value, r)) >= LISTED]
    return tuple(sorted(scored, key=lambda t: (-t[1], t[0].name))[:MAX_CANDIDATES])


def _escape(key: str) -> str:
    return key.replace("~", "~0").replace("/", "~1")


def check(call: ToolCall, field: str, value: str, rows: Sequence[InventoryRow]) -> Verdict | None:
    """ArgValidate's verdict for the target `value` of argument `field`, or None (abstain) when it is exact."""
    if any(r.name.casefold() == value.casefold() for r in rows):
        return None
    found = candidates(value, rows)
    names = tuple(r.name for r, _ in found)
    shown = shown_ascii(value)
    if call.manifest.risk == "read":
        if found and found[0][1] >= REPAIR and all(s < RIVAL for _, s in found[1:]):
            patch = [{"op": "replace", "path": f"/{_escape(field)}", "value": found[0][0].name}]
            return Transform(patch=patch, reason="inventory_repair", semantic=True)
        return _unknown(field, shown, names)
    if not found:
        return _unknown(field, shown, names)
    reason = f"pick_target:{field}"
    text = f"'{shown}' does not name exactly one service on this machine; the human picks the target."
    stub = ApprovalCard(
        tool=call.name, args=copy.deepcopy(call.args), args_hash=call.args_hash, reasons=(reason,),
        label=APPROVAL_LABEL, options=("edit", "reject"), candidates=tuple(r.as_payload() for r, _ in found),
    )
    return Escalate(reason, stub, finding=ArgFinding(field, text, names).as_payload())


def _unknown(field: str, shown: str, names: tuple[str, ...]) -> Deny:
    text = f"'{shown}' is not a service on this machine."
    if names:
        text = f"{text[:-1]}. Did you mean: {', '.join(shown_ascii(n) for n in names)}?"
    return Deny("unknown_target", model_message=text, finding=ArgFinding(field, text, names).as_payload())
