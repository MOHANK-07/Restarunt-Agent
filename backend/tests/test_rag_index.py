"""Building, writing, loading and searching the embedding index, with a mock embedding API."""

import dataclasses
import json
import math
from pathlib import Path

import httpx2
import numpy as np
import pytest
from pydantic import SecretStr

from app.llm.errors import ProviderError
from app.rag.corpus import Corpus, default_corpus
from app.rag.embeddings import DOCUMENT_FORMAT, QUERY_FORMAT, GeminiEmbedder, format_document
from app.rag.index import (
    INDEX_FORMAT,
    MANIFEST_FILE,
    VECTORS_FILE,
    EmbeddingIndex,
    EmbeddingIndexError,
    IndexProblem,
    build_index,
    load_index,
    write_index,
)

from .ai_support import json_reply, run
from .rag_support import GEMINI_KEY, FakeEmbeddings, fake_vector, rewrite_manifest, rewrite_vectors

MODEL = "gemini-embedding-2"
DIMENSIONS = 768


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


def embedder(fake: FakeEmbeddings) -> GeminiEmbedder:
    return GeminiEmbedder(
        api_key=SecretStr(GEMINI_KEY), model=MODEL, dimensions=DIMENSIONS, client=fake.client()
    )


def build(
    fake: FakeEmbeddings,
    corpus: Corpus | None = None,
    *,
    batch_size: int = 20,
    sleep: Sleeps | None = None,
) -> EmbeddingIndex:
    return run(
        build_index(
            corpus or default_corpus(),
            embedder(fake),
            batch_size=batch_size,
            timeout=5,
            sleep=sleep or Sleeps(),
        )
    )


@pytest.fixture
def index_dir(tmp_path: Path) -> Path:
    directory = tmp_path / "index"
    write_index(build(FakeEmbeddings()), directory)
    return directory


def load(directory: Path, corpus: Corpus | None = None, **settings: object) -> EmbeddingIndex:
    options = {"model": MODEL, "dimensions": DIMENSIONS, **settings}
    return load_index(directory, corpus or default_corpus(), **options)


def problem(
    directory: Path, corpus: Corpus | None = None, **settings: object
) -> EmbeddingIndexError:
    with pytest.raises(EmbeddingIndexError) as caught:
        load(directory, corpus, **settings)
    return caught.value


# --- Build -------------------------------------------------------------------------------


