"""Render policy v2: the model request as a pure function of the event log (§8.1).

v2 adds the Gavel notes (gavel/core/notes.py): one user message after a step's receipts. A log without a verified
call that left a note renders exactly as v1 did."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import dataclass
from importlib import resources

from gavel.core.blobs import BlobStore
from gavel.core.canon import sha256_bytes, sha256_hex
from gavel.core.events import Event
from gavel.core.notes import gavel_notes
from gavel.models.base import Message, ModelRequest, ToolCallReq, ToolSpec
from gavel.models.profiles import ModelProfile

RENDER_POLICY = "v2"
SYSTEM_PROMPT_PATH = resources.files("gavel.prompts.system").joinpath("v1.md")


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
                Message(role="tool", text=p["text"], tool_call_id=p["call_id"], is_error=p["is_error"])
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
