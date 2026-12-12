"""Reliability: damaged state files, malformed input, transient HTTP failures, failing tools, spend caps."""
from __future__ import annotations

import json
import subprocess

import httpx
import pytest

from runtriage import anomalies, cli, knowledge, recurrence, retry
from runtriage.adapters.airflow_api import record_from_airflow
from runtriage.adapters.dagster_api import record_from_dagster
from runtriage.adapters.record import context_from_record, load_record
from runtriage.guardrails import Budget
from runtriage.knowledge import BM25Index, Chunk
from runtriage.models import Confidence, Diagnosis, FailureType, RunContext
from runtriage.providers.openai_compat import make_provider
from runtriage.state import atomic_write_text, read_json
from runtriage.tools import MALFORMED, Toolbox


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    """Retries must not slow the suite; remember what they would have waited."""
    waits: list[float] = []
    monkeypatch.setattr(retry.time, "sleep", waits.append)
    return waits


# ---------- state files ----------

def test_atomic_write_replaces_the_file_and_leaves_no_temp_files(tmp_path):
    target = tmp_path / "sub" / "state.json"
    atomic_write_text(target, "one")
    atomic_write_text(target, "two")
    assert target.read_text() == "two" and [p.name for p in target.parent.iterdir()] == ["state.json"]


def test_a_failed_write_keeps_the_old_file(tmp_path, monkeypatch):
    target = tmp_path / "state.json"
    target.write_text("old")
    monkeypatch.setattr("runtriage.state.os.replace", lambda *a: (_ for _ in ()).throw(OSError("disk full")))
    with pytest.raises(OSError):
        atomic_write_text(target, "new")
    assert target.read_text() == "old" and [p.name for p in tmp_path.iterdir()] == ["state.json"]


@pytest.mark.parametrize("content", ['{"incidents": {"a":', "", "[1, 2]", "\xff\xfe"])
def test_a_damaged_state_file_is_moved_aside_and_treated_as_empty(tmp_path, content):
    path = tmp_path / "history.json"
    path.write_bytes(content.encode("latin-1"))
    notes: list[str] = []
    assert read_json(path, {}, note=notes.append) == {}
    assert not path.exists() and (tmp_path / "history.json.corrupt").exists()
    assert "history.json" in notes[0]


