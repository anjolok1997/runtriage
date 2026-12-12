"""Command line: diagnose a failed run, check data for anomalies, index sources, run the benchmark."""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Callable

from . import __version__, anomalies, recurrence, report, rules
from .adapters.dbt import collect
from .guardrails import Budget
from .knowledge import BM25Index, Chunk, SearchIndex, chunks_from_incidents, gather_chunks, load_chunks, save_chunks
from .lineage import find_root_failures
from .models import Diagnosis, FailedNode, RunContext
from .redact import scrub

DEFAULT_INDEX = ".runtriage/index.json"


def _make_provider(model: str | None = None):
    """`model` is a provider:model spec; the agent's comes from RUNTRIAGE_MODEL (default: Groq)."""
    from .providers import DEFAULT_MODEL, make_provider

    return make_provider(model or os.environ.get("RUNTRIAGE_MODEL") or DEFAULT_MODEL)


def _stderr(message: str) -> None:
    print(message, file=sys.stderr)


def _knowledge(ctx: RunContext, index_path: str, note: Callable[[str], None] = _stderr) -> SearchIndex:
    """Everything the agent may search: model docs, local incident notes, and the saved index."""
    chunks = gather_chunks(ctx.manifest, Path(ctx.project_dir) / "incidents", load_chunks(index_path))
    bm25 = BM25Index(chunks)
    embeddings_dir = Path(index_path).parent / "embeddings"
    if not embeddings_dir.exists():  # only when `runtriage index --embeddings` opted in
        return bm25
    try:
        from .embeddings import EmbeddingIndex, HybridIndex

        return HybridIndex(bm25, EmbeddingIndex(chunks, embeddings_dir))
    except Exception as e:
        note(f"warning: embeddings unavailable ({e}); using keyword search only.")
        return bm25


DEFAULT_TOTAL_COST_USD = 1.0


def total_cost_cap() -> float:
    """Most USD one command may spend on models across all its root causes (RUNTRIAGE_MAX_TOTAL_COST)."""
    try:
        return max(float(os.environ.get("RUNTRIAGE_MAX_TOTAL_COST", DEFAULT_TOTAL_COST_USD)), 0.0)
    except ValueError:
        return DEFAULT_TOTAL_COST_USD


def _escalate(ctx: RunContext, diagnoses: list[Diagnosis], args: argparse.Namespace,
              note: Callable[[str], None] = _stderr) -> list[Diagnosis]:
    """Hand symptoms and unknowns to the agent, then optionally to a second model.

    Notes go to `note` (stderr for the CLI; the MCP server collects them into its reply)."""
    if not args.agent or not any(d.needs_agent for d in diagnoses):
        return diagnoses
    from .eval import apply_verification, verify_diagnosis
    from .harness import Trace, run_agent
    from .tools import Toolbox, resolve_no_data

    try:
        provider = _make_provider()
    except ValueError as e:
        note(f"note: agent requested but unavailable ({e}); showing rules-layer results.")
        return diagnoses

    index = _knowledge(ctx, args.index, note)
    try:
        trace = Trace(args.trace)
    except OSError as e:
        note(f"warning: cannot write the agent trace ({e}); continuing without one.")
        trace = Trace(os.devnull)
    no_data = resolve_no_data(getattr(args, "no_data", None))
    if no_data:
        note("note: row data hidden from the model (CI detected or --no-data); only aggregate queries run.")
    cap = total_cost_cap()
    spent = 0.0
    escalated: list[Diagnosis] = []
    for d in diagnoses:
        if not d.needs_agent:
            escalated.append(d)
        elif spent >= cap:  # each diagnosis has its own cap; this one bounds the whole run
            note(f"note: spend limit for this run reached (${cap:g}); {d.model} keeps its rules-layer result.")
            escalated.append(d)
        else:
            try:
                d = run_agent(Toolbox(ctx=ctx, index=index, budget=Budget(), no_data=no_data), provider, trace, hint=d)
                spent += d.cost_usd
            except Exception as e:  # one failed investigation must not hide the others
                note(f"warning: the agent failed for {d.model} ({type(e).__name__}: {e}); keeping the rules-layer result.")
            escalated.append(d)
    diagnoses = escalated
    unfinished = [d.model for d in diagnoses if d.needs_agent]
    if unfinished:
        note(f"note: the agent could not finish for {', '.join(map(str, unfinished))}; "
             "keeping the rules-layer result.")
    note(f"note: agent trace written to {args.trace}")

    if args.verify:
        # A second opinion from the same model would share its mistakes.
        try:
            verifier = _make_provider(args.verify_model)
        except ValueError as e:
            note(f"note: verification unavailable ({e}).")
            return diagnoses
        verified = []
        for d in diagnoses:
            if d.source == "agent" and spent < cap:
                result = verify_diagnosis(d, ctx, verifier)
                note(f"note: second opinion on {d.model} ({args.verify_model}): {result.verdict} - {result.reason}")
                spent += result.cost_usd
                d = apply_verification(d, result)
            verified.append(d)
        diagnoses = verified
    return diagnoses


