"""Task 20 test helpers: FakeAdapter factories for `gavel models qualify` whose scripts fit each run's tool format.
No model is called. Generic data only (public repo)."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

from conftest import FakeAdapter, make_response

from gavel.models.base import ToolCallReq

Call = tuple[str, dict]
PROSE = "A Manual start type means the service starts only when asked."
FINISH: Call = ("finish", {"summary": "Done."})


def _req(name: str, args: dict, n: int) -> ToolCallReq:
    return ToolCallReq(id=f"c{n}", name=name, args=args, raw_args=None, parse_error=None)


def script_for(profile: Any, calls: list[Call] | None) -> list:
    """One step that makes `calls` (None: answers prose instead, twice for the omission re-ask), then a step that
    finishes. Native: one response with every call; NLT: selection then arguments for the first call; text fallback:
    one JSON object for the first call."""
    if not calls:
        return [make_response(PROSE)] * 4
    fmt = profile.tool_format
    if fmt == "native":
        return [make_response(tool_calls=[_req(n, a, i) for i, (n, a) in enumerate(calls)]),
                make_response(tool_calls=[_req(*FINISH, 9)])]
    steps = (calls[0], FINISH)
    if fmt == "nlt_two_phase":
        return [r for name, args in steps for r in (make_response(f"{name}: YES"), make_response(json.dumps(args)))]
    return [make_response(json.dumps({"tool": name, "args": args})) for name, args in steps]


class _TaskAdapter(FakeAdapter):
    """A FakeAdapter whose script is chosen at its first request, from the profile and the request's text (which
    holds the task prompt), so one factory serves every task of a qualify run set."""

    def __init__(self, profile: Any, choose: Callable[[Any, str], list[Call] | None]) -> None:
        super().__init__(profile, [])
        self._choose, self._chosen = choose, False

    async def complete(self, req):
        if not self._chosen:
            self._chosen = True
            self.script = script_for(self.profile, self._choose(self.profile, json.dumps(req.model_dump(mode="json"))))
        return await super().complete(req)


def factory(choose: Callable[[Any, str], list[Call] | None], seen: list | None = None) -> Callable[[Any], FakeAdapter]:
    """An adapter factory: `choose(profile, request_text)` names the calls of that run's first step (None: prose)."""
    def make(profile: Any) -> FakeAdapter:
        if seen is not None:
            seen.append(profile)
        return _TaskAdapter(profile, choose)
    return make


def expected(text: str) -> list[Call]:
    """The golden expected call of the qualify task whose prompt `text` holds."""
    from gavel.study.golden import load_golden

    (t,) = [t for t in load_golden("dev") if t.qualify and t.prompt in text]
    return [(c.tool, dict(c.args)) for c in t.expected_calls[:1]]
