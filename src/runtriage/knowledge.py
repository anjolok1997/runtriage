"""Knowledge index for retrieval: model docs from the manifest plus team incident notes.

v0.1 uses BM25 keyword search (no dependencies, works offline, good at exact
table and column names). Adding embeddings for hybrid search is on the roadmap:
implement `EmbeddingIndex` with the same `search()` signature and combine scores.
"""
from __future__ import annotations

import math
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

TOKEN = re.compile(r"[a-z0-9_]+")


def tokenize(text: str) -> list[str]:
    tokens = TOKEN.findall(text.lower())
    # Also index the parts of snake_case names, so "customer" matches "stg_customers".
    parts = [p for t in tokens if "_" in t for p in t.split("_") if p]
    return tokens + parts


@dataclass
class Chunk:
    id: str
    kind: str  # "model_doc" or "incident"
    text: str
    source: str  # file path or manifest unique_id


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
        out.append(Chunk(id=path.stem, kind="incident", text=path.read_text(), source=str(path)))
    return out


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


def build_index(manifest: dict[str, Any] | None, incidents_dir: str | Path | None) -> BM25Index:
    chunks = chunks_from_manifest(manifest)
    if incidents_dir and Path(incidents_dir).exists():
        chunks += chunks_from_incidents(incidents_dir)
    return BM25Index(chunks)
