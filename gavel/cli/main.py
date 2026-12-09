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
    r = sub.add_parser("run", help="run a task with a model profile")
    r.add_argument("--profile", required=True)
    r.add_argument("--runs-dir", default="runs")
    r.add_argument("--cache", action="store_true", help="cache model responses")
    r.add_argument("task")
    pr = sub.add_parser("prompt", help="inspect prompts")
    pr_sub = pr.add_subparsers(dest="prompt_command", metavar="<subcommand>", required=True)
    ps = pr_sub.add_parser("show", help="print the first request payload")
    ps.add_argument("--profile", required=True)
    ps.add_argument("--task", default="<task>")
    rp = sub.add_parser("replay", help="replay a recorded run")
    rp.add_argument("--exact", action="store_true", required=True, help="exact replay with fidelity check")
    rp.add_argument("run_dir")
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
    if args.command == "run":
        from gavel.cli import run as cli_run

        return cli_run.cmd_run(args.profile, args.task, args.runs_dir, args.cache)
    if args.command == "prompt":
        from gavel.cli import run as cli_run

        return cli_run.cmd_prompt_show(args.profile, args.task)
    if args.command == "replay":
        from gavel.cli import run as cli_run

        return cli_run.cmd_replay_exact(args.run_dir)
    parser.print_help()
    return 0


def _entry() -> None:
    sys.exit(main())
