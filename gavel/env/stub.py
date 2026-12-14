"""WinSimEnv (M4b-1 D21): the EnvController over WinSim's state file (D17).

The "machine" is the state file a `python -m gavel.bench.winsim --state-file` server loads and saves. Reverting
writes the scenario's initial state, holding WinSim's `<state-file>.lock` while it writes: a running WinSim holds
that lock, so a revert with a server open is refused (servers_open, F28) and the file is left untouched. An
out-of-band probe reads the file through the pure functions of gavel/bench/winsim/oob.py, the ones WinSim's own
probe handlers and pending-state advance use, at simulated time now_sim = clock_now + (now_wall - saved_wall) *
rate (P13): no MCP, no dispatcher. Nothing here runs PowerShell, SSH or an elevated command.
"""

from __future__ import annotations

import contextlib
import shutil
import time
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import TYPE_CHECKING, Any

from gavel.bench.winsim import oob
from gavel.bench.winsim.clock import ManualClock
from gavel.bench.winsim.state import Scenario, load_scenario
from gavel.core.owner_lock import exclusive
from gavel.env import EnvError, EnvReady
from gavel.tools.servers import ServerSpec, machine_id, winsim_spec
from gavel.tools.wam import WAM_PIN

if TYPE_CHECKING:
    from gavel.core.ledger_store import LedgerStore

CHECKPOINT = "clean-v1"  # WinSim's one checkpoint: the scenario's initial state (the golden image's name, M4b-2)
# What WinSim, standing in for the pinned WAM on an elevated Windows PowerShell host, reports as ready.
WINSIM_READY = EnvReady(os_build="winsim", ps_version="5.1", pwsh_version="7.5", elevated=True,
                        wam_dist_sha256=WAM_PIN.dist_sha256, ssh_ok=True)


class WinSimEnv:
    name = "winsim"

    def __init__(self, scenario: Path, seed: int, state_file: Path, *, store: LedgerStore | None = None,
                 wall: Callable[[], float] = time.time, time_scale: float = 1.0) -> None:
        """`wall` is the wall clock an out-of-band read converts from (P13; tests inject one). `time_scale` is the
        launched WinSim's (a launch fact, so part of the server fingerprint)."""
        self.scenario = Path(scenario)
        self.seed = seed
        self.state_file = Path(state_file)
        self.store = store
        self._wall = wall
        self._time_scale = time_scale

    def server_specs(self) -> list[ServerSpec]:
        return [winsim_spec(self.scenario, self.seed, self._time_scale, state_file=self.state_file)]

    def _load(self) -> Scenario:
        return load_scenario(self.scenario, clock=ManualClock(), seed=self.seed)

    async def revert(self, checkpoint: str) -> None:
        """Write the scenario's initial state to the state file, then, still holding the state-file lock, mark every
        open ledger entry on this machine (the state file's identity, whatever the seed or fault it was opened
        with) unknown/env_reverted when a store is given (D19). EnvError servers_open while a WinSim holds the file;
        write_failed when the write itself fails (nothing is invalidated then)."""
        if checkpoint != CHECKPOINT:
            raise EnvError("unknown_checkpoint", f"{checkpoint!r}; WinSim has only {CHECKPOINT!r}")
        initial = self._load()
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        with contextlib.ExitStack() as held:
            try:
                held.enter_context(exclusive(self.state_file.with_name(self.state_file.name + ".lock")))
            except OSError as e:
                raise EnvError("servers_open", f"a WinSim server holds {self.state_file.name}: {e}") from e
            try:
                initial.state.save_state(self.state_file, wall=self._wall)
            except OSError as e:
                raise EnvError("write_failed", f"{self.state_file.name}: {e}") from e
            machine = machine_id(self.server_specs()[0])
            if self.store is not None and machine is not None:  # after the write: a failed one never claims it
                self.store.invalidate(machine_id=machine, reason="env_reverted")

    async def start(self) -> None:
        """Nothing to start: the Pipeline launches WinSim from server_specs()."""

    async def wait_ready(self, timeout_s: float) -> EnvReady:
        return WINSIM_READY

    async def collect_logs(self, dest: Path) -> list[Path]:
        """Copy the state file into `dest`; nothing when it has not been written yet."""
        if not self.state_file.is_file():
            return []
        dest = Path(dest)
        dest.mkdir(parents=True, exist_ok=True)
        return [Path(shutil.copy2(self.state_file, dest / self.state_file.name))]

    async def oob_probe(self, name: str, args: Mapping[str, str]) -> Any:
        """Probe `name` (oob.PROBES) out of band. Without a state file, the scenario's initial state (what WinSim
        serves when it starts without one). EnvError unknown_probe or not_found."""
        if name not in oob.PROBES:
            raise EnvError("unknown_probe", repr(name))
        sc = self._load()
        if self.state_file.is_file():
            sc.state.load_state(self.state_file, wall=self._wall)  # primes the clock to sim_now(doc, wall()) (P13)
        try:
            return oob.probe(sc.state.oob_view(), name, args, now=sc.state.clock.now())
        except oob.ProbeNotFound as e:
            raise EnvError("not_found", e.name) from e