def test_diagnose_survives_a_corrupt_recurrence_file(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    (tmp_path / ".runtriage").mkdir()
    (tmp_path / ".runtriage" / "recurrence.json").write_text('{"incidents": {"a":')
    (tmp_path / "run.json").write_text(json.dumps({"format": "runtriage/1", "steps": [
        {"id": "a", "status": "failed", "error_type": "RateLimitError", "error": "HTTP 429"}]}))
    assert cli.main(["diagnose", "--run", "run.json"]) == 1
    captured = capsys.readouterr()
    assert "rate_limited in a" in captured.out and "recurrence.json" in captured.err
    assert json.loads((tmp_path / ".runtriage" / "recurrence.json").read_text())["incidents"]  # rewritten, valid


def test_corrupt_history_and_index_start_empty(tmp_path, capsys):
    (tmp_path / "h.json").write_text("{")
    (tmp_path / "i.json").write_text("{")
    assert anomalies.load_history(tmp_path / "h.json") == {}
    assert knowledge.load_chunks(tmp_path / "i.json") == []
    (tmp_path / "j.json").write_text(json.dumps({"chunks": [{"unexpected": 1}]}))
    assert knowledge.load_chunks(tmp_path / "j.json") == []
    assert "unusable" in capsys.readouterr().err


def test_a_broken_checks_config_is_a_clear_error_not_a_traceback(tmp_path, capsys):
    (tmp_path / "checks.json").write_text('{"checks": [{"nope": 1}]}')
    args = cli.argparse.Namespace(checks=str(tmp_path / "checks.json"), history=str(tmp_path / "h.json"),
                                  project_dir=str(tmp_path), profiles_dir=None, database_url=None, verbose=False)
    code, _ = cli.run_checks(args)
    assert code == 2 and "checks config" in capsys.readouterr().err


# ---------- malformed run records ----------

@pytest.mark.parametrize("record, message", [
    ({"format": "runtriage/1", "steps": [{"status": "failed"}]}, "step 0 has no 'id'"),
    ({"format": "runtriage/1", "steps": ["a"]}, "step 0 has no 'id'"),
    ({"format": "runtriage/1", "steps": {"a": 1}}, "'steps' must be a list"),
])
def test_a_malformed_record_is_rejected_with_a_reason(record, message):
    with pytest.raises(ValueError, match=message):
        context_from_record(record)


def test_null_fields_in_a_record_are_tolerated():
    ctx = context_from_record({"format": "runtriage/1", "run_id": None, "steps": [
        {"id": "a", "status": None, "upstream": None},
        {"id": "b", "status": "failed", "upstream": None, "error": None, "error_type": None}]})
    assert [f.unique_id for f in ctx.failed] == ["b"] and ctx.parents == {"a": [], "b": []}


@pytest.mark.parametrize("body", ["{bad", "[]", ""])
def test_unreadable_run_files_raise_value_error(tmp_path, body):
    (tmp_path / "r.json").write_text(body)
    with pytest.raises(ValueError):
        load_record(tmp_path / "r.json")


@pytest.mark.parametrize("body", [None, "{bad", '{"format": "runtriage/1", "steps": [{"status": "failed"}]}'])
def test_cli_exits_2_with_a_message_for_a_bad_run_file(tmp_path, monkeypatch, capsys, body):
    monkeypatch.chdir(tmp_path)
    if body is not None:
        (tmp_path / "r.json").write_text(body)
    assert cli.main(["diagnose", "--run", "r.json"]) == 2
    assert "Could not read the run record" in capsys.readouterr().err


def test_a_crash_exits_2_not_1_so_it_is_not_mistaken_for_a_finding(monkeypatch, capsys):
    def boom(args):
        raise RuntimeError("kaboom")

    monkeypatch.setattr(cli, "cmd_mcp", boom)
    monkeypatch.delenv("RUNTRIAGE_DEBUG", raising=False)
    assert cli.main(["mcp"]) == 2
    assert "unexpected error: RuntimeError: kaboom" in capsys.readouterr().err
    monkeypatch.setenv("RUNTRIAGE_DEBUG", "1")
    with pytest.raises(RuntimeError):
        cli.main(["mcp"])


# ---------- transient HTTP failures ----------

def _client(statuses: list, seen: list):
    """A client that answers with each item in turn: an int status, a (status, headers), or an exception."""
    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        item = statuses[min(len(seen) - 1, len(statuses) - 1)]
        if isinstance(item, Exception):
            raise item
        status, headers = item if isinstance(item, tuple) else (item, {})
        return httpx.Response(status, headers=headers, json={"ok": status == 200})
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_transient_statuses_are_retried_and_retry_after_is_honoured(no_sleep):
    seen: list = []
    resp = retry.send(_client([(429, {"retry-after": "7"}), 503, 200], seen), "get", "http://x/")
    assert resp.status_code == 200 and len(seen) == 3 and no_sleep == [7.0, 2.0]


def test_retry_after_is_capped(no_sleep):
    retry.send(_client([(429, {"retry-after": "3600"}), 200], []), "get", "http://x/")
    assert no_sleep == [retry.MAX_WAIT]


def test_the_last_failure_is_returned_after_the_attempts_run_out():
    seen: list = []
    assert retry.send(_client([500], seen), "post", "http://x/").status_code == 500
    assert len(seen) == retry.ATTEMPTS


def test_other_statuses_are_not_retried():
    seen: list = []
    assert retry.send(_client([401], seen), "get", "http://x/").status_code == 401
    assert len(seen) == 1


def test_timeouts_are_retried_then_raised():
    seen: list = []
    assert retry.send(_client([httpx.ConnectTimeout("slow"), 200], seen), "get", "http://x/").status_code == 200
    seen.clear()
    with pytest.raises(httpx.ReadTimeout):
        retry.send(_client([httpx.ReadTimeout("slow")], seen), "get", "http://x/")
    assert len(seen) == retry.ATTEMPTS


def _reply_body(message: dict) -> dict:
    return {"choices": [{"message": message}], "usage": {"prompt_tokens": 3, "completion_tokens": 2}}


def test_the_model_provider_retries_a_rate_limit(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    seen: list = []

    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(429, headers={"retry-after": "1"})
        return httpx.Response(200, json=_reply_body({"content": "hi"}))

    provider = make_provider("groq:m", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert provider.complete([], []).text == "hi" and len(seen) == 2


def test_an_unexpected_model_reply_is_a_readable_error(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"error": "overloaded"})))
    with pytest.raises(RuntimeError, match="unexpected reply"):
        make_provider("groq:m", client=client).complete([], [])


