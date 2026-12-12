"""The PowerShell runner (design 6.4, M4a C6) with the subprocess faked: argv, encoding, faults, hashing."""

from __future__ import annotations

import base64
import hashlib
import json
import subprocess
from pathlib import Path
from typing import ClassVar

import pytest
import rfc8785

from gavel.windows import ps
from gavel.windows.ps import PRELUDE, encoded_command, run, scripts_sha256

SHIPPED = Path(ps.__file__).parent / "scripts"
DEFAULT_ROOT = ps.SCRIPTS_ROOT  # read at import, before the autouse fixture below replaces it
FIXTURES = Path(__file__).resolve().parents[1] / "windows_host" / "scripts"  # echo.ps1 lives here (Task 2)


@pytest.fixture(autouse=True)
def _fixture_scripts(monkeypatch):
    """The runner's own tests use the test fixture scripts (echo) as their default root."""
    monkeypatch.setattr(ps, "SCRIPTS_ROOT", FIXTURES)


def _decode(encoded: str) -> str:
    return base64.b64decode(encoded).decode("utf-16-le")


def _shipped_ids() -> list[str]:
    return sorted(p.stem for p in SHIPPED.glob("*.ps1"))


class FakePopen:
    """Captures argv and kwargs; communicate returns the canned (stdout, stderr) or raises TimeoutExpired."""

    instances: ClassVar[list[FakePopen]] = []
    stdout = b"[]"
    stderr = b""
    returncode = 0
    hang = False

    def __init__(self, argv, **kwargs):
        self.argv = argv
        self.kwargs = kwargs
        self.pid = 4242
        self.killed = False
        self.calls = 0
        type(self).instances.append(self)

    def communicate(self, timeout=None):
        self.calls += 1
        if type(self).hang and self.calls == 1:
            raise subprocess.TimeoutExpired(self.argv, timeout)
        self.returncode = type(self).returncode if not self.killed else 1
        return type(self).stdout, type(self).stderr

    def kill(self):
        self.killed = True


@pytest.fixture
def fake(monkeypatch):
    killed: list[int] = []

    class P(FakePopen):
        instances: ClassVar[list[FakePopen]] = []

    monkeypatch.setattr(ps.subprocess, "Popen", P)
    monkeypatch.setattr(ps, "_kill_tree", lambda pid: killed.append(pid))
    P.killed_trees = killed
    return P


def _err(type_: str, id_: str, message: str = "localised text") -> bytes:
    line = json.dumps({"gavel_error": {"type": type_, "id": id_, "message": message}})
    return ("some noise\r\n" + line + "\r\n").encode("utf-8")


def test_argv_is_exactly_the_spec(fake):
    run("echo", {"x": 1}, timeout_s=5)
    p = fake.instances[0]
    argv = p.argv
    assert argv[0].lower().endswith(r"\system32\windowspowershell\v1.0\powershell.exe")
    assert Path(argv[0]).is_absolute()
    assert argv[1:7] == ["-NoProfile", "-NonInteractive", "-NoLogo", "-ExecutionPolicy", "Bypass", "-EncodedCommand"]
    assert argv[7] == encoded_command("echo", {"x": 1})
    assert len(argv) == 8
    assert p.kwargs["creationflags"] & subprocess.CREATE_NO_WINDOW
    assert p.kwargs["stdin"] is subprocess.DEVNULL
    assert p.kwargs.get("shell", False) is False


def test_pwsh_uses_the_resolved_path(fake):
    run("echo", {}, timeout_s=5, shell="pwsh", pwsh_path=r"C:\x\pwsh.exe")
    assert fake.instances[0].argv[0] == r"C:\x\pwsh.exe"


@pytest.mark.parametrize("path", [None, "pwsh.exe", ""])
def test_pwsh_without_an_absolute_path_is_unavailable(fake, path):
    r = run("echo", {}, timeout_s=5, shell="pwsh", pwsh_path=path)
    assert r.fault == "unavailable" and r.value is None and fake.instances == []


def test_launch_failure_is_unavailable(monkeypatch):
    def boom(*a, **k):
        raise FileNotFoundError("no such file")

    monkeypatch.setattr(ps.subprocess, "Popen", boom)
    r = run("echo", {}, timeout_s=5)
    assert r.fault == "unavailable" and r.value is None and r.exit_code is None


