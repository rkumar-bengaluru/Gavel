"""Render policy v4: the model request as a pure function of the event log (§8.1).

v2 added the Gavel notes (gavel/core/notes.py): one user message after a step's receipts. v3 (M4a C9) shows each
model-call result through its tool's view (gavel/core/views.py: enum names, list shape) and appends the mojibake
line to a result that looks mis-decoded; the log keeps the raw text. A viewed result above the profile's spill_tokens
is shown as a line- and character-bounded preview plus a handle the artifact tools read (C10, §8.4).

v4 (M6 D11) marks the small-model tool interface: replay refuses every earlier recording. Its rules for phased steps
and failed parses arrive with their triggers (Tasks 9 and 15); a log with none of them renders exactly as v3 did."""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from importlib import resources

from gavel.core.blobs import BlobStore
from gavel.core.canon import sha256_bytes, sha256_hex
from gavel.core.events import Event
from gavel.core.notes import gavel_notes
from gavel.core.views import MOJIBAKE_LINE, ResultView, bounded_lines, looks_mojibake, viewed_text
from gavel.models.base import Message, ModelRequest, ToolCallReq, ToolSpec
from gavel.models.profiles import ModelProfile

RENDER_POLICY = "v4"
SYSTEM_PROMPT_PATH = resources.files("gavel.prompts.system").joinpath("v1.md")
SPILL_TOKENS, PREVIEW_LINES = 2000, 20  # C10 defaults, for a profile that leaves them None
# Tokens are estimated as ceil(len(text) / 4); the preview is cut to spill_tokens * 4 characters in all.
SPILL_LINE = ("[Gavel: output is {lines} lines ({chars} characters); the first {shown} are shown above{cut}. Handle: "
              "{handle}. Read more with read_artifact(handle, offset, limit) or search it with "
              "grep_artifact(handle, text).]")
SPILL_CUT = " (line {shown} is cut; read it whole from offset {offset})"  # {cut} when the last shown line was cut
ARTIFACT_TOOLS = frozenset({"read_artifact", "grep_artifact"})  # their own results are never spilled (C10)
ARTIFACT_ACTOR = "server:gavel"  # ... when the local server `gavel` answered them (not a same-named tool)


@dataclass(frozen=True)
class RenderedRequest:
    request: ModelRequest
    message_hashes: tuple[str, ...]
    render_policy: str = RENDER_POLICY


def load_system_prompt() -> tuple[str, str]:
    raw = SYSTEM_PROMPT_PATH.read_bytes()
    return raw.decode("utf-8"), sha256_bytes(raw)


def render(
    events: Sequence[Event],
    profile: ModelProfile,
    tools: Sequence[ToolSpec],
    blobs: BlobStore,
    *,
    views: Mapping[str, ResultView] | None = None,  # tool name -> its view (gavel/tools/display.py)
) -> RenderedRequest:
    first = next((e for e in events if e.kind == "input.received"), None)
    if first is None:
        raise ValueError("no input.received event")
    messages: list[Message] = [Message(role="user", text=first.payload["text"])]
    # Receipts (design 6.6): a new user turn after the last tool message of their step, in log order. Then that
    # step's Gavel notes (plan C6), all in one user turn.
    receipts: dict[str | None, list[Event]] = {}
    last_tool: dict[str | None, int] = {}
    notes = gavel_notes(events)
    for e in events:
        if e.kind == "receipt.emitted":
            receipts.setdefault(e.step_id, []).append(e)
        elif e.kind == "tool.result" and e.payload.get("purpose", "model_call") == "model_call":
            last_tool[e.step_id] = e.seq
    for e in events:
        p = e.payload
        if e.kind == "model.response":
            blocks = blobs.get_json(e.blobs["response"]).get("provider_blocks")
            messages.append(
                Message(
                    role="assistant",
                    text=p["text"],
                    tool_calls=tuple(ToolCallReq(**c) for c in p["tool_calls"]),
                    provider=p["provider"],
                    provider_blocks=blocks,
                )
            )
        # Only the model's own calls: harness reads and confirm-flow sub-calls are the harness's (no call_id).
        elif e.kind == "tool.result" and p.get("purpose", "model_call") == "model_call":
            messages.append(
                Message(role="tool", text=_shown(p, views or {}, artifact_handle(e.step_id, p["call_id"]), profile, e.actor),
                        tool_call_id=p["call_id"], is_error=p["is_error"])
            )
            if last_tool.get(e.step_id) == e.seq:
                messages += [Message(role="user", text=json.dumps(r.payload["receipt"], ensure_ascii=False))
                             for r in receipts.get(e.step_id, [])]
                if e.step_id in notes:
                    messages.append(Message(role="user", text="\n".join(notes[e.step_id])))
    request = ModelRequest(
        system=load_system_prompt()[0],
        messages=tuple(messages),
        tools=tuple(tools),
        max_tokens=profile.max_tokens,
        seed=profile.sampling.get("seed"),
        sampling=dict(profile.sampling),
        response_schema=None,
    )
    hashes = tuple(sha256_hex(m.model_dump(mode="json")) for m in messages)
    return RenderedRequest(request=request, message_hashes=hashes)


def artifact_handle(step_id: str | None, call_id: str) -> str:
    """The handle of a model-call result: its step is part of it, since Ollama reuses call_0 (C10, M3c C6)."""
    return f"art:{step_id}:{call_id}"


def spill(text: str, handle: str, profile: ModelProfile) -> str:
    """`text` itself when its estimated tokens are within the profile's spill_tokens; else its first preview_lines
    lines, at most spill_tokens * 4 characters in all, then the spill line naming the handle (C10)."""
    tokens = profile.spill_tokens if profile.spill_tokens is not None else SPILL_TOKENS
    if math.ceil(len(text) / 4) <= tokens:
        return text
    lines = text.split("\n")  # the artifact tools split the same way, so line numbers agree
    preview = bounded_lines(lines, profile.preview_lines or PREVIEW_LINES, tokens * 4)
    shown = len(preview)
    cut = SPILL_CUT.format(shown=shown, offset=shown - 1) if shown and preview[-1] != lines[shown - 1] else ""
    note = SPILL_LINE.format(lines=len(lines), chars=len(text), shown=shown, cut=cut, handle=handle)
    return "\n".join([*preview, note])


def _shown(p: dict, views: Mapping[str, ResultView], handle: str, profile: ModelProfile, actor: str | None) -> str:
    """A model-call result as the model sees it: its viewed text (gavel/core/views.py), spilled unless it is an
    artifact tool's own result (server `gavel` answered it), then the mojibake line if the viewed text looks
    mis-decoded anywhere."""
    text = viewed_text(p, views)
    own = actor == ARTIFACT_ACTOR and p.get("name") in ARTIFACT_TOOLS
    shown = text if own else spill(text, handle, profile)
    return f"{shown}\n{MOJIBAKE_LINE}" if looks_mojibake(text) else shown
