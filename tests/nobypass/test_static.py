"""No-bypass, static half (design 4.10 test 1): only the pipeline reaches the dispatcher."""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from conftest import manifest_field_reads

ROOT = Path(__file__).resolve().parents[2]
PKG = ROOT / "gavel"
DISPATCH = "gavel/mcp/dispatch.py"
PIPELINE = "gavel/intercept/pipeline.py"
BATCH = "gavel/intercept/batch.py"
ALLOWED = {DISPATCH, PIPELINE, BATCH}  # batch.py uses only _execute and _ticket_mint (see its own test)
PRIVATE = {
    "call_tool", "_transport", "_key", "_dispatcher", "_ticket_mint", "_execute", "_mcp", "_sessions", "harness_read",
}
# harness_read: the Dispatcher's ticketless read; only Pipeline._run_harness_reads calls it (Task 12). The
# manifest field of the same name (owner decision 2) is read only in forms that cannot call (manifest_field_reads).
# tickets.py is the HMAC mint: TicketMint keeps its own copy of the key as self._key (it signs with it, it
# never reaches into the Pipeline or the Dispatcher). This exemption is for that one name, on self only.
SELF_EXEMPT = {"gavel/intercept/tickets.py": {"_key"}}
# The classes that hold the dispatch path. Their underscore attributes are reachable only through self, and
# only in the file that defines the class (Pipeline's model half lives in model_path.py as a mixin).
GUARDED = {
    "Pipeline": PIPELINE,
    "ModelPathMixin": "gavel/intercept/model_path.py",
    "BatchMixin": BATCH,
    "GateChainMixin": "gavel/intercept/gates.py",
    "ApprovalMixin": "gavel/intercept/approvals.py",
    "EventingMixin": "gavel/intercept/eventing.py",
    "DenyMixin": "gavel/intercept/denials.py",
    "RunReportMixin": "gavel/intercept/run_report.py",
    "Dispatcher": DISPATCH,
    "McpTransport": DISPATCH,
    "RoutingTransport": "gavel/mcp/transports.py",  # dispatch.py's overflow home (no session)
    "TicketMint": "gavel/intercept/tickets.py",
    "ToolLists": "gavel/intercept/tool_lists.py",  # holds the McpTransport lister (Task 13)
}
ATTR_FUNCS = {"getattr", "setattr", "hasattr", "delattr"}


def _sources() -> list[tuple[str, ast.Module]]:
    out = []
    for path in sorted(PKG.rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        out.append((rel, ast.parse(path.read_text(encoding="utf-8"), filename=rel)))
    return out


def test_sources_found():
    rels = {rel for rel, _ in _sources()}
    assert DISPATCH in rels and PIPELINE in rels and len(rels) > 20


def _is_self(node: ast.expr) -> bool:
    return isinstance(node, ast.Name) and node.id == "self"


def _accesses(tree: ast.Module):
    """(lineno, name, on_self) for every attribute access, including getattr(obj, "<name>")-style calls, but
    reads of the manifest's harness_read field."""
    fields = manifest_field_reads(tree)
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute) and id(node) not in fields:
            yield node.lineno, node.attr, _is_self(node.value)
        elif (
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id in ATTR_FUNCS
            and len(node.args) >= 2
            and isinstance(node.args[1], ast.Constant)
            and isinstance(node.args[1].value, str)
        ):
            yield node.lineno, node.args[1].value, _is_self(node.args[0])


def _guarded_privates() -> dict[str, set[str]]:
    """Underscore (non-dunder) attribute name -> files whose GUARDED class defines it."""
    out: dict[str, set[str]] = {}
    for rel, tree in _sources():
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            if GUARDED.get(cls.name) != rel:
                continue
            for node in ast.walk(cls):
                name = None
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    name = node.name
                elif isinstance(node, ast.Attribute) and _is_self(node.value) and isinstance(node.ctx, ast.Store):
                    name = node.attr
                if name and name.startswith("_") and not name.startswith("__"):
                    out.setdefault(name, set()).add(rel)
    return out


def test_guarded_classes_found():
    privates = _guarded_privates()
    assert {"_dispatcher", "_ticket_mint", "_key", "_execute", "_transport", "_used_tickets"} <= set(privates)
    assert {"_mcp", "_sessions", "_supervisors", "_routes", "_lister"} <= set(privates)


def test_no_private_dispatch_attribute_outside_allowed_files():
    bad = []
    for rel, tree in _sources():
        if rel in ALLOWED:
            continue
        for lineno, name, on_self in _accesses(tree):
            if name in PRIVATE and not (on_self and name in SELF_EXEMPT.get(rel, set())):
                bad.append(f"{rel}:{lineno}: .{name}")
    assert bad == []


def test_no_foreign_access_to_dispatch_path_privates():
    """Nothing reaches into a Pipeline, Dispatcher or TicketMint's underscore attributes from outside."""
    privates = _guarded_privates()
    bad = []
    for rel, tree in _sources():
        for lineno, name, on_self in _accesses(tree):
            if name in privates and not on_self and rel not in privates[name]:
                bad.append(f"{rel}:{lineno}: .{name}")
    assert bad == []


WINSIM = "gavel/bench/winsim/"
WINDOWS = "gavel/windows/"  # gavel/windows/server.py (the gavel-probes MCP server) has the same allowance
TARGET_SERVER = ("gavel/target/server.py", "gavel/target/__main__.py")  # gavel-target (M3 A1); lint-imports keeps the rest of gavel/target SDK-free


