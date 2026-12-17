"""The pinned windows-admin-mcp launch (M4a Task 5, C7 and C8): the checkout check, the spec and its portable
launch facts, the Gavel-written config, the manifests' server pins and `gavel tools pin --impl wam`.

No test here launches WAM or node: the node lookup is faked, and the checkout tests use a stand-in git repo."""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

import pytest
import yaml

from gavel.cli.main import main
from gavel.core.canon import sha256_hex
from gavel.tools import pins, wam
from gavel.tools.servers import IMPLS, wam_spec
from gavel.tools.wam import (
    WAM_PIN,
    WamCheckoutError,
    WamPin,
    check_wam_checkout,
    dist_sha256,
    write_wam_config,
)

ROOT = Path(__file__).resolve().parents[2]
MANIFESTS = ROOT / "gavel" / "tools" / "manifests" / "windows_admin_mcp"
FAKE_NODE = "C:\\fake\\nodejs\\node.exe"
C7_ENV = {"SystemRoot", "windir", "PATH", "TEMP", "TMP", "USERPROFILE", "LOCALAPPDATA", "WINDOWS_ADMIN_MCP_CONFIG"}
LAUNCH_FACTS = {"package", "commit", "dist_sha256", "sdk_version", "zod_version", "node_major", "config_sha256"}


@pytest.fixture
def fake_node(monkeypatch):
    monkeypatch.setattr(wam, "resolve_node", lambda: (FAKE_NODE, 24))


def _git(root: Path, *args: str) -> str:
    cmd = ["git", "-C", str(root), "-c", "user.name=t", "-c", "user.email=t@t", "-c", "commit.gpgsign=false", *args]
    return subprocess.run(cmd, check=True, capture_output=True, text=True, encoding="utf-8").stdout.strip()


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _version(path: Path, version: str) -> None:
    _write(path, json.dumps({"name": path.parent.name, "version": version}))


@pytest.fixture
def checkout(tmp_path) -> tuple[Path, WamPin]:
    """A stand-in fork: one tracked file, an ignored dist/ and node_modules/, and the pin that matches it."""
    root = tmp_path / "wam"
    root.mkdir()
    _git(root, "init", "-q")
    _write(root / ".gitignore", "dist/\nnode_modules/\n")
    _write(root / "package.json", '{"name": "windows-admin-mcp"}\n')
    _git(root, "add", ".")
    _git(root, "commit", "-q", "-m", "init")
    _write(root / "dist" / "index.js", "console.log(1);\n")
    _write(root / "dist" / "modules" / "a.js", "export {};\n")
    _version(root / "node_modules" / "@modelcontextprotocol" / "sdk" / "package.json", "1.32.2")
    _version(root / "node_modules" / "zod" / "package.json", "4.6.7")
    pin = WamPin(package="windows-admin-mcp@1.1.0", commit=_git(root, "rev-parse", "HEAD"),
                 dist_sha256=dist_sha256(root / "dist"), sdk_version="1.32.2", zod_version="4.6.7")
    check_wam_checkout(root, pin)  # the untouched stand-in passes
    return root, pin


def _refused(root: Path, pin: WamPin) -> str:
    with pytest.raises(WamCheckoutError) as e:
        check_wam_checkout(root, pin)
    return str(e.value)


def test_dist_sha256_definition(tmp_path):
    _write(tmp_path / "dist" / "index.js", "x")
    _write(tmp_path / "dist" / "sub" / "b.js", "yy")
    pairs = sorted([rel, hashlib.sha256(data).hexdigest()] for rel, data in (("index.js", b"x"), ("sub/b.js", b"yy")))
    assert dist_sha256(tmp_path / "dist") == sha256_hex(pairs)


