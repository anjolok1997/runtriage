"""Failure modes found by probing: truncated run files and a bad Slack URL must not hide or lose a diagnosis."""
import json

import httpx
import pytest

from runtriage import notify
from runtriage.cli import main

FAILED = {"metadata": {"invocation_id": "abc"},
          "results": [{"unique_id": "model.shop.orders", "status": "error", "message": "boom"}]}


def _project(tmp_path, run_results_text):
    (tmp_path / "target").mkdir()
    (tmp_path / "target" / "run_results.json").write_text(run_results_text)
    return str(tmp_path)


def test_a_truncated_run_results_file_is_an_error_not_a_green_run(tmp_path, capsys):
    text = json.dumps(FAILED)[:-15]  # the writer was killed half way
    assert main(["diagnose", "--project-dir", _project(tmp_path, text), "--no-record"]) == 2
    err = capsys.readouterr().err
    assert "run_results.json" in err and "No failures found" not in err


def test_an_empty_run_results_file_is_an_error(tmp_path, capsys):
    assert main(["diagnose", "--project-dir", _project(tmp_path, ""), "--no-record"]) == 2
    assert "run_results.json" in capsys.readouterr().err


def test_a_result_without_unique_id_is_skipped_not_a_crash(tmp_path, capsys):
    bad = {"results": [{"status": "error", "message": "x"}, *FAILED["results"]]}
    assert main(["diagnose", "--project-dir", _project(tmp_path, json.dumps(bad)), "--no-record"]) == 1
    assert "Traceback" not in capsys.readouterr().err


@pytest.mark.parametrize("url", ["not a url", "ftp://example.com/hook", "http://"])
def test_slack_with_a_bad_url_returns_an_error_text(url):
    error = notify.post_slack({"text": "x"}, url)
    assert isinstance(error, str) and error


def test_a_bad_slack_url_does_not_lose_the_report_or_change_the_exit_code(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("SLACK_WEBHOOK_URL", "not a url")
    code = main(["diagnose", "--project-dir", _project(tmp_path, json.dumps(FAILED)), "--no-record", "--slack"])
    captured = capsys.readouterr()
    assert code == 1
    assert "Slack alert failed" in captured.err
    assert "orders" in captured.out


def test_slack_timeout_is_reported_not_raised():
    def handler(request):
        raise httpx.ReadTimeout("slow", request=request)
    client = httpx.Client(transport=httpx.MockTransport(handler))
    assert "could not reach Slack" in notify.post_slack({"text": "x"}, "https://hooks.example/x", client=client)


# ---------- live clients and CLI exit codes ----------

def _patch_client(monkeypatch, handler):
    real = httpx.Client
    monkeypatch.setattr(httpx, "Client", lambda *a, **k: real(transport=httpx.MockTransport(handler)))
    monkeypatch.setattr("runtriage.retry.time.sleep", lambda s: None)


def test_dagster_that_never_answers_exits_2_with_a_message(monkeypatch, capsys):
    def handler(request):
        raise httpx.ConnectTimeout("no answer", request=request)
    _patch_client(monkeypatch, handler)
    assert main(["diagnose", "--dagster", "http://dagster.invalid", "--no-record"]) == 2
    err = capsys.readouterr().err
    assert "Could not read the run" in err and "Traceback" not in err


def test_airflow_bad_credentials_exit_2_with_a_message(monkeypatch, capsys):
    _patch_client(monkeypatch, lambda request: httpx.Response(401, json={"detail": "Unauthorized"}))
    assert main(["diagnose", "--airflow", "http://airflow.invalid", "--dag-id", "d", "--no-record"]) == 2
    err = capsys.readouterr().err
    assert "Could not read the run" in err and "Traceback" not in err


def test_airflow_serving_html_instead_of_json_exits_2(monkeypatch, capsys):
    _patch_client(monkeypatch, lambda request: httpx.Response(200, text="<html>login</html>"))
    assert main(["diagnose", "--airflow", "http://airflow.invalid", "--dag-id", "d", "--no-record"]) == 2
    assert "Traceback" not in capsys.readouterr().err


def test_index_where_every_source_failed_is_not_exit_1(monkeypatch, tmp_path, capsys):
    """Exit 1 means 'failures found'; a sync that produced nothing is runtriage not working."""
    monkeypatch.setenv("LINEAR_API_KEY", "k")
    _patch_client(monkeypatch, lambda request: httpx.Response(500))
    assert main(["index", "--output", str(tmp_path / "index.json")]) == 2
    assert "sync failed" in capsys.readouterr().err