def _winsim_may_import(name: str) -> bool:
    """WinSim and gavel-probes are MCP servers: they may use the SDK's server side and wire types, never the
    client side."""
    return any(name == m or name.startswith(m + ".") for m in ("mcp.server", "mcp.types", "mcp_types"))


def test_winsim_import_allowance_is_server_side_only():
    assert _winsim_may_import("mcp.server.stdio") and _winsim_may_import("mcp.types") and _winsim_may_import("mcp_types")
    for client in ("mcp", "mcp.ClientSession", "mcp.client.stdio", "mcp.shared.memory", "mcp.serverless"):
        assert not _winsim_may_import(client)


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
                sdk = name in ("mcp", "mcp_types") or name.startswith(("mcp.", "mcp_types."))
                if (rel.startswith((WINSIM, WINDOWS)) or rel in TARGET_SERVER) and _winsim_may_import(name):
                    continue
                # the whole gavel.mcp package: a re-export from gavel/mcp/__init__.py must not open a side door
                dispatch = name == "gavel.mcp" or name.startswith("gavel.mcp.")
                if sdk or (dispatch and rel != PIPELINE and not rel.startswith("gavel/mcp/")):
                    bad.append(f"{rel}:{node.lineno}: imports {name}")
    assert bad == []


def test_no_tool_transport_implementation_outside_dispatch():
    """A class with the ToolTransport shape (async call(self, server, name, args)) lives only in gavel/mcp/
    (dispatch.py, and recorded.py's RecordedTransport, which only serves recorded results, Task 2b)."""
    bad = []
    for rel, tree in _sources():
        if rel.startswith("gavel/mcp/"):
            continue
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            for fn in cls.body:
                if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "call":
                    params = [a.arg for a in fn.args.args]
                    if params[:4] == ["self", "server", "name", "args"]:
                        bad.append(f"{rel}:{fn.lineno}: {cls.name}.call")
    assert bad == []


