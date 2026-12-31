"""Cached query embeddings for the offline retrieval evaluation: one explicit build, strict loading.

The evaluation compares semantic, hybrid and adaptive retrieval on the same query
vectors, so each question is embedded once, ahead of time, and stored here:

- ``vectors.npy``: one unit-length float32 row per question, in dataset order,
  loaded with ``allow_pickle=False``.
- ``manifest.json``: format version, dataset name and version, provider, model,
  dimensions and query format, the knowledge version and vectors hash of the index
  the cache was built for, every question's case ID and the SHA-256 of the text that
  was embedded, and the SHA-256 of ``vectors.npy``. No question text, label or context.

**Build.** ``python -m evaluation.query_cache build`` is a dry run: it validates the
dataset and the index and prints what would be sent. Only ``--live`` sends anything:
one ``batchEmbedContents`` request with exactly the retrieval-evaluated questions
(``evaluation.dataset.retrieval_cases``, 33 for dataset v2), each formatted by
``app.rag.embeddings.format_query``, as the running retriever formats it. Nothing
else is sent: no case ID, label, reference or context. The request uses the existing
``GeminiEmbedder`` and ``GEMINI_API_KEY`` through ``app.config.load_settings``. It is
never retried. Any failure writes nothing, and an existing cache is only replaced
with ``--replace``.

**Load.** ``load_query_cache`` raises ``QueryCacheError`` unless the cache matches
the dataset's questions, the index (model, size, query format, knowledge version,
vectors hash) and its own vectors hash, and every row is finite and unit length.
There is no fallback: the evaluation does not run with a missing or mismatched cache.

Nothing here runs at startup or is imported by the app.

    uv run python -m evaluation.query_cache build          # dry run: validates, sends nothing
    uv run python -m evaluation.query_cache build --live   # one request, writes the cache
    uv run python -m evaluation.query_cache check          # validates the written cache
"""

import argparse
import asyncio
import hashlib
import io
import json
import math
import os
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from enum import StrEnum
from pathlib import Path
from typing import Annotated, Literal, TextIO

import httpx2
import numpy as np
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import (
    MODEL_ID_PATTERN,
    ConfigurationError,
    Settings,
    load_settings,
)
from app.llm.errors import ProviderError
from app.rag.corpus import Corpus, KnowledgeDataError
from app.rag.embeddings import (
    MAX_BATCH_SIZE,
    MAX_DIMENSIONS,
    MIN_DIMENSIONS,
    QUERY_FORMAT,
    GeminiEmbedder,
    embedding_client,
    format_query,
)
from app.rag.index import (
    EmbeddingIndex,
    EmbeddingIndexError,
    IndexManifest,
    load_index,
    read_manifest,
)
from app.redaction import SafeMessageError
from evaluation.dataset import Dataset, DatasetError, load_dataset, retrieval_cases
from evaluation.frozen import FROZEN_INDEX_DIR, frozen_corpus

CACHE_FORMAT = "baratie-eval-query-cache"
CACHE_FORMAT_VERSION = 1
MANIFEST_FILE = "manifest.json"
VECTORS_FILE = "vectors.npy"
DEFAULT_CACHE_DIR = Path(__file__).resolve().parent / "cache" / "restaurant_eval_v2_queries"
DEFAULT_TIMEOUT_SECONDS = 30
MAX_MANIFEST_BYTES = 256 * 1024
MAX_VECTORS_BYTES = 16 * 1024 * 1024
_NORM_TOLERANCE = 1e-3
_SHA256 = r"^[0-9a-f]{64}$"


class CacheProblem(StrEnum):
    MISSING = "missing"
    CORRUPT = "corrupt"
    INCOMPATIBLE = "incompatible"  # another model, size, query format or index
    STALE = "stale"  # the dataset's questions changed since the build


class QueryCacheError(SafeMessageError):
    """The cache cannot be used. The message is fixed text and counts only."""

    def __init__(self, problem: CacheProblem, detail: str) -> None:
        self.problem = problem
        self.detail = detail
        super().__init__(f"query cache {problem.value}: {detail}")


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)


class QueryEntry(_Strict):
    case_id: Annotated[str, Field(pattern=r"^[a-z]+-\d{2}$")]
    text_sha256: Annotated[str, Field(pattern=_SHA256)]


class CacheVectors(_Strict):
    file: Literal["vectors.npy"] = VECTORS_FILE
    dtype: Literal["float32"] = "float32"
    sha256: Annotated[str, Field(pattern=_SHA256)]


