"""External source connectors for RAG: Linear, Jira, Notion, and more."""
from .base import Document, Source
from .linear import LinearSource
from .jira import JiraSource
from .notion import NotionSource
from .github import GitHubSource

__all__ = ["Document", "Source", "LinearSource", "JiraSource", "NotionSource", "GitHubSource"]