def _alert(args: argparse.Namespace, diagnoses: list[Diagnosis], ctx: RunContext,
           note: Callable[[str], None] = _stderr) -> None:
    """Post to Slack when --slack is given and there is something to report."""
    if not getattr(args, "slack", False) or not diagnoses:
        return
    url = os.environ.get("SLACK_WEBHOOK_URL")
    if not url:
        note("note: --slack given but SLACK_WEBHOOK_URL is not set; nothing posted.")
        return
    from . import notify

    error = notify.post_slack(notify.slack_payload(diagnoses, ctx.run_id, ctx.source), url)
    note(f"warning: Slack alert failed: {error}" if error else "note: posted to Slack.")


def _fetch_live(args: argparse.Namespace) -> dict | None:
    """A run record from a running Dagster or Airflow, when --dagster or --airflow is given."""
    if args.dagster:
        from .adapters import dagster_api

        return dagster_api.record_from_dagster(args.dagster, run_id=args.run_id,
                                               token=os.environ.get("DAGSTER_API_TOKEN"))
    if args.airflow:
        from .adapters import airflow_api

        return airflow_api.record_from_airflow(
            args.airflow, args.dag_id, run_id=args.run_id, token=os.environ.get("AIRFLOW_API_TOKEN"),
            username=os.environ.get("AIRFLOW_USERNAME"), password=os.environ.get("AIRFLOW_PASSWORD"))
    return None


EXIT_NO_RUN = 3  # nothing to diagnose yet: not a crash, not a finding (the Action treats it as a warning)


def cmd_diagnose(args: argparse.Namespace) -> int:
    if args.airflow and not args.dag_id:
        print("--airflow needs --dag-id (the DAG whose run to diagnose).", file=sys.stderr)
        return 2
    try:
        live = _fetch_live(args)
    except Exception as e:  # unreachable instance, bad token, no failed run...
        print(f"Could not read the run: {scrub(str(e))}", file=sys.stderr)
        return 2
    if live is not None:
        from .adapters.record import context_from_record, write_record

        try:
            if args.save_record:
                write_record(live, args.save_record)
            ctx = context_from_record(live, args.project_dir)
        except (OSError, ValueError) as e:
            print(f"Could not use the run read from the orchestrator: {e}", file=sys.stderr)
            return 2
    elif args.run:
        from .adapters.record import load_record

        try:
            ctx = load_record(args.run)
        except (OSError, ValueError) as e:  # missing file, bad JSON, a step without an id...
            print(f"Could not read the run record {args.run}: {e}", file=sys.stderr)
            return 2
    else:
        ctx = collect(args.project_dir, target_dir=args.target_dir, log_path=args.log)
        if ctx.run_results_error and not ctx.parse_error:
            print(f"Could not read the dbt run: {ctx.run_results_error}", file=sys.stderr)
            return 2
        results_file = Path(args.project_dir) / args.target_dir / "run_results.json"
        if not ctx.parse_error and not results_file.exists():
            print(f"No dbt run found: {results_file} does not exist. Run `dbt build` first, point "
                  "--project-dir at your dbt project, or read a run with --run, --dagster or --airflow.",
                  file=sys.stderr)
            return EXIT_NO_RUN
    if ctx.run_results_stale and not ctx.parse_error:
        print("warning: run_results.json is older than the latest log; results may be from a previous run.",
              file=sys.stderr)
    diagnoses = _escalate(ctx, rules.diagnose(ctx), args)
    recurrence.annotate(diagnoses, args.recurrence, run_id=ctx.run_id, record=not args.no_record)
    _alert(args, diagnoses, ctx)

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

    verify_model = None
    if args.verify:
        verify_model = args.verify_model or os.environ.get("RUNTRIAGE_VERIFY_MODEL")
        if not verify_model:
            print("error: --verify needs --verify-model or RUNTRIAGE_VERIFY_MODEL.", file=sys.stderr)
            return 2
    return run_benchmark(
        args.scenarios, args.project, args.results,
        check_baseline=args.check_baseline, write_baseline=args.write_baseline,
        table_path=args.table, agent=args.agent, verify_model=verify_model,
    )


