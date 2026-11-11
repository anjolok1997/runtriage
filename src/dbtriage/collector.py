"""Read the files dbt writes after every run and turn them into a RunContext.

Only dbt's own artifacts are used (target/run_results.json, target/manifest.json,
logs/dbt.log), so this works the same for every warehouse adapter.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

from .models import FailedNode, RunContext

FAILED_STATUSES = {"error", "fail", "runtime error"}
# If run_results.json is older than the newest log by more than this, the last
# invocation probably failed before writing it (e.g. a parse error).
STALE_SECONDS = 60
PARSE_ERROR_PATTERNS = [
    r"Compilation Error",
    r"Parsing Error",
    r"depends on a node named",
    r"Encountered an error",
]


def _load_json(path: Path) -> dict[str, Any] | None:
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return None


def _last_invocation(log_text: str) -> str:
    """Return the part of dbt.log written by the most recent dbt command."""
    marker = "Running with dbt="
    idx = log_text.rfind(marker)
    if idx == -1:
        return log_text[-20000:]
    line_start = log_text.rfind("\n", 0, idx) + 1
    return log_text[line_start:]


def _strip_ansi(text: str) -> str:
    return re.sub(r"\x1b\[[0-9;]*m", "", text)


def _excerpt(log_text: str, max_lines: int = 60) -> str:
    """Keep only error-related lines, so the model gets signal instead of noise."""
    keep = []
    for line in log_text.splitlines():
        low = line.lower()
        if any(k in low for k in ("error", "fail", "warn", "exception", "not found", "does not exist")):
            keep.append(line.strip())
    return "\n".join(keep[-max_lines:])


def _ancestors(unique_id: str, parent_map: dict[str, list[str]]) -> set[str]:
    seen: set[str] = set()
    stack = list(parent_map.get(unique_id, []))
    while stack:
        node = stack.pop()
        if node not in seen:
            seen.add(node)
            stack.extend(parent_map.get(node, []))
    return seen


def _subject(node: FailedNode) -> str:
    """The model a failure is about: the attached model for tests, the node itself otherwise."""
    return node.attached_model or node.unique_id


def find_root_failures(failed: list[FailedNode], parent_map: dict[str, list[str]]) -> list[FailedNode]:
    """Drop failures that are explained by a failing ancestor (cascade grouping)."""
    subjects = {_subject(f) for f in failed}
    roots = []
    for f in failed:
        upstream = _ancestors(_subject(f), parent_map)
        if not (upstream & subjects):
            roots.append(f)
    return roots or failed


def collect(project_dir: str | Path, target_dir: str = "target", log_path: str | None = None) -> RunContext:
    project = Path(project_dir)
    run_results_path = project / target_dir / "run_results.json"
    manifest_path = project / target_dir / "manifest.json"
    log_file = Path(log_path) if log_path else project / "logs" / "dbt.log"

    ctx = RunContext(project_dir=str(project))
    log_text = _strip_ansi(log_file.read_text(errors="replace")) if log_file.exists() else ""
    last_log = _last_invocation(log_text) if log_text else ""
    ctx.log_excerpt = _excerpt(last_log)

    run_results = _load_json(run_results_path)
    manifest = _load_json(manifest_path)
    ctx.manifest = manifest

    if run_results and log_file.exists():
        if log_file.stat().st_mtime - run_results_path.stat().st_mtime > STALE_SECONDS:
            ctx.run_results_stale = True

    # A parse or compilation error stops dbt before it runs anything.
    if last_log and (not run_results or ctx.run_results_stale):
        for pattern in PARSE_ERROR_PATTERNS:
            m = re.search(pattern, last_log)
            if m:
                start = last_log.rfind("\n", 0, m.start()) + 1
                ctx.parse_error = last_log[start:start + 2000].strip()
                break

    if not run_results or ctx.run_results_stale:
        return ctx

    nodes = (manifest or {}).get("nodes", {})
    for r in run_results.get("results", []):
        if r.get("status") == "skipped":
            ctx.skipped.append(r["unique_id"])
            continue
        if r.get("status") not in FAILED_STATUSES:
            continue
        uid = r["unique_id"]
        node = nodes.get(uid, {})
        test_meta = node.get("test_metadata") or {}
        ctx.failed.append(
            FailedNode(
                unique_id=uid,
                name=node.get("name", uid.split(".")[-1]),
                resource_type=node.get("resource_type", uid.split(".")[0]),
                status=r.get("status"),
                message=_strip_ansi(r.get("message") or ""),
                file_path=node.get("original_file_path"),
                attached_model=node.get("attached_node"),
                test_name=test_meta.get("name") or (node.get("name") if uid.startswith("test.") else None),
                column=node.get("column_name"),
                failures=r.get("failures"),
            )
        )

    parent_map = {uid: n.get("depends_on", {}).get("nodes", []) for uid, n in nodes.items()}
    ctx.root_failures = find_root_failures(ctx.failed, parent_map)
    return ctx
