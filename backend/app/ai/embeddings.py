"""Optional local embeddings for hybrid clause matching.

`fastembed` is an optional dependency: without it, or on any provider error,
analysis keeps working with the lexical channel and reports the reason in trace.
"""
from __future__ import annotations

import hashlib
import math
import sqlite3
import struct
import time
from contextlib import closing
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from collections import OrderedDict

from app.ai import diagnostics
from typing import Callable, Sequence

from app.core.config import settings

EMBEDDING_DIM = 384
_CACHE_LIMIT = 2048
_DISK_CACHE_LIMIT = 50_000


class PersistentVectors:
    """Private, bounded cache of exact float64 vectors, keyed by model and text hash."""

    def __init__(self, directory: Path, namespace: str, dim: int):
        self.path = directory / "vectors.sqlite3"
        self.namespace = namespace
        self.dim = dim
        directory.mkdir(parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("CREATE TABLE IF NOT EXISTS vectors (key TEXT PRIMARY KEY, "
                       "value BLOB NOT NULL, used INTEGER NOT NULL)")

    def key(self, text):
        return hashlib.sha256((self.namespace + "\\0" + text).encode("utf-8")).hexdigest()

    def get_many(self, texts):
        keys = {self.key(t): t for t in texts}
        result = {}
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            for offset in range(0, len(keys), 500):
                batch = list(keys)[offset:offset+500]
                marks = ','.join('?' for _ in batch)
                for key, blob in db.execute(f"SELECT key, value FROM vectors WHERE key IN ({marks})", batch):
                    if len(blob) == self.dim * 8:
                        vector = list(struct.unpack(f'<{self.dim}d', blob))
                        if all(math.isfinite(v) for v in vector):
                            result[keys[key]] = vector
        return result

    def put_many(self, vectors):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.executemany("INSERT OR REPLACE INTO vectors VALUES (?, ?, ?)",
                           [(self.key(text), struct.pack(f'<{self.dim}d', *value), time.time_ns())
                            for text, value in vectors.items()])
            db.execute("DELETE FROM vectors WHERE key IN (SELECT key FROM vectors ORDER BY used DESC LIMIT -1 OFFSET ?)",
                       (_DISK_CACHE_LIMIT,))



class EmbeddingError(RuntimeError):
    pass


class EmbeddingService:
    def __init__(
        self,
        *,
        enabled: bool | None = None,
        model: str | None = None,
        batch_size: int | None = None,
        provider: Callable[[list[str]], Sequence[Sequence[float]]] | None = None,
        cache_dir: Path | None = None,
    ) -> None:
        self._model_name = model or settings.embedding_model
        self._batch_size = batch_size or settings.embedding_batch_size
        self._provider = provider
        self._embedder = None
        self._cache: OrderedDict[str, list[float]] = OrderedDict()
        self.model_id = f"fastembed:{self._model_name}"
        self.dim = EMBEDDING_DIM
        self.reason: str | None = None
        self._disk = None
        self._cache_dir = cache_dir if cache_dir is not None else (settings.embedding_cache_dir if provider is None else None)

        if provider is not None:
            self.enabled = enabled is not False
        elif enabled is not None:
            self.enabled = enabled
        else:
            self.enabled = settings.embedding_enabled
            if self.enabled and settings.database_url.startswith("sqlite"):
                self.enabled = False
                self.reason = "SQLite: embeddings are only enabled for PostgreSQL"

        if not self.enabled and self.reason is None:
            self.reason = "EMBEDDING_ENABLED=false"
        if self.enabled and self._cache_dir is not None:
            try:
                try:
                    release = version('fastembed') if provider is None else 'test-provider'
                except PackageNotFoundError:
                    release = 'unavailable'
                namespace = f'v1:{self.model_id}:{release}:{self.dim}'
                self._disk = PersistentVectors(Path(self._cache_dir), namespace, self.dim)
            except (OSError, sqlite3.Error) as exc:
                diagnostics.record('embedding.cache_unavailable', error_type=type(exc).__name__)

    def status(self) -> dict:
        return {
            "enabled": self.enabled,
            "model": self.model_id,
            "dim": self.dim,
            "reason": self.reason,
        }

    def embed_documents(self, texts: list[str]) -> list[list[float]]:
        if not self.enabled or not texts:
            return []
        prefixed = [self._with_prefix(text, "passage") for text in texts]
        return self._embed(prefixed)

    def embed_query(self, text: str) -> list[float] | None:
        if not self.enabled or not text.strip():
            return None
        vectors = self._embed([self._with_prefix(text, "query")])
        return vectors[0] if vectors else None

    def _with_prefix(self, text: str, kind: str) -> str:
        if "e5" in self._model_name.casefold():
            return f"{kind}: {text}"
        return text

    def _embed(self, texts: list[str]) -> list[list[float]]:
        started = time.monotonic()
        diagnostics.record(
            "embedding.begin", count=len(texts), chars=sum(len(text) for text in texts),
            model=self.model_id, enabled=self.enabled,
        )
        result: list[list[float] | None] = [None] * len(texts)
        missing: list[tuple[int, str]] = []
        for index, text in enumerate(texts):
            cached = self._cache.get(text)
            if cached is None:
                missing.append((index, text))
            else:
                self._cache.move_to_end(text)
                result[index] = cached

        disk_hits = {}
        if self._disk is not None and missing:
            try:
                disk_hits = self._disk.get_many([text for _, text in missing])
            except (OSError, sqlite3.Error) as exc:
                diagnostics.record('embedding.cache_read_failed', error_type=type(exc).__name__)
        remaining = []
        for index, text in missing:
            if text in disk_hits:
                result[index] = self._cache[text] = disk_hits[text]
            else:
                remaining.append((index, text))
        missing = remaining
        # Identical input strings can occur in different table rows. Compute
        # them once, then fill all original positions without changing order.
        positions = {}
        for index, text in missing:
            positions.setdefault(text, []).append(index)
        unique = list(positions)
        try:
            for start in range(0, len(unique), self._batch_size):
                batch = unique[start:start + self._batch_size]
                vectors = self._call_provider(batch)
                stored = {}
                if len(vectors) != len(batch):
                    raise EmbeddingError("Embedding provider returned a wrong batch size")
                for text, vector in zip(batch, vectors):
                    values = [float(value) for value in vector]
                    if len(values) != self.dim:
                        raise EmbeddingError(
                            f"Expected {self.dim}-dimensional vectors, got {len(values)}"
                        )
                    if not all(math.isfinite(value) for value in values):
                        raise EmbeddingError("Embedding contains non-finite values")
                    self._cache[text] = values
                    self._cache.move_to_end(text)
                    for index in positions[text]:
                        result[index] = values
                    stored[text] = values
                if self._disk is not None and stored:
                    try:
                        self._disk.put_many(stored)
                    except (OSError, sqlite3.Error) as exc:
                        diagnostics.record('embedding.cache_write_failed', error_type=type(exc).__name__)
        except Exception as exc:  # optional channel must never break the analysis
            diagnostics.record(
                "embedding.disabled", error_type=type(exc).__name__,
                model=self.model_id,
                elapsed_ms=round((time.monotonic() - started) * 1000),
            )
            self.enabled = False
            self.reason = str(exc) or exc.__class__.__name__
            return []

        while len(self._cache) > _CACHE_LIMIT:
            self._cache.popitem(last=False)
        vectors = [vector for vector in result if vector is not None]
        diagnostics.record(
            "embedding.finished", count=len(vectors), cache_misses=len(unique),
            disk_cache_hits=len(disk_hits), provider_inputs=len(unique),
            elapsed_ms=round((time.monotonic() - started) * 1000),
        )
        return vectors

    def _call_provider(self, texts: list[str]) -> list[Sequence[float]]:
        if self._provider is not None:
            return list(self._provider(texts))
        if self._embedder is None:
            try:
                from fastembed import TextEmbedding
            except ImportError as exc:
                raise EmbeddingError(
                    "fastembed is not installed; lexical matching is used"
                ) from exc
            kwargs = {}
            if self._cache_dir is not None:
                kwargs['cache_dir'] = str(Path(self._cache_dir) / 'models')
            self._embedder = TextEmbedding(model_name=self._model_name, **kwargs)
        return list(self._embedder.embed(texts))
