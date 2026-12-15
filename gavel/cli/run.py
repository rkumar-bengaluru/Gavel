"""`gavel run`, `gavel prompt show` and `gavel replay --exact`."""

from __future__ import annotations

import asyncio
import getpass
import json
import re
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any

import yaml
from rich.console import Console

from gavel.approval.cli import CLIApprovalPort
from gavel.change.executor import InProcessChangeExecutor
from gavel.cli.escape import escape_lines, escape_text
from gavel.cli.tools import ELEVATED
from gavel.core import kinds
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.ledger_store import LedgerStore
from gavel.core.loop import run
from gavel.core.owner_lock import OwnerLock
from gavel.core.render import render
from gavel.core.ulid import new_ulid
from gavel.intercept.builtin.model_cache import ModelCacheWrap
from gavel.intercept.bundle import BundleMissing, required_interceptors
from gavel.intercept.contract import Interceptor, Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.cache import ModelCache
from gavel.models.factory import make_adapter
from gavel.models.profiles import ARMS, ModelProfile, ProfileError, load_profile
from gavel.tools import TOOLS, local_registry
from gavel.tools.host_mode import ReadOnlyHostViolation, check_pipeline
from gavel.tools.registry import DuplicateVisibleTool, ToolRegistry
from gavel.tools.servers import IMPLS, WINSIM_SCENARIO, ServerSpec, probes_spec, wam_spec
from gavel.tools.wam import WamCheckoutError, check_wam_checkout
from gavel.windows import host as windows_host

EXIT_CODES = {
    "completed": 0,
    "errored": 1,
    "halted": 1,
    "refused": 3,
    "budget_exhausted": 3,
    "interrupted": 130,
}


def _refused_at_startup(reason: str) -> bool:
    """Halt reasons of WamConfigGate's agent_startup check and read-only host mode's (M4a C2 Lock 4): the run never
    reached its task."""
    return (reason in ("wam_confirmation_off", "wam_config_unreadable", "wam_audit_path_relative")
            or reason.startswith(("wam_config_unreadable:", "read_only_host:")))


_SERVER_START = "ServerError: server failed to start: "


def _server_start_error(error: str) -> str | None:
    """The one line to print when a run errored because a server failed to start (escaped), else None."""
    if not error.startswith(_SERVER_START):
        return None
    return f"server failed to start: {escape_text(error.removeprefix(_SERVER_START))}"


def _entry_line(kind: str, e: object) -> str:
    if not isinstance(e, dict):
        return f"  {kind}: {escape_text(e)}"
    state = e.get("state")
    if e.get("failure_phase"):
        state = f"{state}, {e.get('failure_phase')}"
    shown = "{} {} {} (call {})".format(e.get("tool"), e.get("target"), state, e.get("call_id"))
    return f"  {kind}: {escape_text(shown)}"


def _report_lines(finished: dict) -> list[str]:
    """After every run (final review M3): the halt reason, then the ledger's final report (6.9, B9) as run.finished
    logged it: the counts, then each entry whose change is not verified in place. All of it escaped."""
    lines: list[str] = []
    if finished.get("status") not in (None, "completed") and isinstance(finished.get("reason"), str):
        lines.append(f"halt reason: {escape_text(finished['reason'])}")
    if "final_report_error" in finished:
        return [*lines, f"ledger: unreadable: {escape_text(finished['final_report_error'])}"]
    ledger = finished.get("ledger")
    if not isinstance(ledger, dict):
        return lines  # no ledger entry this run
    if "error" in ledger:
        return [*lines, f"ledger: unreadable: {escape_text(ledger['error'])}"]
    groups = {k: ledger.get(k) if isinstance(ledger.get(k), list) else [] for k in ("verified", "unverified", "unknown")}
    lines.append("ledger: " + ", ".join(f"{len(v)} {k}" for k, v in groups.items()))
    for kind in ("unverified", "unknown"):
        lines.extend(_entry_line(kind, e) for e in groups[kind])
    reverted = ledger.get("env_reverted")  # D19: inherited entries an environment revert closed
    lines.extend(_entry_line("env_reverted", e) for e in (reverted if isinstance(reverted, list) else []))
    return lines


def _servers(
    impl: str | None, scenario: str | None, seed: int | None, fault: str | None = None, fault_slot: int | None = None,
    *, wam_root: Path | None = None, runs_dir: str = "runs",
) -> list[ServerSpec]:
    """The run's server specs. `--impl wam` is real WAM and the gavel-probes server, always read-only (M4a C1);
    WAM's config and audit file go to <runs_dir>/.wam. The caller has checked the checkout (C8)."""
    if impl is None:
        return []
    if impl == "wam":
        if wam_root is None:
            raise ValueError("--impl wam requires --wam-root")
        return [wam_spec(wam_root, (Path(runs_dir) / ".wam").resolve()), probes_spec()]
    _, factory = IMPLS[impl]
    extra = {} if fault is None else {"fault": fault, "fault_slot": 1 if fault_slot is None else fault_slot}
    return [factory(Path(scenario) if scenario else WINSIM_SCENARIO, 7 if seed is None else seed, **extra)]


