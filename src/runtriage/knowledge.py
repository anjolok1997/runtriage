"""Knowledge index for retrieval: model docs from the manifest plus team incident notes.

BM25 keyword search has no extra dependencies, works offline, and is good at exact
table and column names. Semantic search is optional and lives in `embeddings.py`:
`EmbeddingIndex` uses the same `search()` signature, and `HybridIndex` combines
the two by reciprocal rank fusion.
"""
from __future__ import annotations

import json
import math
import re
import sys
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol

from .state import atomic_write_text, read_json

TOKEN = re.compile(r"[a-z0-9_]+")


def tokenize(text: str) -> list[str]:
    tokens = TOKEN.findall(text.lower())
    # Also index the parts of snake_case names, so "customer" matches "stg_customers".
    parts = [p for t in tokens if "_" in t for p in t.split("_") if p]
    return tokens + parts


@dataclass
class Chunk:
    id: str
    kind: str  # "model_doc", "incident", or an external source: "linear", "jira", "notion", "github"
    text: str
    source: str  # file path, manifest unique_id, or URL


def chunks_from_manifest(manifest: dict[str, Any] | None) -> list[Chunk]:
    """One chunk per model: its description plus column descriptions."""
    out = []
    for uid, node in (manifest or {}).get("nodes", {}).items():
        if node.get("resource_type") not in ("model", "seed", "snapshot"):
            continue
        cols = "\n".join(f"- {c}: {v.get('description', '')}" for c, v in node.get("columns", {}).items())
        deps = ", ".join(d.split(".")[-1] for d in node.get("depends_on", {}).get("nodes", []))
        text = f"{node['name']}: {node.get('description', '')}\nDepends on: {deps}\nColumns:\n{cols}"
        out.append(Chunk(id=uid, kind="model_doc", text=text, source=node.get("original_file_path", uid)))
    return out


def chunks_from_incidents(folder: str | Path) -> list[Chunk]:
    """One chunk per incident note (markdown files)."""
    out = []
    for path in sorted(Path(folder).glob("*.md")):
        out.append(Chunk(id=path.stem, kind="incident", text=path.read_text(errors="replace"), source=str(path)))
    return out


class SearchIndex(Protocol):
    """What the search tool needs: BM25Index and HybridIndex both provide it."""

    def search(self, query: str, k: int = 3, kind: str | None = None) -> list[tuple[Chunk, float]]: ...


class BM25Index:
    def __init__(self, chunks: list[Chunk], k1: float = 1.5, b: float = 0.75):
        self.chunks = chunks
        self.k1, self.b = k1, b
        self.docs = [Counter(tokenize(c.text)) for c in chunks]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg_len = (sum(self.lengths) / len(self.lengths)) if chunks else 0.0
        df: Counter[str] = Counter()
        for d in self.docs:
            df.update(d.keys())
        n = len(chunks)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int = 3, kind: str | None = None, min_score: float = 0.5) -> list[tuple[Chunk, float]]:
        """Return up to k chunks above min_score. An empty list means 'nothing relevant found'."""
        q = tokenize(query)
        scored = []
        for chunk, doc, length in zip(self.chunks, self.docs, self.lengths):
            if kind and chunk.kind != kind:
                continue
            s = 0.0
            for t in q:
                if t in doc:
                    tf = doc[t]
                    s += self.idf[t] * tf * (self.k1 + 1) / (tf + self.k1 * (1 - self.b + self.b * length / self.avg_len))
            if s >= min_score:
                scored.append((chunk, s))
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:k]


def save_chunks(chunks: list[Chunk], path: str | Path) -> None:
    """Write the index `runtriage index` builds, for `runtriage diagnose` to read later."""
    atomic_write_text(path, json.dumps({"version": 1, "chunks": [asdict(c) for c in chunks]}, indent=2))


def load_chunks(path: str | Path) -> list[Chunk]:
    """Read a saved index. A missing file means no external sources were indexed."""
    data = read_json(path, {})
    try:
        return [Chunk(**c) for c in data.get("chunks", [])]
    except TypeError as e:  # entries that do not match the Chunk fields
        print(f"warning: {path} has unusable entries ({e}); ignoring the saved index.", file=sys.stderr)
        return []


def gather_chunks(manifest: dict[str, Any] | None, incidents_dir: str | Path | None,
                  extra: list[Chunk] | None = None) -> list[Chunk]:
    """Model docs, local incident notes and saved external chunks, without duplicates."""
    chunks = chunks_from_manifest(manifest)
    if incidents_dir and Path(incidents_dir).exists():
        chunks += chunks_from_incidents(incidents_dir)
    seen: set[tuple[str, str]] = set()
    unique = []
    for c in chunks + (extra or []):
        if (c.kind, c.id) not in seen:
            seen.add((c.kind, c.id))
            unique.append(c)
    return unique


def build_index(manifest: dict[str, Any] | None, incidents_dir: str | Path | None,
                extra: list[Chunk] | None = None) -> BM25Index:
    return BM25Index(gather_chunks(manifest, incidents_dir, extra))
