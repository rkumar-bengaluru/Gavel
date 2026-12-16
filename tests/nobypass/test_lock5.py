"""Lock 5 keyed by impl (M4b-1 D24', F5), and the harness-action rollback ticket rule (D12, F4).

Lock 5 refuses arguments that could leave WAM's PowerShell quoting, for every call to a server whose impl is in
ARG_GUARDED_IMPLS, in every mode: `read_only_host_arg` in read-only host mode, `unsafe_arg` otherwise. The Dispatcher
derives its guarded set from the specs it is built with; there is no argument to pass or forget. Every server here is
an in-process stub or a stub transport: nothing reaches this machine.
"""

from __future__ import annotations

import inspect

import pytest

from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.intercept.contract import DispatchRefused, ToolCall, TransportResult
from gavel.intercept.floor import check_harness_read, floor_refusal
from gavel.intercept.tickets import TicketMint
from gavel.mcp.checks import check_ticket
from gavel.mcp.dispatch import Dispatcher
from gavel.tools import MANIFEST_ROOT
from gavel.tools import registry as registry_module
from gavel.tools.manifest import ToolManifest, load_manifests
from gavel.tools.registry import ToolDefinition, ToolRegistry
from gavel.tools.servers import ARG_GUARDED_IMPLS, ServerSpec

WAM = "windows-admin-mcp"
ACTIONS = "gavel-actions"
SHIPPED = load_manifests(MANIFEST_ROOT)
BAD = {"name": "a’b"}  # a curly quote: PowerShell reads it as a quote


def _spec(name: str, impl: str) -> ServerSpec:
    return ServerSpec(name=name, impl=impl, executable="", argv=(), package="p", commit=None, launch=())


class _Stub:
    """A transport that answers every call and records it."""

    def __init__(self) -> None:
        self.sent: list[tuple[str, str, dict]] = []

    async def call(self, server, name, args, *, dispatched_seq, timeout_s=None):
        self.sent.append((server, name, dict(args)))
        return TransportResult("ok", False, {}, "returned")


def _dispatcher(tmp_path, specs, *, read_only=frozenset()) -> tuple[Dispatcher, _Stub, bytes, EventLog]:
    key = b"k" * 32
    log = EventLog.create(tmp_path / "run")
    stub = _Stub()
    return Dispatcher(stub, key, log, lambda: 0.0, read_only_servers=read_only, servers=specs), stub, key, log


def _call(name: str, args: dict, server: str = WAM, manifest: ToolManifest | None = None) -> ToolCall:
    m = manifest if manifest is not None else SHIPPED[(server, name)]
    return ToolCall("c1", server, name, args, sha256_hex(args), m)


def test_dispatcher_derives_lock5_from_impls(tmp_path):
    """F5: no arg_guarded_servers parameter exists; the set comes from the specs' impls (wam and probes guarded;
    winsim, test and actions not)."""
    assert "arg_guarded_servers" not in inspect.signature(Dispatcher.__init__).parameters
    assert "arg_guarded" not in inspect.signature(Dispatcher.__init__).parameters
    assert ARG_GUARDED_IMPLS == frozenset({"wam", "probes"})
    for n, (specs, want) in enumerate((([_spec(WAM, "wam")], {WAM}), ([_spec(WAM, "winsim")], set()), ([_spec(WAM, "test")], set()),
                        ([_spec(ACTIONS, "actions")], set()), ([_spec("gavel-probes", "probes")], {"gavel-probes"}),
                        ([_spec(WAM, "wam"), _spec(ACTIONS, "actions")], {WAM}), ([], set()))):
        d, *_ = _dispatcher(tmp_path / str(n), specs)
        assert d._arg_guarded == frozenset(want), specs
    assert "arg_guarded" in inspect.signature(check_ticket).parameters
    assert inspect.signature(check_ticket).parameters["arg_guarded"].default is inspect.Parameter.empty


async def test_lock5_reason_by_mode(tmp_path, monkeypatch):
    """In read-only host mode the floor refuses a guarded server's bad argument as read_only_host_arg; outside it, a
    Dispatcher-level forged ticket to an impl wam server is refused unsafe_arg, and so is its transport boundary."""
    # The floor, read-only host mode (impl wam marks the registry read-only).
    reg = ToolRegistry(dict(SHIPPED), {})
    reg.set_definitions(WAM, [ToolDefinition(WAM, "services_get", "d", {})], impl="wam")
    reg.bind_enforcers(["arg_validate"])  # no Pipeline: the enforcer of services_get's `inventory` (M6 D13; R26 a)
    assert reg.read_only_host and reg.arg_guarded == {WAM}
    assert floor_refusal(_call("services_get", BAD), reg)[0] == "read_only_host_arg"
    # The floor, every mode: a registry that is not read-only, with winsim guarded for this test only.
    monkeypatch.setattr(registry_module, "ARG_GUARDED_IMPLS", frozenset({"winsim"}))
    sim = ToolRegistry(dict(SHIPPED), {})
    sim.set_definitions(WAM, [ToolDefinition(WAM, "services_get", "d", {})], impl="winsim")
    sim.bind_enforcers(["arg_validate"])
    assert not sim.read_only_host and sim.arg_guarded == {WAM}
    reason, text = floor_refusal(_call("services_get", BAD), sim, visible_only=False)
    assert reason == "unsafe_arg"
    assert text == ("Argument 'name' of 'services_get' contains characters Gavel will not pass to windows-admin-mcp "
                    "(quotes, $, backtick or non-ASCII).")
    with pytest.raises(DispatchRefused, match="^unsafe_arg$"):
        check_harness_read(sim, (WAM, "sim_probe_svc_state"), BAD)
    monkeypatch.undo()
    # The Dispatcher, outside read-only host mode: a valid (forged) ticket, impl wam, no read-only servers.
    d, stub, key, log = _dispatcher(tmp_path, [_spec(WAM, "wam")])
    call = _call("services_get", BAD)
    ticket = TicketMint(key).mint(call, None, log.run_id, "st")
    with pytest.raises(DispatchRefused, match="^unsafe_arg$"):
        await d.call(ticket, call, None, step_id="st")
    tr = await d._send(WAM, "services_get", BAD, dispatched_seq=0)
    assert tr.is_error and tr.text == "error: unsafe_arg"
    assert stub.sent == []
    ok = _call("services_get", {"name": "Spooler"})
    await d.call(TicketMint(key).mint(ok, None, log.run_id, "st"), ok, None, step_id="st")
    assert stub.sent == [(WAM, "services_get", {"name": "Spooler"})]
    # Read-only host mode at the Dispatcher keeps its own reason.
    ro, stub2, key2, log2 = _dispatcher(tmp_path / "ro", [_spec(WAM, "wam")], read_only=frozenset({WAM}))
    with pytest.raises(DispatchRefused, match="^read_only_host_arg$"):
        await ro.call(TicketMint(key2).mint(call, None, log2.run_id, "st"), call, None, step_id="st")
    assert stub2.sent == []
    log.close()
    log2.close()


