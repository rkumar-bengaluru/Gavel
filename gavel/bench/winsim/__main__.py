"""python -m gavel.bench.winsim: serve a WinSim scenario over MCP stdio, in place of windows-admin-mcp."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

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
    return p


def main(argv: list[str] | None = None) -> None:
    parser = _parser()
    a = parser.parse_args(argv)
    if a.time_scale < 0 or a.ttl_s <= 0:
        parser.error("--time-scale must be >= 0 and --ttl-s > 0")
    if a.fault_slot < 1:
        parser.error("--fault-slot must be >= 1")
    try:
        scenario = load_scenario(a.scenario, clock=RealClock(a.time_scale), seed=a.seed)
        server = build_server(
            scenario, confirmation_ttl_s=a.ttl_s, require_confirmation=a.require_confirmation,
            fault=FaultSpec(a.fault, a.fault_slot, a.seed),
        )
    except (OSError, ValueError, yaml.YAMLError) as e:
        parser.error(f"scenario {a.scenario}: {e}")

    async def serve() -> None:
        async with stdio_server() as (read, write):
            await server.run(read, write, init_options(server))

    anyio.run(serve)


if __name__ == "__main__":
    sys.exit(main())
