"""Embedding index for semantic search, complementing BM25 for hybrid retrieval.

Uses sentence-transformers locally (no API calls). It is optional: without the
package, `EmbeddingIndex.available` is False and HybridIndex ranks with BM25 alone.
"""
from __future__ import annotations

import hashlib
from pathlib import Path
from typing import Any

from .knowledge import BM25Index, Chunk

EMBEDDING_MODEL = "all-MiniLM-L6-v2"
RRF_K = 60  # the usual constant for reciprocal rank fusion


class EmbeddingIndex:
    """Cosine-similarity search over sentence embeddings, cached on disk per corpus."""

    def __init__(self, chunks: list[Chunk], cache_dir: Path | None = None):
        self.chunks = chunks
        self.cache_dir = cache_dir
        self._model: Any = None
        self._embeddings: Any = None
        try:
            import sentence_transformers  # noqa: F401
            self._installed = True
        except ImportError:
            self._installed = False
        if self._installed and chunks:
            self._load_or_build()

    @property
    def available(self) -> bool:
        return self._embeddings is not None

    def _cache_path(self) -> Path | None:
        if not self.cache_dir:
            return None
        digest = hashlib.sha256("\x00".join(c.text for c in self.chunks).encode()).hexdigest()[:16]
        return self.cache_dir / f"{EMBEDDING_MODEL}_{digest}.npy"

    def _encoder(self) -> Any:
        if self._model is None:
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(EMBEDDING_MODEL)
        return self._model

    def _load_or_build(self) -> None:
        import numpy as np

        cache_path = self._cache_path()
        if cache_path and cache_path.exists():
            cached = np.load(cache_path, allow_pickle=False)
            if len(cached) == len(self.chunks):
                self._embeddings = cached
                return
        self._embeddings = self._encoder().encode(
            [c.text for c in self.chunks], normalize_embeddings=True, show_progress_bar=False)
        if cache_path:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            np.save(cache_path, self._embeddings, allow_pickle=False)

    def search(self, query: str, k: int = 3, kind: str | None = None, min_score: float = 0.3) -> list[tuple[Chunk, float]]:
        if not self.available:
            return []
        import numpy as np

        similarities = np.dot(self._embeddings, self._encoder().encode([query], normalize_embeddings=True)[0])
        scored = [(c, float(s)) for c, s in zip(self.chunks, similarities)
                  if s >= min_score and (not kind or c.kind == kind)]
        scored.sort(key=lambda x: x[1], reverse=True)
        return scored[:k]


class HybridIndex:
    """BM25 for exact names plus embeddings for paraphrases, fused by rank.

    Each ranker applies its own relevance threshold first, so a query with no
    relevant document still returns nothing. Reciprocal rank fusion then merges
    the two lists without comparing scores that are on different scales.
    """

    def __init__(self, bm25: BM25Index, embedding: Any | None = None):
        self.bm25 = bm25
        self.embedding = embedding
        self.chunks = bm25.chunks

    def search(self, query: str, k: int = 3, kind: str | None = None) -> list[tuple[Chunk, float]]:
        rankings = [self.bm25.search(query, k=k * 2, kind=kind)]
        if self.embedding is not None and self.embedding.available:
            rankings.append(self.embedding.search(query, k=k * 2, kind=kind))
        fused: dict[str, float] = {}
        by_id: dict[str, Chunk] = {}
        for ranking in rankings:
            for rank, (chunk, _) in enumerate(ranking):
                key = f"{chunk.kind}:{chunk.id}"
                by_id[key] = chunk
                fused[key] = fused.get(key, 0.0) + 1.0 / (RRF_K + rank + 1)
        ordered = sorted(fused.items(), key=lambda x: x[1], reverse=True)
        return [(by_id[key], score) for key, score in ordered[:k]]
