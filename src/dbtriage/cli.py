"""Command line: `dbtriage diagnose` after a failed dbt run, `dbtriage bench` to score it."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import __version__, report, rules
from .collector import collect


def cmd_diagnose(args: argparse.Namespace) -> int:
    ctx = collect(args.project_dir, target_dir=args.target_dir, log_path=args.log)
    if ctx.run_results_stale and not ctx.parse_error:
        print("warning: run_results.json is older than the latest log; results may be from a previous run.",
              file=sys.stderr)
    diagnoses = rules.diagnose(ctx)

    if args.agent and any(d.needs_agent for d in diagnoses):
        # The agent loop is not implemented yet (see harness.run_agent).
        print("note: --agent requested, but the agent loop is not implemented in this version; "
              "showing rules-layer results.", file=sys.stderr)

    render = {"text": report.to_text, "markdown": report.to_markdown, "json": report.to_json}[args.format]
    output = render(diagnoses)
    if args.output:
        Path(args.output).write_text(output)
    else:
        print(output)
    return 1 if diagnoses else 0


def cmd_bench(args: argparse.Namespace) -> int:
    from .bench import run_benchmark

    return run_benchmark(args.scenarios, args.project, args.results)


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="dbtriage", description="Find out why a dbt run failed.")
    p.add_argument("--version", action="version", version=f"dbtriage {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser("diagnose", help="Diagnose the last dbt run in a project.")
    d.add_argument("--project-dir", default=".")
    d.add_argument("--target-dir", default="target")
    d.add_argument("--log", default=None, help="Path to dbt.log (default: <project>/logs/dbt.log)")
    d.add_argument("--format", choices=["text", "markdown", "json"], default="text")
    d.add_argument("--output", default=None, help="Write the report to a file instead of stdout.")
    d.add_argument("--agent", action="store_true", help="Escalate unresolved failures to the LLM agent.")
    d.set_defaults(func=cmd_diagnose)

    b = sub.add_parser("bench", help="Run the failure scenarios and record diagnoses.")
    b.add_argument("--scenarios", default="scenarios")
    b.add_argument("--project", default="demo")
    b.add_argument("--results", default="bench_results.json")
    b.set_defaults(func=cmd_bench)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
