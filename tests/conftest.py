import json
import os
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence

from gavel.core.budgets import Budgets, BudgetState
from gavel.core.canon import sha256_hex
from gavel.core.events import EventLog
from gavel.core.exposure import CatalogueEntry
from gavel.core.ports import Stop, ToolResult
from gavel.models.base import ModelAdapter, ModelRequest, ModelResponse, ToolCallReq, ToolSpec
from gavel.tools.core_tools import summary_of

os.environ["PYTHONUTF8"] = "1"


def wait_until(pred, timeout: float, interval: float = 0.05) -> None:
    import time

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if pred():
            return
        time.sleep(interval)
    raise TimeoutError("condition not met in time")


def rechain(run_dir, edit) -> None:
    """Edit a recorded log's event dicts (edit takes the list and returns the new one) and re-hash the chain, so
    the edited log is not refused as broken."""
    from gavel.core.canon import canonical
    from gavel.core.events import GENESIS

    path = run_dir / "events.jsonl"
    dicts = [json.loads(line) for line in path.read_bytes().split(b"\n") if line]
    prev, out = GENESIS, []
    for d in edit(dicts):
        d["prev_hash"] = prev
        d["hash"] = sha256_hex({k: v for k, v in d.items() if k != "hash"})
        prev = d["hash"]
        out.append(canonical(d))
    path.write_bytes(b"\n".join(out) + b"\n")


def edit_fingerprint(run_dir, fn) -> None:
    """Apply fn to run.started's fingerprint (the first event) and re-chain the log."""

    def edit(dicts):
        assert dicts[0]["kind"] == "run.started"
        fn(dicts[0]["payload"]["fingerprint"])
        return dicts

    rechain(run_dir, edit)


def manifest_field_reads(tree) -> set[int]:
    """ids of the `.harness_read` Attribute nodes that read the manifest field (owner decision 2), not the
    Dispatcher's method of the same name: `x.harness_read.at`, `x.harness_read.args`, and
    `x.harness_read is [not] None`. None of these forms can call a method, so the no-bypass AST checks skip
    them and still see every other reference."""
    import ast

    out: set[int] = set()
    for node in ast.walk(tree):
        if (isinstance(node, ast.Attribute) and node.attr in ("at", "args")
                and isinstance(node.value, ast.Attribute) and node.value.attr == "harness_read"):
            out.add(id(node.value))
        elif (isinstance(node, ast.Compare) and isinstance(node.left, ast.Attribute)
              and node.left.attr == "harness_read" and len(node.ops) == 1
              and isinstance(node.ops[0], ast.Is | ast.IsNot)
              and isinstance(node.comparators[0], ast.Constant) and node.comparators[0].value is None):
            out.add(id(node.left))
    return out


def line_count(path) -> int:
    try:
        return open(path, "rb").read().count(b"\n")
    except OSError:
        return 0


def make_response(text="", tool_calls=(), stop_reason=None, model="fake-model"):
    from gavel.models.base import ModelResponse, Usage

    return ModelResponse(
        text=text,
        tool_calls=tuple(tool_calls),
        usage=Usage(input=10, output=5),
        latency_ms=1,
        provider_request_id=None,
        stop_reason=stop_reason or ("tool_use" if tool_calls else "end_turn"),
        model=model,
        provider_blocks=None,
        raw={},
    )


class FakeAdapter:
    """Scripted ModelAdapter: items are ModelResponse (returned) or BaseException (raised). `preflight_error`, when
    set, is what `preflight()` raises (M6b D5); otherwise the preflight passes without a call."""

    def __init__(self, profile, script, *, preflight_error: BaseException | None = None):
        self.profile = profile
        self.script = list(script)
        self.requests = []
        self.preflight_error = preflight_error

    def preflight(self) -> None:
        if self.preflight_error is not None:
            raise self.preflight_error

    def build_payload(self, req) -> dict:
        return {"fake": True, "request": req.model_dump(mode="json")}

    async def complete(self, req):
        self.requests.append(req)
        item = self.script.pop(0)
        if isinstance(item, BaseException):
            raise item
        return item


class ScriptedApprovalPort:
    """ApprovalPort that replays scripted decisions and records the cards it received."""

    def __init__(self, decisions):
        self.decisions = list(decisions)
        self.cards = []

    async def request(self, card):
        self.cards.append(card)
        return self.decisions.pop(0)


