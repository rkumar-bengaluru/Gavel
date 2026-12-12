"""Facts a verified change leaves for the model (design 6.5, 6.6): which other resources it changed.

Pure functions over the expanded effects and the snapshot scope rows. The lists are logged on
`verification.completed`, so their order is part of exact replay: effect order, never a set or dict order.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from gavel.tools.manifest import Effect


def also_changed(
    effects: Sequence[tuple[str, Effect]], before: Mapping[str, Mapping[str, str]], primary: str,
) -> list[dict]:
    """{resource, field, from, to} for each expected effect on a resource other than `primary` whose snapshot value
    is present and differs from the expected one, in effect order. Resources compare case-insensitively (scope keys
    use the canonical service name, effect resources expand from the call args); values compare as str."""
    rows = {k.casefold(): v for k, v in before.items()}
    out: list[dict] = []
    seen: set[tuple[str, str]] = set()
    for res, e in effects:
        if res.casefold() == primary.casefold() or e.equals is None:
            continue
        key = (res.casefold(), e.field)
        row = rows.get(key[0])
        if key in seen:
            continue
        if row is None or e.field not in row:
            continue
        was = row[e.field]
        if str(was) != str(e.equals):
            seen.add(key)
            out.append({"resource": res, "field": e.field, "from": str(was), "to": str(e.equals)})
    return out
