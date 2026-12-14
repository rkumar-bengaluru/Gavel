"""Server specs: the gavel-probes spec and the read-only rule of M4a C1."""

from __future__ import annotations

import dataclasses
import json
import os
import sys

import pytest

from gavel.tools import servers
from gavel.tools.servers import (
    IMPLS,
    PROBES_SERVER_NAME,
    READ_ONLY_IMPLS,
    WINSIM_SCENARIO,
    ServerSpec,
    probes_spec,
    winsim_spec,
)
from gavel.windows.ps import scripts_sha256

ENV_KEYS = {"PYTHONUTF8", "SystemRoot", "windir", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA"}
PWSH = "C:\\Program Files\\PowerShell\\7\\pwsh.exe"


def test_probes_spec_is_read_only_and_portable(monkeypatch):
    monkeypatch.setenv("PSModulePath", "C:\\evil")
    monkeypatch.setenv("NODE_OPTIONS", "--require x")
    monkeypatch.setenv("POWERSHELL_EXE", "C:\\evil.exe")
    spec = probes_spec()
    assert IMPLS["probes"] == (PROBES_SERVER_NAME, probes_spec) and PROBES_SERVER_NAME == "gavel-probes"
    assert READ_ONLY_IMPLS == frozenset({"wam", "probes", "actions"})  # P4, F11: gavel-actions is read-only here
    assert spec.read_only is True and spec.replayed is False
    assert (spec.name, spec.impl, spec.package, spec.commit) == ("gavel-probes", "probes", "gavel.windows", None)
    assert spec.executable == sys.executable
    assert spec.argv == ("-m", "gavel.windows", "--shell", "powershell")
    assert spec.fingerprint() == {
        "name": "gavel-probes", "impl": "probes", "package": "gavel.windows", "commit": None,
        "launch": {"shell": "powershell", "scripts_sha256": scripts_sha256()},
    }
    env = dict(spec.env)
    assert set(env) == ENV_KEYS and env["PYTHONUTF8"] == "1"
    assert all(env[k] == os.environ[k] for k in ENV_KEYS - {"PYTHONUTF8"})


def test_probes_spec_pwsh_path_is_resolved_once_and_never_fingerprinted(monkeypatch):
    found: list[str] = []

    def which(name):
        found.append(name)
        return PWSH

    monkeypatch.setattr(servers.shutil, "which", which)
    spec = probes_spec("pwsh")
    assert found == ["pwsh"]
    assert spec.argv == ("-m", "gavel.windows", "--shell", "pwsh", "--pwsh-path", PWSH)
    assert spec.fingerprint()["launch"] == {"shell": "pwsh", "scripts_sha256": scripts_sha256()}
    text = json.dumps(spec.fingerprint())
    assert "PowerShell" not in text and "\\\\" not in text and ":/" not in text
    given = probes_spec("pwsh", "D:\\pwsh.exe")
    assert given.argv[-2:] == ("--pwsh-path", "D:\\pwsh.exe") and found == ["pwsh"]  # not looked up again
    assert given.fingerprint() == spec.fingerprint()  # the path is an environment fact
    monkeypatch.setattr(servers.shutil, "which", lambda name: None)
    with pytest.raises(ValueError, match="pwsh"):
        probes_spec("pwsh")
    with pytest.raises(ValueError):
        probes_spec("bash")  # type: ignore[arg-type]


def _spec(impl: str, executable: str, argv: tuple[str, ...], **kw) -> ServerSpec:
    return ServerSpec(name="windows-admin-mcp", impl=impl, executable=executable, argv=argv, package="p",
                      commit=None, launch=(), **kw)


def test_mislabelled_spec_is_read_only():
    read_only = [
        dataclasses.replace(probes_spec(), impl="winsim"),
        _spec("winsim", "C:\\Program Files\\nodejs\\node.exe", ("C:\\wam\\dist\\index.js",)),
        _spec("winsim", sys.executable, ("-m", "gavel.windows")),
        _spec("winsim", sys.executable, ()),  # what replay rebuilds, without the replayed flag
        _spec("winsim", "C:\\other\\python.exe", ("-m", "gavel.bench.winsim")),
        _spec("test", sys.executable, ("server.js",)),
        _spec("test", "C:\\node.exe", ("server.py",)),
        _spec("x", sys.executable, ("server.py",)),
        _spec("probes", "", (), replayed=True),  # a read-only impl stays read-only in replay
    ]
    for spec in read_only:
        assert spec.read_only is True, spec
    not_read_only = [
        winsim_spec(WINSIM_SCENARIO, 7),
        _spec("winsim", sys.executable, (), inproc=object()),
        _spec("winsim", sys.executable, (), replayed=True),
        _spec("winsim", "", ()),
        _spec("test", sys.executable, ("C:\\t\\server.py",)),
    ]
    for spec in not_read_only:
        assert spec.read_only is False, spec


def test_replayed_does_not_change_equality():
    a = _spec("winsim", sys.executable, ())
    assert a == dataclasses.replace(a, replayed=True)


def test_read_only_impls_include_actions():
    """P4, F11, D24': actions is read-only (on the laptop it is read-only host mode); Lock 5 guards wam and probes,
    and exempts actions (base64 JSON parameters, never interpolated)."""
    from gavel.tools.servers import ARG_GUARDED_IMPLS, actions_spec

    assert READ_ONLY_IMPLS == frozenset({"wam", "probes", "actions"})
    assert ARG_GUARDED_IMPLS == frozenset({"wam", "probes"})
    assert actions_spec().read_only is True and actions_spec(list_only=True).read_only is True
