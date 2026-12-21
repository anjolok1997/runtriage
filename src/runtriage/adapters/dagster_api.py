"""Read a run from a running Dagster webserver (or Dagster+) through its GraphQL API.

STATUS: the queries follow Dagster's documented GraphQL schema and are tested against
recorded response shapes. Verified against a real local Dagster 1.13.29 webserver (latest
failed run, a given --run-id, unknown run, unreachable server): see
scripts/validate_dagster_live.sh. Not tried against Dagster+ (token auth).

    runtriage diagnose --dagster http://localhost:3000            # latest failed run
    runtriage diagnose --dagster http://localhost:3000 --run-id 71c657e1

Dagster+ needs DAGSTER_API_TOKEN and a URL such as https://<org>.dagster.cloud/<deployment>.
"""
from __future__ import annotations

import re
from typing import Any

import httpx

from ..lineage import descendants
from ..retry import send
from .dagster import _user_location
from .record import FORMAT

LATEST_FAILED = """
query { runsOrError(filter: {statuses: [FAILURE]}, limit: 1) {
  __typename ... on Runs { results { runId } } ... on PythonError { message } } }
"""
RUN = """
query($runId: ID!) { runOrError(runId: $runId) {
  __typename
  ... on Run { runId status
    executionPlan { steps { key inputs { dependsOn { key } } } }
    stepStats { stepKey status } }
  ... on RunNotFoundError { message } ... on PythonError { message } } }
"""
ERROR = "className message stack"
LOGS = """
query($runId: ID!, $afterCursor: String) { logsForRun(runId: $runId, afterCursor: $afterCursor) {
  __typename
  ... on EventConnection { cursor hasMore events { __typename
    ... on ExecutionStepFailureEvent { stepKey error { %s cause { %s cause { %s } } } } } }
  ... on RunNotFoundError { message } ... on PythonError { message } } }
""" % (ERROR, ERROR, ERROR)
MAX_LOG_PAGES = 50


class _Client:
    def __init__(self, url: str, token: str | None, client: httpx.Client | None):
        self.endpoint = url.rstrip("/") + "/graphql"
        self.headers = {"Dagster-Cloud-Api-Token": token} if token else {}
        self.client = client or httpx.Client(timeout=30.0)

    def query(self, query: str, field: str, **variables: Any) -> dict[str, Any]:
        resp = send(self.client, "post", self.endpoint, json={"query": query, "variables": variables},
                    headers=self.headers)
        resp.raise_for_status()
        try:
            body = resp.json()
        except ValueError as e:  # e.g. an HTML login page instead of GraphQL
            raise ValueError(f"Dagster did not return JSON from {self.endpoint}: {resp.text[:120]!r}") from e
        if body.get("errors"):
            raise ValueError(f"Dagster GraphQL error: {body['errors']}")
        result = (body.get("data") or {}).get(field)
        if not isinstance(result, dict):
            raise ValueError(f"Dagster returned no {field} data")
        if result.get("__typename") in ("RunNotFoundError", "PythonError", "InvalidPipelineRunsFilterError"):
            raise ValueError(f"Dagster: {result.get('message')}")
        return result


def _innermost(error: dict[str, Any]) -> dict[str, Any]:
    """Dagster wraps the user's exception; the deepest cause is the real one."""
    while error.get("cause"):
        error = error["cause"]
    return error


def record_from_dagster(url: str, run_id: str | None = None, token: str | None = None,
                        client: httpx.Client | None = None) -> dict[str, Any]:
    api = _Client(url, token, client)
    if not run_id:
        results = api.query(LATEST_FAILED, "runsOrError").get("results") or []
        if not results:
            raise ValueError("Dagster has no failed run to diagnose")
        run_id = results[0]["runId"]

    run = api.query(RUN, "runOrError", runId=run_id)
    parents = {s["key"]: sorted({d["key"] for i in s.get("inputs") or [] for d in i.get("dependsOn") or []})
               for s in (run.get("executionPlan") or {}).get("steps") or []}
    status = {s["stepKey"]: s["status"] for s in run.get("stepStats") or []}

    failed: dict[str, dict[str, Any]] = {}
    cursor = None
    for _ in range(MAX_LOG_PAGES):
        page = api.query(LOGS, "logsForRun", runId=run_id, afterCursor=cursor)
        for event in page.get("events") or []:
            if event.get("__typename") == "ExecutionStepFailureEvent" and event.get("error"):
                cause = _innermost(event["error"])
                etype = cause.get("className") or ""
                message = (cause.get("message") or "").strip()
                if etype:  # drop a leading "module.ClassName:" so the type is not repeated
                    message = re.sub(rf"^[\w.]*{re.escape(etype)}:\s*", "", message)
                failed[event["stepKey"]] = {"error_type": etype, "error": message,
                                            "location": _user_location(cause.get("stack") or [])}
        if not page.get("hasMore"):
            break
        cursor = page.get("cursor")

    for key, s in status.items():  # a failure with no failure event still counts
        if s == "FAILURE":
            failed.setdefault(key, {})
    skipped = set().union(*(descendants(k, parents) for k in failed)) - set(failed) if failed else set()
    steps = []
    for key, upstream in parents.items():
        st = "failed" if key in failed else "skipped" if key in skipped or status.get(key) == "SKIPPED" else "success"
        steps.append({"id": key, "kind": "step", "status": st, "upstream": upstream, "checks": None,
                      **failed.get(key, {})})
    return {"format": FORMAT, "source": "dagster", "run_id": run.get("runId", run_id), "steps": steps}
