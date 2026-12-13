"""The probe set (design 5.3): the harness's independent read path, never model-visible.

McpProbes reads each probe as one harness read through the port the Pipeline binds (Dispatcher.harness_read,
reason "probe"): on WinSim the WinSim-only `sim_probe_<probe>` tools (owner decision 2), on this machine the
Gavel-owned gavel-probes server's `probe_<probe>` tools (M4a C4); `for_servers` picks by the configured impl.
The JSON is parsed from the result text only (a replayed result has raw={}), and every `status` and
`start_mode` is normalised to its name (PS 5.1 integers or strings). Any failure is a ProbeError: the caller
fails closed.
"""

from __future__ import annotations

import json
from collections.abc import Awaitable, Callable, Sequence
from typing import TYPE_CHECKING, Any, Protocol

from gavel.change.types import ProbeError
from gavel.intercept.contract import DispatchRefused
from gavel.tools.servers import PROBES_SERVER_NAME
from gavel.verify.normalise import start_type_name, status_name

if TYPE_CHECKING:
    from gavel.intercept.contract import TransportResult
    from gavel.tools.manifest import ToolKey
    from gavel.tools.servers import ServerSpec

WINSIM_PROBE_SERVER = "windows-admin-mcp"
# The probes beyond the five service methods, read with `probe(name, args)`; gavel-probes checks their shapes.
GENERIC_PROBES = frozenset({"svc_events_since", "task_running_instances", "task_exists", "task_export_xml",
                            "task_info", "proc_snapshot", "proc_alive"})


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
    def __init__(
        self, read: Callable[[ToolKey, dict], Awaitable[TransportResult]], *, server: str = WINSIM_PROBE_SERVER,
        prefix: str = "sim_probe_",
    ) -> None:
        self._read = read
        self._server = server
        self._prefix = prefix

    @classmethod
    def for_servers(cls, read: Callable[[ToolKey, dict], Awaitable[TransportResult]],
                    servers: Sequence[ServerSpec]) -> McpProbes:
        """gavel-probes when a `probes` impl is configured (live, or rebuilt by replay), else WinSim's."""
        if any(s.impl == "probes" for s in servers):
            return cls(read, server=PROBES_SERVER_NAME, prefix="probe_")
        return cls(read)

    async def _text(self, probe: str, name: str, args: dict) -> Any:
        try:
            tr = await self._read((self._server, f"{self._prefix}{probe}"), args)
        except DispatchRefused as exc:
            raise ProbeError(probe, name, f"refused:{exc.reason}", outcome="refused") from exc
        if tr.is_error or tr.outcome != "returned":
            raise ProbeError(probe, name, tr.text, outcome=tr.outcome)
        try:
            return json.loads(tr.text), tr.text
        except (ValueError, RecursionError) as exc:  # JSONDecodeError is a ValueError
            raise ProbeError(probe, name, tr.text) from exc

    async def _probe(self, probe: str, name: str) -> Any:
        raw, text = await self._text(probe, name, {"name": name})
        try:
            value = _normalise(raw)
        except (ValueError, RecursionError) as exc:  # an unknown enum
            raise ProbeError(probe, name, text) from exc
        if not _SHAPES[probe](value):
            raise ProbeError(probe, name, f"unexpected shape: {text}")
        return value

    async def probe(self, name: str, args: dict) -> Any:
        """One of the seven non-service probes (GENERIC_PROBES), its JSON value as the server returned it.
        Not shape-checked here: gavel-probes checks each value against its ProbeSpec shape first."""
        if name not in GENERIC_PROBES:
            raise ValueError(f"not a generic probe: {name!r}")
        value, _ = await self._text(name, json.dumps(args, sort_keys=True, ensure_ascii=False), dict(args))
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
