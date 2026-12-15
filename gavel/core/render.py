"""Render policy v4: the model request as a pure function of the event log (§8.1).

v2 added the Gavel notes (gavel/core/notes.py): one user message after a step's receipts. v3 (M4a C9) shows each
model-call result through its tool's view (gavel/core/views.py: enum names, list shape) and appends the mojibake
line to a result that looks mis-decoded; the log keeps the raw text. A viewed result above the profile's spill_tokens
is shown as a line- and character-bounded preview plus a handle the artifact tools read (C10, §8.4).

v4 (M6 D11) marks the small-model tool interface: replay refuses every earlier recording. Rule (a): a step whose
responses carry a phase other than `single` renders as one assistant message holding the step's proposed calls and
none of its phase answers. Rule (c): a step whose last answer failed to parse and proposed no call renders as one
user message naming the format. Rule (b), under `failed_call_render: describe`: a failed model call leaves its
assistant message and its `tool` message, and one user message describes the failure (Gavel's own line, the server's
words only as one quoted JSON string, F15). A log with none of the triggers renders exactly as v3 did.

Text fallback (profile `tool_format: text_fallback`, every arm): a step renders as one assistant message holding its
final `single` answer as the model wrote it (no `tool_calls`; the step's other phase answers, a `category` one for
arm B, are not rendered) and its results as user messages (FALLBACK_RESULT), so arms A and B show the same history. A fallback result is always a user message, so its text is quoted
(quote_server_text) and a failed one uses rule (b)'s lines, whatever `failed_call_render` is."""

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
from gavel.core.textsafe import quote_server_text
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
# What a failed answer should have been, by phase (or by part, for the packaging call): rule (c), D11c.
FAILED_PARSE_FORMAT: Mapping[str, str] = {
    "category": "one or two category names",
    "selection": "lines of the form name: YES or NO",
    "arguments": "one JSON object",
    "pack": "one JSON object",
    "single": "one fenced tool call",
}
# Text fallback (M6 D9): the model has no native tools, so a model-call result is shown as a user message, never as a
# `tool` message with no matching assistant tool call. `{quoted}` is the viewed and spilled result, as `tool` shows it, quoted as data (F15).
FALLBACK_RESULT = "Gavel: result of {tool}: {quoted}"
# Rule (b), D11b: a failed call is described, not echoed. `finding` -> NOT_RUN (Gavel's words), else by the result's origin.
NOT_RUN = "Gavel: your {tool} call was not run: {field_part}{reason_text}.{cands}"
FAILED_DISPATCHED = "Gavel: your {tool} call failed; the server said: {quoted}"
FAILED_HARNESS = "Gavel: your {tool} call was not run; Gavel said: {quoted}"
# Said after "argument 'x' " (the finding names a field) or "the call " (it does not), keyed by the decision's reason.
REASON_TEXT: Mapping[str, str] = {
    "unknown_target": "is not a service on this machine",
    "invalid_args": "does not match the tool's schema",
    "wrong_tool": "does not fit this tool; another tool does",
    "write_after_failed_read": "cannot be changed until its read succeeds; read it again first",
    "terminal_not_alone": "must be the only call in its response; make the other calls first",
    "default": "did not pass Gavel's check",
}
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
    proposed: dict[str | None, list[Event]] = {}
    last_response: dict[str | None, int] = {}
    phased: set[str | None] = set()  # steps whose responses are phase answers (rule a)
    for e in events:
        if e.kind == "tool.proposed":
            proposed.setdefault(e.step_id, []).append(e)
        elif e.kind == "model.response":
            last_response[e.step_id] = e.seq
            if e.payload.get("phase", "single") != "single":
                phased.add(e.step_id)
    fallback = profile.tool_format == "text_fallback"
    failed, findings = failed_calls(events) if fallback or profile.context_policy.failed_call_render == "describe" else ({}, {})
    limit = (profile.spill_tokens if profile.spill_tokens is not None else SPILL_TOKENS) * 4
    for e in events:
        if e.kind == "receipt.emitted":
            receipts.setdefault(e.step_id, []).append(e)
        elif e.kind == "tool.result" and e.payload.get("purpose", "model_call") == "model_call":
            last_tool[e.step_id] = e.seq
    for e in events:
        p = e.payload
        if e.kind == "model.response":
            m = _model_message(e, blobs, e.step_id in phased, e.seq == last_response[e.step_id], proposed.get(e.step_id, []),
                               fallback, failed)
            if m is not None:
                messages.append(m)
        # Only the model's own calls: harness reads and confirm-flow sub-calls are the harness's (no call_id).
        elif e.kind == "tool.result" and p.get("purpose", "model_call") == "model_call":
            text = _shown(p, views or {}, artifact_handle(e.step_id, p["call_id"]), profile, e.actor)
            if (e.step_id, p["call_id"]) in failed:  # rule (b), and every failed fallback result (a user message)
                messages.append(Message(role="user", text=_described(p, text, findings.get((e.step_id, p["call_id"])), limit)))
            elif fallback:
                messages.append(Message(role="user", text=FALLBACK_RESULT.format(
                    tool=p["name"], quoted=quote_server_text(text, limit))))
            else:
                messages.append(Message(role="tool", text=text, tool_call_id=p["call_id"], is_error=p["is_error"]))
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


MINIMAL_RESULTS = 4  # D10: at most this many results in a minimal argument view