# The services a RecordingTransport reports in its inventory by default (M6 D13): generic names only.
INVENTORY_ROWS = tuple({"name": n, "display_name": d, "status": "Running"} for n, d in (
    ("Spooler", "Print Spooler"), ("Fax", "Fax"), ("W32Time", "Windows Time"), ("wuauserv", "Windows Update"),
    ("BITS", "Background Intelligent Transfer Service"), ("EventLog", "Windows Event Log"), ("Dhcp", "DHCP Client"),
    ("Dnscache", "DNS Client")))


class RecordingTransport:
    """ToolTransport that records every call it receives; it serves any tool name. The live-inventory harness read
    (sim_probe_svc_inventory, M6 D13) is answered from `inventory` through tests/fakes.svc_inventory_text and recorded
    in `inventory_reads`, not in `calls`, which keep the calls under test."""

    def __init__(self, inventory=INVENTORY_ROWS):
        self.calls = []
        self.seqs = []
        self.inventory = list(inventory)
        self.inventory_reads = []

    async def call(self, server, name, args, *, dispatched_seq, timeout_s=None):
        from fakes import SVC_INVENTORY, svc_inventory_text

        if name == SVC_INVENTORY:
            self.inventory_reads.append(dispatched_seq)
            from gavel.intercept.contract import TransportResult

            return TransportResult(svc_inventory_text(self.inventory), False, {})
        self.calls.append((server, name, args))
        self.seqs.append(dispatched_seq)
        from gavel.intercept.contract import result_text

        return result_text({"ok": name, "n": len(self.calls)})


# --- The M1 direct port (no interceptors), test-only since the final review (I5): a production port that
# called tool functions directly could bypass every gate. It implements GovernedPort without gating. ------


class DirectPort:
    """Ungated, test-only GovernedPort: the adapter for the model, tool functions called directly.

    Lifecycle hooks do nothing except agent_startup (writes tools.listed, like the Pipeline) and loop_tick
    (the M1 budget check)."""

    def __init__(
        self,
        adapter: ModelAdapter,
        tools: Mapping[str, tuple[ToolSpec, Callable[[dict], dict]]],
        log: EventLog,
        *,
        budgets: Budgets | None = None,
        principal: str = "tester",
    ) -> None:
        self.adapter = adapter
        self.tools = dict(tools)
        self.log = log
        self.budgets = budgets or Budgets(tokens=adapter.profile.token_budget)
        self.principal = principal
        self.halted: str | None = None
        self.closed = 0
        self.specs = tuple(spec for spec, _ in self.tools.values())
        self.views = {}  # GovernedPort is runtime_checkable: the loop renders with port.views (C9)
        self.catalogue = tuple(  # F9: GovernedPort.catalogue (M6 D6), category gavel, closure empty
            CatalogueEntry(s.name, "gavel", "read", (), summary_of(s.description), s.description) for s in self.specs)
        self.aliases: dict[str, str] = {}  # F9: GovernedPort.aliases (M6 D6, Task 5)

    async def agent_startup(self) -> None:
        hashes = {s.name: sha256_hex(s.model_dump(mode="json")) for s in self.specs}
        self.log.append(
            "tools.listed", {"tool_def_hashes": hashes}, actor="harness", on_behalf_of=self.principal, mode="live"
        )

    async def input(self, task: str) -> str:
        return task

    async def loop_tick(self, state: BudgetState) -> Stop | None:
        reason = state.exceeded(self.budgets)
        return Stop(reason) if reason else None

    async def output(self, text: str) -> str:
        return text

    async def agent_shutdown(self) -> None:
        return None

    async def aclose(self) -> None:
        self.closed += 1

    def fingerprint(self) -> dict:
        return {"interceptors": []}

    def final_report(self) -> dict:
        return {}

    async def __call__(self, req: ModelRequest, *, step_id: str) -> ModelResponse:
        return await self.adapter.complete(req)

    async def run_batch(self, calls: Sequence[ToolCallReq], *, step_id: str) -> list[ToolResult]:
        return [self._run_one(c) for c in calls]

    def _run_one(self, c: ToolCallReq) -> ToolResult:
        def res(text: str, is_error: bool, server: str | None = None) -> ToolResult:
            origin = "dispatched" if server else "harness"
            return ToolResult(call_id=c.id, name=c.name, text=text, is_error=is_error, origin=origin, server=server)

        if c.parse_error is not None:
            return res(f"error: could not parse arguments: {c.parse_error}", True)
        entry = self.tools.get(c.name)
        if entry is None:
            avail = ", ".join(sorted(self.tools))
            return res(f"error: unknown tool '{c.name}'. Available tools: {avail}", True)
        try:
            return res(json.dumps(entry[1](c.args or {}), ensure_ascii=False), False, "toy")
        except Exception as exc:  # noqa: BLE001 - tool failures go back to the model
            return res(f"error: {type(exc).__name__}: {exc}", True, "toy")


