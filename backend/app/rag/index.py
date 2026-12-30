"""The precomputed embedding index: build, save, load with validation, cosine search.

On disk (``BARATIE_RAG_INDEX_DIR``, by default ``backend/knowledge/index``):

- ``embeddings.npy``: one float32 row per chunk, in corpus order, each of length 1.
  Loaded with ``allow_pickle=False``.
- ``manifest.json``: format version, provider, model, dimensions, the document and
  query text formats, the knowledge version, every chunk's ID and hash, and the
  SHA-256 of ``embeddings.npy``.

An index is used only if all of these match the running code, settings and corpus.
Otherwise ``load_index`` raises ``EmbeddingIndexError`` with a ``problem``:
``missing``, ``corrupt`` (unreadable, tampered or malformed), ``incompatible``
(another format, model, size or text format) or ``stale`` (the knowledge changed
since the build). A partial or outdated index is never used: semantic search is
all or nothing for one corpus version.

Nothing here sends a request by itself. Only ``build_index`` calls an embedder, and
only ``python -m app.rag build --live`` calls ``build_index``.
"""

import asyncio
import hashlib
import io
import json
import math
import os
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal

import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import MODEL_ID_PATTERN
from app.llm.errors import ErrorKind, ProviderError
from app.rag.corpus import Chunk, Corpus
from app.rag.embeddings import (
    DOCUMENT_FORMAT,
    MAX_BATCH_SIZE,
    MAX_DIMENSIONS,
    MIN_DIMENSIONS,
    QUERY_FORMAT,
    EmbeddingBatch,
    GeminiEmbedder,
    format_document,
)
from app.redaction import SafeMessageError

INDEX_FORMAT = "baratie-embedding-index"
INDEX_FORMAT_VERSION = 1
MANIFEST_FILE = "manifest.json"
VECTORS_FILE = "embeddings.npy"
MAX_MANIFEST_BYTES = 1024 * 1024
MAX_VECTORS_BYTES = 64 * 1024 * 1024
DEFAULT_BATCH_SIZE = 20
# A rate-limited batch is retried once if Google asks to wait at most this long.
MAX_RATE_LIMIT_WAIT_SECONDS = 60.0
DEFAULT_RATE_LIMIT_WAIT_SECONDS = 30.0
_NORM_TOLERANCE = 1e-3
_SHA256 = r"^[0-9a-f]{64}$"

Sleep = Callable[[float], Awaitable[None]]


class IndexProblem(StrEnum):
    MISSING = "missing"
    CORRUPT = "corrupt"
    INCOMPATIBLE = "incompatible"
    STALE = "stale"


class EmbeddingIndexError(SafeMessageError):
    """The index cannot be used. The message is fixed text plus chunk counts."""

    def __init__(self, problem: IndexProblem, detail: str) -> None:
        self.problem = problem
        self.detail = detail
        super().__init__(f"embedding index {problem.value}: {detail}")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class ChunkEntry(_Strict):
    id: Annotated[str, Field(min_length=3, max_length=200)]
    sha256: Annotated[str, Field(pattern=_SHA256)]


class VectorsEntry(_Strict):
    file: Literal["embeddings.npy"] = VECTORS_FILE
    dtype: Literal["float32"] = "float32"
    sha256: Annotated[str, Field(pattern=_SHA256)]


class IndexManifest(_Strict):
    format: str
    format_version: int
    provider: Literal["gemini"]
    model: Annotated[str, Field(pattern=MODEL_ID_PATTERN)]
    dimensions: Annotated[int, Field(ge=MIN_DIMENSIONS, le=MAX_DIMENSIONS)]
    document_format: Annotated[str, Field(max_length=200)]
    query_format: Annotated[str, Field(max_length=200)]
    knowledge_version: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
    built_at: Annotated[str, Field(max_length=40)]
    prompt_tokens: Annotated[int, Field(ge=0)] | None
    chunks: Annotated[tuple[ChunkEntry, ...], Field(min_length=1, max_length=10_000)]
    vectors: VectorsEntry


@dataclass(frozen=True, slots=True)
class VectorHit:
    chunk: Chunk
    score: float  # cosine similarity, -1 to 1
    rank: int  # 1 is the best match


