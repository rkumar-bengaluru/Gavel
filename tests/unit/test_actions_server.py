"""The gavel-actions server (M4b-1 D12, F11, F24), in process with an injected fake runner, and its spec and pin.

No test here runs PowerShell or an action script: every build_server call passes runner= (a fake that records its
calls), and a marker file exists only in pytest's tmp_path (tests/nobypass/test_static.py holds this).
"""

from __future__ import annotations

import dataclasses
import re
import sys
from contextlib import asynccontextmanager
from pathlib import Path

import anyio
import pytest
from mcp import ClientSession
from mcp.shared.memory import create_client_server_memory_streams

from gavel.tools import servers
from gavel.tools.servers import ACTIONS_SERVER_NAME, IMPLS, READ_ONLY_IMPLS, actions_spec
from gavel.windows import actions as actions_mod
from gavel.windows.actions import (
    ACTIONS,
    GUEST_MARKER,
    LIST_ONLY_REFUSAL,
    ActionsRefused,
    build_server,
    init_options,
)
from gavel.windows.probes import PATH, TASK
from gavel.windows.ps import ACTION_SCRIPTS_ROOT, PsResult, scripts_sha256

SCRIPT = ACTION_SCRIPTS_ROOT / "task_restore_xml.ps1"
TOOL = "action_task_restore_xml"
GOOD = {"xml": "<Task/>", "path": "\\gavel\\", "name": "t1"}


class FakeRunner:
    """Stands in for ps.run: records each call, runs nothing."""

    def __init__(self, result: PsResult | None = None, raises: Exception | None = None) -> None:
        self.calls: list[tuple] = []
        self.result = result if result is not None else PsResult(
            [{"registered": True, "path": "\\gavel\\", "name": "t1"}], None, None, "", 0)
        self.raises = raises

    def __call__(self, script_id, params, *, timeout_s, shell, pwsh_path, scripts_root):
        self.calls.append((script_id, dict(params), shell, scripts_root))
        if self.raises is not None:
            raise self.raises
        return self.result


@pytest.fixture
def marker(tmp_path) -> Path:
    """A stand-in for the guest marker, only ever inside pytest's tmp_path."""
    path = tmp_path / ".gavel-pin.json"
    path.write_text("{}", encoding="utf-8")
    return path


@asynccontextmanager
async def _connect(server):
    async with create_client_server_memory_streams() as (client, srv), anyio.create_task_group() as tg:
        tg.start_soon(lambda: server.run(srv[0], srv[1], init_options(server), raise_exceptions=True))
        async with ClientSession(client[0], client[1]) as s:
            await s.initialize()
            yield s
        tg.cancel_scope.cancel()


async def _call(s: ClientSession, name: str, args: dict) -> tuple[str, bool]:
    res = await s.call_tool(name, args)
    assert len(res.content) == 1 and res.content[0].type == "text"
    return res.content[0].text, bool(res.is_error)


async def test_actions_server_with_fake_runner(marker, monkeypatch):
    """One hidden write tool; a call reaches the injected runner with the fixed script id and the action scripts'
    root, never the real ps.run."""
    monkeypatch.setattr(actions_mod, "run", lambda *a, **k: pytest.fail("the real runner was called"))
    runner = FakeRunner()
    async with _connect(build_server(runner=runner, marker=marker)) as s:
        tools = (await s.list_tools()).tools
        text, err = await _call(s, TOOL, GOOD)
    assert [t.name for t in tools] == [TOOL]
    schema = tools[0].input_schema
    assert schema["required"] == ["name", "path", "xml"] and schema["additionalProperties"] is False
    assert (schema["properties"]["path"]["pattern"], schema["properties"]["name"]["pattern"]) == (PATH, TASK)
    assert tools[0].annotations is not None and tools[0].annotations.read_only_hint is False
    assert not err and text == '{"registered":true,"path":"\\\\gavel\\\\","name":"t1"}'
    assert runner.calls == [("task_restore_xml", GOOD, "powershell", ACTION_SCRIPTS_ROOT)]


@pytest.mark.parametrize("bad", [{"path": "C:\\x"}, {"name": "a*b"}, {"path": "\\a[1]\\"}, {"name": ""},
                                 {"xml": ""}, {"extra": "1"}, {"path": 7}])