def cmd_index(args: argparse.Namespace) -> int:
    """Sync external sources into a local index that `diagnose --agent` reads."""
    from .sources import GitHubSource, JiraSource, LinearSource, NotionSource

    chunks: list[Chunk] = []
    for kind, env_var, source_cls in (("linear", "LINEAR_API_KEY", LinearSource),
                                      ("jira", "JIRA_API_TOKEN", JiraSource),
                                      ("notion", "NOTION_API_KEY", NotionSource),
                                      ("github", "GITHUB_REPO", GitHubSource)):
        if not os.environ.get(env_var):
            continue
        try:
            found = [Chunk(id=doc.id, kind=kind, text=doc.to_chunk_text(), source=doc.url)
                     for doc in source_cls().fetch_all()]
        except Exception as e:
            print(f"warning: {kind} sync failed: {e}", file=sys.stderr)
            continue
        chunks += found
        print(f"Indexed {len(found)} {kind} documents", file=sys.stderr)

    if args.incidents and Path(args.incidents).exists():
        found = chunks_from_incidents(args.incidents)
        chunks += found
        print(f"Indexed {len(found)} local incident notes", file=sys.stderr)

    if not chunks:
        print("Nothing to index. Set LINEAR_API_KEY, JIRA_API_TOKEN, NOTION_API_KEY or GITHUB_REPO, or pass --incidents.",
              file=sys.stderr)
        return 2  # 1 means "failures found"; an index that could not be built is runtriage not working

    save_chunks(chunks, args.output)
    print(f"Index saved to {args.output} ({len(chunks)} chunks)", file=sys.stderr)

    if args.embeddings:
        from .embeddings import EmbeddingIndex

        cache_dir = Path(args.output).parent / "embeddings"
        try:
            available = EmbeddingIndex(chunks, cache_dir).available
        except Exception as e:
            print(f"warning: embedding build failed: {e}", file=sys.stderr)
        else:
            print(f"Embeddings cached to {cache_dir}" if available else
                  'note: sentence-transformers is not installed; run pip install "runtriage[embeddings]".',
                  file=sys.stderr)
    return 0


def _anomaly_context(project_dir: str, found: list[anomalies.Anomaly]) -> tuple[RunContext, list[FailedNode]]:
    """Put anomalies on the dbt lineage graph, so an upstream anomaly explains a downstream one."""
    ctx = collect(project_dir)
    ctx.source, ctx.parse_error, ctx.run_results_stale, ctx.skipped = "checks", None, False, []
    nodes = (ctx.manifest or {}).get("nodes", {})
    ctx.parents = {uid: n.get("depends_on", {}).get("nodes", []) for uid, n in nodes.items()}
    uid_by_name = {n.get("name"): uid for uid, n in nodes.items()
                   if n.get("resource_type") in ("model", "seed", "snapshot")}
    ctx.failed = [FailedNode(unique_id=uid_by_name.get(a.model, a.model), name=a.model, resource_type="check",
                             status="fail", message=a.evidence) for a in found]
    ctx.root_failures = find_root_failures(ctx.failed, ctx.parents)
    ctx.log_excerpt = "\n".join(a.evidence for a in found)
    return ctx, ctx.failed


