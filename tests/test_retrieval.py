"""Retrieval: the saved index, hybrid ranking, and the source connectors (no network)."""
from __future__ import annotations

import json

import httpx

from runtriage import cli
from runtriage.embeddings import HybridIndex
from runtriage.harness import LLMResponse, ToolCall
from runtriage.knowledge import BM25Index, Chunk, build_index, load_chunks, save_chunks
from runtriage.sources.jira import JiraSource
from runtriage.sources.linear import LinearSource
from runtriage.sources.notion import NotionSource
from runtriage.tools import TOOL_SCHEMAS

CHUNKS = [
    Chunk("a", "incident", "stg_payments amount column had text values", "a.md"),
    Chunk("b", "incident", "customers table duplicates after replay", "b.md"),
    Chunk("c", "incident", "payments were late, mentions amount once", "c.md"),
]


def test_saved_index_round_trips_and_merges_without_duplicates(tmp_path):
    path = tmp_path / ".runtriage" / "index.json"
    linear = Chunk("L1", "linear", "[linear] ENG-1: review_text renamed to body", "https://linear.app/x/ENG-1")
    save_chunks([linear, CHUNKS[0]], path)
    loaded = load_chunks(path)
    assert loaded == [linear, CHUNKS[0]]
    index = build_index(None, None, extra=loaded + [CHUNKS[0]])
    assert [c.id for c in index.chunks] == ["L1", "a"]
    assert load_chunks(tmp_path / "missing.json") == []


def test_search_tool_can_filter_on_external_source_kinds():
    schema = next(t for t in TOOL_SCHEMAS if t["name"] == "search_knowledge")
    assert {"linear", "jira", "notion"} <= set(schema["parameters"]["properties"]["kind"]["enum"])


def test_hybrid_without_embeddings_ranks_exactly_like_bm25():
    bm25 = BM25Index(CHUNKS)
    hybrid = HybridIndex(bm25, None)
    assert [c.id for c, _ in hybrid.search("stg_payments amount", k=3)] == \
           [c.id for c, _ in bm25.search("stg_payments amount", k=3)]
    assert hybrid.search("kubernetes", k=3) == []


def test_hybrid_fuses_both_rankings():
    class FakeEmbeddings:
        available = True

        def search(self, query, k=3, kind=None, min_score=0.3):
            return [(CHUNKS[1], 0.9), (CHUNKS[0], 0.5)]

    ids = [c.id for c, _ in HybridIndex(BM25Index(CHUNKS), FakeEmbeddings()).search("stg_payments amount", k=3)]
    assert ids[0] == "a"  # ranked by both
    assert set(ids) == {"a", "b", "c"}  # paraphrase-only and keyword-only hits both survive


class ScriptedProvider:
    def __init__(self, responses):
        self.responses, self.seen = list(responses), []

    def complete(self, messages, tools):
        self.seen.append(json.loads(json.dumps(messages)))
        return self.responses.pop(0)


FINAL = json.dumps({"failure_type": "bad_payload", "model": "raw_reviews", "column": "review_text",
                    "summary": "The API renamed review_text.", "evidence": ["KeyError: 'review_text'"],
                    "suggested_fix": "Map the new name.", "confidence": "medium"})


def _write_failed_run(tmp_path):
    (tmp_path / "run.json").write_text(json.dumps({"format": "runtriage/1", "source": "test", "steps": [
        {"id": "raw_reviews", "status": "success", "upstream": []},
        {"id": "clean_reviews", "status": "failed", "error_type": "KeyError", "error": "'review_text'",
         "upstream": ["raw_reviews"]},
        {"id": "reviews_table", "status": "skipped", "upstream": ["clean_reviews"]},
    ]}))


def test_diagnose_reads_the_index_written_by_runtriage_index(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)
    _write_failed_run(tmp_path)
    save_chunks([Chunk("L1", "linear", "[linear] ENG-1: vendor renamed review_text to body",
                       "https://linear.app/x/ENG-1")], tmp_path / ".runtriage" / "index.json")
    provider = ScriptedProvider([
        LLMResponse(None, [ToolCall("1", "search_knowledge", {"query": "review_text", "kind": "linear"})]),
        LLMResponse(FINAL, []),
    ])
    monkeypatch.setattr(cli, "_make_provider", lambda model=None: provider)

    cli.main(["diagnose", "--run", "run.json", "--agent", "--output", "report.md", "--format", "markdown"])

    tool_result = provider.seen[1][-1]["content"]
    assert "https://linear.app/x/ENG-1" in tool_result
    # The trace must not overwrite (or be overwritten by) the report.
    assert "runtriage diagnosis" in (tmp_path / "report.md").read_text()
    assert (tmp_path / "traces" / "last.jsonl").read_text().strip()
    # The agent's answer keeps the cascade the rules layer found.
    assert "Also explains 1 downstream" in (tmp_path / "report.md").read_text()


