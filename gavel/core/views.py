"""Result views (render policy v3, M4a C9): how a tool's raw result text is shown to the model.

The log keeps the server's raw text; render applies the view, so it stays a pure function of the log (§8.1). A
view names enum integers (WAM under PowerShell 5.1 reports them as ints) and gives list-only tools one shape (WAM
returns an object for one item and null for none). The mojibake detector flags mis-decoded text; it never fixes it.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

MOJIBAKE = re.compile("(Ã[\x80-\xbf]|Â[\x80-\xbf]|â€|�)")  # C9
MOJIBAKE_LINE = ("[Gavel: this output contains character sequences that look mis-decoded; names in it may be "
                 "garbled.]")


@dataclass(frozen=True)
class ResultView:
    """enums: JSON key (spelled as the server spells it) -> {int: name}; as_list: an object or null becomes a list."""

    enums: Mapping[str, Mapping[int, str]]
    as_list: bool


def looks_mojibake(text: str) -> bool:
    return MOJIBAKE.search(text) is not None


def apply_view(view: ResultView | None, text: str) -> str:
    """The viewed text: `text` unchanged when there is no view or it is not JSON; else the JSON with enum ints named
    at any depth (an unknown int is left as it is), an object made [object] and null made [] under as_list (a
    string or number is left as it is), laid out as WAM
    lays it out (indent 2, non-ASCII kept) so line-based reads still work. Anything that cannot be re-encoded as
    UTF-8 or is nested too deeply to walk is shown raw."""
    if view is None:
        return text
    try:
        obj = _name_enums(json.loads(text), view.enums)
        if view.as_list and obj is None:
            obj = []
        elif view.as_list and isinstance(obj, dict):
            obj = [obj]
        out = json.dumps(obj, ensure_ascii=False, indent=2)
        out.encode("utf-8")
    except (ValueError, RecursionError):  # JSONDecodeError and UnicodeEncodeError are ValueErrors
        return text
    return out


def _name_enums(obj: object, enums: Mapping[str, Mapping[int, str]]) -> object:
    if isinstance(obj, list):
        return [_name_enums(v, enums) for v in obj]
    if not isinstance(obj, dict):
        return obj
    out = {}
    for k, v in obj.items():
        table = enums.get(k)
        if table is not None and isinstance(v, int) and not isinstance(v, bool) and v in table:
            out[k] = table[v]
        else:
            out[k] = _name_enums(v, enums)
    return out


def viewed_text(payload: Mapping, views: Mapping[str, ResultView]) -> str:
    """A model-call tool.result's text as the model is shown it, before spill and the mojibake line: an error or a
    substituted result (a wrap's text, not the server's) as it came, a server result through its tool's view."""
    if payload["is_error"] or payload.get("origin") == "substituted":
        return payload["text"]
    return apply_view(views.get(payload.get("name", "")), payload["text"])


def bounded_lines(lines: Sequence[str], max_lines: int, max_chars: int) -> list[str]:
    """At most max_lines of `lines`, whose newline join is at most max_chars long: the line that would pass the
    character budget is cut to fit and ends with "…", and nothing follows it (spill and the artifact tools, C10)."""
    out: list[str] = []
    used = 0
    for line in lines[:max_lines]:
        room = max_chars - used - (1 if out else 0)
        if len(line) <= room:
            out.append(line)
            used += len(line) + (1 if len(out) > 1 else 0)
            continue
        if room >= 1:
            out.append(line[:room - 1] + "…")
        break
    return out