def test_checkout_refusals(checkout, monkeypatch):
    root, pin = checkout
    assert _refused(root, WamPin(**{**pin.__dict__, "commit": "0" * 40})).startswith("HEAD ")

    _write(root / "x.jsonl", "{}\n")  # an untracked audit file is ignored
    check_wam_checkout(root, pin)

    (root / "package.json").write_text("{}\n", encoding="utf-8")
    assert _refused(root, pin) == "dirty: package.json"
    _git(root, "checkout", "--", "package.json")
    _write(root / "notes.txt", "x")  # any other untracked file is dirty
    assert _refused(root, pin) == "dirty: notes.txt"
    (root / "notes.txt").unlink()

    (root / "dist" / "modules" / "a.js").write_text("export { x };\n", encoding="utf-8")
    assert _refused(root, pin).startswith("dist_sha256 ")
    (root / "dist" / "modules" / "a.js").write_text("export {};\n", encoding="utf-8")
    check_wam_checkout(root, pin)

    (root / "dist" / "index.js").rename(root.parent / "index.js.bak")
    assert _refused(root, pin) == "missing dist/index.js"
    (root / "dist" / "modules" / "a.js").rename(root.parent / "a.js.bak")
    assert _refused(root, pin) == "empty dist/"
    (root.parent / "index.js.bak").rename(root / "dist" / "index.js")
    (root.parent / "a.js.bak").rename(root / "dist" / "modules" / "a.js")
    check_wam_checkout(root, pin)

    _version(root / "node_modules" / "zod" / "package.json", "4.6.8")
    assert _refused(root, pin).startswith("zod_version ")
    _version(root / "node_modules" / "zod" / "package.json", "4.6.7")
    _version(root / "node_modules" / "@modelcontextprotocol" / "sdk" / "package.json", "1.33.0")
    assert _refused(root, pin).startswith("sdk_version ")
    (root / "node_modules" / "@modelcontextprotocol" / "sdk" / "package.json").unlink()
    assert _refused(root, pin).startswith("sdk_version ")
    _version(root / "node_modules" / "@modelcontextprotocol" / "sdk" / "package.json", "1.32.2")
    check_wam_checkout(root, pin)

    monkeypatch.setenv("PATH", "")
    assert _refused(root, pin).startswith("git unavailable: ")


def test_checkout_refuses_a_directory_that_is_not_a_repo(tmp_path):
    assert _refused(tmp_path, WAM_PIN).startswith("git unavailable: ")


def test_dirty_paths_of_a_rename():
    """A rename's old path is a field of its own in `-z` output, with no "XY " prefix: it is reported whole."""
    assert wam._dirty("R  new name.txt\0ab cd.txt\0?? audit.jsonl\0 M src/x.ts\0") == [
        "new name.txt", "ab cd.txt", "src/x.ts"]


def _which(monkeypatch, path: str | None) -> None:
    monkeypatch.setattr(wam.shutil, "which", lambda name: path)


def _node_version(monkeypatch, result) -> list:
    calls: list = []

    def run(cmd, **kwargs):
        calls.append(cmd)
        if isinstance(result, BaseException):
            raise result
        return subprocess.CompletedProcess(cmd, 0, stdout=result, stderr="")

    monkeypatch.setattr(wam.subprocess, "run", run)
    return calls


@pytest.mark.parametrize("shim", ["C:\\x\\node.cmd", "C:\\x\\node.bat", "C:\\x\\node.CMD", "C:\\x\\node"])
def test_resolve_node_refuses_a_shim(monkeypatch, shim):
    _which(monkeypatch, shim)
    calls = _node_version(monkeypatch, "v24.11.1\n")
    with pytest.raises(ValueError, match="not node.exe"):
        wam.resolve_node()
    assert calls == []  # refused before anything is run


@pytest.mark.parametrize("found", [None, "", "node.exe"])
def test_resolve_node_refuses_not_found(monkeypatch, found):
    _which(monkeypatch, found)
    calls = _node_version(monkeypatch, "v24.11.1\n")
    with pytest.raises(ValueError, match="node not found on PATH"):
        wam.resolve_node()
    assert calls == []


@pytest.mark.parametrize("out", ["vX", "", "v", "24.11.1", "v24", "vv24.1.0", "v-1.0.0", "v24.11.1 extra"])
def test_resolve_node_refuses_an_unparseable_version(monkeypatch, out):
    _which(monkeypatch, "C:\\x\\node.exe")
    _node_version(monkeypatch, out + "\n")
    with pytest.raises(ValueError, match="node --version"):
        wam.resolve_node()


@pytest.mark.parametrize("exc", [OSError("access denied"), subprocess.TimeoutExpired(["node"], 30.0),
                                 subprocess.CalledProcessError(1, ["node"])])
def test_resolve_node_refuses_a_failing_node(monkeypatch, exc):
    _which(monkeypatch, "C:\\x\\node.exe")
    _node_version(monkeypatch, exc)
    with pytest.raises(ValueError, match="node --version failed"):
        wam.resolve_node()


def test_resolve_node_gives_path_and_major(monkeypatch):
    _which(monkeypatch, "C:\\x\\node.exe")
    calls = _node_version(monkeypatch, "v24.11.1\r\n")
    assert wam.resolve_node() == ("C:\\x\\node.exe", 24)
    assert calls == [["C:\\x\\node.exe", "--version"]]