def run_checks(args: argparse.Namespace, record_history: bool = True,
               note: Callable[[str], None] = _stderr) -> tuple[int, str]:
    """Compare data with its recorded history. Returns (exit code, report text).

    With record_history=False the measurements are compared but not saved, so asking
    twice (as an assistant might) does not add a second data point to the baseline."""
    if not Path(args.checks).exists():
        note(f"Checks config not found: {args.checks}")
        return 2, ""
    url = getattr(args, "database_url", None)
    try:
        checks = anomalies.load_checks(args.checks)
        query = anomalies.sql_query(url) if url else anomalies.dbt_query(args.project_dir, args.profiles_dir)
    except anomalies.CheckError as e:
        note(f"Checks could not run: {e}")
        return 2, ""
    history = anomalies.load_history(args.history)
    found, errors = anomalies.run_anomaly_checks(checks, query, history)
    if record_history:
        anomalies.save_history(history, args.history)

    for e in errors:
        note(f"warning: check could not run: {e}")
    out = []
    pending = anomalies.baselines_pending(checks, history)
    if pending:
        out.append("Recording a baseline, not comparing yet: " + ", ".join(pending))
    if not found:
        out.append("No anomalies detected.")
        return (1 if errors else 0), "\n".join(out)

    ctx, nodes = _anomaly_context(args.project_dir, found)
    roots = {id(n) for n in ctx.root_failures}
    related = [n.unique_id for n in nodes if id(n) not in roots]
    diagnoses = [d for d, n in zip(anomalies.diagnoses_from_anomalies(found), nodes) if id(n) in roots]
    for d in diagnoses:
        d.related_failures = related
    diagnoses = _escalate(ctx, diagnoses, args, note)
    recurrence.annotate(diagnoses, getattr(args, "recurrence", recurrence.DEFAULT_PATH), record=record_history)
    _alert(args, diagnoses, ctx, note)
    out.append(report.to_text(diagnoses, verbose=args.verbose))
    return 1, "\n".join(out)


def cmd_check(args: argparse.Namespace) -> int:
    """Compare data with its recorded history; report anomalies as five-line symptoms."""
    code, text = run_checks(args)
    if text:
        print(text)
    return code


def cmd_resolve(args: argparse.Namespace) -> int:
    """Record what fixed the most recent failures, so the next report can say so."""
    labels = recurrence.resolve(args.recurrence, args.fix, which=args.incident)
    if not labels:
        print("Nothing to resolve: no diagnosis recorded yet (or no such --incident).", file=sys.stderr)
        return 1
    for label in labels:
        print(f"Recorded fix for {label}")
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    try:
        import mcp  # noqa: F401  (the import inside serve() is lazy, so check it here)

        from .mcp_server import serve
    except ImportError:
        print('The MCP server needs the mcp package: pip install "runtriage[mcp]"', file=sys.stderr)
        return 2
    serve()
    return 0


