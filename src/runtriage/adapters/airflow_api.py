"""Read a DAG run from a running Airflow through its stable REST API.

STATUS: follows the documented /api/v1 (Airflow 2) endpoints and is tested against
recorded response shapes; it has NOT been run against a real instance. Airflow 3's
/api/v2 is used the same way; its run-ordering parameter is unverified.

    runtriage diagnose --airflow http://localhost:8080/api/v1 --dag-id reviews   # latest failed run

Auth: AIRFLOW_API_TOKEN (bearer), or AIRFLOW_USERNAME and AIRFLOW_PASSWORD (basic).
The error comes from the tail of the failed task's log: the last "SomeError: message" line.
"""
from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

import httpx

from .airflow import STATE_MAP
from .record import FORMAT

EXCEPTION_LINE = re.compile(r"^(?:[\w.]+\.)?(\w+(?:Error|Exception|Exit|Timeout\w*)):\s*(.*)$")
LOG_TAIL = 200  # lines


def _error_from_log(text: str) -> dict[str, str]:
    for line in reversed(text.splitlines()[-LOG_TAIL:]):
        m = EXCEPTION_LINE.match(line.strip())
        if m:
            return {"error_type": m.group(1), "error": m.group(2)}
    tail = [line for line in text.splitlines() if line.strip()][-3:]
    return {"error": " ".join(tail)[-500:]} if tail else {}


def record_from_airflow(url: str, dag_id: str, run_id: str | None = None, client: httpx.Client | None = None,
                        token: str | None = None, username: str | None = None,
                        password: str | None = None) -> dict[str, Any]:
    base = url.rstrip("/")
    http = client or httpx.Client(timeout=30.0)
    headers: dict[str, str] = {}
    auth = None
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif username:
        auth = httpx.BasicAuth(username, password or "")
    dag = quote(dag_id, safe="")

    def get(path: str, **params: Any) -> httpx.Response:
        resp = http.get(f"{base}{path}", params=params or None, headers=headers, auth=auth)
        resp.raise_for_status()
        return resp

    if not run_id:
        runs = get(f"/dags/{dag}/dagRuns", state="failed", order_by="-start_date", limit=1).json().get("dag_runs") or []
        if not runs:
            raise ValueError(f"Airflow has no failed run of {dag_id} to diagnose")
        run_id = runs[0]["dag_run_id"]
    run = quote(run_id, safe="")

    instances = get(f"/dags/{dag}/dagRuns/{run}/taskInstances").json().get("task_instances") or []
    upstream: dict[str, set[str]] = {}
    for task in get(f"/dags/{dag}/tasks").json().get("tasks") or []:
        upstream.setdefault(task["task_id"], set())
        for child in task.get("downstream_task_ids") or []:
            upstream.setdefault(child, set()).add(task["task_id"])

    steps = []
    for ti in instances:
        tid = ti["task_id"]
        step: dict[str, Any] = {"id": tid, "kind": "task", "checks": None,
                                "status": STATE_MAP.get(str(ti.get("state")), "success"),
                                "upstream": sorted(upstream.get(tid, set()))}
        if step["status"] == "failed":
            try_number = ti.get("try_number") or 1
            log = get(f"/dags/{dag}/dagRuns/{run}/taskInstances/{quote(tid, safe='')}/logs/{try_number}",
                      full_content="true")
            step.update(_error_from_log(log.text))
        steps.append(step)
    return {"format": FORMAT, "source": "airflow", "run_id": run_id, "steps": steps}