def test_missing_systemroot_is_unavailable(fake, monkeypatch):
    monkeypatch.delenv("SystemRoot", raising=False)
    monkeypatch.delenv("SYSTEMROOT", raising=False)
    r = run("echo", {}, timeout_s=5)
    assert r.fault == "unavailable" and fake.instances == []


def test_params_never_interpolated():
    hostile = "'; Remove-Item C:\\ -Recurse #"
    script = _decode(encoded_command("echo", {"x": hostile}))
    assert "Remove-Item" not in script and PRELUDE in script
    assert script.startswith(PRELUDE)
    blob = base64.b64encode(rfc8785.dumps({"x": hostile})).decode("ascii")
    assert f"'{blob}'" in script
    assert "ConvertTo-Json -InputObject @(& {" in script and "-Depth 6 -Compress" in script


def test_params_decode_and_error_check_are_inside_the_try():
    """Fix round 1: a params decode failure and a non-terminating error both land in the catch (gavel_error)."""
    script = _decode(encoded_command("echo", {"x": 1}))
    try_at, catch_at = script.index("try {"), script.index("} catch {")
    decode_at = script.index("$GavelParams = ")
    clear_at, body_at = script.index("$Error.Clear()"), script.index("$GavelParams\n", decode_at + 1)
    check_at = script.index("if ($Error.Count) { throw $Error[0] }")
    assert try_at < decode_at < clear_at < body_at < check_at < catch_at
    assert script.index("[Console]::Out.Write($GavelOut)") > check_at


def test_script_bom_never_reaches_the_template(tmp_path):
    (tmp_path / "bom.ps1").write_bytes(b"\xef\xbb\xbf'body'")
    script = _decode(encoded_command("bom", {}, scripts_root=tmp_path))
    assert "﻿" not in script and "'body'" in script


def test_command_line_over_the_windows_limit_is_refused(fake):
    with pytest.raises(ValueError, match="32767"):
        run("echo", {"x": "a" * 20000}, timeout_s=5)
    assert fake.instances == []
    run("echo", {"x": "a" * 1000}, timeout_s=5)
    assert len(fake.instances) == 1


def test_prelude_is_verbatim():
    assert PRELUDE == (
        "$ErrorActionPreference='Stop'; [Console]::OutputEncoding=[Text.UTF8Encoding]::new($false); "
        "$ProgressPreference='SilentlyContinue'"
    )


def test_success_returns_the_array(fake):
    fake.stdout = '[{"s":"Ünï"}]'.encode()
    r = run("echo", {}, timeout_s=5)
    assert r == ps.PsResult(value=[{"s": "Ünï"}], fault=None, error=None, stderr="", exit_code=0)


@pytest.mark.parametrize(
    ("type_", "id_", "fault"),
    [
        ("System.Management.Automation.PSInvalidOperationException", "x,y", "blocked_on_input"),
        ("System.Exception", "HostFunctionNotImplemented.NonInteractive,z", "blocked_on_input"),
        ("System.Management.Automation.ItemNotFoundException", "PathNotFound,Get-Item", "not_found"),
        ("Microsoft.PowerShell.Commands.ServiceCommandException",
         "NoServiceFoundForGivenName,Microsoft.PowerShell.Commands.GetServiceCommand", "not_found"),
        ("Microsoft.PowerShell.Commands.ServiceCommandException", "CouldNotStopService,x", "script_error"),
        ("Microsoft.PowerShell.Cmdletization.Cim.CimJobException",
         "CmdletizationQuery_NotFound_TaskName,Get-ScheduledTask", "not_found"),
        ("Microsoft.PowerShell.Cmdletization.Cim.CimJobException", "HRESULT 0x8004,x", "script_error"),
        ("System.UnauthorizedAccessException", "x", "script_error"),
    ],
)
def test_fault_classes(fake, type_, id_, fault):
    fake.stdout = b""
    fake.stderr = _err(type_, id_)
    fake.returncode = 1
    r = run("echo", {}, timeout_s=5)
    assert r.fault == fault and r.value is None and r.exit_code == 1
    assert r.error == {"type": type_, "id": id_, "message": "localised text"}
    assert "some noise" in r.stderr


def test_error_line_wins_over_stdout(fake):
    fake.stdout = b"[1]"
    fake.stderr = _err("System.Exception", "x")
    fake.returncode = 0
    r = run("echo", {}, timeout_s=5)
    assert r.fault == "script_error" and r.value is None


