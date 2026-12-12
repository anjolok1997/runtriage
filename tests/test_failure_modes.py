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
