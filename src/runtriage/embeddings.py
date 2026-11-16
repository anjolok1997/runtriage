"""Embedding index for semantic search, complementing BM25 for hybrid retrieval.

Uses sentence-transformers locally (no API calls, works offline).
Falls back gracefully if torch/transformers not installed.
"""
from __future__ import annotations

import hashlib
import json
import pickle
from pathlib import Path
from typing import TYPE_CHECKING

from .knowledge import Chunk

if TYPE_CHECKING:
    import numpy as np

EMBEDDING_MODEL = "all-MiniLM-L6-v2"  # fast, ~80MB, good for code/technical text
CACHE_VERSION = 1


class EmbeddingIndex:
    """Semantic search index using sentence embeddings."""

    def __init__(self, chunks: list[Chunk], cache_dir: Path | None = None):
        self.chunks = chunks
        self.cache_dir = cache_dir
        self._model = None
        self._embeddings: "np.ndarray | None" = None
        self._available = self._check_availability()

        if self._available and chunks:
            self._load_or_build()

    def _check_availability(self) -> bool:
        """Check if sentence-transformers is available."""
        try:
            from sentence_transformers import SentenceTransformer  # noqa: F401
            return True
        except ImportError:
            return False

    @property
    def available(self) -> bool:
        """True if embeddings can be used."""
        return self._available and self._embeddings is not None

    def _get_cache_key(self) -> str:
        """Generate a cache key based on chunk content."""
        content = "".join(c.text for c in self.chunks)
        return hashlib.sha256(content.encode()).hexdigest()[:16]

    def _cache_path(self) -> Path | None:
        if not self.cache_dir:
            return None
        return self.cache_dir / f"embeddings_{EMBEDDING_MODEL.replace('/', '_')}_{self._get_cache_key()}.pkl"

    def _load_or_build(self) -> None:
        """Load embeddings from cache or build them."""
        cache_path = self._cache_path()

        # Try to load from cache
        if cache_path and cache_path.exists():
            try:
                with open(cache_path, "rb") as f:
                    data = pickle.load(f)
                    if data.get("version") == CACHE_VERSION and len(data["embeddings"]) == len(self.chunks):
                        self._embeddings = data["embeddings"]
                        return
            except Exception:
                pass

        # Build embeddings
        self._build_embeddings()

        # Save to cache
        if cache_path and self._embeddings is not None:
            cache_path.parent.mkdir(parents=True, exist_ok=True)
            with open(cache_path, "wb") as f:
                pickle.dump({"version": CACHE_VERSION, "embeddings": self._embeddings}, f)

    def _build_embeddings(self) -> None:
        """Build embeddings for all chunks."""
        if not self._available:
            return

        from sentence_transformers import SentenceTransformer
        import numpy as np

        self._model = SentenceTransformer(EMBEDDING_MODEL)
        texts = [c.text for c in self.chunks]
        self._embeddings = self._model.encode(texts, normalize_embeddings=True, show_progress_bar=False)

    def search(self, query: str, k: int = 3, kind: str | None = None, min_score: float = 0.3) -> list[tuple[Chunk, float]]:
        """Search for similar chunks using cosine similarity."""
        if not self.available or self._embeddings is None:
            return []

        import numpy as np

        if self._model is None:
            from sentence_transformers import SentenceTransformer
            self._model = SentenceTransformer(EMBEDDING_MODEL)

        query_embedding = self._model.encode([query], normalize_embeddings=True)[0]
        similarities = np.dot(self._embeddings, query_embedding)

        # Filter by kind if specified
        indices = list(range(len(self.chunks)))
        if kind:
            indices = [i for i in indices if self.chunks[i].kind == kind]

        # Sort by similarity and filter by threshold
        scored = [(i, similarities[i]) for i in indices if similarities[i] >= min_score]
        scored.sort(key=lambda x: x[1], reverse=True)

        return [(self.chunks[i], float(score)) for i, score in scored[:k]]


class HybridIndex:
    """Combines BM25 (exact matches) and embeddings (semantic matches)."""

    def __init__(self, bm25_index, embedding_index: EmbeddingIndex | None, bm25_weight: float = 0.5):
        self.bm25 = bm25_index
        self.embedding = embedding_index
        self.bm25_weight = bm25_weight

    def search(self, query: str, k: int = 5, kind: str | None = None, min_score: float = 0.3) -> list[tuple[Chunk, float]]:
        """Hybrid search: combine BM25 and embedding scores."""
        # Get BM25 results
        bm25_results = self.bm25.search(query, k=k * 2, kind=kind, min_score=0.1)
        bm25_scores = {c.id: score for c, score in bm25_results}

        # Get embedding results if available
        emb_scores: dict[str, float] = {}
        if self.embedding and self.embedding.available:
            emb_results = self.embedding.search(query, k=k * 2, kind=kind, min_score=0.1)
            emb_scores = {c.id: score for c, score in emb_results}

        # Normalize scores to [0, 1]
        def normalize(scores: dict[str, float]) -> dict[str, float]:
            if not scores:
                return {}
            max_score = max(scores.values())
            min_score = min(scores.values())
            if max_score == min_score:
                return {k: 1.0 for k in scores}
            return {k: (v - min_score) / (max_score - min_score) for k, v in scores.items()}

        bm25_norm = normalize(bm25_scores)
        emb_norm = normalize(emb_scores)

        # Combine scores
        all_ids = set(bm25_norm.keys()) | set(emb_norm.keys())
        combined: dict[str, float] = {}

        for chunk_id in all_ids:
            bm25_s = bm25_norm.get(chunk_id, 0)
            emb_s = emb_norm.get(chunk_id, 0)

            if emb_scores:
                # Weighted combination
                combined[chunk_id] = self.bm25_weight * bm25_s + (1 - self.bm25_weight) * emb_s
            else:
                # BM25 only
                combined[chunk_id] = bm25_s

        # Build result list
        chunk_map = {c.id: c for c in self.bm25.chunks}
        results = [(chunk_map[cid], score) for cid, score in combined.items() if score >= min_score]
        results.sort(key=lambda x: x[1], reverse=True)

        return results[:k]


def build_hybrid_index(
    chunks: list[Chunk],
    cache_dir: Path | None = None,
    use_embeddings: bool = True,
) -> HybridIndex:
    """Build a hybrid index from chunks."""
    from .knowledge import BM25Index

    bm25 = BM25Index(chunks)

    embedding_index = None
    if use_embeddings:
        try:
            embedding_index = EmbeddingIndex(chunks, cache_dir)
        except Exception:
            pass

    return HybridIndex(bm25, embedding_index)