def test_malformed_error_line_is_script_error(fake):
    fake.stdout = b"[1]"
    fake.stderr = b'{"gavel_error": {"type": 1}}\r\n'
    fake.returncode = 1
    r = run("echo", {}, timeout_s=5)
    assert r.fault == "script_error" and r.value is None and r.error is None


def test_nonzero_exit_without_an_error_line_is_script_error(fake):
    fake.stdout = b"[1]"
    fake.stderr = b"ParserError: localised\r\n"
    fake.returncode = 1
    r = run("echo", {}, timeout_s=5)
    assert r.fault == "script_error" and r.value is None and r.error is None


@pytest.mark.parametrize("stdout", [b"", b"\xff\xfe[]", b"not json", b'{"a":1}', b"1", b"[1] trailing", b"null"])
def test_bad_output(fake, stdout):
    fake.stdout = stdout
    r = run("echo", {}, timeout_s=5)
    assert r.fault == "bad_output" and r.value is None and r.exit_code == 0


def test_timeout_kills_the_tree(fake):
    fake.hang = True
    r = run("echo", {}, timeout_s=0.5)
    assert r.fault == "timeout" and r.value is None and r.exit_code is None
    assert fake.killed_trees == [4242]
    assert fake.instances[0].killed


@pytest.mark.parametrize("script_id", ["../x", "Echo", "echo.ps1", "", "a" * 41, "no_such_script", "e-cho"])
def test_unknown_script_id_refused(script_id, fake):
    with pytest.raises(ValueError):
        encoded_command(script_id, {})
    with pytest.raises(ValueError):
        run(script_id, {}, timeout_s=5)
    assert fake.instances == []


def test_scripts_root_is_honoured(tmp_path):
    (tmp_path / "mine.ps1").write_text("'body-marker'", encoding="utf-8")
    assert "'body-marker'" in _decode(encoded_command("mine", {}, scripts_root=tmp_path))
    with pytest.raises(ValueError):
        encoded_command("echo", {}, scripts_root=tmp_path)


def test_every_shipped_script_fits_the_command_line():
    ids = _shipped_ids()
    assert ids and "echo" not in ids  # the fixture is test-only, so scripts_sha256 covers only the probes
    assert all(len(encoded_command(s, {"a": "x" * 300}, scripts_root=SHIPPED)) < 32000 for s in ids)


def test_params_are_decoded_without_date_coercion():
    """PowerShell 6+ ConvertFrom-Json alters ISO 8601 and /Date()/ strings unless -DateKind String; a shell
    without that parameter is refused, and 5.1 keeps the plain decode (Task 2 fix round 1)."""
    script = _decode(encoded_command("echo", {"x": 1}))
    assert "if ($PSVersionTable.PSVersion.Major -ge 6) {" in script
    assert "(Get-Command ConvertFrom-Json).Parameters.ContainsKey('DateKind')" in script
    assert "ConvertFrom-Json -InputObject $GavelJson -DateKind String" in script
    assert "} else { $GavelParams = ConvertFrom-Json -InputObject $GavelJson }" in script
    assert script.index("-DateKind String") < script.index("$Error.Clear()") < script.index("} catch {")


def test_scripts_sha256_matches_jcs_definition(tmp_path):
    (tmp_path / "b.ps1").write_bytes(b"two")
    (tmp_path / "a.ps1").write_bytes("Ünï".encode())
    pairs = sorted([["a.ps1", hashlib.sha256("Ünï".encode()).hexdigest()],
                    ["b.ps1", hashlib.sha256(b"two").hexdigest()]])
    assert scripts_sha256(tmp_path) == hashlib.sha256(rfc8785.dumps(pairs)).hexdigest()
    (tmp_path / "b.ps1").write_bytes(b"changed")
    assert scripts_sha256(tmp_path) != hashlib.sha256(rfc8785.dumps(pairs)).hexdigest()


def test_scripts_sha256_default_is_the_shipped_dir(monkeypatch):
    assert DEFAULT_ROOT.resolve() == SHIPPED.resolve()
    monkeypatch.setattr(ps, "SCRIPTS_ROOT", DEFAULT_ROOT)
    assert scripts_sha256() == scripts_sha256(SHIPPED)


def test_result_is_frozen():
    r = ps.PsResult(value=[], fault=None, error=None, stderr="", exit_code=0)
    with pytest.raises(AttributeError):
        r.value = None  # type: ignore[misc]