async def reconcile_open(pipeline) -> None:
    """Close every open ledger entry as verified: a stand-in for Task 13a's verification, so a test of the
    Dispatcher's own single-use checks reaches the Dispatcher instead of the ledger's identical-intent refusal."""
    for entry in pipeline.executor.ledger.report()["unknown"]:
        await pipeline.executor.ledger.close(entry["intent_key"], "verified")


def registry_of(manifests, specs=(), server=None, *, unproven=False):
    """A ToolRegistry over `manifests` (a name -> manifest dict or an iterable) for pipeline tests.

    A manifest whose name has a spec in `specs` gets that definition; any other gets a permissive
    `{"type": "object"}` one. Every definition is pinned, so every model-visible tool is offered. unproven: built
    by tests/fakes.unproven_registry, so the AWAITING_VM_PROOF tools are not hidden (M4b-1 D14)."""
    from fakes import unproven_registry

    from gavel.tools.registry import ToolDefinition, ToolRegistry, pins_from_definitions

    ms = list(manifests.values() if isinstance(manifests, Mapping) else manifests)
    ms += _inventory_probe(ms)
    by_name = {s.name: s for s in specs}
    defs = [
        ToolDefinition.from_spec(m.server, by_name[m.tool])
        if m.tool in by_name
        else ToolDefinition(m.server, m.tool, "", {"type": "object"}, None)
        for m in ms
    ]
    reg = (unproven_registry if unproven else ToolRegistry)({(m.server, m.tool): m for m in ms},
                                                            pins_from_definitions(defs))
    for s in sorted({d.server for d in defs}):
        reg.set_definitions(s, [d for d in defs if d.server == s], impl="local")
    return reg


def _inventory_probe(ms):
    """The shipped sim_probe_svc_inventory manifest, when a windows-admin-mcp manifest declares `inventory` and the
    list lacks it (M6 D13): the batch's inventory read needs it, as a real WinSim listing has it."""
    from gavel.tools import MANIFEST_ROOT
    from gavel.tools.manifest import load_manifests

    server = "windows-admin-mcp"
    wants = any(m.server == server and any(getattr(p, "inventory", None) for p in m.args_policy.values()) for m in ms)
    if not wants or any((m.server, m.tool) == (server, "sim_probe_svc_inventory") for m in ms):
        return []
    return [load_manifests(MANIFEST_ROOT)[(server, "sim_probe_svc_inventory")]]


# --- process helpers (test-only: find the children this test process started) ------------------------


def _parents() -> dict[int, int]:
    """pid -> parent pid for every process on the machine."""
    if sys.platform == "win32":
        import ctypes
        from ctypes import wintypes

        class Entry(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD), ("cntUsage", wintypes.DWORD), ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t), ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD), ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", ctypes.c_long), ("dwFlags", wintypes.DWORD), ("szExeFile", ctypes.c_wchar * 260),
            ]

        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        snap = k32.CreateToolhelp32Snapshot(0x2, 0)  # TH32CS_SNAPPROCESS
        out: dict[int, int] = {}
        try:
            e = Entry()
            e.dwSize = ctypes.sizeof(Entry)
            ok = k32.Process32FirstW(snap, ctypes.byref(e))
            while ok:
                out[e.th32ProcessID] = e.th32ParentProcessID
                ok = k32.Process32NextW(snap, ctypes.byref(e))
        finally:
            k32.CloseHandle(wintypes.HANDLE(snap))
        return out
    text = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True, check=True).stdout
    return {int(a): int(b) for a, b in (line.split() for line in text.splitlines() if line.strip())}


def _descendants() -> set[int]:
    parents = _parents()
    found, frontier = set(), {os.getpid()}
    while frontier:
        frontier = {p for p, pp in parents.items() if pp in frontier and p not in found}
        found |= frontier
    return found


def _alive(pids: set[int]) -> set[int]:
    return pids & set(_parents())


def _direct_children(pids: set[int]) -> set[int]:
    parents = _parents()
    return {p for p in pids if parents.get(p) == os.getpid()}
