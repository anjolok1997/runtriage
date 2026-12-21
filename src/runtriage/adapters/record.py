"""The neutral run record: one small JSON format every orchestrator adapter produces.

{
  "format": "runtriage/1",
  "source": "dagster",                # which adapter wrote it
  "run_id": "abc123",
  "steps": [
    {"id": "raw_reviews",             # unique within the run
     "kind": "asset",                 # asset, task, model, test, check...
     "status": "failed",              # failed | skipped | success
     "error_type": "RateLimitError",  # optional
     "error": "HTTP 429 ...",         # optional
     "location": "pipeline.py:42",    # optional: where in user code it failed
     "checks": null,                  # for tests/checks: the id of the step being checked
     "upstream": []}                  # ids of the steps this one depends on
  ]
}
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from ..lineage import find_root_failures
from ..models import FailedNode, RunContext

FORMAT = "runtriage/1"
FAILED = {"failed", "error", "fail"}
SKIPPED = {"skipped", "upstream_failed"}


def context_from_record(record: dict[str, Any], project_dir: str = ".") -> RunContext:
    if record.get("format") != FORMAT:
        raise ValueError(f"Unsupported run record format: {record.get('format')!r} (expected {FORMAT})")
    steps = record.get("steps") or []
    if not isinstance(steps, list):
        raise ValueError(f"Run record: 'steps' must be a list, not {type(steps).__name__}")
    ctx = RunContext(project_dir=project_dir, source=record.get("source", "unknown"), run_id=record.get("run_id"))
    for n, step in enumerate(steps):
        if not isinstance(step, dict) or not step.get("id"):
            raise ValueError(f"Run record: step {n} has no 'id'")
        sid, status = str(step["id"]), str(step.get("status") or "").lower()
        ctx.parents[sid] = [str(u) for u in step.get("upstream") or []]
        if status in SKIPPED:
            ctx.skipped.append(sid)
        elif status in FAILED:
            etype, err = str(step.get("error_type") or ""), str(step.get("error") or "")
            message = f"{etype}: {err}" if etype and not err.startswith(etype) else err
            ctx.failed.append(FailedNode(
                unique_id=sid, name=sid, resource_type=step.get("kind", "step"), status="error",
                message=message, file_path=step.get("location"), attached_model=step.get("checks"),
            ))
    ctx.root_failures = find_root_failures(ctx.failed, ctx.parents)
    ctx.log_excerpt = "\n".join(f"{f.unique_id}: {f.message}" for f in ctx.failed)
    return ctx


def load_record(path: str | Path, project_dir: str | None = None) -> RunContext:
    p = Path(path)
    try:
        record = json.loads(p.read_text())
    except json.JSONDecodeError as e:
        raise ValueError(f"{p} is not valid JSON: {e}") from e
    if not isinstance(record, dict):
        raise ValueError(f"{p} is not a run record (expected a JSON object)")
    return context_from_record(record, project_dir or str(p.parent))


def write_record(record: dict[str, Any], path: str | Path) -> None:
    Path(path).write_text(json.dumps(record, indent=2))