def minimal_args_view(events: Sequence[Event], step_id: str | None, closure: Sequence[str], *,
                      profile: ModelProfile | None = None,
                      views: Mapping[str, ResultView] | None = None) -> tuple[list[Message], tuple[int, ...]]:
    """The minimal argument view (D10, IFFC style): the first input.received text, then as user messages the
    model-call results of the step before `step_id` and the latest result of each tool in `closure`, the latest
    MINIMAL_RESULTS of them in log order. Returns the messages and the seqs of the results shown. Results are shown
    as a full view shows them (viewed and spilled) when `profile` is given, else as logged."""
    first = next((e for e in events if e.kind == "input.received"), None)
    if first is None:
        raise ValueError("no input.received event")
    earlier = [e for e in events if e.step_id is not None and e.step_id != step_id]
    previous = earlier[-1].step_id if earlier else None
    results = [e for e in events if e.kind == "tool.result" and e.payload.get("purpose", "model_call") == "model_call"
               and e.step_id != step_id]
    keep = {e.seq for e in results if e.step_id == previous}
    for name in closure:
        latest = [e.seq for e in results if e.payload["name"] == name]
        keep.update(latest[-1:])
    shown = sorted(keep)[-MINIMAL_RESULTS:]
    messages = [Message(role="user", text=first.payload["text"])]
    for e in results:
        if e.seq in shown:
            text = (_shown(e.payload, views or {}, artifact_handle(e.step_id, e.payload["call_id"]), profile, e.actor)
                    if profile is not None else e.payload["text"])
            messages.append(Message(role="user", text=f"Result of {e.payload['name']}:\n{text}"))
    return messages, tuple(shown)


def failed_calls(events: Sequence[Event]) -> tuple[dict, dict]:
    """The model calls that failed, as {(step_id, call_id): True}, and the finding of each one a Deny or Escalate from
    ArgValidate recorded, as {(step_id, call_id): (decision reason, finding)}. Keyed by step as well as call: Ollama
    reuses call_0 (carryover note)."""
    failed = {(e.step_id, e.payload["call_id"]): True for e in events if e.kind == "tool.result"
              and e.payload.get("purpose", "model_call") == "model_call" and e.payload["is_error"]}
    found = {(e.step_id, e.payload["call_id"]): (e.payload["reason"], e.payload["finding"]) for e in events
             if e.kind == "decision.made" and e.payload.get("finding") and e.payload.get("call_id")}
    return failed, found


def _described(p: dict, text: str, found: tuple[str, dict] | None, limit: int) -> str:
    """The user message that stands for a failed call (rule b, D11b). A finding becomes Gavel's own sentence (field,
    reason text, candidates quoted); without one the result's text arrives quoted, as the server's when it was
    dispatched and as Gavel's otherwise (a floor or gate refusal ran no server, P22)."""
    tool = p["name"]
    if found is not None:
        code, f = found
        field = f.get("field")
        shown = isinstance(field, str) and 0 < len(field) <= 64 and field.isascii() and field.isprintable()
        cands = ", ".join(quote_server_text(c, limit) for c in f.get("candidates") or ())
        return NOT_RUN.format(
            tool=tool, field_part=f"argument '{field}' " if shown else "the call ",
            reason_text=REASON_TEXT.get(code.split(":")[0], REASON_TEXT["default"]),
            cands=f" Valid values: {cands}." if cands else "")
    line = FAILED_DISPATCHED if p.get("origin") == "dispatched" else FAILED_HARNESS  # fail closed: not the server's
    return line.format(tool=tool, quoted=quote_server_text(text, limit))


def _model_message(e: Event, blobs: BlobStore, phased: bool, last: bool, calls: Sequence[Event],
                   fallback: bool = False, failed: Mapping | None = None) -> Message | None:
    """The message a model.response renders as, or None when it renders as nothing. Rule (a): in a phased step only
    the last response renders, as one assistant message with empty text and the step's proposed calls (named as the
    model called them, `name_as_called`, else the tool's own name, P16). Rule (c): the last answer of a step that
    proposed no call renders as the failed-parse line when it did not parse (or hit its thinking cap)."""
    p = e.payload
    if (phased or fallback) and not last:
        return None
    if last and not calls and (p.get("parse") == "failed" or p.get("think_capped")):
        fmt = FAILED_PARSE_FORMAT["pack" if p.get("part") == "pack" else p.get("phase", "single")]
        return Message(role="user", text=f"Gavel: your last answer could not be read as {fmt}.")
    if fallback:  # the model's own answer, as recorded; its results follow as user messages
        return Message(role="assistant", text=p["text"], provider=p["provider"])
    failed = failed or {}
    if phased:
        kept = [c for c in calls if (e.step_id, c.payload["call_id"]) not in failed]
        if not kept:
            return None
        return Message(role="assistant", text="", provider=p["provider"], tool_calls=tuple(
            ToolCallReq(id=c.payload["call_id"], name=c.payload.get("name_as_called") or c.payload["name"],
                        args=c.payload["args"], parse_error=c.payload.get("parse_error")) for c in kept))
    shown = [c for c in p["tool_calls"] if (e.step_id, c["id"]) not in failed]  # rule (b): a failed call leaves
    if len(shown) < len(p["tool_calls"]) and not shown and not p["text"]:
        return None  # nothing left of the message
    return Message(role="assistant", text=p["text"], tool_calls=tuple(ToolCallReq(**c) for c in shown),
                   provider=p["provider"], provider_blocks=blobs.get_json(e.blobs["response"]).get("provider_blocks"))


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