async def test_actions_schema_patterns(marker, bad):
    """F24: a path or name outside the probes' PATH/TASK patterns, or any other shape, is refused before the
    runner."""
    runner = FakeRunner()
    async with _connect(build_server(runner=runner, marker=marker)) as s:
        text, err = await _call(s, TOOL, {**GOOD, **bad})
    assert err and text.startswith("bad_arg: ")
    assert runner.calls == []


async def test_actions_runner_faults_and_too_long(marker):
    fault = FakeRunner(PsResult(None, "script_error", {"type": "T", "id": "I", "message": "m"}, "", 1))
    long = FakeRunner(raises=ValueError("command line for 'task_restore_xml' exceeds the Windows limit"))
    async with _connect(build_server(runner=fault, marker=marker)) as s:
        assert await _call(s, TOOL, GOOD) == ("script_error: T I", True)
        assert await _call(s, "action_nope", {}) == ("bad_arg: no such action tool: 'action_nope'", True)
    async with _connect(build_server(runner=long, marker=marker)) as s:
        text, err = await _call(s, TOOL, GOOD)
    assert err and text.startswith("too_long: ")


async def test_actions_list_only_refuses_calls(tmp_path):
    """F11: --list-only lists the tool and refuses every call; nothing runs, and no marker is needed."""
    runner = FakeRunner()
    async with _connect(build_server(runner=runner, list_only=True, marker=tmp_path / "absent")) as s:
        tools = (await s.list_tools()).tools
        text, err = await _call(s, TOOL, GOOD)
    assert [t.name for t in tools] == [TOOL]
    assert (text, err) == (LIST_ONLY_REFUSAL, True)
    assert runner.calls == []


def test_actions_real_runner_needs_guest_marker(tmp_path):
    """F11: without --list-only the server refuses to start unless the guest marker exists, whatever the runner;
    the real marker path is the golden image's, which does not exist on this laptop."""
    with pytest.raises(ActionsRefused, match="no guest marker"):
        build_server(runner=FakeRunner(), marker=tmp_path / "absent")
    assert GUEST_MARKER == Path("C:\\gavel\\wam\\.gavel-pin.json")
    assert not GUEST_MARKER.exists()  # never on the laptop: the default refuses here
    with pytest.raises(ActionsRefused):
        build_server(runner=FakeRunner())


def test_build_server_runner_is_required_with_no_default():
    """Fix round 2: no default runner, so a builder reached by any alias without one cannot pick up ps.run."""
    import inspect

    p = inspect.signature(build_server).parameters["runner"]
    assert p.default is inspect.Parameter.empty and p.kind is inspect.Parameter.KEYWORD_ONLY
    alias = build_server
    with pytest.raises(TypeError):
        alias(list_only=True)  # list_only: even the marker check is not reached


def test_action_script_static_scan():
    """F24: the action script never evaluates text, never starts a process and never forces; it registers the task
    from the decoded JSON parameters only."""
    body = SCRIPT.read_text(encoding="utf-8-sig")
    code = "\n".join(line for line in body.splitlines() if not line.lstrip().startswith("#"))
    for banned in (r"Invoke-Expression", r"\biex\b", r"\[scriptblock\]::Create", r"Start-Process", r"-Force\b",
                   r"Invoke-Command", r"&\s*\$", r"\$\("):
        assert re.search(banned, body, re.IGNORECASE) is None, banned
    register = [line.strip() for line in code.splitlines() if "Register-ScheduledTask" in line]
    assert register == ["$null = Register-ScheduledTask -Xml $GavelXml -TaskPath $GavelPath -TaskName $GavelName"]
    variables = set(re.findall(r"\$([A-Za-z_][A-Za-z0-9_]*)", code))
    assert variables <= {"GavelParams", "GavelXml", "GavelPath", "GavelName", "null", "true"}, variables
    for field in ("xml", "path", "name"):
        assert f"$GavelParams.{field}" in code
    assert set(ACTIONS) == {SCRIPT.stem} and [p.name for p in ACTION_SCRIPTS_ROOT.glob("*.ps1")] == [SCRIPT.name]


