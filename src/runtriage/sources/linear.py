"""Linear issue tracker connector."""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Iterator

import httpx

from ..retry import send
from .base import Document, Source, parse_time

LINEAR_API_URL = "https://api.linear.app/graphql"


class LinearSource(Source):
    """Fetch issues and comments from Linear."""

    def __init__(self, api_key: str | None = None, team_id: str | None = None,
                 client: httpx.Client | None = None):
        self.api_key = api_key or os.environ.get("LINEAR_API_KEY")
        if not self.api_key:
            raise ValueError("LINEAR_API_KEY environment variable is required")
        self.team_id = team_id or os.environ.get("LINEAR_TEAM_ID")
        self.client = client or httpx.Client(timeout=30.0)

    @property
    def source_type(self) -> str:
        return "linear"

    def _query(self, query: str, variables: dict[str, Any] | None = None) -> dict[str, Any]:
        headers = {
            "Authorization": self.api_key,
            "Content-Type": "application/json",
        }
        resp = send(
            self.client, "post", LINEAR_API_URL,
            headers=headers,
            json={"query": query, "variables": variables or {}},
        )
        resp.raise_for_status()
        data = resp.json()
        if "errors" in data:
            raise ValueError(f"Linear API error: {data['errors']}")
        return data["data"]

    def fetch_all(self, since: datetime | None = None) -> Iterator[Document]:
        """Fetch all issues, optionally updated since a given date."""
        query = """
        query($filter: IssueFilter, $after: String) {
            issues(first: 50, after: $after, filter: $filter, orderBy: updatedAt) {
                pageInfo { hasNextPage endCursor }
                nodes {
                    id identifier title description url
                    state { name }
                    labels { nodes { name } }
                    assignee { name }
                    updatedAt
                    comments { nodes { body user { name } } }
                }
            }
        }
        """
        # Only filter on what is configured: a null comparator is not "no filter".
        issue_filter: dict[str, Any] = {}
        if self.team_id:
            issue_filter["team"] = {"id": {"eq": self.team_id}}
        if since:
            issue_filter["updatedAt"] = {"gte": since.isoformat()}
        variables: dict[str, Any] = {"filter": issue_filter}

        cursor = None
        while True:
            variables["after"] = cursor
            data = self._query(query, variables)
            issues = data["issues"]

            for issue in issues["nodes"]:
                # Combine description and comments
                text_parts = [issue.get("description") or ""]
                for comment in issue.get("comments", {}).get("nodes", []):
                    author = (comment.get("user") or {}).get("name", "Unknown")
                    text_parts.append(f"\n---\nComment by {author}:\n{comment.get('body', '')}")

                yield Document(
                    id=issue["id"],
                    title=f"{issue['identifier']}: {issue['title']}",
                    text="\n".join(text_parts),
                    url=issue["url"],
                    source_type=self.source_type,
                    updated_at=parse_time(issue.get("updatedAt")),
                    labels=[l["name"] for l in issue.get("labels", {}).get("nodes", [])],
                    author=issue.get("assignee", {}).get("name") if issue.get("assignee") else None,
                )

            if not issues["pageInfo"]["hasNextPage"]:
                break
            cursor = issues["pageInfo"]["endCursor"]

    def fetch_one(self, doc_id: str) -> Document | None:
        """Fetch a single issue by ID."""
        query = """
        query($id: String!) {
            issue(id: $id) {
                id identifier title description url
                state { name }
                labels { nodes { name } }
                assignee { name }
                updatedAt
                comments { nodes { body user { name } } }
            }
        }
        """
        try:
            data = self._query(query, {"id": doc_id})
            issue = data.get("issue")
            if not issue:
                return None

            text_parts = [issue.get("description") or ""]
            for comment in issue.get("comments", {}).get("nodes", []):
                author = (comment.get("user") or {}).get("name", "Unknown")
                text_parts.append(f"\n---\nComment by {author}:\n{comment.get('body', '')}")

            return Document(
                id=issue["id"],
                title=f"{issue['identifier']}: {issue['title']}",
                text="\n".join(text_parts),
                url=issue["url"],
                source_type=self.source_type,
                updated_at=parse_time(issue.get("updatedAt")),
                labels=[l["name"] for l in issue.get("labels", {}).get("nodes", [])],
                author=issue.get("assignee", {}).get("name") if issue.get("assignee") else None,
            )
        except Exception:
            return None