class CacheManifest(_Strict):
    format: str
    format_version: int
    dataset_name: Annotated[str, Field(min_length=1, max_length=100)]
    dataset_version: Annotated[int, Field(ge=1)]
    provider: Literal["gemini"]
    model: Annotated[str, Field(pattern=MODEL_ID_PATTERN)]
    dimensions: Annotated[int, Field(ge=MIN_DIMENSIONS, le=MAX_DIMENSIONS)]
    query_format: Annotated[str, Field(max_length=200)]
    knowledge_version: Annotated[str, Field(pattern=r"^[0-9a-f]{16}$")]
    index_vectors_sha256: Annotated[str, Field(pattern=_SHA256)]
    built_at: Annotated[str, Field(max_length=40)]
    prompt_tokens: Annotated[int, Field(ge=0)] | None
    queries: Annotated[tuple[QueryEntry, ...], Field(min_length=1, max_length=MAX_BATCH_SIZE)]
    vectors: CacheVectors


@dataclass(frozen=True, eq=False)
class QueryCache:
    manifest: CacheManifest
    manifest_sha256: str
    vectors: np.ndarray  # (questions, dimensions), float32, unit rows, read-only

    def vector_for(self, formatted_query: str) -> np.ndarray | None:
        """The cached row for a text formatted by ``format_query``, or None."""
        digest = text_sha256(formatted_query)
        for row, entry in enumerate(self.manifest.queries):
            if entry.text_sha256 == digest:
                return self.vectors[row]
        return None


def text_sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def query_texts(dataset: Dataset) -> list[tuple[str, str]]:
    """(case ID, text to embed) for every retrieval-evaluated question, in dataset order.
    The text is the question alone, formatted as the retriever formats it."""
    return [(case.id, format_query(case.question)) for case in retrieval_cases(dataset)]


def expected_queries(dataset: Dataset) -> tuple[QueryEntry, ...]:
    return tuple(
        QueryEntry(case_id=case_id, text_sha256=text_sha256(text))
        for case_id, text in query_texts(dataset)
    )


# --- Building -----------------------------------------------------------------------------


