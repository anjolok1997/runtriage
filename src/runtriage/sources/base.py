"""Base classes for external source connectors."""
from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from typing import Iterator


@dataclass
class Document:
    """A document from an external source, ready for chunking and indexing."""
    id: str
    title: str
    text: str
    url: str
    source_type: str  # "linear", "jira", "notion", "github", etc.
    updated_at: datetime | None = None
    labels: list[str] | None = None  # tags, labels, or categories
    author: str | None = None

    def to_chunk_text(self) -> str:
        """Format for indexing: title + text, with metadata prefix."""
        meta = f"[{self.source_type}] {self.title}"
        if self.labels:
            meta += f" ({', '.join(self.labels)})"
        return f"{meta}\n{self.text}"


class Source(ABC):
    """Base class for external source connectors."""

    @property
    @abstractmethod
    def source_type(self) -> str:
        """Return the source type identifier (e.g., 'linear', 'jira')."""
        ...

    @abstractmethod
    def fetch_all(self, since: datetime | None = None) -> Iterator[Document]:
        """Fetch all documents, optionally since a given date."""
        ...

    @abstractmethod
    def fetch_one(self, doc_id: str) -> Document | None:
        """Fetch a single document by ID (for live lookup)."""
        ...

    def test_connection(self) -> bool:
        """Test if the connection is working. Override for custom checks."""
        try:
            next(iter(self.fetch_all()), None)
            return True
        except Exception:
            return False
