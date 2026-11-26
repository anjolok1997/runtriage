"""GitHub connector: merged pull requests as retrievable context ("renamed in #128")."""
from __future__ import annotations

from datetime import datetime, timezone

import httpx
import pytest

from runtriage.sources.github import GitHubSource
from runtriage.tools import TOOL_SCHEMAS

NOW = datetime(2026, 11, 26, tzinfo=timezone.utc)


def _pr(number, merged_at, updated_at=None, body="Rename for the v2 vendor API."):
    return {"number": number, "title": f"PR {number}", "body": body, "merged_at": merged_at,
            "updated_at": updated_at or merged_at or "2026-11-20T00:00:00Z",
            "html_url": f"https://github.com/acme/data/pull/{number}",
            "labels": [{"name": "dbt"}], "user": {"login": "dev"}}


def _github(calls, pages):
    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        path = request.url.path
        if path.endswith("/files"):
            return httpx.Response(200, json=[{"filename": "models/stg_orders.sql", "status": "modified"},
                                             {"filename": "models/schema.yml", "status": "modified"}])
        if path.endswith("/pulls"):
            page = int(request.url.params.get("page", "1"))
            headers = {}
            if page < len(pages):
                headers["Link"] = (f'<https://api.github.com/repos/acme/data/pulls?state=closed&page={page + 1}>; '
                                   f'rel="next"')
            return httpx.Response(200, json=pages[page - 1], headers=headers)
        return httpx.Response(404)
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_merged_prs_become_documents_with_changed_files():
    calls: list = []
    pages = [[_pr(128, "2026-11-12T09:00:00Z"), _pr(127, None)],  # 127 was closed without merging
             [_pr(120, "2026-11-01T09:00:00Z")]]
    src = GitHubSource(repo="acme/data", token="ghp_x", client=_github(calls, pages))
    docs = list(src.fetch_all(since=datetime(2026, 10, 1, tzinfo=timezone.utc)))

    assert [d.id for d in docs] == ["acme/data#128", "acme/data#120"]
    d = docs[0]
    assert d.title == "#128: PR 128" and d.url == "https://github.com/acme/data/pull/128"
    assert "Rename for the v2 vendor API." in d.text and "models/stg_orders.sql" in d.text
    assert d.labels == ["dbt"] and d.author == "dev" and d.source_type == "github"
    assert calls[0].headers["authorization"] == "Bearer ghp_x"
    assert calls[0].url.params["state"] == "closed" and calls[0].url.params["sort"] == "updated"


def test_paging_stops_at_prs_older_than_since():
    calls: list = []
    pages = [[_pr(128, "2026-11-12T09:00:00Z"), _pr(90, "2026-06-01T09:00:00Z", updated_at="2026-06-01T09:00:00Z")],
             [_pr(80, "2026-05-01T09:00:00Z")]]
    src = GitHubSource(repo="acme/data", token="t", client=_github(calls, pages))
    docs = list(src.fetch_all(since=datetime(2026, 9, 1, tzinfo=timezone.utc)))
    assert [d.id for d in docs] == ["acme/data#128"]
    assert not any(c.url.params.get("page") == "2" for c in calls)  # sorted by update: no need to read on


def test_the_number_of_prs_is_capped():
    calls: list = []
    pages = [[_pr(n, "2026-11-12T09:00:00Z") for n in range(200, 190, -1)]]
    src = GitHubSource(repo="acme/data", token="t", max_prs=3, client=_github(calls, pages))
    assert len(list(src.fetch_all(since=datetime(2026, 10, 1, tzinfo=timezone.utc)))) == 3
    assert sum(c.url.path.endswith("/files") for c in calls) == 3


def test_repo_is_required_and_must_be_owner_slash_name(monkeypatch):
    monkeypatch.delenv("GITHUB_REPO", raising=False)
    with pytest.raises(ValueError, match="GITHUB_REPO"):
        GitHubSource(token="t")
    with pytest.raises(ValueError, match="owner/name"):
        GitHubSource(repo="just-a-name", token="t")


def test_the_agent_can_filter_search_to_github():
    [schema] = [t for t in TOOL_SCHEMAS if t["name"] == "search_knowledge"]
    assert "github" in schema["parameters"]["properties"]["kind"]["enum"]
    from runtriage.mcp_server import KINDS

    assert "github" in KINDS