def test_actions_spec_is_read_only_and_list_only_for_pin(monkeypatch):
    """F11: actions_spec().read_only is True (impl actions is a read-only impl); the pin's spec is list-only."""
    spec = actions_spec()
    assert IMPLS["actions"] == (ACTIONS_SERVER_NAME, actions_spec) and ACTIONS_SERVER_NAME == "gavel-actions"
    assert "actions" in READ_ONLY_IMPLS and spec.read_only is True
    assert (spec.name, spec.impl, spec.package) == ("gavel-actions", "actions", "gavel.windows.actions")
    assert spec.executable == sys.executable and spec.argv == ("-m", "gavel.windows.actions", "--shell", "powershell")
    pin = actions_spec(list_only=True)
    assert pin.argv[-1] == "--list-only" and pin.read_only is True
    assert pin.fingerprint()["launch"] == {"shell": "powershell", "scripts_sha256": scripts_sha256(ACTION_SCRIPTS_ROOT),
                                           "list_only": True}
    assert dict(spec.env).keys() == dict(servers.probes_spec().env).keys()
    assert scripts_sha256(ACTION_SCRIPTS_ROOT) != scripts_sha256()  # a separate root: the probes' hash is unchanged


@pytest.mark.parametrize("spec", [
    actions_spec(),  # no --list-only
    dataclasses.replace(actions_spec(list_only=True), executable="C:\\other\\python.exe"),
    dataclasses.replace(actions_spec(list_only=True), argv=("-m", "gavel.windows", "--shell", "powershell",
                                                            "--list-only")),
    dataclasses.replace(actions_spec(list_only=True), argv=("C:\\x\\evil.py", "--list-only")),
    dataclasses.replace(actions_spec(), argv=("-m", "gavel.windows.actions", "--list-only", "--shell", "powershell")),
])
async def test_dispatch_launches_impl_actions_only_list_only(spec, monkeypatch):
    """F11, at the one place servers are launched: an impl actions spec is launched only as `sys.executable -m
    gavel.windows.actions ... --list-only`; anything else is refused before any process starts (stdio_client is
    replaced so that a lock regression fails here instead of spawning a child)."""
    from gavel.mcp import dispatch
    from gavel.mcp.dispatch import McpTransport
    from gavel.mcp.limits import ServerError

    def never(*a, **k):
        pytest.fail("stdio_client reached: a child process would have been spawned")

    monkeypatch.setattr(dispatch, "stdio_client", never)
    transport = McpTransport()
    try:
        with pytest.raises((ServerError, ExceptionGroup)) as exc:
            await transport.open([spec])
    finally:
        await transport.close()
    assert "impl 'actions' launches only" in repr(exc.value)


def _xml(uri: str | None) -> str:
    reg = f"<RegistrationInfo><URI>{uri}</URI></RegistrationInfo>" if uri is not None else ""
    return f'<Task xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">{reg}<Actions/></Task>'


@pytest.mark.parametrize(("args", "ok"), [
    ({"path": "\\gavel\\", "name": "t1", "xml": _xml("\\gavel\\t1")}, True),
    ({"path": "\\", "name": "t1", "xml": _xml("\\t1")}, True),
    ({"path": "\\gavel\\", "name": "t1", "xml": _xml(None)}, True),  # no URI: nothing to compare
    ({"path": "\\gavel\\", "name": "t1", "xml": _xml("\\other\\t1")}, False),
    ({"path": "\\gavel\\", "name": "t1", "xml": _xml("\\gavel\\t2")}, False),
    ({"path": "\\gavel\\", "name": "t\x00", "xml": _xml(None)}, False),  # NUL
    ({"path": "\\gavel\\", "name": "t\n1", "xml": _xml(None)}, False),  # newline
    ({"path": "\\ga\tvel\\", "name": "t1", "xml": _xml(None)}, False),  # tab
    ({"path": "\\ga\x7fvel\\", "name": "t1", "xml": _xml(None)}, False),  # DEL
    ({"path": "\\..\\", "name": "t1", "xml": _xml(None)}, False),
    ({"path": "\\gavel\\.\\", "name": "t1", "xml": _xml(None)}, False),
    ({"path": "\\gavel\\", "name": "..", "xml": _xml(None)}, False),
    ({"path": "\\gavel\\", "name": "t1", "xml": "<Task"}, False),  # unparsable
    ({"path": "\\gavel\\", "name": "t1", "xml": "<!DOCTYPE x><Task/>"}, False),  # no DTDs
])
async def test_actions_server_path_name_and_uri_checks(marker, args, ok):
    """Fix round 1: control characters, `.`/`..` segments and an XML URI that names another task are refused before
    the runner."""
    runner = FakeRunner()
    async with _connect(build_server(runner=runner, marker=marker)) as s:
        text, err = await _call(s, TOOL, args)
    assert err is (not ok), text
    assert (runner.calls != []) is ok
    if not ok:
        assert text.startswith("bad_arg: ")