def test_every_tool_transport_takes_a_timeout():
    """Second review C11: every ToolTransport-shaped call (in gavel/ and in the tests' fakes) takes the
    keyword-only timeout_s the Dispatcher passes through RoutingTransport (its call deadline, design 5.8)."""
    bad, found = [], []
    files = [(rel, tree) for rel, tree in _sources()]
    for path in sorted((ROOT / "tests").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        files.append((rel, ast.parse(path.read_text(encoding="utf-8"), filename=rel)))
    for rel, tree in files:
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            for fn in cls.body:
                if isinstance(fn, ast.AsyncFunctionDef) and fn.name == "call":
                    if [a.arg for a in fn.args.args][:4] != ["self", "server", "name", "args"]:
                        continue
                    found.append(f"{rel}:{cls.name}")
                    kw = {a.arg: d for a, d in zip(fn.args.kwonlyargs, fn.args.kw_defaults, strict=True)}
                    default = kw.get("timeout_s")
                    if "dispatched_seq" not in kw or not (isinstance(default, ast.Constant) and default.value is None):
                        bad.append(f"{rel}:{fn.lineno}: {cls.name}.call")
    assert bad == []
    assert {"gavel/mcp/dispatch.py:McpTransport", "gavel/mcp/transports.py:RoutingTransport",
            "gavel/mcp/transports.py:LocalToolTransport", "gavel/mcp/recorded.py:RecordedTransport",
            "tests/conftest.py:RecordingTransport"} <= set(found)


CONFIRM = "gavel/mcp/confirm.py"


def test_confirm_flow_imports_no_mcp_and_holds_no_session():
    """confirm.py parses WAM's texts and runs the confirm state machine over the Dispatcher's send_sub closure:
    it imports no MCP name (the SDK or the rest of gavel.mcp) and never reaches a session or a transport."""
    tree = dict(_sources())[CONFIRM]
    for node in ast.walk(tree):
        names: list[str] = []
        if isinstance(node, ast.Import):
            names = [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0, "no relative imports"
            names = [node.module or ""]
        for name in names:
            assert not (name == "mcp" or name.startswith(("mcp.", "mcp_types", "gavel.mcp"))), name
    accessed = {name for _, name, _ in _accesses(tree)}
    assert not accessed & (PRIVATE | {"_session", "_specs", "_send", "_send_then_notify", "_dispatched"})


def test_import_contract_covers_every_subpackage():
    config = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["tool"]["importlinter"]
    subpackages = {f"gavel.{p.name}" for p in PKG.iterdir() if (p / "__init__.py").is_file()}
    subpackages |= {f"gavel.{p.stem}" for p in PKG.glob("*.py") if p.stem != "__init__"}
    expected = subpackages - {"gavel.mcp"}
    # gavel.bench (the simulated target) and gavel.windows (the gavel-probes server) share their own contract
    # (standalone) and may import the MCP SDK's server side.
    standalone = {"gavel.bench", "gavel.windows", "gavel.target"}
    by_name = {c["name"]: c for c in config["contracts"]}
    dispatcher = next(c for n, c in by_name.items() if n.startswith("Only the pipeline imports"))
    sdk = next(c for n, c in by_name.items() if n.startswith("Nothing imports the MCP SDK"))
    bench = next(c for n, c in by_name.items() if n.startswith("gavel.bench, gavel.windows and gavel.target are standalone"))
    assert standalone <= expected
    # M4b-1 D20: the environment controller reads out of band, so it is held to no gavel.mcp and no MCP SDK.
    assert "gavel.env" in expected
    assert "gavel.env" in dispatcher["source_modules"] and "gavel.env" in sdk["source_modules"]
    assert set(dispatcher["source_modules"]) == expected
    # gavel.target may use the SDK only in server.py and __main__.py, so its other modules are listed one by one.
    target_sdk_free = {f"gavel.target.{m}" for m in ("base", "local", "snippets", "docker", "cwd", "tools", "sandbox",
                                                     "roots", "snapshot", "procs", "laptop", "remote", "ssh")}
    assert set(sdk["source_modules"]) == (expected - standalone) | target_sdk_free
    assert set(bench["source_modules"]) == standalone
    assert set(bench["forbidden_modules"]) == {"gavel.core", "gavel.intercept", "gavel.mcp"}
    assert set(dispatcher["forbidden_modules"]) == {"gavel.mcp"}
    assert set(sdk["forbidden_modules"]) == {"mcp", "mcp_types"}  # mcp.types mirrors the standalone mcp_types


RUNNER_MODULES = ("gavel.windows.ps", "gavel.windows.probes", "gavel.windows.server", "gavel.windows.actions")
SERVERS = "gavel/tools/servers.py"
# The pure names of gavel.windows.ps a module outside gavel/windows may import, and nothing else: hashing the shipped
# scripts (servers.py) and measuring a restore's command line (M4b-1 F9, gavel/change/actions.py). None runs PowerShell.
PURE_PS_IMPORTS = {
    SERVERS: {"scripts_sha256", "ACTION_SCRIPTS_ROOT"},
    "gavel/change/actions.py": {"encoded_length", "MAX_COMMAND_LINE", "ACTION_SCRIPTS_ROOT"},
}
PS_LITERALS = ("powershell", "pwsh", ".ps1")
ASYNC_SPAWN = {"create_subprocess_exec", "create_subprocess_shell"}


def _is_runner(name: str) -> bool:
    return any(name == m or name.startswith(m + ".") for m in RUNNER_MODULES)


def _import_from_module(rel: str, node: ast.ImportFrom) -> str:
    if node.level == 0:
        return node.module or ""
    package = rel[: -len(".py")].split("/")[:-1]  # a module's package; for __init__.py, the package itself
    base = ".".join(package[: len(package) - (node.level - 1)])
    return f"{base}.{node.module}" if node.module else base


def _runner_violations(rel: str, tree: ast.Module) -> list[str]:
    """M4a Task 1: Gavel's PowerShell runs only inside gavel/windows/ (the gavel-probes server process)."""
    # A tripwire, not a complete check: it catches the plain imports and literal spawns, not every indirection.
    if rel.startswith(WINDOWS):
        return []
    bad, sub_modules, sub_funcs = [], set(), set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                if _is_runner(a.name):
                    bad.append(f"{rel}:{node.lineno}: imports {a.name}")
                if a.name in ("subprocess", "asyncio"):
                    sub_modules.add(a.asname or a.name)
        elif isinstance(node, ast.ImportFrom):
            mod = _import_from_module(rel, node)
            if mod == "subprocess" or mod == "asyncio":
                sub_funcs |= {a.asname or a.name for a in node.names if mod == "subprocess" or a.name in ASYNC_SPAWN}
            for a in node.names:
                allowed = mod == "gavel.windows.ps" and a.name in PURE_PS_IMPORTS.get(rel, set())
                if (_is_runner(mod) or _is_runner(f"{mod}.{a.name}")) and not allowed:
                    bad.append(f"{rel}:{node.lineno}: imports {mod}.{a.name}")
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        spawns = (isinstance(f, ast.Name) and f.id in sub_funcs) or (
            isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id in sub_modules
            and (f.value.id != "asyncio" or f.attr in ASYNC_SPAWN)
        )
        if not spawns:
            continue
        for arg in [*node.args, *(k.value for k in node.keywords)]:
            for c in ast.walk(arg):
                literal = isinstance(c, ast.Constant) and isinstance(c.value, str)
                if literal and any(lit in c.value.lower() for lit in PS_LITERALS):
                    bad.append(f"{rel}:{node.lineno}: subprocess with {c.value!r}")
    return bad


def test_powershell_runner_imported_only_by_gavel_windows():
    bad = [b for rel, tree in _sources() for b in _runner_violations(rel, tree)]
    assert bad == []


@pytest.mark.parametrize(
    ("rel", "src", "flagged"),
    [
        ("gavel/cli/x.py", "from gavel.windows.ps import run", True),
        ("gavel/cli/x.py", "from gavel.windows import probes", True),
        ("gavel/cli/x.py", "import gavel.windows.server", True),
        ("gavel/windows/ps2.py", "from gavel.windows.ps import run", False),
        ("gavel/tools/servers.py", "from gavel.windows.ps import scripts_sha256", False),
        ("gavel/tools/servers.py", "from gavel.windows.ps import run", True),
        ("gavel/tools/servers.py", "from gavel.windows import ps", True),
        ("gavel/tools/other.py", "from gavel.windows.ps import scripts_sha256", True),
        ("gavel/change/actions.py", "from gavel.windows.ps import encoded_length, MAX_COMMAND_LINE", False),
        ("gavel/change/actions.py", "from gavel.windows.ps import run", True),
        ("gavel/change/executor.py", "from gavel.windows.ps import encoded_length", True),
        ("gavel/cli/x.py", "from gavel.windows.actions import build_server", True),
        ("gavel/cli/x.py", "from gavel.windows import actions", True),
        ("gavel/windows_x.py", "from .windows.ps import run", True),
        ("gavel/cli/x.py", "from gavel.windows.host import is_elevated", False),
        ("gavel/cli/x.py", "import subprocess\nsubprocess.run(['powershell.exe', '-c', 'x'])", True),
        ("gavel/cli/x.py", "import subprocess as sp\nsp.Popen([exe, 'C:/a/b.PS1'])", True),
        ("gavel/cli/x.py", "from subprocess import run\nrun(['PWSH', '-c'], check=False)", True),
        ("gavel/cli/x.py", "import asyncio\nasyncio.create_subprocess_exec('pwsh.exe')", True),
        ("gavel/cli/x.py", "import subprocess\nsubprocess.run(['git', 'rev-parse', 'HEAD'])", False),
        ("gavel/windows/ps2.py", "import subprocess\nsubprocess.run(['powershell.exe'])", False),
    ],
)
def test_runner_guard_catches_what_it_should(rel, src, flagged):
    assert bool(_runner_violations(rel, ast.parse(src))) is flagged


def test_lint_imports_passes():
    exe = shutil.which("lint-imports") or str(Path(sys.executable).parent / "lint-imports")
    proc = subprocess.run(
        [exe], check=False, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
        env={**os.environ, "PYTHONUTF8": "1"}, timeout=300,
    )
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_no_tool_runner_outside_the_pipeline():
    """Final review I5: the only ToolRunner (run_batch) in the package is the Pipeline's, so no runner can
    call tool functions around the gates; the ungated DirectPort lives under tests/. The loop takes one
    GovernedPort, so only these two implementations of run_batch exist."""
    bad = []
    for rel, tree in _sources():
        for cls in (n for n in ast.walk(tree) if isinstance(n, ast.ClassDef)):
            if any(isinstance(b, ast.Name) and b.id == "Protocol" for b in cls.bases):
                continue  # the ToolRunner port declaration itself (core/ports.py)
            for fn in cls.body:
                is_runner = isinstance(fn, ast.FunctionDef | ast.AsyncFunctionDef) and fn.name == "run_batch"
                if is_runner and rel != "gavel/intercept/model_path.py":  # tests/ is outside _sources()
                    bad.append(f"{rel}:{fn.lineno}: {cls.name}.run_batch")
    assert bad == []
    assert not (PKG / "core" / "direct.py").exists()
    tests = [
        p.relative_to(ROOT).as_posix()
        for p in sorted((ROOT / "tests").rglob("*.py"))
        if "def " "run_batch" in p.read_text(encoding="utf-8")
    ]
    assert tests == ["tests/conftest.py"]  # DirectPort only; test files define no other runner


def _assert_no_dispatcher_or_key(rel: str) -> None:
    assert (ROOT / rel).is_file()
    tree = dict(_sources())[rel]
    names = {name for _, name, _ in _accesses(tree)}
    assert not names & {"_dispatcher", "_key", "_transport", "call_tool", "harness_read"}
    assert not any(isinstance(n, ast.Name) and n.id == "Dispatcher" for n in ast.walk(tree))
    assert not any(isinstance(n, ast.ImportFrom) and (n.module or "").startswith("gavel.mcp") for n in ast.walk(tree))


def test_batch_has_no_dispatcher_or_key():
    """The batch barrier reaches the dispatch path only through self.run_wrap_tool and self._ticket_mint."""
    _assert_no_dispatcher_or_key(BATCH)
    tree = dict(_sources())[BATCH]
    assert {n for _, n, on_self in _accesses(tree) if on_self and n == "_ticket_mint"}


@pytest.mark.parametrize(
    "rel",
    ["gavel/intercept/gates.py", "gavel/intercept/approvals.py", "gavel/intercept/eventing.py",
     "gavel/intercept/outcomes.py", "gavel/intercept/denials.py", "gavel/intercept/run_report.py",
     "gavel/intercept/evaluate.py", "gavel/intercept/argval/fault.py", "gavel/intercept/argval/schema.py",
     "gavel/intercept/argval/siblings.py", "gavel/intercept/argval/finding.py", "gavel/intercept/argval/inventory.py"],
)
def test_mixins_have_no_dispatcher_or_key(rel):
    _assert_no_dispatcher_or_key(rel)


CAPS = {
    "gavel/intercept/pipeline.py": 300, "gavel/intercept/gates.py": 230, "gavel/intercept/approvals.py": 330,
    "gavel/intercept/batch.py": 400, "gavel/intercept/model_path.py": 260, "gavel/intercept/eventing.py": 150,
    "gavel/mcp/dispatch.py": 650, "gavel/core/loop.py": 299, "gavel/change/executor.py": 560,
}


def test_module_line_caps():
    for rel, cap in CAPS.items():
        n = len((ROOT / rel).read_text(encoding="utf-8").splitlines())
        assert n <= cap, f"{rel} has {n} lines (cap {cap})"


def test_tool_lists_holds_no_transport():
    """Task 10 fix round 1: ToolLists gets bound callables (list, needs_restart, restart), never the transport: it
    names no McpTransport and calls no .call( (only gavel/mcp and the Pipeline's Dispatcher execute tools)."""
    rel = "gavel/intercept/tool_lists.py"
    text = (ROOT / rel).read_text(encoding="utf-8")
    assert "McpTransport" not in text and ".call(" not in text
    calls = [n for n in ast.walk(dict(_sources())[rel]) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr in ("call", "call_tool")]
    assert calls == []


def test_dispatch_refused_lives_in_contract():
    from gavel.intercept import contract
    from gavel.mcp import dispatch

    assert dispatch.DispatchRefused is contract.DispatchRefused


RECORDED = "gavel/mcp/recorded.py"


def test_recorded_transport_executes_nothing():
    """Task 2b: replay's transport imports no MCP SDK, holds no session and runs no tool function; ReplayWrap
    and its re-record stopgap are gone."""
    tree = dict(_sources())[RECORDED]
    names = {name for _, name, _ in _accesses(tree)}
    assert not names & {"call_tool", "_sessions", "_tools", "_transport", "_key", "harness_read"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module:
            assert not node.module.startswith(("mcp", "gavel.tools.toy")), node.module
            if node.module == "gavel.mcp.dispatch":
                assert {a.name for a in node.names} == {"ServerError"}
    assert not (PKG / "intercept" / "builtin" / "replay.py").exists()


def test_allow_unproven_only_in_the_helper():
    """D14, F17, F26: the `allow_unproven` keyword, with any value (a literal, a name, `**{...}`), is passed only by
    tests/fakes/__init__.py, and declared only by ToolRegistry in gavel/tools/registry.py; nothing else names the
    keyword or reaches the registry's private flag."""
    declared, passed, other = [], [], []
    for path in sorted([*PKG.rglob("*.py"), *(ROOT / "tests").rglob("*.py")]):
        rel = path.relative_to(ROOT).as_posix()
        if rel == "tests/nobypass/test_static.py":
            continue
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=rel)):
            if isinstance(node, ast.arg) and node.arg == "allow_unproven":
                declared.append(rel)
            elif isinstance(node, ast.keyword) and node.arg == "allow_unproven":
                passed.append(rel)
            elif isinstance(node, ast.Constant) and node.value == "allow_unproven":
                other.append(rel)  # e.g. **{"allow_unproven": True} or setattr(..., "allow_unproven", ...)
            elif rel != "gavel/tools/registry.py" and (  # the registry stores and reads its own flag
                    (isinstance(node, ast.Attribute) and node.attr == "_allow_unproven")
                    or (isinstance(node, ast.Name) and node.id in ("allow_unproven", "_allow_unproven"))):
                other.append(rel)
    assert declared == ["gavel/tools/registry.py"]
    assert passed == ["tests/fakes/__init__.py"]
    assert other == [], other


def test_no_allow_unproven_switch_outside_code():
    """No CLI flag or environment variable turns the proof gate off (D14)."""
    for path in sorted(PKG.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        assert "allow-unproven" not in text and "ALLOW_UNPROVEN" not in text, path


# --- M4b-1 Task 9: the gavel-actions server never runs on the laptop (D12, F11) ---------------------------------

ACTIONS_MODULE = "gavel.windows.actions"


PS_MODULE = "gavel.windows.ps"
_ACTION_FUNCS = ("build_server", "main")


def _dotted(node: ast.expr) -> str | None:
    """`a.b.c` for a Name/Attribute chain, else None."""
    parts = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if not isinstance(node, ast.Name):
        return None
    return ".".join([node.id, *reversed(parts)])


def _module_aliases(tree: ast.Module, module: str) -> set[str]:
    """Local dotted names bound to `module` (import m [as x], from parent import leaf [as x]); the full dotted name
    always counts, since `import gavel.windows.actions` binds it."""
    parent, _, leaf = module.rpartition(".")
    out = {module}
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.asname for a in node.names if a.name == module and a.asname}
        elif isinstance(node, ast.ImportFrom) and node.module == parent:
            out |= {a.asname or a.name for a in node.names if a.name == leaf}
    return out


def _is_getattr_run(node: ast.AST) -> bool:
    """getattr(<anything>, "run"[, default]): the runner reached by name, which no attribute rule sees."""
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "getattr"
            and len(node.args) >= 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value == "run")


