"""`run_once`: the one run assembly `gavel run` and the bench share (F23, P23).

It is the assembly only, from the tool registry to `log.close()`, the owner lock included. It prints nothing and
imports nothing from `gavel.cli`: the elevation and checkout checks, the server-spec errors and every printed line
stay in `cmd_run`. `BundleMissing`, `DuplicateVisibleTool`, `ReadOnlyHostViolation` and `KeyboardInterrupt`
propagate to the caller."""

from __future__ import annotations

import asyncio
import getpass
import socket
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Literal

from gavel.change.executor import InProcessChangeExecutor
from gavel.core.budgets import Budgets, BudgetState
from gavel.core.events import EventLog
from gavel.core.ledger_store import LedgerStore
from gavel.core.loop import RunResult, run
from gavel.core.owner_lock import OwnerLock
from gavel.core.ulid import new_ulid
from gavel.intercept.builtin.model_cache import ModelCacheWrap
from gavel.intercept.bundle import required_interceptors
from gavel.intercept.contract import Interceptor, Principal
from gavel.intercept.pipeline import Pipeline
from gavel.models.cache import ModelCache
from gavel.models.profiles import ModelProfile, load_profile
from gavel.tools import TOOLS, local_registry
from gavel.tools.host_mode import check_pipeline
from gavel.tools.servers import ServerSpec
from gavel.windows import host as windows_host


@dataclass
class RunSpec:
    """One run's inputs. `toy` is whether the toy server is on. `run_mode` is "live" or "bench", the caller's label:
    `gavel run` passes "bench" exactly when it armed a WinSim fault (`--fault`); the study runner always passes "live"
    (D15). Under either, gates and policy deciders see a live context: both mutate WinSim live.
    Faults come from the servers' launch facts (`winsim_spec(..., fault=)`), never from run_mode; the required
    interceptors enforce in both, and the read-only host check is the same for both. `profile` is the already-loaded profile (loaded from
    `profile_name` and `overrides` when absent), so one load decides the budgets and the recorded profile hash.
    `registry_factory` is not a constructor argument: only `cmd_run` sets it (as an attribute), so a test that patches
    `gavel.cli.run.local_registry` still applies; a static test pins that. The Pipeline and the required interceptors
    are never injectable. `qualify` (M6 D16; only gavel/study/qualify.py sets it, a static test pins that) defines
    the canary tools and lets the profile load a `rotate:<n>:<tool>` candidate order; the floor is the same.
    `overlay_profile` (M6b D6; a prereg arm's `overlay`) names the description overlay the registry selects in place
    of `profile_name`; the run records it as config.port.overlay_profile, so replay rebuilds it."""

    profile_name: str
    overrides: dict[str, Any]
    task_text: str
    servers: list[ServerSpec]
    runs_dir: str
    approval_port: Any
    adapter_factory: Callable[[Any], Any]
    budgets: Budgets
    run_mode: Literal["live", "bench"] = "live"
    cache: bool = False
    toy: bool = False
    run_id: str | None = None
    profile: ModelProfile | None = None
    overlay_profile: str | None = None  # M6b D6: the arm's overlay, selected in place of profile_name when set
    qualify: bool = field(default=False, kw_only=True)  # keyword only: never set by position
    policy_deciders: tuple = field(default=(), kw_only=True)  # M3 C: the embedding app's PolicyDeciders, recorded
    registry_factory: Callable[..., Any] = field(init=False, default_factory=lambda: local_registry, repr=False)


def run_once(spec: RunSpec) -> tuple[RunResult, Path]:
    """Assemble and run one run; return its result and run directory. ValueError, before anything is written, for a
    run_mode other than live or bench, or a given profile that is not the one `profile_name` names."""
    if spec.run_mode not in ("live", "bench"):
        raise ValueError(f"run_mode must be live or bench, not {spec.run_mode!r}")
    profile = spec.profile or load_profile(spec.profile_name, spec.overrides or None, allow_probe=spec.qualify)
    if profile.name != spec.profile_name:
        raise ValueError(f"profile {profile.name!r} is not the named profile {spec.profile_name!r}")
    # Manifests and pin files: a bad one fails here, before a log exists. The artifact tools are on (C10), the core
    # tools for a small profile (M6 D5) and the canaries for a qualify run (D16), each passed only when on, so a
    # frontier call is unchanged.
    registry = spec.registry_factory(spec.servers, artifacts=True, profile_name=spec.overlay_profile or spec.profile_name,
                                     **({"core": True} if profile.size_class == "small" else {}),
                                     **({"qualify": spec.qualify} if spec.qualify else {}))
    check_pipeline(registry, spec.servers, "live")  # the Pipeline checks again; here it refuses before a log exists
    if not spec.toy:
        registry.set_definitions("toy", [], impl="local")
    run_id = spec.run_id or new_ulid()
    run_dir = Path(spec.runs_dir) / run_id
    owner = OwnerLock(run_dir).acquire()  # D19: first, for the run's whole life (a dead owner's entries are inherited)
    try:
        log = EventLog.create(run_dir, run_id)
        try:  # closed on every exit, so a failed cell can be moved in the same process (M6b F17)
            principal = "user:" + getpass.getuser()
            state = BudgetState()  # shared by BudgetGate and the loop, which updates it
            # One per run: the Pipeline and LedgerGate share it (C10).
            executor = InProcessChangeExecutor(registry, servers=spec.servers,
                                               store=LedgerStore(Path(spec.runs_dir) / "ledger.sqlite"))
            interceptors: list[Interceptor] = required_interceptors(registry, spec.budgets, state, executor,
                                                                       deciders=spec.policy_deciders)
            if spec.cache:
                interceptors.append(ModelCacheWrap(ModelCache(Path(".cache/models")), profile))
            pipeline = Pipeline(
                interceptors,
                log,
                Principal(user=principal, host=socket.gethostname(), session_id=run_id,
                          elevation="elevated" if windows_host.is_elevated() else "standard"),  # M4a C3
                spec.approval_port,
                run_mode=spec.run_mode,
                tools={name: fn for name, (_, fn) in TOOLS.items()} if spec.toy else {},
                artifacts=True,
                registry=registry,
                servers=spec.servers,
                adapter=spec.adapter_factory(profile),
                executor=executor,
            )
            result = asyncio.run(
                run(
                    spec.task_text,
                    profile=profile,
                    port=pipeline,
                    log=log,
                    principal=principal,
                    budgets=spec.budgets,
                    budget_state=state,
                    extra_fingerprint={"profile_name": spec.profile_name, "toy": spec.toy,
                                       **({"profile_overrides": dict(sorted(spec.overrides.items()))}
                                          if spec.overrides else {})},
                )
            )
        finally:
            log.close()
    finally:
        owner.release()
    return result, run_dir