async def build_query_cache(
    dataset: Dataset,
    embedder: GeminiEmbedder,
    index_manifest: IndexManifest,
    *,
    timeout: float,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> tuple[CacheManifest, np.ndarray]:
    """Embed every retrieval-evaluated question in one request. Raises ``ProviderError``."""
    if (embedder.model, embedder.dimensions) != (index_manifest.model, index_manifest.dimensions):
        raise ValueError("the embedder must use the index's model and size")
    entries = query_texts(dataset)
    if not 1 <= len(entries) <= MAX_BATCH_SIZE:
        raise ValueError(f"expected 1 to {MAX_BATCH_SIZE} questions for one request")
    batch = await embedder.embed([text for _, text in entries], timeout=timeout)
    vectors = np.ascontiguousarray(batch.vectors, dtype=np.float32)
    manifest = CacheManifest(
        format=CACHE_FORMAT,
        format_version=CACHE_FORMAT_VERSION,
        dataset_name=dataset.name,
        dataset_version=dataset.version,
        provider="gemini",
        model=embedder.model,
        dimensions=embedder.dimensions,
        query_format=QUERY_FORMAT,
        knowledge_version=index_manifest.knowledge_version,
        index_vectors_sha256=index_manifest.vectors.sha256,
        built_at=now().isoformat(timespec="seconds").replace("+00:00", "Z"),
        prompt_tokens=batch.prompt_tokens,
        queries=expected_queries(dataset),
        vectors=CacheVectors(sha256=hashlib.sha256(_npy_bytes(vectors)).hexdigest()),
    )
    return manifest, vectors


def _npy_bytes(vectors: np.ndarray) -> bytes:
    buffer = io.BytesIO()
    np.save(buffer, np.ascontiguousarray(vectors, dtype=np.float32), allow_pickle=False)
    return buffer.getvalue()


def write_query_cache(directory: Path, manifest: CacheManifest, vectors: np.ndarray) -> None:
    """Vectors first, then the manifest, each through a temporary file and a rename. If the
    manifest is not written, the old one's hash no longer matches and the cache reads as
    corrupt instead of mixing two builds."""
    data = _npy_bytes(vectors)
    if hashlib.sha256(data).hexdigest() != manifest.vectors.sha256:
        raise ValueError("the vectors do not match the manifest")
    directory.mkdir(parents=True, exist_ok=True)
    _replace(directory / VECTORS_FILE, data)
    _replace(directory / MANIFEST_FILE, (manifest.model_dump_json(indent=1) + "\n").encode())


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


# --- Loading ------------------------------------------------------------------------------


def _read(path: Path, limit: int) -> bytes:
    try:
        if not path.is_file():
            if path.exists():
                raise QueryCacheError(CacheProblem.CORRUPT, f"{path.name} is not a file")
            raise QueryCacheError(CacheProblem.MISSING, f"{path.name} not found")
        if path.stat().st_size > limit:
            raise QueryCacheError(CacheProblem.CORRUPT, f"{path.name} is too large")
        return path.read_bytes()
    except OSError:
        raise QueryCacheError(CacheProblem.CORRUPT, f"{path.name} is unreadable") from None


def read_cache_manifest(directory: Path) -> tuple[CacheManifest, str]:
    data = _read(directory / MANIFEST_FILE, MAX_MANIFEST_BYTES)
    try:
        raw = json.loads(data)
    except ValueError:
        raise QueryCacheError(CacheProblem.CORRUPT, "manifest is not JSON") from None
    if not isinstance(raw, dict):
        raise QueryCacheError(CacheProblem.CORRUPT, "manifest is not an object")
    if raw.get("format") != CACHE_FORMAT or raw.get("format_version") != CACHE_FORMAT_VERSION:
        raise QueryCacheError(CacheProblem.INCOMPATIBLE, "unknown cache format or version")
    try:
        manifest = CacheManifest.model_validate_json(data)
    except ValidationError:
        # Not chained: pydantic's message quotes file contents.
        raise QueryCacheError(CacheProblem.CORRUPT, "manifest failed validation") from None
    return manifest, hashlib.sha256(data).hexdigest()


def load_query_cache(
    directory: Path, dataset: Dataset, index_manifest: IndexManifest
) -> QueryCache:
    """Load and check a cache against the dataset and the index. Raises ``QueryCacheError``."""
    manifest, manifest_sha256 = read_cache_manifest(directory)
    if (manifest.dataset_name, manifest.dataset_version) != (dataset.name, dataset.version):
        raise QueryCacheError(CacheProblem.STALE, "built for another dataset or version")
    if (
        manifest.model != index_manifest.model
        or manifest.dimensions != index_manifest.dimensions
        or manifest.query_format != index_manifest.query_format
        or manifest.query_format != QUERY_FORMAT
    ):
        raise QueryCacheError(
            CacheProblem.INCOMPATIBLE, "built with another model, size or query format"
        )
    if (
        manifest.knowledge_version != index_manifest.knowledge_version
        or manifest.index_vectors_sha256 != index_manifest.vectors.sha256
    ):
        raise QueryCacheError(CacheProblem.INCOMPATIBLE, "built for another embedding index")
    expected = expected_queries(dataset)
    if manifest.queries != expected:
        changed = sum(1 for entry in expected if entry not in manifest.queries) + abs(
            len(expected) - len(manifest.queries)
        )
        raise QueryCacheError(
            CacheProblem.STALE,
            f"the dataset's questions changed since the build ({changed} differ); rebuild it",
        )
    data = _read(directory / VECTORS_FILE, MAX_VECTORS_BYTES)
    if hashlib.sha256(data).hexdigest() != manifest.vectors.sha256:
        raise QueryCacheError(CacheProblem.CORRUPT, "vectors.npy does not match the manifest")
    try:
        vectors = np.load(io.BytesIO(data), allow_pickle=False)
    except (ValueError, OSError, EOFError):
        raise QueryCacheError(CacheProblem.CORRUPT, "vectors.npy is unreadable") from None
    if not isinstance(vectors, np.ndarray) or vectors.dtype != np.float32:
        raise QueryCacheError(CacheProblem.CORRUPT, "vectors.npy is not float32")
    if vectors.shape != (len(expected), manifest.dimensions):
        raise QueryCacheError(CacheProblem.CORRUPT, "vectors.npy has the wrong shape")
    if not np.isfinite(vectors).all():
        raise QueryCacheError(CacheProblem.CORRUPT, "vectors.npy has non-finite values")
    norms = np.linalg.norm(vectors.astype(np.float64), axis=1)
    if (np.abs(norms - 1.0) > _NORM_TOLERANCE).any():
        raise QueryCacheError(CacheProblem.CORRUPT, "vectors.npy rows are not unit length")
    vectors.flags.writeable = False
    return QueryCache(manifest=manifest, manifest_sha256=manifest_sha256, vectors=vectors)


def load_index_for(directory: Path, corpus: Corpus) -> tuple[EmbeddingIndex, IndexManifest]:
    """The index with the model and size its own manifest names, checked against the corpus.
    Raises ``EmbeddingIndexError``."""
    manifest = read_manifest(directory)
    index = load_index(directory, corpus, model=manifest.model, dimensions=manifest.dimensions)
    return index, manifest


# --- Command ------------------------------------------------------------------------------


class _Failed(Exception):
    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation.query_cache",
        description="Build or check the cached query embeddings for the retrieval evaluation.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name, text in (
        ("build", "embed the evaluation questions (dry run without --live)"),
        ("check", "validate the written cache against the dataset and the index"),
    ):
        command = commands.add_parser(name, help=text)
        command.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
        command.add_argument("--index-dir", type=Path, default=FROZEN_INDEX_DIR)
        if name == "build":
            command.add_argument(
                "--live", action="store_true", help="send the one request (needs GEMINI_API_KEY)"
            )
            command.add_argument("--replace", action="store_true", help="replace an existing cache")
            command.add_argument(
                "--timeout",
                type=int,
                choices=range(1, 121),
                metavar="1-120",
                default=DEFAULT_TIMEOUT_SECONDS,
                help=f"seconds for the request (default {DEFAULT_TIMEOUT_SECONDS})",
            )
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """``settings`` and ``transport`` replace the environment and the network in tests.
    Settings (and with them the key) are read only for ``build --live``."""
    out, err = stdout or sys.stdout, stderr or sys.stderr
    args = _parser().parse_args(argv)
    try:
        try:
            dataset = load_dataset()
            corpus = frozen_corpus()
        except (DatasetError, KnowledgeDataError) as exc:
            raise _Failed(f"the dataset or knowledge base is invalid: {exc}") from None
        try:
            _, index_manifest = load_index_for(args.index_dir.expanduser(), corpus)
        except EmbeddingIndexError as exc:
            raise _Failed(f"{exc} ({args.index_dir})") from None
        cache_dir = args.cache_dir.expanduser()
        if args.command == "check":
            _check(dataset, cache_dir, index_manifest, out)
        else:
            _build(args, dataset, cache_dir, index_manifest, settings, transport, out)
    except _Failed as exc:
        print(exc, file=err)
        return exc.code
    return 0


