"""Mutations refuse to run unelevated (design 13.3; plan D25, F20).

A change against a target that is not elevated would fail half-way through WAM's cmdlets, so it is refused before
approval (ElevationDecider, the third PolicyGate decider) and again at dispatch (the executor's precheck backstop).
The fact is each target's `startup` host_info harness read, handed to the executor by the Pipeline
(`host_facts` then `executor.set_host_facts`), so a replay decides from the recorded reads. No read, a failed read
or a non-bool `elevated` counts as not elevated (fail closed).
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from gavel.change.rows import NOT_ELEVATED
from gavel.intercept.pdp import AuthzRequest, PolicyDecision

HOST_INFO_TOOLS = frozenset({"probe_host_info", "sim_probe_host_info"})  # gavel-probes', WinSim's and the fake's


def host_facts(reads: Mapping[str, Mapping[str, Any]]) -> dict[str, dict]:
    """The startup harness reads ("server/tool" -> {text, is_error, ...}) as each server's host facts: the parsed
    host_info object, or {} for a read that was refused, failed or is not a JSON object (its elevation is None).
    A tool the server does not define is no read at all, so the executor falls back to gavel-probes' facts."""
    out: dict[str, dict] = {}
    for key, read in reads.items():
        server, _, tool = key.rpartition("/")
        if tool not in HOST_INFO_TOOLS or read.get("refused") == "not_defined":
            continue  # a server that does not serve the tool made no read (real WAM: gavel-probes' read counts)
        try:
            value = json.loads(read.get("text", "")) if not read.get("is_error") else None
        except (ValueError, RecursionError):
            value = None
        out[server] = value if isinstance(value, dict) else {}
    return out


class ElevationDecider:
    """Deny a call whose manifest risk is not `read` unless its server's recorded elevation is True; else abstain."""

    id = "host_elevation"
    version = "1"

    def __init__(self, executor: Any) -> None:
        self.executor = executor

    async def decide(self, req: AuthzRequest) -> PolicyDecision:
        if req.context.get("risk") == "read":
            return PolicyDecision("abstain")
        server = req.action.partition("::")[0]
        if self.executor.host_elevated(server) is True:
            return PolicyDecision("abstain")
        return PolicyDecision("deny", ("not_elevated",), NOT_ELEVATED)