def test_malformed_tool_arguments_reach_the_model_as_a_tool_error(monkeypatch, tmp_path):
    monkeypatch.setenv("GROQ_API_KEY", "k")
    body = _reply_body({"content": None, "tool_calls": [
        {"id": "1", "type": "function", "function": {"name": "read_logs", "arguments": '{"contains": "ab'}},
        {"id": "2", "type": "function", "function": {"name": "read_logs", "arguments": "[1]"}}]})
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json=body)))
    calls = make_provider("groq:m", client=client).complete([], []).tool_calls
    assert all(MALFORMED in c.arguments for c in calls)
    box = Toolbox(ctx=RunContext(project_dir=str(tmp_path)), index=BM25Index([]), budget=Budget())
    assert "not a valid JSON object" in box.call("read_logs", calls[0].arguments)
    assert box.budget.steps == 0  # the bad call did not use up a step


# ---------- tools that fail ----------

def _box(tmp_path, **kw):
    return Toolbox(ctx=RunContext(project_dir=str(tmp_path)), index=BM25Index([]), budget=Budget(), **kw)


def test_run_sql_without_dbt_installed_is_a_tool_result_not_a_crash(tmp_path, monkeypatch):
    def missing(*a, **k):
        raise FileNotFoundError(2, "No such file or directory", "dbt")

    monkeypatch.setattr(subprocess, "run", missing)
    out = _box(tmp_path).call("run_sql", {"sql": "select 1"})
    assert "run_sql is not available" in out and "dbt" in out


def test_a_tool_timeout_is_a_tool_result(tmp_path, monkeypatch):
    def slow(*a, **k):
        raise subprocess.TimeoutExpired("dbt", 120)

    monkeypatch.setattr(subprocess, "run", slow)
    assert "timed out after 120s" in _box(tmp_path).call("run_sql", {"sql": "select 1"})


def test_an_unexpected_tool_exception_is_a_tool_result(tmp_path):
    box = _box(tmp_path)
    box.index = None  # search_knowledge will raise AttributeError
    assert "search_knowledge failed: AttributeError" in box.call("search_knowledge", {"query": "x"})


# ---------- live Airflow and Dagster, partial or odd answers ----------

def _airflow_pages(total: int, log_status: int = 200, log_json: bool = False):
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        path = request.url.path
        if path.endswith("/taskInstances"):
            offset, limit = int(request.url.params["offset"]), int(request.url.params["limit"])
            ids = [f"t{i}" for i in range(total)][offset:offset + limit]
            return httpx.Response(200, json={"total_entries": total, "task_instances": [
                {"task_id": i, "state": "failed" if i == "t150" else "success", "try_number": 1} for i in ids]})
        if path.endswith("/tasks"):
            return httpx.Response(200, json={"tasks": []})
        if "/logs/" in path:
            if log_status != 200:
                return httpx.Response(log_status)
            if log_json:
                return httpx.Response(200, json={"content": "boom\nValueError: bad row\n", "continuation_token": None})
            return httpx.Response(200, text="ValueError: bad row\n")
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler)), seen


def test_airflow_task_instances_are_paged_past_the_default_limit():
    client, seen = _airflow_pages(230)
    record = record_from_airflow("http://a/api/v1", "d", run_id="r", client=client)
    assert len(record["steps"]) == 230
    [failed] = [s for s in record["steps"] if s["status"] == "failed"]
    assert failed["error_type"] == "ValueError"
    assert [r.url.params["offset"] for r in seen if r.url.path.endswith("/taskInstances")] == ["0", "100", "200"]
    assert next(r for r in seen if "/logs/" in r.url.path).headers["accept"] == "text/plain"


def test_airflow_log_returned_as_json_is_read():
    client, _ = _airflow_pages(151, log_json=True)
    record = record_from_airflow("http://a/api/v1", "d", run_id="r", client=client)
    assert next(s for s in record["steps"] if s["status"] == "failed")["error"] == "bad row"


