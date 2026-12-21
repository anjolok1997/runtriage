"""GitHub connector: merged pull requests, so the agent can find "this column was renamed in #128".

The agent can already read the local git log (`git_changes`); pull requests add the why:
the description, the labels, and which files changed. Uses the REST API with
GITHUB_TOKEN and GITHUB_REPO ("owner/name"). Tested against recorded responses only.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Iterator

import httpx

from ..retry import send
from .base import Document, Source, parse_time

API = "https://api.github.com"
DEFAULT_DAYS = 90
DEFAULT_MAX_PRS = 100
NEXT_LINK = re.compile(r'<([^>]+)>;\s*rel="next"')
REPO = re.compile(r"^[\w.-]+/[\w.-]+\Z")


class GitHubSource(Source):
    def __init__(self, repo: str | None = None, token: str | None = None, max_prs: int | None = None,
                 client: httpx.Client | None = None):
        self.repo = repo or os.environ.get("GITHUB_REPO")
        if not self.repo:
            raise ValueError("GITHUB_REPO environment variable is required (owner/name)")
        if not REPO.match(self.repo):
            raise ValueError(f"GITHUB_REPO must be owner/name, got {self.repo!r}")
        self.token = token or os.environ.get("GITHUB_TOKEN")
        self.max_prs = max_prs or int(os.environ.get("GITHUB_MAX_PRS", DEFAULT_MAX_PRS))
        self.client = client or httpx.Client(timeout=30.0)

    @property
    def source_type(self) -> str:
        return "github"

    def _get(self, url: str, params: dict[str, Any] | None = None) -> httpx.Response:
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2022-11-28"}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        resp = send(self.client, "get", url, params=params, headers=headers)
        resp.raise_for_status()
        return resp

    def _document(self, pr: dict[str, Any]) -> Document:
        files = self._get(f"{API}/repos/{self.repo}/pulls/{pr['number']}/files", {"per_page": 100}).json()
        changed = [f"{f.get('status', 'changed')} {f['filename']}" for f in files]
        text = "\n".join(filter(None, [(pr.get("body") or "").strip(),
                                       "Files changed:\n" + "\n".join(changed) if changed else ""]))
        return Document(
            id=f"{self.repo}#{pr['number']}", title=f"#{pr['number']}: {pr.get('title', '')}", text=text,
            url=pr.get("html_url", ""), source_type=self.source_type,
            updated_at=parse_time(pr.get("merged_at")),
            labels=[label["name"] for label in pr.get("labels") or []] or None,
            author=(pr.get("user") or {}).get("login"),
        )

    def fetch_all(self, since: datetime | None = None) -> Iterator[Document]:
        """Merged PRs updated since `since` (default: the last 90 days), newest first."""
        since = since or datetime.now(timezone.utc) - timedelta(days=DEFAULT_DAYS)
        url: str | None = f"{API}/repos/{self.repo}/pulls"
        params: dict[str, Any] | None = {"state": "closed", "sort": "updated", "direction": "desc", "per_page": 50}
        yielded = 0
        while url:
            resp = self._get(url, params)
            for pr in resp.json():
                updated = parse_time(pr.get("updated_at"))
                if updated and updated < since:
                    return  # sorted by update time: everything after this is older
                merged = parse_time(pr.get("merged_at"))
                if not merged or merged < since:
                    continue
                yield self._document(pr)
                yielded += 1
                if yielded >= self.max_prs:
                    return
            match = NEXT_LINK.search(resp.headers.get("Link", ""))
            url, params = (match.group(1), None) if match else (None, None)

    def fetch_one(self, doc_id: str) -> Document | None:
        number = doc_id.rsplit("#", 1)[-1]
        try:
            return self._document(self._get(f"{API}/repos/{self.repo}/pulls/{number}").json())
        except httpx.HTTPStatusError:
            return None