@dataclass(frozen=True, eq=False)
class EmbeddingIndex:
    """Unit-length float32 rows aligned with ``corpus.chunks``. Read-only."""

    corpus: Corpus
    model: str
    dimensions: int
    vectors: np.ndarray
    built_at: str
    prompt_tokens: int | None = None

    def __post_init__(self) -> None:
        expected = (len(self.corpus.chunks), self.dimensions)
        if self.vectors.dtype != np.float32 or self.vectors.shape != expected:
            raise ValueError("vectors must be float32 with one row per chunk")
        self.vectors.flags.writeable = False

    def scores(self, query_vector: np.ndarray) -> np.ndarray:
        """Cosine similarity of the query with every chunk, in corpus order."""
        query = np.asarray(query_vector, dtype=np.float32)
        if query.shape != (self.dimensions,):
            raise ValueError("query vector has the wrong size")
        norm = float(np.linalg.norm(query))
        if not math.isfinite(norm) or norm < 1e-12:
            raise ValueError("query vector must be finite and non-zero")
        return self.vectors @ (query / norm)

    def search(self, query_vector: np.ndarray, *, top_k: int = 5) -> tuple[VectorHit, ...]:
        """The ``top_k`` chunks closest to the query by cosine similarity, best first.

        Equal scores keep corpus order, so results are deterministic.
        """
        if top_k < 1:
            raise ValueError("top_k must be at least 1")
        scores = self.scores(query_vector)
        # Highest score first; equal scores in corpus order. A full sort of a few
        # hundred rows costs microseconds.
        order = np.lexsort((np.arange(scores.shape[0]), -scores))[:top_k]
        return tuple(
            VectorHit(chunk=self.corpus.chunks[index], score=float(scores[index]), rank=rank)
            for rank, index in enumerate(order.tolist(), start=1)
        )


def batches(chunks: Sequence[Chunk], size: int) -> list[Sequence[Chunk]]:
    if not 1 <= size <= MAX_BATCH_SIZE:
        raise ValueError(f"batch size must be 1 to {MAX_BATCH_SIZE}")
    return [chunks[start : start + size] for start in range(0, len(chunks), size)]