def test_airflow_missing_log_does_not_abort_the_read():
    client, _ = _airflow_pages(151, log_status=404)
    record = record_from_airflow("http://a/api/v1", "d", run_id="r", client=client)
    failed = next(s for s in record["steps"] if s["status"] == "failed")
    assert "could not be read" in failed["error"]


@pytest.mark.parametrize("response", [httpx.Response(200, json={"data": None}),
                                      httpx.Response(200, text="<html>login</html>"),
                                      httpx.Response(200, json={"data": {"runsOrError": None}})])
def test_dagster_odd_answers_are_clear_errors(response):
    client = httpx.Client(transport=httpx.MockTransport(lambda r: response))
    with pytest.raises(ValueError, match="Dagster"):
        record_from_dagster("http://d:3000", client=client)


def test_dagster_retries_a_gateway_error():
    seen: list = []

    def handler(request):
        seen.append(request)
        if len(seen) == 1:
            return httpx.Response(502)
        return httpx.Response(200, json={"data": {"runsOrError": {"__typename": "Runs", "results": []}}})

    with pytest.raises(ValueError, match="no failed run"):
        record_from_dagster("http://d:3000", client=httpx.Client(transport=httpx.MockTransport(handler)))
    assert len(seen) == 2


# ---------- spend cap across root causes ----------

def _symptom(name: str) -> Diagnosis:
    return Diagnosis(FailureType.UNKNOWN, name, None, "s", [], None, Confidence.LOW, "rules", needs_agent=True)


def _args(tmp_path):
    return cli.argparse.Namespace(agent=True, verify=False, index=str(tmp_path / "i.json"),
                                  trace=str(tmp_path / "t.jsonl"), no_data=None)


def test_total_spend_stops_further_investigations(tmp_path, monkeypatch):
    import runtriage.harness as harness
    from dataclasses import replace

    investigated: list[str] = []

    def agent(toolbox, provider, trace, hint=None):
        investigated.append(hint.model)
        return replace(hint, cost_usd=0.6, needs_agent=False)

    monkeypatch.setattr(cli, "_make_provider", lambda model=None: object())
    monkeypatch.setattr(harness, "run_agent", agent)
    monkeypatch.setenv("RUNTRIAGE_MAX_TOTAL_COST", "1.0")
    notes: list[str] = []
    out = cli._escalate(RunContext(project_dir=str(tmp_path)), [_symptom("a"), _symptom("b"), _symptom("c")],
                        _args(tmp_path), notes.append)
    assert investigated == ["a", "b"] and out[2].needs_agent
    assert any("spend limit" in n and "c" in n for n in notes)


def test_a_crashing_investigation_keeps_the_rules_result_and_the_others_run(tmp_path, monkeypatch):
    import runtriage.harness as harness

    def agent(toolbox, provider, trace, hint=None):
        if hint.model == "a":
            raise RuntimeError("bug")
        return hint

    monkeypatch.setattr(cli, "_make_provider", lambda model=None: object())
    monkeypatch.setattr(harness, "run_agent", agent)
    notes: list[str] = []
    out = cli._escalate(RunContext(project_dir=str(tmp_path)), [_symptom("a"), _symptom("b")],
                        _args(tmp_path), notes.append)
    assert [d.model for d in out] == ["a", "b"] and any("agent failed for a" in n for n in notes)


@pytest.mark.parametrize("value, expected", [("2.5", 2.5), ("abc", 1.0), ("-3", 0.0)])
def test_total_cost_cap_setting(monkeypatch, value, expected):
    monkeypatch.setenv("RUNTRIAGE_MAX_TOTAL_COST", value)
    assert cli.total_cost_cap() == expected


def test_an_unwritable_trace_does_not_stop_the_diagnosis(tmp_path, monkeypatch):
    import runtriage.harness as harness

    (tmp_path / "blocker").write_text("a file, so a directory cannot be made under it")
    monkeypatch.setattr(cli, "_make_provider", lambda model=None: object())
    monkeypatch.setattr(harness, "run_agent", lambda toolbox, provider, trace, hint=None: hint)
    args = _args(tmp_path)
    args.trace = str(tmp_path / "blocker" / "t.jsonl")
    notes: list[str] = []
    cli._escalate(RunContext(project_dir=str(tmp_path)), [_symptom("a")], args, notes.append)
    assert any("cannot write the agent trace" in n for n in notes)
