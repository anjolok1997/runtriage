"""Command line: `runtriage diagnose` after a failed run, `runtriage bench` to score it."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, report, rules
from .adapters.dbt import collect


def cmd_diagnose(args: argparse.Namespace) -> int:
    if args.run:
        from .adapters.record import load_record

        ctx = load_record(args.run)
    else:
        ctx = collect(args.project_dir, target_dir=args.target_dir, log_path=args.log)
    if ctx.run_results_stale and not ctx.parse_error:
        print("warning: run_results.json is older than the latest log; results may be from a previous run.",
              file=sys.stderr)
    diagnoses = rules.diagnose(ctx)

    if args.agent and any(d.needs_agent for d in diagnoses):
        # The agent loop is not implemented yet (see harness.run_agent).
        print("note: --agent requested, but the agent loop is not implemented in this version; "
              "showing rules-layer results.", file=sys.stderr)

    if args.format == "text":
        output = report.to_text(diagnoses, verbose=args.verbose)
    else:
        output = {"markdown": report.to_markdown, "json": report.to_json}[args.format](diagnoses)
    if args.output:
        Path(args.output).write_text(output)
    else:
        print(output)
    return 1 if diagnoses else 0


def cmd_bench(args: argparse.Namespace) -> int:
    from .bench import run_benchmark

    return run_benchmark(args.scenarios, args.project, args.results)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="runtriage", description="Find out why a pipeline run failed.")
    p.add_argument("--version", action="version", version=f"runtriage {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser("diagnose", help="Diagnose a failed run: a run record (--run) or the last dbt run.")
    d.add_argument("--run", default=None, help="Path to a run record JSON written by an orchestrator adapter.")
    d.add_argument("--verbose", action="store_true", help="Show all evidence and downstream steps.")
    d.add_argument("--project-dir", default=".", help="dbt project directory (used when --run is not given).")
    d.add_argument("--target-dir", default="target")
    d.add_argument("--log", default=None, help="Path to dbt.log (default: <project>/logs/dbt.log)")
    d.add_argument("--format", choices=["text", "markdown", "json"], default="text")
    d.add_argument("--output", default=None, help="Write the report to a file instead of stdout.")
    d.add_argument("--agent", action="store_true", help="Escalate unresolved failures to the LLM agent.")
    d.set_defaults(func=cmd_diagnose)

    b = sub.add_parser("bench", help="Run the failure scenarios and record diagnoses.")
    b.add_argument("--scenarios", default="scenarios")
    b.add_argument("--project", default="demo_dbt")
    b.add_argument("--results", default="bench_results.json")
    b.set_defaults(func=cmd_bench)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