async def test_actions_server_is_not_arg_guarded(tmp_path):
    """D24': restore XML holds quotes; gavel-actions (impl actions) is exempt, as are winsim and the test fake."""
    d, stub, _, _ = _dispatcher(tmp_path, [_spec(WAM, "test"), _spec(ACTIONS, "actions")])
    tr = await d._send(ACTIONS, "action_task_restore_xml", {"xml": "<a b='c'/>", "path": "\\", "name": "t"},
                       dispatched_seq=0)
    assert not tr.is_error and stub.sent


# --- the harness-action rollback ticket (D12, F4) ---------------------------------------------------------------


def _hidden_write(server: str, tool: str, implements: str | None = None) -> ToolManifest:
    return ToolManifest(tool=tool, server=server, category="c", model_visible=False, risk="write",
                        implements=implements)


async def test_rollback_ticket_needs_exact_harness_action_key(tmp_path):
    """F4: a rollback of scheduler_delete reaches only the exact harness_action_key, and only a manifest that
    implements the action: another hidden write tool on gavel-actions, or the right name without `implements`, is
    ticket_purpose_mismatch; with gavel-actions configured the sim_action_* fallback is refused too."""
    sched = SHIPPED[(WAM, "scheduler_delete")]
    args = {"xml": "<Task/>", "path": "\\gavel\\", "name": "t1"}
    specs = [_spec(WAM, "test"), _spec(ACTIONS, "test")]  # impl test: neither read-only nor arg-guarded
    d, stub, key, log = _dispatcher(tmp_path, specs)

    async def attempt(call: ToolCall) -> str | None:
        ticket = TicketMint(key).mint(call, None, log.run_id, "st", purpose="rollback")
        try:
            await d.call(ticket, call, None, step_id="st", rollback_of=sched)
        except DispatchRefused as exc:
            return exc.reason
        return None

    wrong = [
        _call("action_wipe", args, ACTIONS, _hidden_write(ACTIONS, "action_wipe")),
        _call("action_wipe", args, ACTIONS, _hidden_write(ACTIONS, "action_wipe")),
        _call("action_task_restore_xml", args, ACTIONS, _hidden_write(ACTIONS, "action_task_restore_xml")),
        _call("sim_action_task_restore_xml", args, WAM, SHIPPED[(WAM, "sim_action_task_restore_xml")]),
        _call("scheduler_delete", {"taskPath": "\\gavel\\", "taskName": "t1"}),
    ]
    for c in wrong:
        assert await attempt(c) == "ticket_purpose_mismatch", c.name
    assert stub.sent == []
    exact = _call("action_task_restore_xml", args, ACTIONS, SHIPPED[(ACTIONS, "action_task_restore_xml")])
    assert await attempt(exact) is None
    assert stub.sent == [(ACTIONS, "action_task_restore_xml", args)]
    model = TicketMint(key).mint(exact, None, log.run_id, "st")  # a model_call ticket never reaches it as rollback
    with pytest.raises(DispatchRefused, match="ticket_purpose_mismatch"):
        await d.call(model, exact, None, step_id="st", rollback_of=sched)
    log.close()


async def test_rollback_ticket_sim_action_only_without_gavel_actions(tmp_path):
    """F30 at the Dispatcher: on the fake alone the key is sim_action_*; on real WAM there is none, so no ticket."""
    sched = SHIPPED[(WAM, "scheduler_delete")]
    args = {"xml": "<Task/>", "path": "\\gavel\\", "name": "t1"}
    sim = _call("sim_action_task_restore_xml", args, WAM, SHIPPED[(WAM, "sim_action_task_restore_xml")])
    for impl, want in (("test", None), ("winsim", None), ("wam", "ticket_purpose_mismatch")):
        d, _, key, log = _dispatcher(tmp_path / impl, [_spec(WAM, impl)])
        ticket = TicketMint(key).mint(sim, None, log.run_id, "st", purpose="rollback")
        try:
            await d.call(ticket, sim, None, step_id="st", rollback_of=sched)
            reason = None
        except DispatchRefused as exc:
            reason = exc.reason
        assert reason == want, impl
        log.close()
