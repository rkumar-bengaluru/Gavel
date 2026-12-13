"""The gavel-probes MCP server (M4a Task 3), in process with a faked runner, and McpProbes over it."""

from __future__ import annotations

import json
import threading
from contextlib import asynccontextmanager

import anyio
import pytest
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from gavel.change.probes import WINSIM_PROBE_SERVER, McpProbes
from gavel.change.types import ProbeError
from gavel.intercept.contract import DispatchRefused, TransportResult
from gavel.tools import local_registry
from gavel.tools.servers import PROBES_SERVER_NAME, WINSIM_SCENARIO, ServerSpec, probes_spec, winsim_spec
from gavel.windows.__main__ import _parser, main
from gavel.windows.probes import PROBES, WindowsProbeError
from gavel.windows.server import build_server, init_options

PWSH = "C:\\Tools\\pwsh.exe"
HOST = {"ps_version": "7.5.4", "ps_edition": "Core", "os_build": 26300}


class _Runner:
    """Stands in for run_probe and run_host_info; records each call and the thread it ran on."""

    def __init__(self, answer=None, error: WindowsProbeError | None = None) -> None:
        self.answer, self.error = answer, error
        self.calls: list[tuple] = []
        self.threads: list[int] = []

    def probe(self, name, args, *, shell, pwsh_path=None, timeout_s=30):
        self.calls.append((name, dict(args), shell, pwsh_path))
        self.threads.append(threading.get_ident())
        if self.error is not None:
            raise self.error
        return self.answer

    def host_info(self, *, shell, pwsh_path=None, timeout_s=30):
        self.calls.append(("host_info", {}, shell, pwsh_path))
        return HOST


@asynccontextmanager
async def _connect(runner: _Runner, shell="pwsh", pwsh_path=PWSH):
    server = build_server(shell, pwsh_path, probe=runner.probe, host_info=runner.host_info)
    async with create_client_server_memory_streams() as (client, srv), anyio.create_task_group() as tg:
        tg.start_soon(lambda: server.run(srv[0], srv[1], init_options(server), raise_exceptions=True))
        async with ClientSession(client[0], client[1]) as s:
            await s.initialize()
            yield s
        tg.cancel_scope.cancel()


async def _call(s: ClientSession, name: str, args: dict | None = None) -> tuple[str, bool]:
    res = await s.call_tool(name, args)
    assert len(res.content) == 1 and res.content[0].type == "text"
    return res.content[0].text, bool(res.is_error)


async def test_probe_server_lists_hidden_probe_tools():
    async with _connect(_Runner()) as s:
        tools = (await s.list_tools()).tools
    by_name = {t.name: t for t in tools}
    assert len(tools) == 13 and set(by_name) == {f"probe_{n}" for n in PROBES} | {"probe_host_info"}
    for name, spec in PROBES.items():
        schema = by_name[f"probe_{name}"].input_schema
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert schema["properties"] == {k: {"type": "string", "pattern": p} for k, p in spec.args.items()}
        assert set(schema["required"]) == set(spec.args)
    assert by_name["probe_host_info"].input_schema["properties"] == {}
    assert all(t.annotations is not None and t.annotations.read_only_hint is True for t in tools)


async def test_probe_call_returns_compact_json_from_a_worker_thread():
    runner = _Runner({"name": "EventLog", "status": "Running", "note": "ü"})
    async with _connect(runner) as s:
        text, err = await _call(s, "probe_svc_state", {"name": "EventLog"})
    assert not err and text == '{"name":"EventLog","status":"Running","note":"ü"}'
    assert runner.calls == [("svc_state", {"name": "EventLog"}, "pwsh", PWSH)]
    assert runner.threads[0] != threading.get_ident()  # the blocking runner never runs on the event loop


async def test_probe_error_is_is_error():
    runner = _Runner(error=WindowsProbeError("svc_state", "not_found", "ServiceCommandException NoService"))
    async with _connect(runner) as s:
        text, err = await _call(s, "probe_svc_state", {"name": "Nope"})
        unknown, unknown_err = await _call(s, "probe_nope", {})
    assert err and text == "not_found: ServiceCommandException NoService"
    assert unknown_err and unknown == "bad_arg: no such probe tool: 'probe_nope'"


async def test_host_info_takes_no_args():
    runner = _Runner()
    async with _connect(runner, shell="powershell", pwsh_path=None) as s:
        text, err = await _call(s, "probe_host_info", {})
        bad, bad_err = await _call(s, "probe_host_info", {"x": "1"})
    assert not err and json.loads(text) == HOST
    assert bad_err and bad.startswith("bad_arg: ")
    assert runner.calls == [("host_info", {}, "powershell", None)]


