"""No-bypass, static half (design 4.10 test 1): only the pipeline reaches the dispatcher."""

from __future__ import annotations

import ast
import os
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "gavel"
DISPATCH = "gavel/mcp/dispatch.py"
PIPELINE = "gavel/intercept/pipeline.py"
ALLOWED = {DISPATCH, PIPELINE}
PRIVATE = {"call_tool", "_transport", "_key"}
# tickets.py is the HMAC mint: TicketMint keeps its own copy of the key as self._key (it signs with it, it
# never reaches into the Pipeline or the Dispatcher). This exemption is for that one name, on self only.
SELF_EXEMPT = {"gavel/intercept/tickets.py": {"_key"}}


def _sources() -> list[tuple[str, ast.Module]]:
    out = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        out.append((rel, ast.parse(path.read_text(encoding="utf-8"), filename=rel)))
    return out


def test_sources_found():
    rels = {rel for rel, _ in _sources()}
    assert DISPATCH in rels and PIPELINE in rels and len(rels) > 20


def test_no_private_dispatch_attribute_outside_allowed_files():
    bad = []
    for rel, tree in _sources():
        if rel in ALLOWED:
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.Attribute) and node.attr in PRIVATE:
                own = isinstance(node.value, ast.Name) and node.value.id == "self"
                if own and node.attr in SELF_EXEMPT.get(rel, set()):
                    continue
                bad.append(f"{rel}:{node.lineno}: .{node.attr}")
    assert bad == []


def test_no_dispatch_or_mcp_import_outside_allowed_files():
    bad = []
    for rel, tree in _sources():
        if rel == DISPATCH:
            continue
        for node in ast.walk(tree):
            names: list[str] = []
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
                names = [node.module] + [f"{node.module}.{a.name}" for a in node.names]
            for name in names:
                sdk = name == "mcp" or name.startswith("mcp.")
                dispatch = name == "gavel.mcp.dispatch" or name.startswith("gavel.mcp.dispatch.")
                if sdk or (dispatch and rel != PIPELINE):
                    bad.append(f"{rel}:{node.lineno}: imports {name}")
    assert bad == []


def test_no_tool_transport_implementation_outside_dispatch():
    """A class with the ToolTransport shape (async call(self, server, name, args)) lives only in dispatch.py."""
    bad = []
    for rel, tree in _sources():
        if rel == DISPATCH:
            continue
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            for fn in cls.body:
                if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "call":
                    params = [a.arg for a in fn.args.args]
                    if params[:4] == ["self", "server", "name", "args"]:
                        bad.append(f"{rel}:{fn.lineno}: {cls.name}.call")
    assert bad == []


def test_import_contract_covers_every_subpackage():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["importlinter"]
    subpackages = {f"gavel.{p.name}" for p in PKG.iterdir() if (p / "__init__.py").is_file()}
    subpackages |= {f"gavel.{p.stem}" for p in PKG.glob("*.py") if p.stem != "__init__"}
    expected = subpackages - {"gavel.mcp"}
    for contract in config["contracts"]:
        assert set(contract["source_modules"]) == expected, contract["name"]
    forbidden = {m for c in config["contracts"] for m in c["forbidden_modules"]}
    assert forbidden == {"gavel.mcp.dispatch", "mcp"}


def test_lint_imports_passes():
    exe = shutil.which("lint-imports") or str(Path(sys.executable).parent / "lint-imports")
    proc = subprocess.run(
        [exe], check=False, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONUTF8": "1"}, timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr
