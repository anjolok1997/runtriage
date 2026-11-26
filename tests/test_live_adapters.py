"""Reading runs from a running Dagster (GraphQL) or Airflow (REST) instance.

The responses below follow each API's documented shapes; neither adapter has been run
against a real instance yet.
"""
from __future__ import annotations

import base64
import json

import httpx
import pytest

from runtriage import cli, rules
from runtriage.adapters.airflow_api import record_from_airflow
from runtriage.adapters.dagster_api import record_from_dagster
from runtriage.adapters.record import context_from_record
from runtriage.models import FailureType


# ---------- Dagster ----------

def _dagster(handler_log: list, pages: int = 1):
    """Fake Dagster webserver: answers the three GraphQL queries by operation."""
    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        handler_log.append((request, body))
        q = body["query"]
        if "runsOrError" in q:
            return httpx.Response(200, json={"data": {"runsOrError": {
                "__typename": "Runs", "results": [{"runId": "71c657e1"}]}}})
        if "runOrError" in q:
            return httpx.Response(200, json={"data": {"runOrError": {
                "__typename": "Run", "runId": body["variables"]["runId"], "status": "FAILURE",
                "executionPlan": {"steps": [
                    {"key": "raw_reviews", "inputs": []},
                    {"key": "clean_reviews", "inputs": [{"dependsOn": [{"key": "raw_reviews"}]}]},
                    {"key": "reviews_table", "inputs": [{"dependsOn": [{"key": "clean_reviews"}]}]}]},
                "stepStats": [{"stepKey": "raw_reviews", "status": "FAILURE"}]}}})
        if "logsForRun" in q:
            cursor = body["variables"].get("afterCursor")
            failure = {"__typename": "ExecutionStepFailureEvent", "stepKey": "raw_reviews", "error": {
                "className": "DagsterExecutionStepExecutionError", "message": "Error occurred while executing",
                "stack": [], "cause": {"className": "RateLimitError",
                                       "message": "reviews_api.RateLimitError: HTTP 429 Too Many Requests",
                                       "stack": ['File "/app/pipeline.py", line 42, in raw_reviews\n'],
                                       "cause": None}}}
            if pages == 2 and cursor is None:
                return httpx.Response(200, json={"data": {"logsForRun": {
                    "__typename": "EventConnection", "events": [{"__typename": "RunStartEvent"}],
                    "cursor": "c1", "hasMore": True}}})
            return httpx.Response(200, json={"data": {"logsForRun": {
                "__typename": "EventConnection", "events": [failure], "cursor": "c2", "hasMore": False}}})
        return httpx.Response(400)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_dagster_latest_failed_run_becomes_one_root_cause_with_the_real_exception():
    log: list = []
    record = record_from_dagster("http://dagster:3000", client=_dagster(log))
    assert record["run_id"] == "71c657e1" and record["source"] == "dagster"
    steps = {s["id"]: s for s in record["steps"]}
    assert steps["raw_reviews"]["error_type"] == "RateLimitError"
    assert steps["raw_reviews"]["error"] == "HTTP 429 Too Many Requests"
    assert steps["raw_reviews"]["location"] == "/app/pipeline.py:42"
    assert steps["clean_reviews"]["status"] == "skipped" and steps["reviews_table"]["upstream"] == ["clean_reviews"]
    assert str(log[0][0].url) == "http://dagster:3000/graphql"

    [d] = rules.diagnose(context_from_record(record))
    assert d.failure_type == FailureType.RATE_LIMITED and set(d.related_failures) == {"clean_reviews", "reviews_table"}


def test_dagster_follows_the_event_cursor_and_sends_the_cloud_token():
    log: list = []
    record = record_from_dagster("https://org.dagster.cloud/prod/", run_id="r9", token="tok",
                                 client=_dagster(log, pages=2))
    assert not any("runsOrError" in b["query"] for _, b in log)  # run id given: no lookup
    assert [b["variables"].get("afterCursor") for _, b in log if "logsForRun" in b["query"]] == [None, "c1"]
    assert all(r.headers["Dagster-Cloud-Api-Token"] == "tok" for r, _ in log)
    assert {s["id"]: s["status"] for s in record["steps"]}["raw_reviews"] == "failed"


def test_dagster_with_no_failed_runs_says_so():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={
        "data": {"runsOrError": {"__typename": "Runs", "results": []}}})))
    with pytest.raises(ValueError, match="no failed run"):
        record_from_dagster("http://dagster:3000", client=client)


