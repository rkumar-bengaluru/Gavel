"""python -m gavel.bench.winsim: serve a WinSim scenario over MCP stdio, in place of windows-admin-mcp."""

from __future__ import annotations

import argparse
import contextlib
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import IO

import anyio
import yaml
from mcp.server.stdio import stdio_server

from gavel.bench.winsim.clock import RealClock
from gavel.bench.winsim.faults import FAULTS, FaultSpec
from gavel.bench.winsim.server import build_server, init_options
from gavel.bench.winsim.state import load_scenario


def _bool(v: str) -> bool:
    if v.lower() not in ("true", "false"):
        raise argparse.ArgumentTypeError("expected true or false")
    return v.lower() == "true"


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m gavel.bench.winsim", description=__doc__)
    p.add_argument("--scenario", type=Path, required=True, help="scenario YAML file")
    p.add_argument("--seed", type=int, required=True, help="seed for crashes and confirmation ids")
    p.add_argument("--time-scale", type=float, default=1.0, help="multiplier for simulated latencies (0 = instant)")
    p.add_argument("--ttl-s", type=float, default=300.0, help="confirmationId lifetime in seconds")
    p.add_argument("--require-confirmation", type=_bool, default=True, metavar="true|false")
    p.add_argument("--fault", choices=FAULTS, default="clean", help="the fault to inject (design 11.5)")
    p.add_argument("--fault-slot", type=int, default=1, help="inject at this eligible action (1 = the first)")
    p.add_argument("--state-file", type=Path, default=None,
                   help="load the service state from this file when it exists, and save it after every call (D17)")
    p.add_argument("--catalogue", choices=("services", "full"), default="services",
                   help="services: WAM's services tools (the default); full: the whole model-visible WAM catalogue (M6 D18)")
    return p


@contextlib.contextmanager
def owner_lock(state_file: Path) -> Iterator[IO[bytes]]:
    """D17: an exclusive OS lock on <state-file>.lock while this WinSim runs (msvcrt.locking on Windows, fcntl.flock
    elsewhere). The OS drops it when the process dies, so a reader knows the process is gone without a PID.
    OSError when another process holds it."""
    f = open(state_file.with_name(state_file.name + ".lock"), "a+b")  # noqa: SIM115 - held for the whole run
    try:
        f.seek(0)
        if sys.platform == "win32":
            import msvcrt

            msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl

            fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        try:
            yield f
        finally:  # unlock byte 0 before the close: on Windows closing alone leaves the release to the OS, later
            f.seek(0)
            if sys.platform == "win32":
                msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(f.fileno(), fcntl.LOCK_UN)
    finally:
        f.close()


def main(argv: list[str] | None = None) -> None:
    parser = _parser()
    a = parser.parse_args(argv)
    if a.time_scale < 0 or a.ttl_s <= 0:
        parser.error("--time-scale must be >= 0 and --ttl-s > 0")
    if a.fault_slot < 1:
        parser.error("--fault-slot must be >= 1")
    with contextlib.ExitStack() as stack:
        state_file: Path | None = a.state_file
        try:
            if state_file is not None:
                stack.enter_context(owner_lock(state_file))
        except OSError as e:
            parser.error(f"state file {state_file} is in use: {e}")
        try:
            scenario = load_scenario(a.scenario, clock=RealClock(a.time_scale), seed=a.seed)
        except (OSError, ValueError, yaml.YAMLError) as e:
            parser.error(f"scenario {a.scenario}: {e}")
        try:
            if state_file is not None and state_file.exists():
                scenario.state.load_state(state_file)
            if state_file is not None:
                scenario.state.save_state(state_file)
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            parser.error(f"state file {state_file}: {type(e).__name__}: {e}")

        def save(name: str) -> None:
            if state_file is None or name.startswith("sim_"):  # the harness's reads change nothing
                return
            try:
                scenario.state.save_state(state_file)
            except OSError as e:  # the tool's result stands; the failed save is reported, never the answer
                print(f"winsim: could not save state file {state_file}: {e}", file=sys.stderr)

        try:
            server = build_server(
                scenario, confirmation_ttl_s=a.ttl_s, require_confirmation=a.require_confirmation,
                fault=FaultSpec(a.fault, a.fault_slot, a.seed), after_call=save, catalogue=a.catalogue,
            )
        except (OSError, ValueError, yaml.YAMLError) as e:
            parser.error(f"scenario {a.scenario}: {e}")

        async def serve() -> None:
            async with stdio_server() as (read, write):
                await server.run(read, write, init_options(server))

        anyio.run(serve)  # returns on stdin EOF, as before


if __name__ == "__main__":
    sys.exit(main())
