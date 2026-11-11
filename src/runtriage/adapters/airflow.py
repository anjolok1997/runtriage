"""Airflow adapter: turn an on_failure_callback context into a neutral run record.

STATUS: sketch. Unit-tested with stand-in objects only; NOT yet run against a real
Airflow installation. The attributes used (dag_run.get_task_instances(), ti.state,
task.upstream_task_ids, context["exception"]) are the classic callback interface;
check them against your Airflow version, especially Airflow 3.

Usage (task-level callback, so the exception is available):

    from runtriage.adapters.airflow import record_from_context
    from runtriage.adapters.record import write_record

    def on_failure(context):
        write_record(record_from_context(context), "/tmp/run.json")
"""
from __future__ import annotations

from typing import Any

from .record import FORMAT

STATE_MAP = {"failed": "failed", "upstream_failed": "skipped", "skipped": "skipped", "success": "success"}


def record_from_context(context: dict[str, Any]) -> dict[str, Any]:
    dag, dag_run = context["dag"], context["dag_run"]
    failing_ti = context.get("task_instance") or context.get("ti")
    exception = context.get("exception")

    steps = []
    for ti in dag_run.get_task_instances():
        task = dag.get_task(ti.task_id)
        step: dict[str, Any] = {
            "id": ti.task_id, "kind": "task", "checks": None,
            "status": STATE_MAP.get(str(ti.state), "success"),
            "upstream": sorted(task.upstream_task_ids),
        }
        if failing_ti is not None and ti.task_id == failing_ti.task_id and exception is not None:
            step["status"] = "failed"
            step["error_type"] = type(exception).__name__
            step["error"] = str(exception)
        steps.append(step)
    return {"format": FORMAT, "source": "airflow", "run_id": getattr(dag_run, "run_id", None), "steps": steps}
