"""The probe set (design 5.3): the harness's independent read path, never model-visible.

McpProbes is the WinSim implementation: each probe is one harness read of the WinSim-only `sim_probe_<probe>`
tool (owner decision 2) through the port the Pipeline binds (Dispatcher.harness_read, reason "probe"). The
JSON is parsed from the result text only (a replayed result has raw={}), and every `status` and `start_mode`
is normalised to its name (PS 5.1 integers or strings). Any failure is a ProbeError: the caller fails closed.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable
from typing import TYPE_CHECKING, Any, Protocol

from gavel.change.types import ProbeError
from gavel.intercept.contract import DispatchRefused
from gavel.verify.normalise import start_type_name, status_name

if TYPE_CHECKING:
    from gavel.intercept.contract import TransportResult
    from gavel.tools.manifest import ToolKey

PROBE_SERVER = "windows-admin-mcp"


class Probes(Protocol):
    async def svc_state(self, name: str) -> dict: ...

    async def svc_config(self, name: str) -> dict: ...

    async def svc_dependents(self, name: str) -> list: ...

    async def svc_recovery(self, name: str) -> dict: ...

    async def svc_triggers(self, name: str) -> list: ...


def _normalise(obj: Any) -> Any:
    """Every `status` and `start_mode` value, at any depth, as its name (ValueError for anything else)."""
    if isinstance(obj, list):
        return [_normalise(v) for v in obj]
    if isinstance(obj, dict):
        out = {}
        for k, v in obj.items():
            if k == "status":
                out[k] = status_name(v)
            elif k == "start_mode":
                out[k] = start_type_name(v)
            else:
                out[k] = _normalise(v)
        return out
    return obj


def _named(v: Any) -> bool:
    return isinstance(v, dict) and isinstance(v.get("name"), str) and v["name"] != ""


def _named_list(v: Any) -> bool:
    return isinstance(v, list) and all(_named(d) and "status" in d for d in v)


# The shape each probe must have (design 5.3); anything else is a ProbeError.
_SHAPES: dict[str, Callable[[Any], bool]] = {
    "svc_state": lambda v: _named(v) and "status" in v,
    "svc_config": lambda v: _named(v) and "start_mode" in v
    and isinstance(v.get("depends_on", []), list) and all(isinstance(d, str) for d in v.get("depends_on", [])),
    "svc_dependents": _named_list,
    "svc_recovery": lambda v: isinstance(v, dict) and isinstance(v.get("actions"), list),
    "svc_triggers": lambda v: isinstance(v, list) and all(isinstance(t, dict) for t in v),
}


class McpProbes:
    def __init__(self, read: Callable[[ToolKey, dict], Awaitable[TransportResult]]) -> None:
        self._read = read

    async def _probe(self, probe: str, name: str) -> Any:
        try:
            tr = await self._read((PROBE_SERVER, f"sim_probe_{probe}"), {"name": name})
        except DispatchRefused as exc:
            raise ProbeError(probe, name, f"refused:{exc.reason}", outcome="refused") from exc
        if tr.is_error or tr.outcome != "returned":
            raise ProbeError(probe, name, tr.text, outcome=tr.outcome)
        try:
            value = _normalise(json.loads(tr.text))
        except (ValueError, RecursionError) as exc:  # JSONDecodeError is a ValueError; so is an unknown enum
            raise ProbeError(probe, name, tr.text) from exc
        if not _SHAPES[probe](value):
            raise ProbeError(probe, name, f"unexpected shape: {tr.text}")
        return value

    async def svc_state(self, name: str) -> dict:
        return await self._probe("svc_state", name)

    async def svc_config(self, name: str) -> dict:
        return await self._probe("svc_config", name)

    async def svc_dependents(self, name: str) -> list:
        return await self._probe("svc_dependents", name)

    async def svc_recovery(self, name: str) -> dict:
        return await self._probe("svc_recovery", name)

    async def svc_triggers(self, name: str) -> list:
        return await self._probe("svc_triggers", name)