def _add_agent_args(p: argparse.ArgumentParser) -> None:
    from .providers.groq import DEFAULT_VERIFY_MODEL

    p.add_argument("--verbose", action="store_true", help="Show all evidence and downstream steps.")
    p.add_argument("--agent", action="store_true", help="Escalate symptoms and unknowns to the LLM agent.")
    p.add_argument("--verify", action="store_true", help="Have a second model review agent diagnoses.")
    p.add_argument("--verify-model", default=os.environ.get("RUNTRIAGE_VERIFY_MODEL", DEFAULT_VERIFY_MODEL),
                   help="Model for --verify; should differ from the agent's (default: %(default)s).")
    p.add_argument("--index", default=DEFAULT_INDEX, help="Index written by `runtriage index`.")
    p.add_argument("--trace", default="traces/last.jsonl", help="Where to write the agent trace.")
    p.add_argument("--slack", action="store_true",
                   help="Post the report to the Slack incoming webhook in SLACK_WEBHOOK_URL.")
    p.add_argument("--recurrence", default=recurrence.DEFAULT_PATH,
                   help="Where past diagnoses and their fixes are recorded (default: %(default)s).")
    data = p.add_mutually_exclusive_group()
    data.add_argument("--no-data", dest="no_data", action="store_const", const=True, default=None,
                      help="Never send row values to the model; only aggregate queries (default in CI).")
    data.add_argument("--allow-data", dest="no_data", action="store_const", const=False,
                      help="Allow row values even in CI.")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(prog="runtriage", description="Find out why a pipeline run failed.")
    p.add_argument("--version", action="version", version=f"runtriage {__version__}")
    sub = p.add_subparsers(dest="command", required=True)

    d = sub.add_parser("diagnose", help="Diagnose a failed run: a run record (--run) or the last dbt run.")
    source = d.add_mutually_exclusive_group()
    source.add_argument("--run", default=None, help="Path to a run record JSON written by an orchestrator adapter.")
    source.add_argument("--dagster", metavar="URL", default=None,
                        help="Read the run from a Dagster webserver, e.g. http://localhost:3000 "
                             "(Dagster+: set DAGSTER_API_TOKEN).")
    source.add_argument("--airflow", metavar="URL", default=None,
                        help="Read the run from Airflow's REST API, e.g. http://localhost:8080/api/v1 "
                             "(auth: AIRFLOW_API_TOKEN, or AIRFLOW_USERNAME and AIRFLOW_PASSWORD).")
    d.add_argument("--dag-id", default=None, help="With --airflow: the DAG whose run to diagnose.")
    d.add_argument("--run-id", default=None, help="With --dagster or --airflow: a specific run (default: latest failed).")
    d.add_argument("--save-record", metavar="PATH", default=None,
                   help="With --dagster or --airflow: also write the fetched run record here.")
    d.add_argument("--project-dir", default=".", help="dbt project directory (used when --run is not given).")
    d.add_argument("--target-dir", default="target")
    d.add_argument("--log", default=None, help="Path to dbt.log (default: <project>/logs/dbt.log)")
    d.add_argument("--format", choices=["text", "markdown", "json"], default="text")
    d.add_argument("--output", default=None, help="Write the report to a file instead of stdout.")
    d.add_argument("--no-record", action="store_true",
                   help="Do not add this run to the recurrence history (it is still compared with it).")
    _add_agent_args(d)
    d.set_defaults(func=cmd_diagnose)

    b = sub.add_parser("bench", help="Score labelled failures (rules path, or --agent). See docs/evals.md.")
    b.add_argument("--scenarios", default="scenarios")
    b.add_argument("--project", default="demo_dbt", help="dbt project for edits and break cases.")
    b.add_argument("--results", default="bench_results.json")
    b.add_argument("--table", default=None, help="Also write a markdown results table.")
    b.add_argument("--check-baseline", default=None, dest="check_baseline",
                   help="Exit 1 if a rules-path case regressed against this JSON file.")
    b.add_argument("--write-baseline", default=None, dest="write_baseline",
                   help="Write the rules-path scores as a baseline JSON file.")
    b.add_argument("--agent", action="store_true",
                   help="Hand needs_agent cases to RUNTRIAGE_MODEL. Not compared to the rules baseline.")
    b.add_argument("--verify", action="store_true",
                   help="Review agent diagnoses with --verify-model. Opt-in; CI does not use it.")
    b.add_argument("--verify-model", default=None,
                   help="provider:model for --verify. No default: a second opinion is not implied.")
    b.set_defaults(func=cmd_bench)

    i = sub.add_parser("index", help="Sync external sources (Linear, Jira, Notion, GitHub) into a local search index.")
    i.add_argument("--output", default=DEFAULT_INDEX, help="Path to save the index.")
    i.add_argument("--incidents", default=None, help="Path to local incident notes directory.")
    i.add_argument("--embeddings", action="store_true", help="Also build an embedding index for semantic search.")
    i.set_defaults(func=cmd_index)

    c = sub.add_parser("check", help="Check dbt models or database tables for data anomalies against their recorded history.")
    c.add_argument("--checks", default=".runtriage/checks.json", help="Path to checks config file.")
    c.add_argument("--history", default=".runtriage/history.json",
                   help="Where measurements are recorded between runs.")
    c.add_argument("--project-dir", default=".", help="dbt project directory.")
    c.add_argument("--profiles-dir", default=None, help="dbt profiles directory.")
    c.add_argument("--database-url", default=os.environ.get("RUNTRIAGE_DATABASE_URL"),
                   help="Query a database directly instead of through dbt (for checks with a `table`), "
                        "e.g. sqlite:///warehouse.db or postgresql://... (needs runtriage[sql]).")
    _add_agent_args(c)
    c.set_defaults(func=cmd_check)

    r = sub.add_parser("resolve", help="Record what fixed the most recent failures; shown next time they recur.")
    r.add_argument("fix", help='What fixed it, e.g. "Raised the vendor quota to 600 rpm".')
    r.add_argument("--incident", type=int, default=None,
                   help="Only the Nth diagnosis from the last report (default: all of them).")
    r.add_argument("--recurrence", default=recurrence.DEFAULT_PATH, help="Recurrence history file.")
    r.set_defaults(func=cmd_resolve)

    m = sub.add_parser("mcp", help="Serve diagnose, search and check as MCP tools over stdio (for coding assistants).")
    m.set_defaults(func=cmd_mcp)

    args = p.parse_args(argv)
    try:
        return args.func(args)
    except KeyboardInterrupt:
        return 130
    except Exception as e:
        # Exit 1 means "a failure was found"; a crash of runtriage itself must not look like that.
        if os.environ.get("RUNTRIAGE_DEBUG"):
            raise
        print(f"runtriage: unexpected error: {type(e).__name__}: {e} "
              "(set RUNTRIAGE_DEBUG=1 for the traceback)", file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
