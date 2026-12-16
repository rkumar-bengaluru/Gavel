"""Fail closed by risk for ArgValidate's own faults (design 4.5, 7.6; M6 D12, F5)."""

from __future__ import annotations

from collections.abc import Collection

from gavel.intercept.builtin.arg_validate import ArgValidate
from gavel.intercept.contract import Deny, Escalate, InterceptContext, Interceptor, Verdict


def fail_closed(
    i: Interceptor, verdict: Verdict | None, ctx: InterceptContext, ids: Collection[str]
) -> tuple[Verdict | None, bool]:
    """(verdict, fault). A host error from an interceptor whose id is in `ids` **and** that is an ArgValidate is a
    fault; on a tool with risk other than read it becomes an Escalate with the same reason. Only the type decides,
    never an attribute, so no other interceptor can turn its own host error into a liftable escalation (P20)."""
    fault = (
        i.id in ids and isinstance(i, ArgValidate)
        and isinstance(verdict, Deny) and verdict.reason.startswith("host_error:")
    )
    if fault and ctx.tool is not None and ctx.tool.manifest.risk != "read":
        return Escalate(verdict.reason), True  # type: ignore[union-attr]
    return verdict, fault
