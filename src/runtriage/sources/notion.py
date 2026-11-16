"""Notion pages and databases connector."""
from __future__ import annotations

import os
from datetime import datetime
from typing import Any, Iterator

import httpx

from .base import Document, Source

NOTION_API_URL = "https://api.notion.com/v1"
NOTION_VERSION = "2022-06-28"


class NotionSource(Source):
    """Fetch pages from Notion workspaces."""

    def __init__(self, api_key: str | None = None, database_id: str | None = None):
        self.api_key = api_key or os.environ.get("NOTION_API_KEY")
        if not self.api_key:
            raise ValueError("NOTION_API_KEY environment variable is required")
        self.database_id = database_id or os.environ.get("NOTION_DATABASE_ID")
        self.client = httpx.Client(timeout=30.0)

    @property
    def source_type(self) -> str:
        return "notion"

    def _headers(self) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "Notion-Version": NOTION_VERSION,
            "Content-Type": "application/json",
        }

    def _get(self, endpoint: str) -> dict[str, Any]:
        resp = self.client.get(f"{NOTION_API_URL}{endpoint}", headers=self._headers())
        resp.raise_for_status()
        return resp.json()

    def _post(self, endpoint: str, json: dict[str, Any]) -> dict[str, Any]:
        resp = self.client.post(f"{NOTION_API_URL}{endpoint}", headers=self._headers(), json=json)
        resp.raise_for_status()
        return resp.json()

    def _extract_text(self, rich_text: list[dict[str, Any]]) -> str:
        """Extract plain text from Notion rich text array."""
        return "".join(item.get("plain_text", "") for item in rich_text)

    def _get_page_title(self, page: dict[str, Any]) -> str:
        """Extract page title from properties."""
        props = page.get("properties", {})
        for prop in props.values():
            if prop.get("type") == "title":
                return self._extract_text(prop.get("title", []))
        return "Untitled"

    def _get_block_text(self, block: dict[str, Any]) -> str:
        """Extract text from a Notion block."""
        block_type = block.get("type", "")
        block_data = block.get(block_type, {})

        if "rich_text" in block_data:
            text = self._extract_text(block_data["rich_text"])
            if block_type in ("heading_1", "heading_2", "heading_3"):
                return f"\n## {text}\n"
            elif block_type == "bulleted_list_item":
                return f"• {text}"
            elif block_type == "numbered_list_item":
                return f"- {text}"
            elif block_type == "to_do":
                checked = "x" if block_data.get("checked") else " "
                return f"[{checked}] {text}"
            elif block_type == "code":
                lang = block_data.get("language", "")
                return f"\n```{lang}\n{text}\n```\n"
            return text
        elif block_type == "divider":
            return "\n---\n"
        return ""

    def _get_page_content(self, page_id: str) -> str:
        """Fetch all blocks from a page and convert to text."""
        blocks = []
        cursor = None

        while True:
            endpoint = f"/blocks/{page_id}/children"
            if cursor:
                endpoint += f"?start_cursor={cursor}"

            data = self._get(endpoint)

            for block in data.get("results", []):
                text = self._get_block_text(block)
                if text:
                    blocks.append(text)

            if not data.get("has_more"):
                break
            cursor = data.get("next_cursor")

        return "\n".join(blocks)

    def fetch_all(self, since: datetime | None = None) -> Iterator[Document]:
        """Fetch all pages, either from a database or by searching."""
        if self.database_id:
            yield from self._fetch_from_database(since)
        else:
            yield from self._fetch_by_search(since)

    def _fetch_from_database(self, since: datetime | None = None) -> Iterator[Document]:
        """Fetch pages from a specific database."""
        cursor = None
        filter_obj: dict[str, Any] = {}

        if since:
            filter_obj = {
                "timestamp": "last_edited_time",
                "last_edited_time": {"on_or_after": since.isoformat()},
            }

        while True:
            body: dict[str, Any] = {"page_size": 100}
            if cursor:
                body["start_cursor"] = cursor
            if filter_obj:
                body["filter"] = filter_obj

            data = self._post(f"/databases/{self.database_id}/query", body)

            for page in data.get("results", []):
                yield self._page_to_document(page)

            if not data.get("has_more"):
                break
            cursor = data.get("next_cursor")

    def _fetch_by_search(self, since: datetime | None = None) -> Iterator[Document]:
        """Search for all pages the integration has access to."""
        cursor = None

        while True:
            body: dict[str, Any] = {"filter": {"property": "object", "value": "page"}, "page_size": 100}
            if cursor:
                body["start_cursor"] = cursor

            data = self._post("/search", body)

            for page in data.get("results", []):
                if page.get("object") != "page":
                    continue

                # Filter by date if specified
                if since:
                    edited = page.get("last_edited_time", "")
                    if edited:
                        edited_dt = datetime.fromisoformat(edited.replace("Z", "+00:00"))
                        if edited_dt < since:
                            continue

                yield self._page_to_document(page)

            if not data.get("has_more"):
                break
            cursor = data.get("next_cursor")

    def _page_to_document(self, page: dict[str, Any]) -> Document:
        """Convert a Notion page to a Document."""
        page_id = page["id"]
        title = self._get_page_title(page)
        content = self._get_page_content(page_id)

        edited = page.get("last_edited_time")
        updated_at = datetime.fromisoformat(edited.replace("Z", "+00:00")) if edited else None

        return Document(
            id=page_id,
            title=title,
            text=content,
            url=page.get("url", f"https://notion.so/{page_id.replace('-', '')}"),
            source_type=self.source_type,
            updated_at=updated_at,
            labels=None,
            author=None,
        )

    def fetch_one(self, doc_id: str) -> Document | None:
        """Fetch a single page by ID."""
        try:
            page = self._get(f"/pages/{doc_id}")
            return self._page_to_document(page)
        except Exception:
            return None
