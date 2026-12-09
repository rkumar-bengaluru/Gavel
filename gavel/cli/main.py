"""Gavel command-line entry point."""

from __future__ import annotations

import argparse
import sys

import gavel


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gavel", description="Gavel agent harness")
    parser.add_argument("--version", action="store_true", help="print version and exit")
    sub = parser.add_subparsers(dest="command", metavar="<command>")
    log = sub.add_parser("log", help="inspect a run's event log")
    log_sub = log.add_subparsers(dest="log_command", metavar="<subcommand>", required=True)
    for name, helptext in (("verify", "verify the hash chain"), ("show", "print a readable timeline")):
        sp = log_sub.add_parser(name, help=helptext)
        sp.add_argument("run_dir")
    return parser


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"gavel {gavel.__version__}")
        return 0
    if args.command == "log":
        from gavel.cli import logview

        return logview.cmd_verify(args.run_dir) if args.log_command == "verify" else logview.cmd_show(args.run_dir)
    parser.print_help()
    return 0


def _entry() -> None:
    sys.exit(main())
