"""Jira issue tracker connector."""
from __future__ import annotations

import base64
import os
from datetime import datetime
from typing import Any, Iterator

import httpx

from ..retry import send
from .base import Document, Source, parse_time

DEFAULT_LOOKBACK_DAYS = 365


class JiraSource(Source):
    """Fetch issues and comments from Jira Cloud or Server."""

    def __init__(
        self,
        domain: str | None = None,
        email: str | None = None,
        api_token: str | None = None,
        project_key: str | None = None,
        client: httpx.Client | None = None,
    ):
        self.domain = domain or os.environ.get("JIRA_DOMAIN")  # e.g., "company.atlassian.net"
        self.email = email or os.environ.get("JIRA_EMAIL")
        self.api_token = api_token or os.environ.get("JIRA_API_TOKEN")
        self.project_key = project_key or os.environ.get("JIRA_PROJECT_KEY")

        if not all([self.domain, self.email, self.api_token]):
            raise ValueError("JIRA_DOMAIN, JIRA_EMAIL, and JIRA_API_TOKEN are required")

        self.base_url = f"https://{self.domain}/rest/api/3"
        self.client = client or httpx.Client(timeout=30.0)

    @property
    def source_type(self) -> str:
        return "jira"

    def _auth_header(self) -> str:
        credentials = base64.b64encode(f"{self.email}:{self.api_token}".encode()).decode()
        return f"Basic {credentials}"

    def _get(self, endpoint: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {
            "Authorization": self._auth_header(),
            "Accept": "application/json",
        }
        resp = send(self.client, "get", f"{self.base_url}{endpoint}", headers=headers, params=params)
        resp.raise_for_status()
        return resp.json()

    def _parse_adf(self, content: dict[str, Any] | None) -> str:
        """Parse Atlassian Document Format to plain text."""
        if not content:
            return ""

        def extract_text(node: dict[str, Any]) -> str:
            if node.get("type") == "text":
                return node.get("text", "")
            if "content" in node:
                return "".join(extract_text(child) for child in node["content"])
            return ""

        return extract_text(content)

    def fetch_all(self, since: datetime | None = None) -> Iterator[Document]:
        """Fetch all issues, optionally updated since a given date."""
        # /rest/api/3/search was removed; /search/jql pages by token and rejects
        # queries with no restriction, so fall back to a one-year window.
        clauses = []
        if self.project_key:
            clauses.append(f'project = "{self.project_key}"')
        if since:
            clauses.append(f"updated >= '{since.strftime('%Y-%m-%d')}'")
        if not clauses:
            clauses.append(f"updated >= -{DEFAULT_LOOKBACK_DAYS}d")
        jql = " AND ".join(clauses) + " ORDER BY updated DESC"

        token = None
        while True:
            params = {"jql": jql, "maxResults": 50, "fields": "summary,description,labels,assignee,updated,comment"}
            if token:
                params["nextPageToken"] = token
            data = self._get("/search/jql", params)

            for issue in data.get("issues", []):
                fields = issue["fields"]
                key = issue["key"]

                # Build text from description and comments
                text_parts = [self._parse_adf(fields.get("description"))]

                comments = fields.get("comment", {}).get("comments", [])
                for comment in comments:
                    author = comment.get("author", {}).get("displayName", "Unknown")
                    body = self._parse_adf(comment.get("body"))
                    text_parts.append(f"\n---\nComment by {author}:\n{body}")

                yield Document(
                    id=issue["id"],
                    title=f"{key}: {fields.get('summary', '')}",
                    text="\n".join(text_parts),
                    url=f"https://{self.domain}/browse/{key}",
                    source_type=self.source_type,
                    updated_at=parse_time(fields.get("updated")),
                    labels=[l["name"] if isinstance(l, dict) else l for l in fields.get("labels", [])],
                    author=fields.get("assignee", {}).get("displayName") if fields.get("assignee") else None,
                )

            token = data.get("nextPageToken")
            if data.get("isLast", True) or not token:
                break

    def fetch_one(self, doc_id: str) -> Document | None:
        """Fetch a single issue by ID or key."""
        try:
            issue = self._get(f"/issue/{doc_id}", {"fields": "summary,description,labels,assignee,updated,comment"})
            fields = issue["fields"]
            key = issue["key"]

            text_parts = [self._parse_adf(fields.get("description"))]
            comments = fields.get("comment", {}).get("comments", [])
            for comment in comments:
                author = comment.get("author", {}).get("displayName", "Unknown")
                body = self._parse_adf(comment.get("body"))
                text_parts.append(f"\n---\nComment by {author}:\n{body}")

            return Document(
                id=issue["id"],
                title=f"{key}: {fields.get('summary', '')}",
                text="\n".join(text_parts),
                url=f"https://{self.domain}/browse/{key}",
                source_type=self.source_type,
                updated_at=parse_time(fields.get("updated")),
                labels=[l["name"] if isinstance(l, dict) else l for l in fields.get("labels", [])],
                author=fields.get("assignee", {}).get("displayName") if fields.get("assignee") else None,
            )
        except Exception:
            return None