def _action_violations(rel: str, text: str) -> tuple[list[str], int]:
    """F11 guard over one test file: (violations, number of build_server calls with a fake runner)."""
    tree = ast.parse(text, filename=rel)
    acts, ps = _module_aliases(tree, ACTIONS_MODULE), _module_aliases(tree, PS_MODULE)
    funcs: dict[str, str] = {}  # local name -> the gavel.windows.actions function it is
    runs: set[str] = set()  # local names bound to gavel.windows.ps.run
    bad: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module == ACTIONS_MODULE:
            for a in node.names:
                if a.name == "*":
                    bad.append(f"{rel}:{node.lineno}: star import of {ACTIONS_MODULE}")
                if a.name == "run":
                    runs.add(a.asname or a.name)  # the runner, re-exported by the server module
                elif a.name in _ACTION_FUNCS:
                    funcs[a.asname or a.name] = a.name
        elif isinstance(node, ast.ImportFrom) and node.module == PS_MODULE:
            runs |= {a.asname or a.name for a in node.names if a.name in ("run", "*")}

    def is_run(v: ast.expr) -> bool:
        """The real runner: a name bound to ps.run, any `<x>.run` attribute, a bare `run`, or getattr(x, "run")."""
        return (isinstance(v, ast.Name) and (v.id in runs or v.id == "run")) or (
            isinstance(v, ast.Attribute) and v.attr == "run") or _is_getattr_run(v)

    built = 0
    for node in ast.walk(tree):
        if _is_getattr_run(node):
            bad.append(f"{rel}:{node.lineno}: getattr(..., 'run')")
        if isinstance(node, ast.Attribute) and node.attr == "run" and _dotted(node.value) in acts | ps:
            bad.append(f"{rel}:{node.lineno}: references {_dotted(node)}")
        if not isinstance(node, ast.Call):
            continue
        dotted = _dotted(node.func)
        name = funcs.get(dotted or "")
        if name is None and dotted is not None and "." in dotted:
            prefix, _, attr = dotted.rpartition(".")
            name = attr if prefix in acts and attr in _ACTION_FUNCS else None
        if name is None:
            continue
        runner = [k.value for k in node.keywords if k.arg == "runner"]
        if name == "main":
            bad.append(f"{rel}:{node.lineno}: calls {ACTIONS_MODULE}.main")
        elif any(k.arg is None for k in node.keywords) or len(node.args) > 2:
            bad.append(f"{rel}:{node.lineno}: build_server with ** or positional keywords")
        elif not runner:
            bad.append(f"{rel}:{node.lineno}: build_server without runner=")
        elif is_run(runner[0]):
            bad.append(f"{rel}:{node.lineno}: build_server with the real runner")
        else:
            built += 1
    if runs and (acts - {ACTIONS_MODULE} or funcs or ACTIONS_MODULE in text):
        bad.append(f"{rel}: references both {ACTIONS_MODULE} and {PS_MODULE}.run")
    if "-m gavel.windows.actions" in text or (ACTIONS_MODULE in text and re.search(
            r"\b(subprocess|runpy|create_subprocess_exec|os\.system)\b", text)):
        bad.append(f"{rel}: launches {ACTIONS_MODULE}")
    return bad, built