async def build_index(
    corpus: Corpus,
    embedder: GeminiEmbedder,
    *,
    batch_size: int = DEFAULT_BATCH_SIZE,
    timeout: float,
    sleep: Sleep = asyncio.sleep,
    on_batch: Callable[[int, int], None] | None = None,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> EmbeddingIndex:
    """Embed every chunk, one request per batch, in order. Raises ``ProviderError``.

    A batch that is rate limited is retried once, after Google's delay (or 30 s),
    if that delay is at most 60 s. Nothing else is retried.
    """
    groups = batches(corpus.chunks, batch_size)
    parts: list[np.ndarray] = []
    reported: list[int | None] = []
    for number, group in enumerate(groups, start=1):
        texts = [format_document(chunk) for chunk in group]
        batch = await _embed_batch(embedder, texts, timeout=timeout, sleep=sleep)
        parts.append(batch.vectors)
        reported.append(batch.prompt_tokens)
        if on_batch is not None:
            on_batch(number, len(groups))
    tokens = None if None in reported else sum(count for count in reported if count is not None)
    return EmbeddingIndex(
        corpus=corpus,
        model=embedder.model,
        dimensions=embedder.dimensions,
        vectors=np.concatenate(parts, axis=0),
        built_at=now().isoformat(timespec="seconds").replace("+00:00", "Z"),
        prompt_tokens=tokens,
    )


async def _embed_batch(
    embedder: GeminiEmbedder, texts: list[str], *, timeout: float, sleep: Sleep
) -> EmbeddingBatch:
    try:
        return await embedder.embed(texts, timeout=timeout)
    except ProviderError as exc:
        wait = exc.retry_after_seconds
        wait = DEFAULT_RATE_LIMIT_WAIT_SECONDS if wait is None else wait
        if exc.kind is not ErrorKind.RATE_LIMITED or wait > MAX_RATE_LIMIT_WAIT_SECONDS:
            raise
    await sleep(wait)
    return await embedder.embed(texts, timeout=timeout)


def _npy_bytes(vectors: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, np.ascontiguousarray(vectors, dtype=np.float32), allow_pickle=False)
    return buffer.getvalue()


def write_index(index: EmbeddingIndex, directory: Path) -> IndexManifest:
    """Write both files. Each is written to a temporary name, then renamed into place.

    The vectors go first; if the manifest is not written, the old manifest's hash no
    longer matches and the index reads as ``corrupt`` instead of mixing two builds.
    """
    vectors = _npy_bytes(index.vectors)
    manifest = IndexManifest(
        format=INDEX_FORMAT,
        format_version=INDEX_FORMAT_VERSION,
        provider="gemini",
        model=index.model,
        dimensions=index.dimensions,
        document_format=DOCUMENT_FORMAT,
        query_format=QUERY_FORMAT,
        knowledge_version=index.corpus.version,
        built_at=index.built_at,
        prompt_tokens=index.prompt_tokens,
        chunks=tuple(ChunkEntry(id=chunk.id, sha256=chunk.sha256) for chunk in index.corpus.chunks),
        vectors=VectorsEntry(sha256=hashlib.sha256(vectors).hexdigest()),
    )
    directory.mkdir(parents=True, exist_ok=True)
    _replace(directory / VECTORS_FILE, vectors)
    _replace(directory / MANIFEST_FILE, (manifest.model_dump_json(indent=1) + "\n").encode())
    return manifest


def _replace(path: Path, data: bytes) -> None:
    temporary = path.with_name(f".{path.name}.tmp")
    try:
        with temporary.open("wb") as file:
            file.write(data)
            file.flush()
            os.fsync(file.fileno())
        os.replace(temporary, path)
    except BaseException:
        temporary.unlink(missing_ok=True)
        raise


def _read(path: Path, limit: int) -> bytes:
    try:
        size = path.stat().st_size
        if not path.is_file():
            raise EmbeddingIndexError(IndexProblem.CORRUPT, f"{path.name} is not a file")
        if size > limit:
            raise EmbeddingIndexError(IndexProblem.CORRUPT, f"{path.name} is too large")
        return path.read_bytes()
    except FileNotFoundError:
        raise EmbeddingIndexError(IndexProblem.MISSING, f"{path.name} not found") from None
    except OSError:
        raise EmbeddingIndexError(IndexProblem.CORRUPT, f"{path.name} is unreadable") from None


def read_manifest(directory: Path) -> IndexManifest:
    data = _read(directory / MANIFEST_FILE, MAX_MANIFEST_BYTES)
    try:
        raw = json.loads(data)
    except ValueError:
        raise EmbeddingIndexError(IndexProblem.CORRUPT, "manifest is not JSON") from None
    if not isinstance(raw, dict):
        raise EmbeddingIndexError(IndexProblem.CORRUPT, "manifest is not an object")
    if raw.get("format") != INDEX_FORMAT or raw.get("format_version") != INDEX_FORMAT_VERSION:
        raise EmbeddingIndexError(IndexProblem.INCOMPATIBLE, "unknown index format or version")
    try:
        return IndexManifest.model_validate_json(data)
    except ValidationError:
        # Not chained: pydantic's message quotes file contents.
        raise EmbeddingIndexError(IndexProblem.CORRUPT, "manifest failed validation") from None


def load_index(directory: Path, corpus: Corpus, *, model: str, dimensions: int) -> EmbeddingIndex:
    """Load and check an index against the corpus and settings. Raises ``EmbeddingIndexError``."""
    manifest = read_manifest(directory)
    if manifest.model != model or manifest.dimensions != dimensions:
        raise EmbeddingIndexError(
            IndexProblem.INCOMPATIBLE, "built with another embedding model or size"
        )
    if manifest.document_format != DOCUMENT_FORMAT or manifest.query_format != QUERY_FORMAT:
        raise EmbeddingIndexError(IndexProblem.INCOMPATIBLE, "built with other text formats")
    _check_chunks(manifest, corpus)
    data = _read(directory / VECTORS_FILE, MAX_VECTORS_BYTES)
    if hashlib.sha256(data).hexdigest() != manifest.vectors.sha256:
        raise EmbeddingIndexError(
            IndexProblem.CORRUPT, "embeddings.npy does not match the manifest"
        )
    try:
        vectors = np.load(io.BytesIO(data), allow_pickle=False)
    except (ValueError, OSError, EOFError):
        raise EmbeddingIndexError(IndexProblem.CORRUPT, "embeddings.npy is unreadable") from None
    if not isinstance(vectors, np.ndarray) or vectors.dtype != np.float32:
        raise EmbeddingIndexError(IndexProblem.CORRUPT, "embeddings.npy is not float32")
    if vectors.shape != (len(corpus.chunks), dimensions):
        raise EmbeddingIndexError(IndexProblem.CORRUPT, "embeddings.npy has the wrong shape")
    if not np.isfinite(vectors).all():
        raise EmbeddingIndexError(IndexProblem.CORRUPT, "embeddings.npy has non-finite values")
    norms = np.linalg.norm(vectors.astype(np.float64), axis=1)
    if (np.abs(norms - 1.0) > _NORM_TOLERANCE).any():
        raise EmbeddingIndexError(IndexProblem.CORRUPT, "embeddings.npy rows are not unit length")
    return EmbeddingIndex(
        corpus=corpus,
        model=manifest.model,
        dimensions=manifest.dimensions,
        vectors=vectors,
        built_at=manifest.built_at,
        prompt_tokens=manifest.prompt_tokens,
    )


def _check_chunks(manifest: IndexManifest, corpus: Corpus) -> None:
    indexed = {entry.id: entry.sha256 for entry in manifest.chunks}
    if len(indexed) != len(manifest.chunks):
        raise EmbeddingIndexError(IndexProblem.CORRUPT, "manifest lists a chunk twice")
    current = {chunk.id: chunk.sha256 for chunk in corpus.chunks}
    if list(indexed.items()) == list(current.items()):  # same chunks, texts and order
        if manifest.knowledge_version != corpus.version:
            raise EmbeddingIndexError(IndexProblem.CORRUPT, "knowledge version does not match")
        return
    changed = sum(1 for key, digest in current.items() if indexed.get(key, digest) != digest)
    added = len(current.keys() - indexed.keys())
    removed = len(indexed.keys() - current.keys())
    counts = f"{changed} changed, {added} added, {removed} removed"
    if not (changed or added or removed):
        counts = "chunks reordered"
    raise EmbeddingIndexError(
        IndexProblem.STALE,
        f"knowledge changed since the build ({counts}); run python -m app.rag build --live",
    )
