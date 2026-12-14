"""Replay's transport (design 11.1, owner decision 1): innermost for every tool call, MCP and local.

It only serves recorded results; it launches no server, lists nothing and executes nothing. The real
Dispatcher and every wrap run in replay; each transport call they make is served by the seq of its own
tool.dispatched, which a replay that follows the recording writes at the recorded seq.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from typing import TYPE_CHECKING, Any, get_args

from gavel.core import kinds
from gavel.core.canon import sha256_hex
from gavel.core.ports import TransportOutcome
from gavel.intercept.contract import ReplayDivergence, TransportResult

if TYPE_CHECKING:
    from gavel.core.blobs import BlobStore
    from gavel.core.events import Event
    from gavel.tools.registry import ToolDefinition
    from gavel.tools.servers import ServerSpec

# Results the Dispatcher writes for its own transport calls (rule 1), in the order one is preferred when two
# hang off the same seq: a confirm_id rollback action logs the first request's raw result (confirm_flow) and
# the action's final result (rollback); the transport answered the first request (second review C9).
DISPATCHER_PURPOSES = ("confirm_flow", "harness_read", "rollback")
OUTCOMES = frozenset(get_args(TransportOutcome))


def _step(step_id: Any) -> int:
    try:
        return int(str(step_id or "").rsplit("-", 1)[-1])
    except ValueError:
        return 0  # a harness read has no step: it happens at agent_startup


class RecordedTransport:
    """Serves call(server, name, args, dispatched_seq) from the recording:

    1. a Dispatcher-written tool.result (DISPATCHER_PURPOSES) whose parent_seq is dispatched_seq;
    2. else the model-call tool.result whose parent_seq is dispatched_seq: its transport field, else its text;
    3. else the model-call tool.result of the same step with the dispatched event's call_id (a substituted
       result hangs off its proposal): its transport field, else its text (absent means equal);
    4. else ReplayDivergence.

    The recorded event at dispatched_seq must be a tool.dispatched for the same server, tool, purpose and
    args hash; `replayed` (the replay's own log events, required) supplies the purpose of the call being made,
    so the purpose check is never vacuous. Anything
    else raises ReplayDivergence, which the Dispatcher lets through; the first is kept in `divergence`."""

    def __init__(self, recorded: Sequence[Event], blobs: BlobStore | None, *, replayed: Sequence[Event]) -> None:
        # blobs: every served field is in the event payloads, so none is read (kept for the M3b interface).
        self._recorded = list(recorded)
        self._replayed = replayed
        self._own_results: dict[int, list[dict]] = {}
        self._by_parent: dict[int, dict] = {}
        self._by_call: dict[tuple[str | None, str], dict] = {}
        for e in self._recorded:
            if e.kind != kinds.TOOL_RESULT:
                continue
            purpose = e.payload.get("purpose")
            if purpose in DISPATCHER_PURPOSES and e.parent_seq is not None:
                self._own_results.setdefault(e.parent_seq, []).append(e.payload)
            elif purpose == "model_call":
                if e.parent_seq is not None:
                    self._by_parent.setdefault(e.parent_seq, e.payload)
                if isinstance(e.payload.get("call_id"), str):
                    self._by_call.setdefault((e.step_id, e.payload["call_id"]), e.payload)
        self.divergence: ReplayDivergence | None = None

    def _diverge(self, step: int, expected: Any, got: Any) -> ReplayDivergence:
        div = ReplayDivergence(step, expected, got)
        if self.divergence is None:
            self.divergence = div
        return div

    async def open(self, specs: Iterable[ServerSpec]) -> dict[str, list[ToolDefinition]]:
        from gavel.mcp.dispatch import ServerError

        raise ServerError("replay launches no server")

    async def list(self, server: str) -> list[ToolDefinition]:
        from gavel.mcp.dispatch import ServerError

        raise ServerError(f"server '{server}': replay lists nothing (the recorded tools.listed are applied)")

    async def close(self) -> None:
        return None

    def needs_restart(self, step_id: str | None = None) -> list[str]:
        """D16: the servers the recording restarted at this step (its tools.listed with restarted true)."""
        return sorted({e.payload["server"] for e in self._recorded if e.kind == kinds.TOOLS_LISTED
                       and e.step_id is not None and e.step_id == step_id and e.payload.get("restarted") is True})

    async def restart(self, server: str) -> list[ToolDefinition]:
        from gavel.mcp.dispatch import ServerError

        raise ServerError(f"server '{server}': replay restarts nothing (the recorded tools.listed are applied)")

    def _event(self, events: Sequence[Event], seq: int) -> Event | None:
        if not 0 <= seq < len(events):
            return None
        e = events[seq]
        return e if e.seq == seq and e.kind == kinds.TOOL_DISPATCHED else None

    async def call(
        self, server: str, name: str, args: dict, *, dispatched_seq: int, timeout_s: float | None = None
    ) -> TransportResult:
        del timeout_s  # a recorded answer cannot hang: the recording already holds the call's outcome
        mine = self._event(self._replayed, dispatched_seq)
        rec = self._event(self._recorded, dispatched_seq)
        step = _step(mine.step_id if mine is not None else rec.step_id if rec is not None else None)
        try:
            args_hash: str | None = sha256_hex(args)
        except Exception:  # noqa: BLE001 - unhashable args match nothing
            args_hash = None
        got = (server, name, mine.payload.get("purpose") if mine is not None else None, args_hash)
        if rec is None:
            raise self._diverge(step, f"a recorded tool.dispatched at seq {dispatched_seq}", got)
        p = rec.payload
        expected = (p.get("server"), p.get("tool"), p.get("purpose"), p.get("args_hash"))
        if got != expected:
            raise self._diverge(step, expected, got)
        served = self._served(dispatched_seq, rec)
        if served is None:
            raise self._diverge(step, f"a recorded result for seq {dispatched_seq}", got)
        return served

    def _served(self, seq: int, rec: Event) -> TransportResult | None:
        own = self._own_results.get(seq, [])
        for purpose in DISPATCHER_PURPOSES:  # rule 1
            hit = next((r for r in own if r.get("purpose") == purpose), None)
            if hit is not None:
                return _result(hit.get("text"), hit.get("is_error"), hit.get("transport_outcome"))
        p = self._by_parent.get(seq)  # rule 2
        if p is None and isinstance(rec.payload.get("call_id"), str):  # rule 3
            p = self._by_call.get((rec.step_id, rec.payload["call_id"]))
        if p is None:
            return None
        t = p.get("transport")
        if isinstance(t, dict):
            return _result(t.get("text"), t.get("is_error"), t.get("outcome"))
        # No fallback (M3c Task 8): a harness-made result with no transport outcome is a send whose answer was
        # never captured (_ran_unknown with produced=(seq, None)); replay cannot serve it, so it diverges.
        return _result(p.get("text"), p.get("is_error"), p.get("transport_outcome"))


def _result(text: Any, is_error: Any, outcome: Any) -> TransportResult | None:
    if not isinstance(text, str) or not isinstance(is_error, bool) or outcome not in OUTCOMES:
        return None
    return TransportResult(text, is_error, {}, outcome)
