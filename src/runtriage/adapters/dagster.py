"""Dagster adapter: turn a finished Dagster run into a neutral run record.

Tested against Dagster 1.13 with in-process runs (`dagster.materialize`).
Limits in this version: single-key assets only (no multi-assets or key prefixes),
and no captured stdout/stderr logs, only the exception Dagster recorded.
"""
from __future__ import annotations

import re
from typing import Any, Iterable

from ..lineage import descendants
from .record import FORMAT

LIBRARY_MARKERS = ("site-packages", "dist-packages", "/lib/python")


def _user_location(stack: Iterable[str]) -> str | None:
    """Last stack frame that is in user code, as 'file:line'."""
    location = None
    for frame in stack or []:
        first = frame.strip().splitlines()[0] if frame.strip() else ""
        if first.startswith('File "') and not any(m in first for m in LIBRARY_MARKERS):
            path, _, rest = first[6:].partition('", line ')
            location = f"{path}:{rest.split(',')[0]}"
    return location


def record_from_result(result: Any, assets: Iterable[Any]) -> dict[str, Any]:
    """Build a run record from `dagster.materialize(..., raise_on_error=False)`.

    `assets` are the asset definitions that were selected for the run; they supply
    the dependency graph.
    """
    parents: dict[str, list[str]] = {}
    for a in assets:
        parents[a.key.to_user_string()] = [k.to_user_string() for k in a.dependency_keys]

    failed: dict[str, dict[str, Any]] = {}
    for event in result.get_step_failure_events():
        error = event.event_specific_data.error
        cause = error.cause or error  # Dagster wraps the user's exception; the cause is the real one
        message = (cause.message or "").strip()
        etype = cause.cls_name or ""
        if etype:  # drop a leading "module.ClassName:" so the type is not repeated
            message = re.sub(rf"^[\w.]*{re.escape(etype)}:\s*", "", message)
        failed[event.step_key] = {
            "error_type": etype, "error": message, "location": _user_location(cause.stack),
        }

    skipped: set[str] = set()
    for step_id in failed:
        skipped |= descendants(step_id, parents)
    skipped -= set(failed)

    steps = []
    for step_id, upstream in parents.items():
        status = "failed" if step_id in failed else "skipped" if step_id in skipped else "success"
        steps.append({"id": step_id, "kind": "asset", "status": status, "upstream": upstream,
                      "checks": None, **failed.get(step_id, {})})
    return {"format": FORMAT, "source": "dagster", "run_id": getattr(result, "run_id", None), "steps": steps}
