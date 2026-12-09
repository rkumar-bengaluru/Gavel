"""Gavel command-line entry point."""

from __future__ import annotations

import argparse
import sys

import gavel


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="gavel", description="Gavel agent harness")
    parser.add_argument("--version", action="store_true", help="print version and exit")
    parser.add_subparsers(dest="command", metavar="<command>")  # sub-commands added by later tasks
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.version:
        print(f"gavel {gavel.__version__}")
        return 0
    parser.print_help()
    return 0


def _entry() -> None:
    sys.exit(main())