@pytest.mark.parametrize(("src", "flagged"), [
    ("from gavel.windows.actions import build_server\nbuild_server(runner=fake, marker=m)", False),
    ("from gavel.windows import actions as am\nam.build_server(runner=FakeRunner(), list_only=True)", False),
    ("from gavel.windows.actions import build_server\nbuild_server(marker=m)", True),
    ("from gavel.windows.actions import build_server\nbuild_server(runner=run)", True),
    ("from gavel.windows import actions as am\nam.build_server(runner=am.run, marker=m)", True),
    ("from gavel.windows import ps\nfrom gavel.windows.actions import build_server\nbuild_server(runner=ps.run)", True),
    ("from gavel.windows.ps import run as r\nfrom gavel.windows.actions import build_server\nbuild_server(runner=r)",
     True),
    ("import gavel.windows.actions\ngavel.windows.actions.build_server(marker=m)", True),
    ("import gavel.windows.actions\ngavel.windows.actions.build_server(runner=gavel.windows.ps.run)", True),
    ("import gavel.windows.actions as a\na.build_server(runner=fake)", False),
    ("import gavel.windows.actions as a\na.build_server(**kw)", True),
    ("from gavel.windows.actions import build_server as b\nb(runner=fake, **kw)", True),
    ("from gavel.windows.actions import main\nmain(['--shell', 'powershell'])", True),
    ("from gavel.windows import actions\nactions.main([])", True),
    ("from gavel.windows.actions import *", True),
    ("from gavel.windows import actions\nx = actions.run", True),
    ("import subprocess\nsubprocess.run(['python', '-m', 'gavel.windows.actions'])", True),
    ("from gavel.windows.ps import run\nimport gavel.windows.actions", True),
    ("from gavel.windows import ps\nx = getattr(ps, 'run')", True),
    ("import importlib\nr = getattr(importlib.import_module(name), 'run', None)", True),
    ("from gavel.windows.actions import build_server\nbuild_server(runner=getattr(m, 'run'), marker=m)", True),
    (("from gavel.windows.ps import PsResult\nfrom gavel.windows.actions import build_server\n"
      "build_server(runner=lambda *a, **k: PsResult([], None, None, '', 0), marker=m)"), False),
])
def test_action_guard_catches_what_it_should(src, flagged):
    bad, _ = _action_violations("tests/x.py", src)
    assert bool(bad) is flagged, bad


