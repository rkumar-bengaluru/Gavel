"""The response policy by outcome, certainty and risk (design 6.7).

plan_response is the table itself; response_for adds the fail-closed rule that a rollback needs a reversible
snapshot; after_rollback is its last row (a rollback whose own verification failed halts).
"""

from __future__ import annotations

from typing import TYPE_CHECKING, Literal

if TYPE_CHECKING:
    from gavel.intercept.contract import Finding

Response = Literal[
    "allow", "receipt", "rollback_receipt", "rollback_escalate", "receipt_escalate", "escalate", "ledger_receipt",
    "ledger_escalate", "halt_escalate",
]
ESCALATING: frozenset[str] = frozenset(
    {"rollback_escalate", "receipt_escalate", "escalate", "ledger_escalate", "halt_escalate"}
)
# inverse_op, and snapshot_restore from M4b-1 (D13: the scheduler XML restore runs as a gavel-actions harness action).
REVERSIBLE = ("inverse_op", "snapshot_restore")

# Columns: a reversible write, a reversible destructive call, an irreversible one (risk read is answered first).
_MISMATCH_EXACT: dict[str, Response] = {"write": "rollback_receipt", "destructive": "rollback_escalate",
                                        "irreversible": "escalate"}
_MISMATCH_HEURISTIC: dict[str, Response] = {"write": "receipt_escalate", "destructive": "escalate",
                                            "irreversible": "escalate"}
_UNKNOWN: dict[str, Response] = {"write": "ledger_receipt", "destructive": "ledger_escalate",
                                 "irreversible": "ledger_escalate"}


def plan_response(risk: str, reversibility: str | None, outcome: str, certainty: str, inherited: bool = False
                  ) -> Response:
    """Design 6.7, exactly. An outcome or certainty outside the table raises ValueError (never a guess). An inherited
    outcome (M4b-1 D19, F3: an entry a dead run left open, or one re-reconciled after its own call's response) is
    escalate, never a rollback or a retry: nobody in this run approved that call for one."""
    if outcome not in ("verified", "mismatch", "unknown") or certainty not in ("exact", "heuristic"):
        raise ValueError(f"no 6.7 response for outcome {outcome!r}, certainty {certainty!r}")
    if outcome == "verified":
        return "allow"
    if inherited:
        return "escalate"
    if risk == "read":
        return "receipt"
    if risk not in ("write", "destructive"):
        raise ValueError(f"no 6.7 response for risk {risk!r}")
    column = risk if reversibility in REVERSIBLE else "irreversible"
    if outcome == "unknown":
        return _UNKNOWN[column]
    return (_MISMATCH_EXACT if certainty == "exact" else _MISMATCH_HEURISTIC)[column]


def response_for(risk: str, reversibility: str | None, finding: Finding) -> Response:
    """plan_response for a finding; a rollback response for a call whose snapshot is missing or not reversible
    (finding.rollback_available is false) is escalate (fail closed)."""
    response = plan_response(risk, reversibility, finding.outcome, finding.certainty)
    if response.startswith("rollback_") and not finding.rollback_available:
        return "escalate"
    return response


def after_rollback(response: Response, verified: bool) -> Response:
    """The last row of 6.7: a rollback whose own verification failed halts and escalates."""
    return "halt_escalate" if response.startswith("rollback_") and not verified else response
