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
        import os
        if not os.environ.get("GROQ_API_KEY"):
            print("note: --agent requested but GROQ_API_KEY not set; showing rules-layer results.", file=sys.stderr)
        else:
            from .harness import Trace, run_agent
            from .knowledge import build_index
            from .tools import Toolbox
            from .guardrails import Budget
            from .providers.groq import GroqProvider

            index = build_index(ctx.manifest, args.project_dir + "/incidents" if not args.run else None)
            provider = GroqProvider()
            trace_path = args.output.replace(".txt", ".trace.jsonl") if args.output else "/tmp/runtriage_trace.jsonl"
            trace = Trace(trace_path)

            agent_diagnoses = []
            for d in diagnoses:
                if d.needs_agent:
                    toolbox = Toolbox(ctx=ctx, index=index, budget=Budget())
                    agent_d = run_agent(toolbox, provider, trace, hint=d)
                    agent_diagnoses.append(agent_d)
                else:
                    agent_diagnoses.append(d)
            diagnoses = agent_diagnoses
            print(f"note: agent trace written to {trace_path}", file=sys.stderr)

            # Verify diagnoses if requested
            if args.verify:
                from .eval import apply_verification, verify_diagnosis

                verified = []
                for d in diagnoses:
                    if d.source == "agent":
                        result = verify_diagnosis(d, toolbox, provider)
                        verified.append(apply_verification(d, result))
                        print(f"note: verification for {d.model}: {result.verdict} - {result.reason}", file=sys.stderr)
                    else:
                        verified.append(d)
                diagnoses = verified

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


def cmd_index(args: argparse.Namespace) -> int:
    """Sync external sources and build the search index."""
    import json
    import os
    from datetime import datetime

    from .knowledge import Chunk, BM25Index

    chunks: list[Chunk] = []
    index_path = Path(args.output)

    # Load from Linear
    if os.environ.get("LINEAR_API_KEY"):
        try:
            from .sources.linear import LinearSource
            source = LinearSource()
            for doc in source.fetch_all():
                chunks.append(Chunk(id=doc.id, kind="linear", text=doc.to_chunk_text(), source=doc.url))
            print(f"Indexed {len([c for c in chunks if c.kind == 'linear'])} Linear issues", file=sys.stderr)
        except Exception as e:
            print(f"warning: Linear sync failed: {e}", file=sys.stderr)

    # Load from Jira
    if os.environ.get("JIRA_API_TOKEN"):
        try:
            from .sources.jira import JiraSource
            source = JiraSource()
            for doc in source.fetch_all():
                chunks.append(Chunk(id=doc.id, kind="jira", text=doc.to_chunk_text(), source=doc.url))
            print(f"Indexed {len([c for c in chunks if c.kind == 'jira'])} Jira issues", file=sys.stderr)
        except Exception as e:
            print(f"warning: Jira sync failed: {e}", file=sys.stderr)

    # Load from Notion
    if os.environ.get("NOTION_API_KEY"):
        try:
            from .sources.notion import NotionSource
            source = NotionSource()
            for doc in source.fetch_all():
                chunks.append(Chunk(id=doc.id, kind="notion", text=doc.to_chunk_text(), source=doc.url))
            print(f"Indexed {len([c for c in chunks if c.kind == 'notion'])} Notion pages", file=sys.stderr)
        except Exception as e:
            print(f"warning: Notion sync failed: {e}", file=sys.stderr)

    # Load local incidents
    if args.incidents and Path(args.incidents).exists():
        from .knowledge import chunks_from_incidents
        incident_chunks = chunks_from_incidents(args.incidents)
        chunks.extend(incident_chunks)
        print(f"Indexed {len(incident_chunks)} local incident notes", file=sys.stderr)

    if not chunks:
        print("No sources configured. Set LINEAR_API_KEY, JIRA_API_TOKEN, or NOTION_API_KEY.", file=sys.stderr)
        return 1

    # Save index
    index_data = {
        "version": 1,
        "created_at": datetime.now().isoformat(),
        "chunks": [{"id": c.id, "kind": c.kind, "text": c.text, "source": c.source} for c in chunks],
    }
    index_path.parent.mkdir(parents=True, exist_ok=True)
    index_path.write_text(json.dumps(index_data, indent=2))
    print(f"Index saved to {index_path} ({len(chunks)} chunks)", file=sys.stderr)

    # Build embeddings if available
    if args.embeddings:
        try:
            from .embeddings import EmbeddingIndex
            cache_dir = index_path.parent / "embeddings"
            emb_index = EmbeddingIndex(chunks, cache_dir)
            if emb_index.available:
                print(f"Embeddings cached to {cache_dir}", file=sys.stderr)
            else:
                print("note: sentence-transformers not installed; skipping embeddings", file=sys.stderr)
        except Exception as e:
            print(f"warning: embedding build failed: {e}", file=sys.stderr)

    return 0