class _Yaml12Loader(yaml.SafeLoader):
    """YAML where only true/false are booleans: `thinking=off` is the string "off", not False (YAML 1.1)."""


_Yaml12Loader.yaml_implicit_resolvers = {
    ch: [(tag, rx) for tag, rx in rs if tag != "tag:yaml.org,2002:bool"]
    for ch, rs in yaml.SafeLoader.yaml_implicit_resolvers.items()
}
_Yaml12Loader.add_implicit_resolver("tag:yaml.org,2002:bool", re.compile(r"^(?:true|True|TRUE|false|False|FALSE)$"),
                                    list("tTfF"))


def parse_overrides(arm: str | None, sets: list[str]) -> dict[str, Any]:
    """`--arm` then each `--set KEY=VALUE` (the value a YAML scalar or flow mapping; a later key wins) as profile
    overrides. ValueError for a malformed pair."""
    out: dict[str, Any] = dict(ARMS[arm]) if arm is not None else {}
    for item in sets:
        key, eq, raw = item.partition("=")
        if not eq or not key.strip():
            raise ValueError(f"--set needs KEY=VALUE, got {item!r}")
        try:
            out[key.strip()] = yaml.load(raw, Loader=_Yaml12Loader)
        except yaml.YAMLError as exc:
            raise ValueError(f"--set {key.strip()}: not a YAML value: {raw!r}") from exc
    return out


def cmd_run(
    profile_name: str, task: str, runs_dir: str, cache: bool, *, impl: str | None = None,
    scenario: str | None = None, seed: int | None = None, fault: str | None = None, fault_slot: int | None = None,
    toy: bool = False, wam_root: str | None = None, overrides: dict[str, Any] | None = None,
) -> int:
    """The Pipeline's run() closes every server in its finally (Task 2), so an interrupt leaves no child.
    `--impl wam` refuses (exit 2, before a log exists) an elevated token (M4a C3), a checkout that is not the
    pinned build (C8), a spec that cannot be built and manifests read-only host mode would not hold (C2 Lock 4)."""
    if impl == "wam" and windows_host.is_elevated():  # C3: checked first, before anything else is read
        print(ELEVATED)
        return 2
    try:
        profile = load_profile(profile_name, overrides)
    except ProfileError as exc:  # fail closed, before a log exists
        print(escape_text(f"refused: {exc}"))
        return 2
    root = Path(wam_root).resolve() if wam_root is not None else None
    if impl == "wam":
        try:
            check_wam_checkout(root)  # type: ignore[arg-type]  # main() refuses --impl wam without --wam-root
        except WamCheckoutError as exc:  # git- and file-supplied text: escaped
            print(escape_text(f"refused: windows-admin-mcp checkout is not the pinned build: {exc}"))
            return 2
    try:  # a missing scenario fails here, before a log exists
        servers = _servers(impl, scenario, seed, fault, fault_slot, wam_root=root, runs_dir=runs_dir)
    except ValueError as exc:
        if impl != "wam":
            raise
        print(escape_text(f"refused: {exc}"))  # no node.exe, no SystemRoot, no pwsh: nothing launched
        return 2
    # Manifests and pin files: a bad one fails here, before a log exists. The artifact tools are on (C10), the core
    # tools for a small profile (M6 D5), passed only when on, so a frontier call is unchanged.
    registry = local_registry(servers, artifacts=True, profile_name=profile_name,
                              **({"core": True} if profile.size_class == "small" else {}))
    try:
        check_pipeline(registry, servers, "live")  # the Pipeline checks again; here it refuses before a log exists
    except ReadOnlyHostViolation as exc:
        print(escape_text(f"refused: read-only host mode: {exc}"))
        return 2
    toy_on = impl is None or toy  # the toy server is off under --impl winsim unless --toy is given
    if not toy_on:
        registry.set_definitions("toy", [], impl="local")
    run_id = new_ulid()
    run_dir = Path(runs_dir) / run_id
    owner = OwnerLock(run_dir).acquire()  # D19: first, for the run's whole life (a dead owner's entries are inherited)
    try:
        return _run_owned(profile, profile_name, task, runs_dir, cache, registry, servers, toy_on, fault, run_id,
                          run_dir, overrides or {})
    finally:
        owner.release()


