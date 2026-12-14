"""Whether a `-m` expression positively opts in to the live model run."""

from __future__ import annotations

from _pytest.mark.expression import Expression


def live_opted_in(markexpr: str) -> bool:
    """True iff the expression holds for the marks {live, windows_host} and fails for {windows_host} alone."""
    if not markexpr or not markexpr.strip():
        return False
    expr = Expression.compile(markexpr)
    return expr.evaluate(lambda name: name in {"live", "windows_host"}) and not expr.evaluate(
        lambda name: name == "windows_host")