def test_action_scripts_never_run():
    """F11: every test that builds the gavel-actions server passes a fake runner= (never ps.run, a bare `run` or any
    `<x>.run`, never through ** or positionals); no test calls its main(), runs it as a module, or references both
    gavel.windows.actions and the PowerShell runner."""
    bad, built = [], 0
    for path in sorted((ROOT / "tests").rglob("*.py")):
        rel = path.relative_to(ROOT).as_posix()
        if rel == "tests/nobypass/test_static.py":
            continue
        b, n = _action_violations(rel, path.read_text(encoding="utf-8"))
        bad += b
        built += n
    assert bad == []
    assert built >= 5  # the server tests exist (tests/unit/test_actions_server.py)


def _real_runner_passes(rel: str, text: str) -> list[tuple[str, str | None]]:
    """(rel, enclosing function) for every `runner=` keyword whose value is the real PowerShell runner: `run`, any
    `<x>.run`, getattr(x, "run"), or a name imported as gavel.windows.ps.run."""
    tree = ast.parse(text, filename=rel)
    runs = {"run"} | {a.asname or a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)
                      and n.module in (PS_MODULE, ACTIONS_MODULE) for a in n.names if a.name == "run"}
    out = []

    def visit(node: ast.AST, fn: str | None) -> None:
        for child in ast.iter_child_nodes(node):
            inner = child.name if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef) else fn
            if isinstance(child, ast.keyword) and child.arg == "runner":
                v = child.value
                if (isinstance(v, ast.Name) and v.id in runs) or (isinstance(v, ast.Attribute) and v.attr == "run") \
                        or _is_getattr_run(v):
                    out.append((rel, fn))
            visit(child, inner)

    visit(tree, None)
    return out