def test_wam_pin_is_well_formed():
    assert WAM_PIN.package == "windows-admin-mcp@1.1.0"
    assert re.fullmatch(r"[0-9a-f]{40}", WAM_PIN.commit) and re.fullmatch(r"[0-9a-f]{64}", WAM_PIN.dist_sha256)
    assert re.fullmatch(r"\d+\.\d+\.\d+", WAM_PIN.sdk_version) and re.fullmatch(r"\d+\.\d+\.\d+", WAM_PIN.zod_version)


def test_wam_spec_launch_facts_portable(fake_node, tmp_path, monkeypatch):
    for key in ("PSModulePath", "NODE_OPTIONS", "POWERSHELL_EXE"):
        monkeypatch.setenv(key, "C:\\evil")
    monkeypatch.setenv("SystemRoot", "C:\\WINDOWS")
    root, state = tmp_path / "wam", tmp_path / "state"
    spec = wam_spec(root, state)
    assert IMPLS["wam"] == ("windows-admin-mcp", wam_spec)
    assert (spec.name, spec.impl, spec.package, spec.commit) == (
        "windows-admin-mcp", "wam", WAM_PIN.package, WAM_PIN.commit)
    assert spec.read_only is True
    assert spec.executable == FAKE_NODE and spec.argv == (str(root / "dist" / "index.js"),)  # node direct, no shim
    assert spec.call_timeout_s == 60.0 and wam_spec(root, state, call_timeout_s=5.0).call_timeout_s == 5.0
    env = dict(spec.env)
    assert set(env) == C7_ENV
    assert env["PATH"] == "C:\\WINDOWS\\System32;C:\\WINDOWS\\System32\\WindowsPowerShell\\v1.0"
    assert env["WINDOWS_ADMIN_MCP_CONFIG"] == str(state.resolve() / "wam-config.json")
    launch = dict(spec.launch)
    assert set(launch) == LAUNCH_FACTS
    assert launch == {
        "package": WAM_PIN.package, "commit": WAM_PIN.commit, "dist_sha256": WAM_PIN.dist_sha256,
        "sdk_version": WAM_PIN.sdk_version, "zod_version": WAM_PIN.zod_version, "node_major": 24,
        "config_sha256": launch["config_sha256"],
    }
    text = json.dumps(spec.fingerprint())
    for path in (str(tmp_path), json.dumps(str(tmp_path))[1:-1], "fake", "node.exe", "C:", "wam-audit"):
        assert path not in text
    # the same config in another state dir gives the same fingerprint: paths are environment facts
    assert wam_spec(tmp_path / "other", tmp_path / "s2").fingerprint() == spec.fingerprint()


def test_wam_spec_refuses_relative_root(fake_node, tmp_path):
    with pytest.raises(ValueError, match="absolute"):
        wam_spec(Path("windows-admin-mcp"), tmp_path / "state")
    assert not (tmp_path / "state").exists()  # refused before anything is written


def test_wam_spec_refuses_without_system_root(fake_node, tmp_path, monkeypatch):
    monkeypatch.delenv("SystemRoot", raising=False)
    with pytest.raises(ValueError, match="SystemRoot"):
        wam_spec(tmp_path / "wam", tmp_path / "state")


def test_wam_config_has_absolute_audit_path_and_confirmation(fake_node, tmp_path):
    path = write_wam_config(tmp_path / "state")
    assert path == (tmp_path / "state").resolve() / "wam-config.json"
    config = json.loads(path.read_text(encoding="utf-8"))
    assert config["safety"]["requireConfirmation"] is True
    audit = Path(config["audit"]["path"])
    assert audit.is_absolute() and audit == (tmp_path / "state").resolve() / "wam-audit.jsonl"
    assert config["audit"]["enabled"] is True and config["modules"]["safety"] is True
    without = json.loads(json.dumps(config))
    del without["audit"]["path"]
    assert dict(wam_spec(tmp_path / "wam", tmp_path / "state").launch)["config_sha256"] == sha256_hex(without)


def test_manifest_server_pins_match_wam_pin():
    files = sorted(MANIFESTS.glob("*.yaml"))
    assert len(files) >= 16
    for f in files:
        doc = yaml.safe_load(f.read_text(encoding="utf-8"))
        assert doc["server_pin"] == {"package": WAM_PIN.package, "commit": WAM_PIN.commit[:7]}, f.name


def test_run_accepts_impl_wam_only_with_wam_root(capsys):
    """Task 6b wired `gavel run --impl wam` (read-only host mode; tests/unit/test_cli_run.py covers it)."""
    with pytest.raises(SystemExit) as e:
        main(["run", "--profile", "test-frontier", "--impl", "wam", "t"])
    assert e.value.code == 2
    assert "--impl wam requires --wam-root" in capsys.readouterr().err


# --- gavel tools pin --impl wam ---------------------------------------------------------------------------------


@pytest.fixture
def pin_root(tmp_path, monkeypatch) -> Path:
    root = tmp_path / "pins"
    monkeypatch.setattr(pins, "PIN_ROOT", root)
    return root


def _listing(monkeypatch, defs) -> list:
    from gavel.intercept.pipeline import Pipeline

    specs: list = []

    async def listed(spec):
        specs.append(spec)
        return defs

    monkeypatch.setattr(Pipeline, "list_definitions", staticmethod(listed))
    return specs


def _no_input(monkeypatch):
    monkeypatch.setattr("builtins.input", lambda *_: pytest.fail("must not ask"))


def test_pin_wam_requires_wam_root(capsys):
    with pytest.raises(SystemExit) as e:
        main(["tools", "pin", "--impl", "wam", "--review"])
    assert e.value.code == 2 and "--impl wam requires --wam-root" in capsys.readouterr().err
    with pytest.raises(SystemExit) as e:
        main(["tools", "pin", "--impl", "winsim", "--review", "--wam-root", "C:\\x"])
    assert e.value.code == 2 and "--wam-root requires --impl wam" in capsys.readouterr().err


def test_pin_wam_checks_the_checkout_after_elevation(pin_root, fake_node, monkeypatch, capsys, tmp_path):
    from gavel.cli import tools as cli_tools

    specs = _listing(monkeypatch, [])
    _no_input(monkeypatch)
    order: list[str] = []
    monkeypatch.setattr(cli_tools, "is_elevated", lambda: order.append("elevated") or True)
    monkeypatch.setattr(cli_tools, "check_wam_checkout", lambda root: order.append("checkout"))
    assert main(["tools", "pin", "--impl", "wam", "--wam-root", str(tmp_path), "--review", "--yes"]) == 2
    assert order == ["elevated"] and specs == []  # elevation first: nothing checked or launched

    def refuse(root):
        raise WamCheckoutError("dirty: src/\x1b[31mx.ts")

    monkeypatch.setattr(cli_tools, "is_elevated", lambda: False)
    monkeypatch.setattr(cli_tools, "check_wam_checkout", refuse)
    capsys.readouterr()
    assert main(["tools", "pin", "--impl", "wam", "--wam-root", str(tmp_path), "--review", "--yes"]) == 2
    out = capsys.readouterr().out
    assert out.startswith("refused: windows-admin-mcp checkout is not the pinned build: dirty: src/")
    assert "\x1b" not in out  # git-supplied text is escaped
    assert specs == [] and not pin_root.exists()


def test_pin_wam_spec_refusal_is_escaped_exit_2(pin_root, monkeypatch, capsys, tmp_path):
    from gavel.cli import tools as cli_tools

    specs = _listing(monkeypatch, [])
    _no_input(monkeypatch)
    monkeypatch.setattr(cli_tools, "is_elevated", lambda: False)
    monkeypatch.setattr(cli_tools, "check_wam_checkout", lambda root: None)

    def refuse():
        raise ValueError("node resolves to C:\\x\\\x1b[31mnode.cmd, not node.exe")

    monkeypatch.setattr(wam, "resolve_node", refuse)
    assert main(["tools", "pin", "--impl", "wam", "--wam-root", str(tmp_path), "--review", "--yes"]) == 2
    out = capsys.readouterr().out
    assert out.startswith("refused: node resolves to ") and out.rstrip().endswith("not node.exe")
    assert "\x1b" not in out and len(out.splitlines()) == 1
    assert specs == [] and not pin_root.exists()


def test_pin_wam_lists_the_pinned_spec(pin_root, fake_node, monkeypatch, capsys, tmp_path):
    from gavel.cli import tools as cli_tools
    from gavel.tools.registry import ToolDefinition

    specs = _listing(monkeypatch, [ToolDefinition("windows-admin-mcp", "services_list", "d", {"type": "object"}, None)])
    _no_input(monkeypatch)
    checked: list[Path] = []
    monkeypatch.setattr(cli_tools, "is_elevated", lambda: False)
    monkeypatch.setattr(cli_tools, "check_wam_checkout", checked.append)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "wam").mkdir()
    assert main(["tools", "pin", "--impl", "wam", "--wam-root", "wam", "--review", "--yes"]) == 0
    assert checked == [(tmp_path / "wam").resolve()]  # a relative --wam-root is resolved before the check
    [spec] = specs
    assert (spec.name, spec.impl, spec.commit) == ("windows-admin-mcp", "wam", WAM_PIN.commit)
    assert spec.argv == (str((tmp_path / "wam").resolve() / "dist" / "index.js"),)
    assert (pin_root / "windows-admin-mcp.wam.json").exists()
