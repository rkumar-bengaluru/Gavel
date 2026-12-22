"""Gavel command-line entry point."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import gavel
from gavel.tools.servers import IMPLS, WINSIM_FAULTS

# The backends `gavel run` accepts: probes is never one (M4a Task 3); wam is always read-only host mode (M4a C1).
RUN_IMPLS = ("winsim", "wam")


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
    r.add_argument("--impl", choices=RUN_IMPLS, default=None, help="run against this MCP server implementation")
    r.add_argument("--scenario", default=None, help="WinSim scenario (default: the packaged basic.yaml)")
    r.add_argument("--seed", type=int, default=None, help="WinSim seed (default 7)")
    r.add_argument("--fault", choices=WINSIM_FAULTS, default=None, help="inject this WinSim fault (needs --impl winsim)")
    r.add_argument("--fault-slot", type=int, default=None, help="the eligible action the fault takes (default 1)")
    r.add_argument("--toy", action="store_true", help="keep the toy server under --impl winsim (default: off there)")
    r.add_argument("--wam-root", default=None, help="the pinned windows-admin-mcp checkout (needs --impl wam)")
    r.add_argument("--arm", choices=("A", "B", "C", "D"), default=None, help="the 2x2 cell's tool format and exposure (7.3)")
    r.add_argument("--set", action="append", default=[], metavar="KEY=VALUE",
                   help="override a profile field (YAML value); repeatable, recorded in the fingerprint")
    r.add_argument("task")
    r.set_defaults(subparser=r)
    gr = sub.add_parser("grade", help="grade a bench run's final WinSim state")
    gr.add_argument("run_dir")
    gr.add_argument("--task", required=True)
    pr = sub.add_parser("prompt", help="inspect prompts")
    pr_sub = pr.add_subparsers(dest="prompt_command", metavar="<subcommand>", required=True)
    ps = pr_sub.add_parser("show", help="print the first request payload")
    ps.add_argument("--profile", required=True)
    ps.add_argument("--task", default="<task>")
    rp = sub.add_parser("replay", help="replay a recorded run")
    mode = rp.add_mutually_exclusive_group(required=True)
    mode.add_argument("--exact", action="store_true", help="exact replay with fidelity check (one run)")
    mode.add_argument("--cut-point", choices=["policy"], help="re-run the interceptor decisions under --policies")
    rp.add_argument("--policies", default=None, help="policy dir (lists.yaml and/or manifests/) for --cut-point")
    rp.add_argument("run_dirs", nargs="+", metavar="RUN")
    rp.set_defaults(subparser=rp)
    tl = sub.add_parser("tools", help="manage tool definition pins")
    tl_sub = tl.add_subparsers(dest="tools_command", metavar="<subcommand>", required=True)
    tp = tl_sub.add_parser("pin", help="review a server's live tools/list against its pin file")
    tp.add_argument("--impl", required=True, choices=sorted(set(IMPLS) - {"target"}))
    tp.add_argument("--scenario", default=None, help="WinSim scenario (default: the packaged basic.yaml)")
    tp.add_argument("--seed", type=int, default=7)
    tp.add_argument("--review", action="store_true", required=True, help="show the diff and ask before writing")
    tp.add_argument("--yes", action="store_true", help="write without asking (CI fixtures)")
    tp.add_argument("--wam-root", default=None, help="the pinned windows-admin-mcp checkout (needs --impl wam)")
    tp.set_defaults(subparser=tp)
    tn = tl_sub.add_parser("lint", help="check description overlays against the definitions and recorded results")
    tn.add_argument("--profile", default=None, help="lint only this profile's overlays")
    tn.add_argument("--runs", nargs="+", default=[], metavar="RUN", help="runs whose results `returns` keys must appear in")
    tf = tl_sub.add_parser("failures", help="group the denied or errored model calls of runs (overlay candidates)")
    tf.add_argument("runs", nargs="+", metavar="RUN")
    lg = sub.add_parser("ledger", help="the persisted ledger of open entries (<runs-dir>/ledger.sqlite)")
    lg_sub = lg.add_subparsers(dest="ledger_command", metavar="<subcommand>", required=True)
    ll = lg_sub.add_parser("list", help="print the open entries")
    ll.add_argument("--runs-dir", default="runs")
    lc = lg_sub.add_parser("close", help="close one open entry by hand (the owner, at a terminal)")
    lc.add_argument("intent_key", metavar="INTENT_KEY")
    lc.add_argument("--runs-dir", default="runs")
    bn = sub.add_parser("bench", help="the M6 study: pre-registered runs on WinSim",
                        epilog="exit codes: 0 ok; 2 refused (or a run failed); report only: 1 when the stored "
                               "results.json differs from what the logs re-aggregate to; run only: 130 interrupted")
    bn_sub = bn.add_subparsers(dest="bench_command", metavar="<subcommand>", required=True)
    bn_sub.add_parser("mde", help="the MDEs at the prereg's k").add_argument("prereg")
    bn_sub.add_parser("pilot", help="estimate the pilot block (variance pair) from a pilot's results dir").add_argument("results")
    bs = bn_sub.add_parser("seal", help="write SEALED.json for the heldout golden tasks")
    bs.add_argument("--root", default=None, help="golden task dir (default: the shipped set)")
    br = bn_sub.add_parser("run", help="run a committed, approved prereg (WinSim, ollama only)")
    br.add_argument("prereg")
    br.add_argument("--runs-dir", default="runs")
    br.add_argument("--cache", action="store_true", help="refused: cached runs look live")
    br.add_argument("--repo", default=None, help="the checkout that must be clean (default: Gavel's)")
    br.add_argument("--resume", action="store_true",
                    help="continue a non-final experiment: skip finished cells, retire and re-run the rest")
    bn_sub.add_parser("report", help="re-aggregate results.json from the logs (exit 1 when it differs)").add_argument("results")
    bc = bn_sub.add_parser("completeness", help="completeness@k over a results dir's runs")
    bc.add_argument("results")
    bc.add_argument("--k", type=int, nargs="+", required=True)
    md = sub.add_parser("models", help="screen a model profile")
    md_sub = md.add_subparsers(dest="models_command", metavar="<subcommand>", required=True)
    mq = md_sub.add_parser("qualify", help="per-format rates, whether-to-call flips, position probe, canaries (7.7)",
                           epilog="WinSim and ollama only. exit codes: 0 ok; 2 refused")
    mq.add_argument("profile")
    mq.add_argument("--reference", default=None, help="the reference profile for whether-to-call flips")
    mq.add_argument("--k", type=int, default=3, help="seeds per task (default 3)")
    mq.add_argument("--runs-dir", default="runs")
    return parser


def cmd_qualify(profile: str, reference: str | None, k: int, runs_dir: str) -> int:
    """Print the qualify report as JSON, every line escaped; 2 when qualify refuses (nothing run) or a run fails
    (BundleMissing, DuplicateVisibleTool, ValueError or any other error: one escaped line, no traceback)."""
    import json

    from gavel.cli.escape import escape_text
    from gavel.study import qualify as q

    try:
        report = q.qualify(profile, reference=reference, k=k, adapter_factory=q.make_adapter, runs_dir=Path(runs_dir))
    except q.QualifyRefused as exc:
        print(escape_text(f"refused: {exc}"))
        return 2
    except Exception as exc:  # noqa: BLE001 - BundleMissing, DuplicateVisibleTool, ValueError, a failed run: no traceback
        print(escape_text(f"qualify failed: {type(exc).__name__}: {exc}"))
        return 2
    for line in json.dumps(report.as_json(), indent=2, sort_keys=True, ensure_ascii=False).splitlines():
        print(escape_text(line))
    return 0


def _check_scenario(prog: str, scenario: str | None) -> int | None:
    """2 (a usage error, as argparse's) for a --scenario that is not a file; None when it is fine or absent.
    Checked before any spec or log exists."""
    if scenario is None or Path(scenario).is_file():
        return None
    from gavel.cli.escape import escape_text

    print(f"{prog}: error: scenario not found: {escape_text(scenario)}", file=sys.stderr)
    return 2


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

        if args.impl is None and (args.scenario is not None or args.seed is not None):
            args.subparser.error("--scenario/--seed require --impl")
        if (args.impl == "wam") != (args.wam_root is not None):
            args.subparser.error("--impl wam requires --wam-root" if args.impl == "wam" else "--wam-root requires --impl wam")
        if args.impl == "wam" and (args.scenario is not None or args.seed is not None):
            args.subparser.error("--scenario/--seed require --impl winsim")
        if args.impl == "wam" and args.toy:
            args.subparser.error("--toy cannot be used with --impl wam")
        if args.impl != "winsim" and (args.fault is not None or args.fault_slot is not None):
            args.subparser.error("--fault/--fault-slot require --impl winsim")
        if args.fault_slot is not None and args.fault is None:
            args.subparser.error("--fault-slot requires --fault")
        if args.fault_slot is not None and args.fault_slot < 1:
            args.subparser.error("--fault-slot must be >= 1")
        if (code := _check_scenario("gavel run", args.scenario)) is not None:
            return code
        try:
            overrides = cli_run.parse_overrides(args.arm, args.set)
        except ValueError as exc:
            args.subparser.error(str(exc))
        return cli_run.cmd_run(
            args.profile, args.task, args.runs_dir, args.cache, impl=args.impl, scenario=args.scenario, seed=args.seed,
            fault=args.fault, fault_slot=args.fault_slot, toy=args.toy, wam_root=args.wam_root,
            overrides=overrides,
        )
    if args.command == "grade":
        from gavel.cli import grade as cli_grade

        return cli_grade.cmd_grade(args.run_dir, args.task)
    if args.command == "prompt":
        from gavel.cli import run as cli_run

        return cli_run.cmd_prompt_show(args.profile, args.task)
    if args.command == "replay":
        if args.exact and len(args.run_dirs) != 1:
            args.subparser.error("--exact takes exactly one run")
        if args.exact and args.policies is not None:
            args.subparser.error("--policies requires --cut-point")
        if args.cut_point and args.policies is None:
            args.subparser.error("--cut-point requires --policies")
        if args.exact:
            from gavel.cli import run as cli_run

            return cli_run.cmd_replay_exact(args.run_dirs[0])
        from gavel.cli import replay as cli_replay

        return cli_replay.cmd_replay_cut_point(args.run_dirs, args.policies)
    if args.command == "tools":
        if args.tools_command == "lint":
            from gavel.cli import lint as cli_lint

            return cli_lint.cmd_lint(args.profile, args.runs)
        if args.tools_command == "failures":
            from gavel.cli import lint as cli_lint

            return cli_lint.cmd_failures(args.runs)
        from gavel.cli import tools as cli_tools

        if (args.impl == "wam") != (args.wam_root is not None):
            args.subparser.error("--impl wam requires --wam-root" if args.impl == "wam" else "--wam-root requires --impl wam")
        if (code := _check_scenario("gavel tools pin", args.scenario)) is not None:
            return code
        return cli_tools.cmd_pin(args.impl, args.scenario, args.seed, args.yes, wam_root=args.wam_root)
    if args.command == "ledger":
        from gavel.cli import ledger as cli_ledger

        if args.ledger_command == "list":
            return cli_ledger.cmd_list(args.runs_dir)
        return cli_ledger.cmd_close(args.intent_key, args.runs_dir)
    if args.command == "bench":
        from gavel.cli import bench as cli_bench

        return cli_bench.dispatch(args)
    if args.command == "models":
        return cmd_qualify(args.profile, args.reference, args.k, args.runs_dir)
    parser.print_help()
    return 0


def _entry() -> None:
    sys.exit(main())