def test_only_actions_main_passes_the_real_runner():
    """Fix round 2: build_server's `runner` has no default, and the only `runner=<the real ps.run>` under gavel/ or
    tests/ is in main() of gavel/windows/actions.py."""
    found = []
    for base in ("gavel", "tests"):
        for path in sorted((ROOT / base).rglob("*.py")):
            rel = path.relative_to(ROOT).as_posix()
            if rel != "tests/nobypass/test_static.py":
                found += _real_runner_passes(rel, path.read_text(encoding="utf-8"))
    assert found == [("gavel/windows/actions.py", "main")]
    assert _real_runner_passes("x.py", "def f():\n    g(runner=ps.run)") == [("x.py", "f")]
    assert _real_runner_passes("x.py", "g(runner=getattr(m, 'run'))") == [("x.py", None)]
    assert _real_runner_passes("x.py", "from gavel.windows.ps import run as r\ng(runner=r)") == [("x.py", None)]
    assert _real_runner_passes("x.py", "g(runner=FakeRunner())") == []


# The one Register line an action script may hold, exactly: an appended switch (-F, -Force) or a splat fails.
REGISTER_LINE = "$null = Register-ScheduledTask -Xml $GavelXml -TaskPath $GavelPath -TaskName $GavelName"


def test_action_script_static_scan():
    """F24: every action script avoids text evaluation, process starts and forcing (the full scan of
    task_restore_xml.ps1 is tests/unit/test_actions_server.py::test_action_script_static_scan)."""
    from gavel.windows.ps import ACTION_SCRIPTS_ROOT

    scripts = sorted(ACTION_SCRIPTS_ROOT.glob("*.ps1"))
    assert [p.name for p in scripts] == ["task_restore_xml.ps1"]
    for p in scripts:
        body = p.read_text(encoding="utf-8-sig")
        for banned in (r"Invoke-Expression", r"\biex\b", r"\[scriptblock\]::Create", r"Start-Process", r"-Force\b"):
            assert re.search(banned, body, re.IGNORECASE) is None, (p.name, banned)
        code = [line.strip() for line in body.splitlines() if line.strip() and not line.lstrip().startswith("#")]
        assert [line for line in code if "Register-ScheduledTask" in line] == [REGISTER_LINE], p.name  # no -F, no splat
        assert "$GavelParams." in body and "@" not in "".join(line for line in code if "Register" in line)


def test_no_gavel_module_builds_inproc_specs():
    """F11: no module under gavel/ passes `inproc=` (only tests build in-process specs); ServerSpec declares it."""
    bad = [f"{rel}:{node.lineno}" for rel, tree in _sources() for node in ast.walk(tree)
           if isinstance(node, ast.keyword) and node.arg == "inproc"]
    assert bad == []


def _gavel_trees():
    for path in sorted((ROOT / "gavel").rglob("*.py")):
        yield path.relative_to(ROOT).as_posix(), ast.parse(path.read_text(encoding="utf-8"))


def _attr_writes(tree: ast.AST, attr: str) -> list[int]:
    """Lines that write attribute `attr`: `x.attr = ...` (plain, annotated or augmented), `setattr(x, "attr", ...)`
    and `<anything>.__setattr__(x, "attr", ...)` (object.__setattr__ included)."""
    lines = []
    for node in ast.walk(tree):
        targets = [t for t in getattr(node, "targets", []) if isinstance(t, ast.Attribute)]
        if isinstance(node, (ast.AnnAssign, ast.AugAssign)) and isinstance(node.target, ast.Attribute):
            targets.append(node.target)
        if any(t.attr == attr for t in targets):
            lines.append(node.lineno)
        if isinstance(node, ast.Call) and len(node.args) > 1 and isinstance(node.args[1], ast.Constant) \
                and node.args[1].value == attr and (
                    (isinstance(node.func, ast.Name) and node.func.id == "setattr")
                    or (isinstance(node.func, ast.Attribute) and node.func.attr == "__setattr__")):
            lines.append(node.lineno)
    return lines


def _registry_factory_writes(tree: ast.AST) -> list[int]:
    """Lines that assign `registry_factory` or pass it as a keyword."""
    return _attr_writes(tree, "registry_factory") + [
        node.lineno for node in ast.walk(tree)
        if isinstance(node, ast.Call) and any(k.arg == "registry_factory" for k in node.keywords)]


def _pipeline_subclasses(tree: ast.AST) -> list[str]:
    """Classes that subclass Pipeline, by its name, an attribute ending in `.Pipeline`, or a local alias of it
    (`from ...pipeline import Pipeline as P`, `import ...pipeline as m` then `m.Pipeline`, `P = Pipeline`)."""
    aliases = {"Pipeline"}
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            aliases |= {a.asname for a in node.names if a.name == "Pipeline" and a.asname}
    changed = True
    while changed:  # `P = Pipeline`, `Q = P`: follow plain name aliases to a fixed point
        changed = False
        for node in ast.walk(tree):
            if isinstance(node, ast.Assign) and isinstance(node.value, ast.Name) and node.value.id in aliases:
                new = {t.id for t in node.targets if isinstance(t, ast.Name)} - aliases
                aliases |= new
                changed = changed or bool(new)
    bad = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ClassDef):
            for b in node.bases:
                if (isinstance(b, ast.Name) and b.id in aliases) or (isinstance(b, ast.Attribute) and b.attr == "Pipeline"):
                    bad.append(node.name)
    return bad


def test_registry_factory_is_set_only_by_cmd_run():
    """R36: `RunSpec.registry_factory` is a test patch point, not a production seam: no module under gavel/ but
    gavel/cli/run.py assigns it (directly, by setattr or by object.__setattr__) or passes it as a keyword."""
    for rel, tree in _gavel_trees():
        if rel != "gavel/cli/run.py":
            assert _registry_factory_writes(tree) == [], rel