def cmd_check(args: argparse.Namespace) -> int:
    """Run data anomaly checks."""
    import json

    from .anomalies import AnomalyCheck, HistoricalStats, run_anomaly_checks

    # Load checks config
    checks_path = Path(args.checks)
    if not checks_path.exists():
        print(f"Checks config not found: {checks_path}", file=sys.stderr)
        return 1

    config = json.loads(checks_path.read_text())
    checks = [AnomalyCheck(**c) for c in config.get("checks", [])]

    # Load historical stats
    stats: dict[str, HistoricalStats] = {}
    stats_path = Path(args.stats) if args.stats else None
    if stats_path and stats_path.exists():
        stats_data = json.loads(stats_path.read_text())
        for key, s in stats_data.items():
            stats[key] = HistoricalStats(
                model=s["model"],
                column=s.get("column"),
                avg_row_count=s["avg_row_count"],
                stddev_row_count=s.get("stddev_row_count", 0),
                avg_null_rate=s.get("avg_null_rate"),
                last_updated=datetime.fromisoformat(s["last_updated"]),
            )

    anomalies = run_anomaly_checks(checks, args.project_dir, stats, args.profiles_dir)

    if not anomalies:
        print("No anomalies detected.")
        return 0

    for a in anomalies:
        print(f"[{a.severity.upper()}] {a.anomaly_type.value} in {a.model}" +
              (f".{a.column}" if a.column else ""))
        print(f"    {a.description}")
        print(f"    Current: {a.current_value}, Expected: {a.expected_value}")
        print()

    return 1 if any(a.severity == "high" for a in anomalies) else 0


def main(argv: list[str] | None = None) -> int:
    from datetime import datetime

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
    d.add_argument("--verify", action="store_true", help="Verify agent diagnoses with a second opinion.")
    d.set_defaults(func=cmd_diagnose)

    b = sub.add_parser("bench", help="Run the failure scenarios and record diagnoses.")
    b.add_argument("--scenarios", default="scenarios")
    b.add_argument("--project", default="demo_dbt")
    b.add_argument("--results", default="bench_results.json")
    b.set_defaults(func=cmd_bench)

    i = sub.add_parser("index", help="Sync external sources (Linear, Jira, Notion) and build the search index.")
    i.add_argument("--output", default=".runtriage/index.json", help="Path to save the index.")
    i.add_argument("--incidents", default=None, help="Path to local incident notes directory.")
    i.add_argument("--embeddings", action="store_true", help="Build embedding index for semantic search.")
    i.set_defaults(func=cmd_index)

    c = sub.add_parser("check", help="Run data anomaly checks (row count drops, null spikes, freshness).")
    c.add_argument("--checks", default=".runtriage/checks.json", help="Path to checks config file.")
    c.add_argument("--stats", default=None, help="Path to historical stats file.")
    c.add_argument("--project-dir", default=".", help="dbt project directory.")
    c.add_argument("--profiles-dir", default=None, help="dbt profiles directory.")
    c.set_defaults(func=cmd_check)

    args = p.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