def test_dagster_graphql_errors_are_raised_with_the_message():
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={
        "data": {"runOrError": {"__typename": "RunNotFoundError", "message": "Run r1 not found"}}})))
    with pytest.raises(ValueError, match="Run r1 not found"):
        record_from_dagster("http://dagster:3000", run_id="r1", client=client)


# ---------- Airflow ----------

LOG = """[2026-11-26, 03:12:01 UTC] {taskinstance.py:2905} ERROR - Task failed with exception
Traceback (most recent call last):
  File "/opt/airflow/dags/reviews.py", line 18, in fetch
    raise RateLimitError("HTTP 429 Too Many Requests")
reviews_api.RateLimitError: HTTP 429 Too Many Requests
[2026-11-26, 03:12:01 UTC] {taskinstance.py:1206} INFO - Marking task as FAILED.
"""


def _airflow(log: list):
    def handler(request: httpx.Request) -> httpx.Response:
        log.append(request)
        path = request.url.path
        if path.endswith("/dagRuns"):
            return httpx.Response(200, json={"dag_runs": [{"dag_run_id": "scheduled__2026-11-26"}]})
        if path.endswith("/taskInstances"):
            return httpx.Response(200, json={"task_instances": [
                {"task_id": "fetch", "state": "failed", "try_number": 2},
                {"task_id": "clean", "state": "upstream_failed", "try_number": 0},
                {"task_id": "load", "state": "upstream_failed", "try_number": 0}]})
        if path.endswith("/tasks"):
            return httpx.Response(200, json={"tasks": [
                {"task_id": "fetch", "downstream_task_ids": ["clean"]},
                {"task_id": "clean", "downstream_task_ids": ["load"]},
                {"task_id": "load", "downstream_task_ids": []}]})
        if "/logs/" in path:
            return httpx.Response(200, text=LOG)
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_airflow_latest_failed_run_with_error_from_the_log_tail():
    log: list = []
    record = record_from_airflow("http://airflow:8080/api/v1", "reviews", client=_airflow(log),
                                 username="u", password="p")
    assert record["run_id"] == "scheduled__2026-11-26" and record["source"] == "airflow"
    steps = {s["id"]: s for s in record["steps"]}
    assert steps["fetch"]["error_type"] == "RateLimitError"
    assert steps["fetch"]["error"] == "HTTP 429 Too Many Requests"
    assert steps["clean"]["upstream"] == ["fetch"] and steps["load"]["status"] == "skipped"

    lookup = log[0]
    assert lookup.url.params["state"] == "failed" and lookup.url.params["limit"] == "1"
    assert lookup.headers["authorization"] == "Basic " + base64.b64encode(b"u:p").decode()
    assert any(r.url.path.endswith("/taskInstances/fetch/logs/2") for r in log)

    [d] = rules.diagnose(context_from_record(record))
    assert d.failure_type == FailureType.RATE_LIMITED and d.model == "fetch"


def test_airflow_bearer_token_and_given_run_id():
    log: list = []
    record_from_airflow("http://airflow:8080/api/v2/", "reviews", run_id="manual__1", token="jwt",
                        client=_airflow(log))
    assert not any(r.url.path.endswith("/dagRuns") for r in log)
    assert all(r.headers["authorization"] == "Bearer jwt" for r in log)
    assert log[0].url.path == "/api/v2/dags/reviews/dagRuns/manual__1/taskInstances"


# ---------- CLI ----------

def test_cli_diagnoses_a_live_dagster_run_and_can_save_the_record(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    record = record_from_dagster("http://dagster:3000", client=_dagster([]))
    seen = {}

    def fake(url, run_id=None, token=None, client=None):
        seen.update(url=url, run_id=run_id)
        return record

    import runtriage.adapters.dagster_api as dagster_api
    monkeypatch.setattr(dagster_api, "record_from_dagster", fake)
    code = cli.main(["diagnose", "--dagster", "http://dagster:3000", "--run-id", "71c657e1",
                     "--save-record", "fetched.json", "--no-record"])
    assert code == 1 and seen == {"url": "http://dagster:3000", "run_id": "71c657e1"}
    assert "rate_limited in raw_reviews" in capsys.readouterr().out
    assert json.loads((tmp_path / "fetched.json").read_text())["run_id"] == "71c657e1"


def test_cli_airflow_needs_a_dag_id(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    assert cli.main(["diagnose", "--airflow", "http://airflow:8080/api/v1"]) == 2
    assert "--dag-id" in capsys.readouterr().err
