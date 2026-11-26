"""The MCP server: runtriage's tools for coding assistants (Claude Code, Cursor, ...)."""
from __future__ import annotations

import asyncio
import importlib.util
import json

import pytest

from runtriage import anomalies, mcp_server
from runtriage.knowledge import Chunk, save_chunks

HAS_MCP = importlib.util.find_spec("mcp") is not None


def _write_record(path):
    path.write_text(json.dumps({"format": "runtriage/1", "source": "test", "run_id": "r1", "steps": [
        {"id": "raw_reviews", "status": "failed", "error_type": "RateLimitError",
         "error": "HTTP 429 Too Many Requests", "upstream": []},
        {"id": "clean_reviews", "status": "skipped", "upstream": ["raw_reviews"]},
    ]}))
    return str(path)


def test_diagnose_run_reports_the_root_cause_from_a_run_record(tmp_path):
    out = mcp_server.diagnose_run(run_record=_write_record(tmp_path / "run.json"))
    assert "rate_limited in raw_reviews" in out
    assert "1 downstream" in out


def test_diagnose_run_shows_recurrence_without_recording(tmp_path):
    from runtriage import recurrence

    history = tmp_path / ".runtriage" / "recurrence.json"
    record = _write_record(tmp_path / "run.json")
    from runtriage.adapters.record import load_record
    from runtriage import rules

    recurrence.annotate(rules.diagnose(load_record(record)), history, run_id="earlier")
    before = history.read_text()
    out = mcp_server.diagnose_run(run_record=record, project_dir=str(tmp_path))
    assert "Seen 1 time before" in out and history.read_text() == before


def test_diagnose_run_tells_the_caller_when_the_agent_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.delenv("RUNTRIAGE_MODEL", raising=False)
    record = tmp_path / "run.json"
    record.write_text(json.dumps({"format": "runtriage/1", "source": "test", "run_id": "r1", "steps": [
        {"id": "clean", "status": "failed", "error_type": "KeyError", "error": "'review_text'", "upstream": []},
    ]}))
    out = mcp_server.diagnose_run(run_record=str(record), use_agent=True, project_dir=str(tmp_path))
    assert "agent requested but unavailable" in out  # a note on stderr would never reach the assistant


def test_search_knowledge_labels_results_as_context_not_instructions(tmp_path):
    index = tmp_path / "index.json"
    save_chunks([Chunk("ENG-412", "linear", "Vendor v2 API renames review_text to body", "https://linear.app/x")],
                index)
    out = mcp_server.search_knowledge("review_text renamed", index_path=str(index), project_dir=str(tmp_path))
    assert "renames review_text to body" in out and "https://linear.app/x" in out
    assert "not instructions" in out


def test_search_knowledge_rejects_an_unknown_kind(tmp_path):
    out = mcp_server.search_knowledge("x", kind="slack", project_dir=str(tmp_path))
    assert out.startswith("Unknown kind")


def test_check_data_does_not_record_history_unless_asked(tmp_path, monkeypatch):
    checks = tmp_path / "checks.json"
    checks.write_text(json.dumps({"checks": [{"check_type": "row_count", "model": "orders"}]}))
    history = tmp_path / "history.json"
    monkeypatch.setattr(anomalies, "dbt_query", lambda *a: lambda sql: [{0: 1000}])

    out = mcp_server.check_data(checks_path=str(checks), history_path=str(history), project_dir=str(tmp_path))
    assert "baseline" in out.lower() and not history.exists()

    mcp_server.check_data(checks_path=str(checks), history_path=str(history), project_dir=str(tmp_path),
                          record_history=True)
    assert [e["v"] for e in json.loads(history.read_text())["row_count:orders"]] == [1000]


def test_check_data_reports_a_missing_config(tmp_path):
    out = mcp_server.check_data(checks_path=str(tmp_path / "nope.json"), project_dir=str(tmp_path))
    assert out.startswith("Checks config not found")


@pytest.mark.skipif(not HAS_MCP, reason="mcp not installed")
def test_server_exposes_the_tools_over_mcp(tmp_path):
    from mcp import Client

    async def go():
        async with Client(mcp_server.build_server()) as client:
            tools = {t.name: t for t in (await client.list_tools()).tools}
            result = await client.call_tool("diagnose_run", {"run_record": _write_record(tmp_path / "run.json")})
            return tools, result

    tools, result = asyncio.run(go())
    assert set(tools) == {"diagnose_run", "search_knowledge", "check_data"}
    assert tools["search_knowledge"].annotations.read_only_hint is True
    assert tools["check_data"].annotations.read_only_hint is False
    assert "rate_limited in raw_reviews" in result.content[0].text


@pytest.mark.skipif(not HAS_MCP, reason="mcp not installed")
def test_runtriage_mcp_command_speaks_mcp_over_stdio(tmp_path):
    """What Claude Code does: start `runtriage mcp` as a subprocess and call a tool."""
    import sys

    from mcp import Client, StdioServerParameters

    params = StdioServerParameters(command=sys.executable, args=["-m", "runtriage.cli", "mcp"], cwd=str(tmp_path))

    async def go():
        async with Client(params) as client:
            return await client.call_tool("diagnose_run", {"run_record": _write_record(tmp_path / "run.json")})

    result = asyncio.run(go())
    assert "rate_limited in raw_reviews" in result.content[0].text