def test_every_chunk_is_embedded_once_in_order_in_bounded_batches() -> None:
    corpus = default_corpus()
    fake = FakeEmbeddings()

    index = build(fake, batch_size=20)

    sizes = [len(fake.body(i)["requests"]) for i in range(len(fake.requests))]
    assert len(fake.requests) == math.ceil(len(corpus.chunks) / 20)
    assert sizes == [20] * (len(corpus.chunks) // 20) + [len(corpus.chunks) % 20]
    sent = [text for i in range(len(fake.requests)) for text in fake.texts(i)]
    assert sent == [format_document(chunk) for chunk in corpus.chunks]
    assert all(text.startswith("title: ") and " | text: " in text for text in sent)
    assert index.vectors.shape == (len(corpus.chunks), DIMENSIONS)
    assert index.vectors.dtype == np.float32
    np.testing.assert_allclose(np.linalg.norm(index.vectors, axis=1), 1.0, atol=1e-6)
    assert index.prompt_tokens == 7 * len(corpus.chunks)


def test_tokens_are_unknown_if_any_batch_did_not_report_them() -> None:
    fake = FakeEmbeddings(tokens_per_text=None)

    assert build(fake).prompt_tokens is None


def test_a_rate_limited_batch_is_retried_once_after_the_requested_delay() -> None:
    fake = FakeEmbeddings()
    sleeps = Sleeps()
    fake.queue(json_reply({"error": {"status": "RESOURCE_EXHAUSTED"}}, 429, {"Retry-After": "2"}))

    index = build(fake, sleep=sleeps)

    assert sleeps.calls == [2.0]
    assert len(fake.requests) == math.ceil(len(index.corpus.chunks) / 20) + 1
    assert fake.texts(0) == fake.texts(1)  # the same batch again


def test_a_rate_limit_without_a_delay_waits_30_seconds() -> None:
    fake = FakeEmbeddings()
    sleeps = Sleeps()
    fake.queue(json_reply({}, 429))

    build(fake, sleep=sleeps)

    assert sleeps.calls == [30.0]


@pytest.mark.parametrize(
    "replies",
    [
        [json_reply({}, 429, {"Retry-After": "120"})],  # longer than 60 s: give up at once
        [json_reply({}, 429, {"Retry-After": "1"}), json_reply({}, 429, {"Retry-After": "1"})],
        [json_reply({}, 503)],
        [json_reply({}, 401)],
        [httpx2.ConnectError("refused")],
    ],
    ids=["long-delay", "twice", "unavailable", "auth", "network"],
)
def test_other_failures_stop_the_build(replies: list[object]) -> None:
    fake = FakeEmbeddings()
    sleeps = Sleeps()
    fake.queue(*replies)

    with pytest.raises(ProviderError):
        build(fake, sleep=sleeps)
    assert len(sleeps.calls) <= 1
    assert len(fake.requests) == len(replies)


# --- Write and load ----------------------------------------------------------------------


def test_the_index_round_trips_with_a_versioned_manifest(index_dir: Path) -> None:
    corpus = default_corpus()
    manifest = json.loads((index_dir / MANIFEST_FILE).read_text())

    assert sorted(path.name for path in index_dir.iterdir()) == [VECTORS_FILE, MANIFEST_FILE]
    assert manifest["format"] == INDEX_FORMAT and manifest["format_version"] == 1
    assert manifest["provider"] == "gemini" and manifest["model"] == MODEL
    assert manifest["dimensions"] == DIMENSIONS
    assert manifest["document_format"] == DOCUMENT_FORMAT == "title: {title} | text: {text}"
    assert manifest["query_format"] == QUERY_FORMAT
    assert QUERY_FORMAT == "task: question answering | query: {query}"
    assert manifest["knowledge_version"] == corpus.version
    assert manifest["chunks"] == [{"id": c.id, "sha256": c.sha256} for c in corpus.chunks]
    assert manifest["vectors"]["dtype"] == "float32"
    assert manifest["prompt_tokens"] == 7 * len(corpus.chunks)
    raw = np.load(index_dir / VECTORS_FILE, allow_pickle=False)
    assert raw.dtype == np.float32 and raw.shape == (len(corpus.chunks), DIMENSIONS)
    # Compact: the float32 rows plus a small .npy header.
    assert (index_dir / VECTORS_FILE).stat().st_size < raw.nbytes + 256

    index = load(index_dir)

    np.testing.assert_array_equal(index.vectors, raw)
    assert index.model == MODEL and index.dimensions == DIMENSIONS
    assert index.corpus is corpus
    assert not index.vectors.flags.writeable


def test_rewriting_replaces_both_files(index_dir: Path) -> None:
    first = (index_dir / VECTORS_FILE).read_bytes()
    fake = FakeEmbeddings()
    fake.same_as = {format_document(c): f"other {c.id}" for c in default_corpus().chunks}

    write_index(build(fake), index_dir)

    assert (index_dir / VECTORS_FILE).read_bytes() != first
    assert sorted(path.name for path in index_dir.iterdir()) == [VECTORS_FILE, MANIFEST_FILE]
    load(index_dir)


def test_a_missing_index_is_missing(tmp_path: Path, index_dir: Path) -> None:
    assert problem(tmp_path / "nowhere").problem is IndexProblem.MISSING
    (index_dir / VECTORS_FILE).unlink()
    assert problem(index_dir).problem is IndexProblem.MISSING


@pytest.mark.parametrize(
    "settings",
    [{"model": "gemini-embedding-001"}, {"dimensions": 1536}],
    ids=["model", "dimensions"],
)
def test_another_model_or_size_is_incompatible(index_dir: Path, settings: dict) -> None:
    assert problem(index_dir, **settings).problem is IndexProblem.INCOMPATIBLE


@pytest.mark.parametrize(
    "changes",
    [
        {"format_version": 2},
        {"format": "something-else"},
        {"document_format": "{text}"},
        {"query_format": "task: search result | query: {query}"},
    ],
)
def test_another_format_is_incompatible(index_dir: Path, changes: dict) -> None:
    rewrite_manifest(index_dir, **changes)

    assert problem(index_dir).problem is IndexProblem.INCOMPATIBLE


def _with_chunks(corpus: Corpus, chunks: tuple) -> Corpus:
    return dataclasses.replace(corpus, chunks=chunks)


def test_changed_knowledge_makes_the_index_stale(index_dir: Path) -> None:
    corpus = default_corpus()
    chunks = corpus.chunks
    edited = dataclasses.replace(chunks[0], text=chunks[0].text + " Updated.")
    retitled = dataclasses.replace(chunks[1], section=chunks[1].section + " (new)")
    cases = [
        ("1 changed, 0 added, 0 removed", (edited, *chunks[1:])),
        ("1 changed, 0 added, 0 removed", (chunks[0], retitled, *chunks[2:])),
        ("0 changed, 1 added, 0 removed", (*chunks, dataclasses.replace(chunks[0], id="x#new"))),
        ("0 changed, 0 added, 1 removed", chunks[:-1]),
        ("chunks reordered", (chunks[1], chunks[0], *chunks[2:])),
    ]
    for expected, changed in cases:
        error = problem(index_dir, _with_chunks(corpus, changed))
        assert error.problem is IndexProblem.STALE
        assert f"({expected})" in str(error)
        assert "python -m app.rag build --live" in str(error)


def test_a_tampered_knowledge_version_is_corrupt(index_dir: Path) -> None:
    rewrite_manifest(index_dir, knowledge_version="0" * 16)

    assert problem(index_dir).problem is IndexProblem.CORRUPT


def test_tampered_or_mismatched_vectors_are_corrupt(index_dir: Path) -> None:
    path = index_dir / VECTORS_FILE
    data = bytearray(path.read_bytes())
    data[-1] ^= 0xFF
    path.write_bytes(bytes(data))

    error = problem(index_dir)

    assert error.problem is IndexProblem.CORRUPT
    assert "does not match the manifest" in str(error)


def _vectors() -> np.ndarray:
    count = len(default_corpus().chunks)
    rows = np.ones((count, DIMENSIONS), dtype=np.float32)
    return rows / np.linalg.norm(rows, axis=1, keepdims=True)


def _with_nan() -> np.ndarray:
    rows = _vectors()
    rows[3, 5] = np.nan
    return rows


@pytest.mark.parametrize(
    ("array", "detail"),
    [
        (_vectors().astype(np.float64), "not float32"),
        (_vectors()[:-1], "wrong shape"),
        (_vectors()[:, :128], "wrong shape"),
        (_vectors() * 2, "not unit length"),
        (_with_nan(), "non-finite"),
    ],
    ids=["float64", "rows", "columns", "not-unit", "nan"],
)
def test_vectors_that_do_not_fit_are_corrupt(
    index_dir: Path, array: np.ndarray, detail: str
) -> None:
    rewrite_vectors(index_dir, array)

    error = problem(index_dir)

    assert error.problem is IndexProblem.CORRUPT
    assert detail in str(error)


def test_pickled_vectors_are_never_unpickled(index_dir: Path) -> None:
    rewrite_vectors(index_dir, np.array([object()] * 3, dtype=object), allow_pickle=True)

    error = problem(index_dir)

    assert error.problem is IndexProblem.CORRUPT and "unreadable" in str(error)


@pytest.mark.parametrize(
    "content",
    [
        b"not json",
        b"[]",
        b'{"format": "baratie-embedding-index", "format_version": 1}',
    ],
    ids=["not-json", "not-an-object", "incomplete"],
)
def test_a_malformed_manifest_is_corrupt(index_dir: Path, content: bytes) -> None:
    (index_dir / MANIFEST_FILE).write_bytes(content)

    assert problem(index_dir).problem is IndexProblem.CORRUPT


def test_manifest_errors_never_quote_the_file(index_dir: Path) -> None:
    rewrite_manifest(index_dir, unexpected="private-value", model="private-model/../x")

    error = problem(index_dir)

    assert error.problem is IndexProblem.CORRUPT
    assert "private" not in str(error) and error.__cause__ is None


def test_duplicate_chunks_in_the_manifest_are_corrupt(index_dir: Path) -> None:
    manifest = json.loads((index_dir / MANIFEST_FILE).read_text())

    rewrite_manifest(index_dir, chunks=[manifest["chunks"][0], *manifest["chunks"][:-1]])

    assert problem(index_dir).problem is IndexProblem.CORRUPT


def test_an_oversized_manifest_is_refused_before_parsing(index_dir: Path) -> None:
    (index_dir / MANIFEST_FILE).write_bytes(b" " * (1024 * 1024 + 1))

    error = problem(index_dir)

    assert error.problem is IndexProblem.CORRUPT and "too large" in str(error)


# --- Search ------------------------------------------------------------------------------


def small_index(rows: list[list[float]]) -> EmbeddingIndex:
    corpus = default_corpus()
    small = _with_chunks(corpus, corpus.chunks[: len(rows)])
    vectors = np.zeros((len(rows), 128), dtype=np.float32)
    vectors[:, : len(rows[0])] = rows
    vectors /= np.linalg.norm(vectors, axis=1, keepdims=True)
    return EmbeddingIndex(corpus=small, model=MODEL, dimensions=128, vectors=vectors, built_at="t")


def query(*values: float) -> np.ndarray:
    vector = np.zeros(128, dtype=np.float32)
    vector[: len(values)] = values
    return vector


def test_search_ranks_by_cosine_with_ties_in_corpus_order() -> None:
    index = small_index([[1, 0], [0, 1], [1, 1], [1, 0], [-1, 0]])
    chunks = index.corpus.chunks

    hits = index.search(query(5, 0), top_k=10)  # length does not matter

    assert [hit.chunk for hit in hits] == [chunks[0], chunks[3], chunks[2], chunks[1], chunks[4]]
    assert [hit.rank for hit in hits] == [1, 2, 3, 4, 5]
    assert [round(hit.score, 4) for hit in hits] == [1.0, 1.0, 0.7071, 0.0, -1.0]
    assert [hit.chunk for hit in index.search(query(1, 0), top_k=2)] == [chunks[0], chunks[3]]


@pytest.mark.parametrize(
    ("vector", "top_k"),
    [
        (query(1, 0), 0),
        (np.ones(127, dtype=np.float32), 1),
        (query(0, 0), 1),
        (query(np.nan, 1), 1),
        (query(np.inf, 1), 1),
    ],
    ids=["top-k", "size", "zero", "nan", "infinite"],
)
def test_invalid_searches_are_refused(vector: np.ndarray, top_k: int) -> None:
    index = small_index([[1, 0], [0, 1]])

    with pytest.raises(ValueError):
        index.search(vector, top_k=top_k)


def test_the_index_refuses_vectors_that_do_not_match_the_corpus() -> None:
    corpus = default_corpus()
    for vectors in (
        np.ones((len(corpus.chunks) - 1, 128), dtype=np.float32),
        np.ones((len(corpus.chunks), 128), dtype=np.float64),
    ):
        with pytest.raises(ValueError):
            EmbeddingIndex(
                corpus=corpus, model=MODEL, dimensions=128, vectors=vectors, built_at="t"
            )


def test_a_loaded_index_finds_the_chunk_a_query_matches(index_dir: Path) -> None:
    index = load(index_dir)
    target = index.corpus.by_id["restaurant_services#wifi"]
    expected = fake_vector(format_document(target), DIMENSIONS)

    hits = index.search(expected.astype(np.float32), top_k=3)

    assert hits[0].chunk is target
    assert hits[0].score == pytest.approx(1.0, abs=1e-5)
    assert hits[1].score < 0.5  # random directions are nearly orthogonal