def _check(dataset: Dataset, directory: Path, index_manifest: IndexManifest, out: TextIO) -> None:
    try:
        cache = load_query_cache(directory, dataset, index_manifest)
    except QueryCacheError as exc:
        raise _Failed(f"{exc} ({directory})") from None
    manifest = cache.manifest
    print(
        f"Query cache OK: {len(manifest.queries)} questions of {dataset.name} "
        f"v{dataset.version}, {manifest.model}, {manifest.dimensions} dimensions, "
        f"index knowledge {manifest.knowledge_version}, built {manifest.built_at}.",
        file=out,
    )


def _build(
    args: argparse.Namespace,
    dataset: Dataset,
    directory: Path,
    index_manifest: IndexManifest,
    settings: Settings | None,
    transport: httpx2.AsyncBaseTransport | None,
    out: TextIO,
) -> None:
    count = len(query_texts(dataset))
    print(
        f"{dataset.name} v{dataset.version}: {count} retrieval-evaluated questions, "
        f"one request to {index_manifest.provider} {index_manifest.model} "
        f"({index_manifest.dimensions} dimensions) for index knowledge "
        f"{index_manifest.knowledge_version}. Sent: the question texts only.",
        file=out,
    )
    if not args.live:
        print("Dry run: nothing was sent or written. Add --live to build.", file=out)
        return
    if (directory / MANIFEST_FILE).exists() and not args.replace:
        raise _Failed(f"{directory} already has a cache; add --replace to rebuild it", 2)
    if settings is None:
        try:
            settings = load_settings()
        except ConfigurationError as exc:
            raise _Failed(str(exc), 2) from None
    if (settings.gemini_embedding_model, settings.embedding_dimensions) != (
        index_manifest.model,
        index_manifest.dimensions,
    ):
        raise _Failed("the configured embedding model or size does not match the index", 2)
    if settings.gemini_api_key is None:
        raise _Failed("GEMINI_API_KEY is not set; build --live needs a Gemini key", 2)
    timeout = float(args.timeout)

    async def run() -> tuple[CacheManifest, np.ndarray]:
        async with embedding_client(timeout=timeout, transport=transport) as client:
            embedder = GeminiEmbedder(
                api_key=settings.gemini_api_key,
                model=settings.gemini_embedding_model,
                dimensions=settings.embedding_dimensions,
                client=client,
            )
            return await build_query_cache(dataset, embedder, index_manifest, timeout=timeout)

    try:
        manifest, vectors = asyncio.run(run())
    except ProviderError as exc:
        raise _Failed(f"build failed, nothing written: {_describe(exc)}") from None
    try:
        write_query_cache(directory, manifest, vectors)
    except OSError as exc:
        raise _Failed(
            f"could not write {directory}: {exc.strerror or type(exc).__name__}"
        ) from None
    tokens = "not reported" if manifest.prompt_tokens is None else str(manifest.prompt_tokens)
    print(f"Wrote {directory} (input tokens: {tokens}).", file=out)
    _check(dataset, directory, index_manifest, out)


def _describe(exc: ProviderError) -> str:
    text = str(exc)  # fixed text: provider, kind, status, error code
    if exc.retry_after_seconds is not None:
        text += f"; retry after {math.ceil(exc.retry_after_seconds)} s"
    return text


if __name__ == "__main__":
    sys.exit(main())