def test_main_parser_requires_an_absolute_pwsh_path():
    p = _parser()
    assert p.parse_args(["--shell", "powershell"]).shell == "powershell"
    assert p.parse_args(["--shell", "pwsh", "--pwsh-path", PWSH]).pwsh_path == PWSH
    for argv in (["--shell", "bash"], []):
        with pytest.raises(SystemExit) as e:
            p.parse_args(argv)
        assert e.value.code == 2
    for argv in (["--shell", "pwsh"], ["--shell", "pwsh", "--pwsh-path", "pwsh.exe"],
                 ["--shell", "powershell", "--pwsh-path", PWSH]):
        with pytest.raises(SystemExit) as e:
            main(argv)  # refused before any server is built
        assert e.value.code == 2


# --- McpProbes over gavel-probes ---------------------------------------------------------------------------------


def _reader(answers: dict[str, TransportResult | Exception]):
    calls: list[tuple[tuple[str, str], dict]] = []

    async def read(key, args):
        calls.append((key, args))
        a = answers[key[1]]
        if isinstance(a, Exception):
            raise a
        return a

    return read, calls


def _ok(obj) -> TransportResult:
    return TransportResult(json.dumps(obj), False, {})


async def test_mcp_probes_for_servers_picks_gavel_probes():
    read, calls = _reader({
        "probe_svc_state": _ok({"name": "EventLog", "status": "Running"}),
        "sim_probe_svc_state": _ok({"name": "Spooler", "status": 4}),
        "probe_task_exists": _ok(True),
    })
    real = McpProbes.for_servers(read, [probes_spec()])
    assert await real.svc_state("EventLog") == {"name": "EventLog", "status": "Running"}
    assert await real.probe("task_exists", {"path": "\\", "task": "T"}) is True
    sim = McpProbes.for_servers(read, [winsim_spec(WINSIM_SCENARIO, 7)])
    assert await sim.svc_state("Spooler") == {"name": "Spooler", "status": "Running"}
    none = McpProbes.for_servers(read, [])
    await none.svc_state("Spooler")
    assert [k for k, _ in calls] == [
        (PROBES_SERVER_NAME, "probe_svc_state"), (PROBES_SERVER_NAME, "probe_task_exists"),
        (WINSIM_PROBE_SERVER, "sim_probe_svc_state"), (WINSIM_PROBE_SERVER, "sim_probe_svc_state"),
    ]
    assert calls[1][1] == {"path": "\\", "task": "T"}


async def test_mcp_probes_generic_probe_fails_closed():
    read, _ = _reader({
        "probe_task_info": TransportResult("not_found: x", True, {}),
        "probe_proc_alive": TransportResult("not json", False, {}),
        "probe_task_exists": DispatchRefused("read_only_host_arg"),
        "probe_proc_snapshot": TransportResult("", False, {}, "timeout"),
    })
    p = McpProbes(read, server=PROBES_SERVER_NAME, prefix="probe_")
    for name, args, outcome in (
        ("task_info", {"path": "\\", "task": "T"}, "returned"), ("proc_alive", {"pid": "1", "start_time": "x"}, "returned"),
        ("task_exists", {"path": "\\", "task": "T"}, "refused"), ("proc_snapshot", {"target": "pid:1"}, "timeout"),
    ):
        with pytest.raises(ProbeError) as e:
            await p.probe(name, args)
        assert e.value.probe == name and e.value.outcome == outcome
    with pytest.raises(ValueError):
        await p.probe("svc_state", {"name": "x"})  # the five service probes have their own methods


def test_probe_manifests_match_the_server():
    """Each probe tool's manifest: hidden, read, diagnostics, harness_read with the ProbeSpec's exact args."""
    spec = ServerSpec(name=PROBES_SERVER_NAME, impl="probes", executable="", argv=(), package="p", commit=None,
                      launch=())
    reg = local_registry([spec])
    names = {k[1] for k in reg.manifests if k[0] == PROBES_SERVER_NAME}
    assert names == {f"probe_{n}" for n in PROBES} | {"probe_host_info"}
    for name in names:
        m = reg.manifest((PROBES_SERVER_NAME, name))
        assert (m.category, m.model_visible, m.risk, m.native_gate, m.inverse) == ("diagnostics", False, "read",
                                                                                    "none", None)
        if name == "probe_host_info":
            assert (m.harness_read.at, m.harness_read.args) == ("startup", {})
        else:
            assert (m.harness_read.at, m.harness_read.args) == ("probe", dict(PROBES[name[len("probe_"):]].args))