def test_verifier_runs_on_a_different_model(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    _write_failed_run(tmp_path)
    models = []

    def make(model=None):
        models.append(model)
        if len(models) == 1:
            return ScriptedProvider([LLMResponse(FINAL, [])])
        return ScriptedProvider([LLMResponse('{"verdict": "plausible", "reason": "not proven"}', [])])

    monkeypatch.setattr(cli, "_make_provider", make)
    cli.main(["diagnose", "--run", "run.json", "--agent", "--verify"])
    from runtriage.providers.groq import DEFAULT_MODEL, DEFAULT_VERIFY_MODEL
    assert models == [None, DEFAULT_VERIFY_MODEL] and DEFAULT_VERIFY_MODEL != DEFAULT_MODEL


# ---------- source connectors against a fake HTTP transport ----------

def test_jira_uses_the_jql_search_endpoint_and_follows_page_tokens():
    calls = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        issue = lambda key: {"id": key, "key": key, "fields": {
            "summary": "s", "updated": "2026-11-01T10:00:00.000+0000", "labels": ["data"],
            "description": {"type": "doc", "content": [{"type": "paragraph", "content": [
                {"type": "text", "text": "body"}]}]},
            "comment": {"comments": []}}}
        if "nextPageToken" not in request.url.params:
            return httpx.Response(200, json={"issues": [issue("DE-1")], "nextPageToken": "t2", "isLast": False})
        return httpx.Response(200, json={"issues": [issue("DE-2")], "isLast": True})

    src = JiraSource(domain="x.atlassian.net", email="a@b.c", api_token="t",
                     client=httpx.Client(transport=httpx.MockTransport(handler)))
    docs = list(src.fetch_all())
    assert [d.title for d in docs] == ["DE-1: s", "DE-2: s"]
    assert docs[0].text == "body" and docs[0].url == "https://x.atlassian.net/browse/DE-1"
    assert all(c.url.path == "/rest/api/3/search/jql" for c in calls)
    assert "updated >=" in calls[0].url.params["jql"]  # the endpoint rejects unbounded queries


def test_linear_only_filters_on_what_was_configured():
    bodies = []

    def handler(request: httpx.Request) -> httpx.Response:
        bodies.append(json.loads(request.content))
        return httpx.Response(200, json={"data": {"issues": {
            "pageInfo": {"hasNextPage": False, "endCursor": None},
            "nodes": [{"id": "i1", "identifier": "ENG-1", "title": "t", "description": "d",
                       "url": "https://linear.app/x/ENG-1", "updatedAt": "2026-11-01T10:00:00.000Z",
                       "labels": {"nodes": [{"name": "data"}]}, "assignee": None,
                       "comments": {"nodes": [{"body": "fixed by raising timeout", "user": None}]}}]}}})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    [doc] = list(LinearSource(api_key="k", team_id=None, client=client).fetch_all())
    assert doc.title == "ENG-1: t" and "fixed by raising timeout" in doc.text
    assert bodies[0]["variables"]["filter"] == {}

    list(LinearSource(api_key="k", team_id="team-1", client=client).fetch_all())
    assert bodies[1]["variables"]["filter"] == {"team": {"id": {"eq": "team-1"}}}


def test_notion_flattens_blocks_to_text():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/v1/search":
            return httpx.Response(200, json={"has_more": False, "results": [{
                "object": "page", "id": "p-1", "url": "https://notion.so/p1",
                "last_edited_time": "2026-11-01T10:00:00.000Z",
                "properties": {"Name": {"type": "title", "title": [{"plain_text": "Runbook"}]}}}]})
        return httpx.Response(200, json={"has_more": False, "results": [
            {"type": "heading_2", "heading_2": {"rich_text": [{"plain_text": "Payments"}]}},
            {"type": "paragraph", "paragraph": {"rich_text": [{"plain_text": "Restart the sync."}]}}]})

    src = NotionSource(api_key="k", database_id=None, client=httpx.Client(transport=httpx.MockTransport(handler)))
    [doc] = list(src.fetch_all())
    assert doc.title == "Runbook" and "Payments" in doc.text and "Restart the sync." in doc.text