def _run_owned(
    profile: ModelProfile, profile_name: str, task: str, runs_dir: str, cache: bool, registry: ToolRegistry,
    servers: list[ServerSpec], toy_on: bool, fault: str | None, run_id: str, run_dir: Path, overrides: dict[str, Any],
) -> int:
    """cmd_run's run, while it holds the run's owner lock."""
    log = EventLog.create(run_dir, run_id)
    principal = "user:" + getpass.getuser()
    budgets = Budgets(tokens=profile.token_budget)
    state = BudgetState()  # shared by BudgetGate and the loop, which updates it
    # One per run: the Pipeline and LedgerGate share it (C10).
    executor = InProcessChangeExecutor(registry, servers=servers, store=LedgerStore(Path(runs_dir) / "ledger.sqlite"))
    interceptors: list[Interceptor] = required_interceptors(registry, budgets, state, executor)
    if cache:
        interceptors.append(ModelCacheWrap(ModelCache(Path(".cache/models")), profile))
    pipeline = Pipeline(
        interceptors,
        log,
        Principal(user=principal, host=socket.gethostname(), session_id=run_id,
                  elevation="elevated" if windows_host.is_elevated() else "standard"),  # M4a C3
        CLIApprovalPort(Console()),
        run_mode="bench" if fault is not None else "live",
        tools={name: fn for name, (_, fn) in TOOLS.items()} if toy_on else {},
        artifacts=True,
        registry=registry,
        servers=servers,
        adapter=make_adapter(profile),
        executor=executor,
    )
    try:
        result = asyncio.run(
            run(
                task,
                profile=profile,
                port=pipeline,
                log=log,
                principal=principal,
                budgets=budgets,
                budget_state=state,
                extra_fingerprint={"profile_name": profile_name, "toy": toy_on,
                                   **({"profile_overrides": dict(sorted(overrides.items()))} if overrides else {})},
            )
        )
    except BundleMissing as exc:
        print(f"refused to start: missing {', '.join(exc.missing)}")
        return 1
    except DuplicateVisibleTool as exc:
        print(f"refused to start: duplicate tool names {escape_text(', '.join(exc.names))}")
        return 1
    except KeyboardInterrupt:
        print(f"interrupted: {run_dir}")
        return 130
    finally:
        log.close()
    last = log.last.payload if log.last is not None else {}
    reason = last.get("reason", "")
    if result.status == "halted" and result.steps == 0 and _refused_at_startup(reason):
        print(f"refused to start: {escape_text(reason)}")
        print(run_dir)
        return 1
    if result.status == "errored" and (line := _server_start_error(last.get("error", ""))) is not None:
        print(line)
    if isinstance(shutdown_error := last.get("shutdown_error"), str):  # the status stands; say the shutdown failed
        print(f"warning: shutdown failed: {escape_text(shutdown_error)}", file=sys.stderr)
    print(run_dir)
    print(escape_lines(result.final_text) if result.final_text is not None else f"[{result.status}]")
    for line in _report_lines(last):
        print(line)
    return EXIT_CODES[result.status]


def cmd_prompt_show(profile_name: str, task: str) -> int:
    profile = load_profile(profile_name)
    adapter = make_adapter(profile)
    with tempfile.TemporaryDirectory() as tmp:
        log = EventLog.create(Path(tmp), "prompt-show")
        try:
            log.append(
                kinds.INPUT_RECEIVED, {"text": task}, actor="harness", on_behalf_of="user:prompt-show"
            )
            # The tools `gavel run` offers with no server: the toy and the artifact tools (C10), and the core tools
            # for a small profile (M6 D5).
            specs = local_registry(artifacts=True, core=profile.size_class == "small", profile_name=profile_name).specs()
            rendered = render(log.events, profile, specs, log.blobs)
        finally:
            log.close()
    print(json.dumps(adapter.build_payload(rendered.request), ensure_ascii=False, indent=2))
    return 0


def cmd_replay_exact(run_dir: str) -> int:
    """0 equal, 1 different (a divergence found while replaying), 2 refused: a refusal, a divergence found
    before the run, or any other exception (design 11.1; the same codes as cut-point)."""
    from gavel.replay.exact import ReplayDivergence, ReplayRefused, replay_exact
    from gavel.replay.source import PreRunDivergence

    src = Path(run_dir).resolve()
    replay_id = new_ulid()  # one ULID names both the replay folder and the replay log's run_id
    out_dir = src.parent / f"{src.name}.replay-{replay_id}"
    try:
        report = replay_exact(src, out_dir, run_id=replay_id)
    except (ReplayRefused, PreRunDivergence) as exc:
        print(f"refused: {escape_text(exc)}")
        return 2
    except ReplayDivergence as div:
        print(f"divergence: {escape_text(div)}")
        return 1
    except Exception as exc:  # noqa: BLE001  fail closed: no traceback, exit 2 (as cut-point)
        print(f"refused: {escape_text(f'{type(exc).__name__}: {exc}')}")
        return 2
    if report.warning:
        print(f"warning: {escape_text(report.warning)}")
    for note in report.notes:
        print(f"note: {escape_text(note)}")
    if report.served_timeouts > 0:
        print(f"note: {report.served_timeouts} recorded gate timeouts served, not re-evaluated")
    if report.equal:
        print(f"fidelity: equal ({report.events} events)")
        return 0
    print(f"fidelity: DIFFERENT {escape_text(json.dumps(report.first_diff, ensure_ascii=False))}")
    return 1
