"""The two artifact tools of server `gavel` (M4a C10, §8.4): read_artifact and grep_artifact.

A spilled model-call result is shown as a preview and a handle `art:<step_id>:<call_id>` (gavel/core/render.py).
These local tools read the whole viewed text back from the event log: they are impl `local`, risk read, and never
reach a server or PowerShell. The Pipeline runs them through its local route, so the Dispatcher logs each call and
replay serves their recorded results (no tool runs in replay). Their own results are never spilled.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence

from gavel.core import kinds
from gavel.core.events import Event
from gavel.core.render import artifact_handle
from gavel.core.views import ResultView, bounded_lines, viewed_text
from gavel.intercept.contract import TransportResult
from gavel.models.base import ToolSpec

READ_LIMIT, READ_MAX_LINES, MAX_CHARS, GREP_MAX_LINES = 50, 200, 16_000, 50

READ_ARTIFACT = ToolSpec(
    name="read_artifact",
    description=(
        "Read lines of a long tool output that Gavel shortened. handle is the Handle Gavel gave (art:...); offset "
        "is the first line to read, counting from 0 (default 0); limit is how many lines (default 50, at most 200)."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "handle": {"type": "string"},
            "offset": {"type": "integer", "minimum": 0},
            "limit": {"type": "integer", "minimum": 1, "maximum": READ_MAX_LINES},
        },
        "required": ["handle"],
    },
)
GREP_ARTIFACT = ToolSpec(
    name="grep_artifact",
    description=(
        "Find the lines of a long tool output that Gavel shortened which contain some text (plain text, not a "
        "pattern; case is ignored). handle is the Handle Gavel gave (art:...). Shows at most 50 lines."
    ),
    input_schema={
        "type": "object",
        "properties": {"handle": {"type": "string"}, "text": {"type": "string"}},
        "required": ["handle", "text"],
    },
)
ARTIFACT_SPECS = (READ_ARTIFACT, GREP_ARTIFACT)


def resolve_handle(events: Sequence[Event], handle: str, views: Mapping[str, ResultView] | None = None) -> str | None:
    """The viewed text (as render shows it before spill) of the model-call tool.result whose (step_id, call_id) the
    handle names, else None."""
    for e in events:
        p = e.payload
        if (e.kind == kinds.TOOL_RESULT and p.get("purpose", "model_call") == "model_call" and "call_id" in p
                and artifact_handle(e.step_id, p["call_id"]) == handle):
            return viewed_text(p, views or {})
    return None


def _count(value: object, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


def _error(text: str) -> TransportResult:
    return TransportResult(text, True, {})


def artifact_tools(
    events: Callable[[], Sequence[Event]], views: Mapping[str, ResultView]
) -> dict[str, Callable[[dict], TransportResult]]:
    """The two tools, by name, over the log as it stands when each is called. Each returns a TransportResult, so an
    unknown handle or bad arguments is an is_error result the model sees."""

    def text_of(handle: str) -> str | None:
        return resolve_handle(events(), handle, views)

    def read_artifact(args: dict) -> TransportResult:
        handle, offset, limit = args.get("handle"), args.get("offset", 0), args.get("limit", READ_LIMIT)
        if not isinstance(handle, str) or not _count(offset, 0) or not _count(limit, 1):
            return _error("read_artifact takes handle (a string), offset (an integer >= 0) and limit (an integer >= 1)")
        if (text := text_of(handle)) is None:
            return _error(f"no artifact with handle {handle}")
        lines = text.split("\n")  # as spill splits, so the preview's line numbers hold here
        if offset >= len(lines):
            return TransportResult(f"no lines at offset {offset} of {len(lines)}", False, {})
        window = lines[offset:offset + min(limit, READ_MAX_LINES)]
        shown = bounded_lines(window, READ_MAX_LINES, MAX_CHARS)
        last = offset + len(shown)
        cut = f" (line {last} cut)" if shown[-1] != window[len(shown) - 1] else ""
        return TransportResult("\n".join([f"lines {offset + 1}-{last} of {len(lines)}{cut}:", *shown]), False, {})

    def grep_artifact(args: dict) -> TransportResult:
        handle, needle = args.get("handle"), args.get("text")
        if not isinstance(handle, str) or not isinstance(needle, str):
            return _error("grep_artifact takes handle (a string) and text (a string)")
        if (text := text_of(handle)) is None:
            return _error(f"no artifact with handle {handle}")
        folded = needle.casefold()  # a literal substring, never a regex: the model cannot hang the harness
        found = [(i, line) for i, line in enumerate(text.split("\n"), start=1) if folded in line.casefold()]
        hits = [f"{i}: {line}" for i, line in found]
        shown = bounded_lines(hits, GREP_MAX_LINES, MAX_CHARS)
        cut = f", line {found[len(shown) - 1][0]} cut" if shown and shown[-1] != hits[len(shown) - 1] else ""
        return TransportResult("\n".join([f"{len(hits)} matching lines ({len(shown)} shown{cut}):", *shown]),
                               False, {})

    return {"read_artifact": read_artifact, "grep_artifact": grep_artifact}