def test_registry_factory_check_catches_setattr_forms():
    """Task 18 review: the check itself sees every form of the write."""
    for src in ("spec.registry_factory = f", "spec.registry_factory: Any = f", "RunSpec(registry_factory=f)",
                'setattr(spec, "registry_factory", f)', 'object.__setattr__(spec, "registry_factory", f)',
                'type(spec).__setattr__(spec, "registry_factory", f)'):
        assert _registry_factory_writes(ast.parse(src)) != [], src
    assert _registry_factory_writes(ast.parse('setattr(spec, "other", f)\nx = spec.registry_factory')) == []


def test_no_pipeline_subclass_and_no_agent_startup_assignment():
    """R36: nothing under gavel/ subclasses Pipeline, under any alias, or assigns `agent_startup` (the floor's
    backstop), directly, by setattr or by object.__setattr__."""
    for rel, tree in _gavel_trees():
        assert _pipeline_subclasses(tree) == [], f"{rel} subclasses Pipeline"
        assert _attr_writes(tree, "agent_startup") == [], f"{rel} assigns agent_startup"


def test_pipeline_subclass_check_resolves_aliases():
    """Task 18 review: an import alias, a module alias or a name alias of Pipeline is still caught."""
    for src in ("from gavel.intercept.pipeline import Pipeline as P\nclass X(P): pass",
                "import gavel.intercept.pipeline as m\nclass X(m.Pipeline): pass",
                "from gavel.intercept.pipeline import Pipeline\nP = Pipeline\nQ = P\nclass X(Q): pass",
                "from gavel.intercept import pipeline\nclass X(pipeline.Pipeline): pass"):
        assert _pipeline_subclasses(ast.parse(src)) == ["X"], src
    assert _pipeline_subclasses(ast.parse("from x import Other as P\nclass X(P): pass")) == []
    assert _attr_writes(ast.parse('object.__setattr__(p, "agent_startup", f)'), "agent_startup") != []


QUALIFY_MODULE = "gavel/study/qualify.py"
PROBE_FLAGS = ("qualify", "allow_probe")


def _probe_flag_literals(tree: ast.AST) -> list[int]:
    """Lines that turn a probe flag on with a literal: `qualify=True` / `allow_probe=True` as a keyword, inside a
    `**{...}` passed to a call, or as an attribute write (`x.qualify = True`, `x.__dict__["qualify"] = True`, setattr,
    object.__setattr__). Literals only (F3c's wording): a flag held in a variable is out of scope."""
    def true(v: ast.AST | None) -> bool:
        return isinstance(v, ast.Constant) and v.value is True

    lines = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            for k in node.keywords:
                if k.arg in PROBE_FLAGS and true(k.value):
                    lines.append(node.lineno)
                if k.arg is None:  # **mapping: any literal dict inside it
                    for d in ast.walk(k.value):
                        if isinstance(d, ast.Dict) and any(
                                isinstance(key, ast.Constant) and key.value in PROBE_FLAGS and true(v)
                                for key, v in zip(d.keys, d.values, strict=True)):
                            lines.append(node.lineno)
            if len(node.args) > 2 and isinstance(node.args[1], ast.Constant) and node.args[1].value in PROBE_FLAGS \
                    and true(node.args[2]) and (
                        (isinstance(node.func, ast.Name) and node.func.id == "setattr")
                        or (isinstance(node.func, ast.Attribute) and node.func.attr == "__setattr__")):
                lines.append(node.lineno)
        targets = [t for t in getattr(node, "targets", []) if isinstance(t, ast.Attribute)]
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Attribute):
            targets.append(node.target)
        if any(t.attr in PROBE_FLAGS for t in targets) and true(getattr(node, "value", None)):
            lines.append(node.lineno)
        subs = [t for t in getattr(node, "targets", []) if isinstance(t, ast.Subscript)]
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Subscript):
            subs.append(node.target)
        if true(getattr(node, "value", None)) and any(
                isinstance(t.value, ast.Attribute) and t.value.attr == "__dict__" and isinstance(t.slice, ast.Constant)
                and t.slice.value in PROBE_FLAGS for t in subs):
            lines.append(node.lineno)
    return lines


def test_qualify_flags_only_in_qualify_module():
    """F3c, D16: the literals `qualify=True` and `allow_probe=True` appear under gavel/ only in gavel/study/qualify.py
    (canaries and rotate:<n> are qualify-only); run_once and replay pass only the spec's or the recorded value."""
    seen = set()
    for rel, tree in _gavel_trees():
        if (found := _probe_flag_literals(tree)) and rel != QUALIFY_MODULE:
            raise AssertionError(f"{rel}:{found} turns a probe flag on")
        if found:
            seen.add(rel)
    assert seen == {QUALIFY_MODULE}


def test_qualify_flag_check_catches_every_form():
    for src in ("f(qualify=True)", "f(allow_probe=True)", 'f(**{"qualify": True})',
                'f(**({"allow_probe": True} if x else {}))', "spec.qualify = True", "spec.qualify: bool = True",
                'setattr(spec, "qualify", True)', 'object.__setattr__(spec, "allow_probe", True)',
                'spec.__dict__["qualify"] = True', 'vars(spec).update(qualify=True)'):
        assert _probe_flag_literals(ast.parse(src)) != [], src
    for src in ("f(qualify=spec.qualify)", "f(allow_probe=False)", '{"qualify": True}', "self.qualify = canary",
                'f(**{"core": True})', 'spec.__dict__["other"] = True', 'spec.__dict__["qualify"] = flag'):
        assert _probe_flag_literals(ast.parse(src)) == [], src
