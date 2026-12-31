"""The evaluation query cache: dry run, one live request against a mock API, strict loading.

Nothing reaches a provider: the endpoint is ``FakeEmbeddings`` and the key a dummy."""

import asyncio
import hashlib
import io
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from pydantic import SecretStr

import evaluation.query_cache as query_cache
from app.rag.embeddings import GeminiEmbedder, format_query
from app.rag.index import IndexManifest
from evaluation.dataset import (
    DEFAULT_DATASET,
    Dataset,
    load_dataset,
    parse_dataset,
    read_json,
    retrieval_cases,
)
from evaluation.frozen import FROZEN_INDEX_DIR, frozen_corpus
from evaluation.query_cache import (
    MANIFEST_FILE,
    VECTORS_FILE,
    CacheProblem,
    QueryCacheError,
    build_query_cache,
    load_index_for,
    load_query_cache,
    main,
    write_query_cache,
)

from .ai_support import json_reply
from .rag_support import GEMINI_KEY, FakeEmbeddings
from .support import SettingsFactory


class Result:
    def __init__(self, code: int, out: str, err: str) -> None:
        self.code, self.out, self.err = code, out, err


@pytest.fixture(scope="module")
def dataset() -> Dataset:
    return load_dataset()


@pytest.fixture(scope="module")
def index_manifest() -> IndexManifest:
    return load_index_for(FROZEN_INDEX_DIR, frozen_corpus())[1]


@pytest.fixture
def fake() -> FakeEmbeddings:
    return FakeEmbeddings()


@pytest.fixture
def cache_dir(tmp_path: Path) -> Path:
    return tmp_path / "cache"


@pytest.fixture
def cli(make_settings: SettingsFactory, fake: FakeEmbeddings, cache_dir: Path):
    def call(*argv: str, key: str | None = GEMINI_KEY, **settings: object) -> Result:
        options: dict[str, object] = dict(settings)
        if key:
            options["GEMINI_API_KEY"] = key
        out, err = io.StringIO(), io.StringIO()
        code = main(
            [*argv, "--cache-dir", str(cache_dir)],
            settings=make_settings(**options),
            transport=fake.transport,
            stdout=out,
            stderr=err,
        )
        return Result(code, out.getvalue(), err.getvalue())

    return call


def built_cache(
    directory: Path, dataset: Dataset, index_manifest: IndexManifest, fake: FakeEmbeddings
) -> None:
    async def run() -> tuple[Any, np.ndarray]:
        async with fake.client() as client:
            embedder = GeminiEmbedder(
                api_key=SecretStr(GEMINI_KEY),
                model=index_manifest.model,
                dimensions=index_manifest.dimensions,
                client=client,
            )
            return await build_query_cache(dataset, embedder, index_manifest, timeout=5.0)

    manifest, vectors = asyncio.run(run())
    write_query_cache(directory, manifest, vectors)


# --- Building -----------------------------------------------------------------------------


def test_build_without_live_reads_no_settings_and_sends_nothing(
    fake: FakeEmbeddings, cache_dir: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_settings() -> None:
        raise AssertionError("a dry run must not read settings or keys")

    monkeypatch.setattr(query_cache, "load_settings", no_settings)
    out = io.StringIO()

    code = main(["build", "--cache-dir", str(cache_dir)], transport=fake.transport, stdout=out)

    assert code == 0
    assert "33 retrieval-evaluated questions, one request" in out.getvalue()
    assert "Dry run: nothing was sent or written" in out.getvalue()
    assert fake.requests == []
    assert not cache_dir.exists()


def test_live_build_sends_one_request_with_only_the_question_texts(
    cli, fake: FakeEmbeddings, cache_dir: Path, dataset: Dataset
) -> None:
    result = cli("build", "--live")

    assert result.code == 0, result.err
    assert len(fake.requests) == 1
    request = fake.requests[0]
    assert request.headers["x-goog-api-key"] == GEMINI_KEY
    assert GEMINI_KEY not in str(request.url)
    expected = [format_query(case.question) for case in retrieval_cases(dataset)]
    assert fake.texts(0) == expected and len(expected) == 33
    # No labels, IDs, references or context leave the process, and the cache keeps no text.
    body = request.content.decode()
    manifest = (cache_dir / MANIFEST_FILE).read_text()
    for case in dataset.cases:
        assert f'"{case.id}"' not in body
        assert case.question not in manifest
    for word in ("relevant", "acceptable", "reference", "eligible"):
        assert word not in body
    assert "Query cache OK: 33 questions" in result.out
    for text in (result.out, result.err, manifest):
        assert GEMINI_KEY not in text


def test_an_existing_cache_is_only_replaced_on_request(cli, fake: FakeEmbeddings) -> None:
    assert cli("build", "--live").code == 0

    refused = cli("build", "--live")
    assert refused.code == 2 and "--replace" in refused.err
    assert len(fake.requests) == 1  # refused before sending

    assert cli("build", "--live", "--replace").code == 0
    assert len(fake.requests) == 2


def test_live_build_needs_a_key_and_the_index_model(cli, fake: FakeEmbeddings) -> None:
    missing = cli("build", "--live", key=None)
    other_model = cli("build", "--live", gemini_embedding_model="gemini-embedding-001")
    other_size = cli("build", "--live", embedding_dimensions=1536)

    assert missing.code == 2 and "GEMINI_API_KEY is not set" in missing.err
    assert other_model.code == 2 and "does not match the index" in other_model.err
    assert other_size.code == 2
    assert fake.requests == []


@pytest.mark.parametrize(
    "reply",
    [
        json_reply({"error": {"code": 429, "status": "RESOURCE_EXHAUSTED"}}, 429),
        json_reply({"embeddings": []}),
    ],
    ids=["rate limited", "wrong number of vectors"],
)
def test_a_failed_build_writes_nothing_and_is_not_retried(
    cli, fake: FakeEmbeddings, cache_dir: Path, reply: Any
) -> None:
    fake.queue(reply)

    result = cli("build", "--live")

    assert result.code == 1 and "build failed, nothing written" in result.err
    assert len(fake.requests) == 1
    assert not cache_dir.exists()
    assert GEMINI_KEY not in result.err


def test_check_reports_a_valid_and_a_missing_cache(cli) -> None:
    missing = cli("check")
    assert missing.code == 1 and "query cache missing" in missing.err

    assert cli("build", "--live").code == 0
    ok = cli("check")
    assert ok.code == 0 and "Query cache OK" in ok.out


# --- Loading ------------------------------------------------------------------------------


def _rewrite_manifest(directory: Path, **changes: Any) -> None:
    path = directory / MANIFEST_FILE
    manifest = json.loads(path.read_text())
    manifest.update(changes)
    path.write_text(json.dumps(manifest))


def _rewrite_vectors(directory: Path, array: np.ndarray, *, allow_pickle: bool = False) -> None:
    """New vectors with their hash recorded, so only the content checks can fail."""
    path = directory / VECTORS_FILE
    with path.open("wb") as file:
        np.save(file, array, allow_pickle=allow_pickle)
    manifest = json.loads((directory / MANIFEST_FILE).read_text())
    manifest["vectors"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (directory / MANIFEST_FILE).write_text(json.dumps(manifest))


def _vectors(directory: Path) -> np.ndarray:
    return np.load(directory / VECTORS_FILE)


Tamper = Callable[[Path], None]

TAMPERED: dict[str, tuple[Tamper, CacheProblem, str]] = {
    "edited vectors": (
        lambda d: (d / VECTORS_FILE).write_bytes(
            (d / VECTORS_FILE).read_bytes()[:-4] + b"\0\0\0\0"
        ),
        CacheProblem.CORRUPT,
        "does not match the manifest",
    ),
    "not unit length": (
        lambda d: _rewrite_vectors(d, _vectors(d) * 2.0),
        CacheProblem.CORRUPT,
        "not unit length",
    ),
    "not finite": (
        lambda d: _rewrite_vectors(d, np.full_like(_vectors(d), np.nan)),
        CacheProblem.CORRUPT,
        "non-finite",
    ),
    "missing a row": (
        lambda d: _rewrite_vectors(d, _vectors(d)[:-1]),
        CacheProblem.CORRUPT,
        "wrong shape",
    ),
    "float64": (
        lambda d: _rewrite_vectors(d, _vectors(d).astype(np.float64)),
        CacheProblem.CORRUPT,
        "not float32",
    ),
    "pickled": (
        lambda d: _rewrite_vectors(d, np.array([{"a": 1}], dtype=object), allow_pickle=True),
        CacheProblem.CORRUPT,
        "unreadable",
    ),
    "other model": (
        lambda d: _rewrite_manifest(d, model="gemini-embedding-001"),
        CacheProblem.INCOMPATIBLE,
        "another model",
    ),
    "other query format": (
        lambda d: _rewrite_manifest(d, query_format="query: {query}"),
        CacheProblem.INCOMPATIBLE,
        "query format",
    ),
    "other index": (
        lambda d: _rewrite_manifest(d, index_vectors_sha256="0" * 64),
        CacheProblem.INCOMPATIBLE,
        "another embedding index",
    ),
    "other dataset version": (
        lambda d: _rewrite_manifest(d, dataset_version=1),
        CacheProblem.STALE,
        "another dataset",
    ),
    "unknown format": (
        lambda d: _rewrite_manifest(d, format_version=2),
        CacheProblem.INCOMPATIBLE,
        "unknown cache format",
    ),
    "unexpected field": (
        lambda d: _rewrite_manifest(d, questions=["Is there Wi-Fi?"]),
        CacheProblem.CORRUPT,
        "failed validation",
    ),
    "not JSON": (
        lambda d: (d / MANIFEST_FILE).write_text("{"),
        CacheProblem.CORRUPT,
        "not JSON",
    ),
    "no vectors": (
        lambda d: (d / VECTORS_FILE).unlink(),
        CacheProblem.MISSING,
        "vectors.npy not found",
    ),
}


@pytest.mark.parametrize("name", TAMPERED)
def test_a_tampered_or_mismatched_cache_is_refused(
    name: str,
    cache_dir: Path,
    dataset: Dataset,
    index_manifest: IndexManifest,
    fake: FakeEmbeddings,
) -> None:
    built_cache(cache_dir, dataset, index_manifest, fake)
    load_query_cache(cache_dir, dataset, index_manifest)  # valid before
    tamper, problem, detail = TAMPERED[name]
    tamper(cache_dir)

    with pytest.raises(QueryCacheError) as error:
        load_query_cache(cache_dir, dataset, index_manifest)

    assert error.value.problem is problem
    assert detail in str(error.value)


def test_a_changed_question_makes_the_cache_stale(
    cache_dir: Path, dataset: Dataset, index_manifest: IndexManifest, fake: FakeEmbeddings
) -> None:
    built_cache(cache_dir, dataset, index_manifest, fake)
    data = read_json(DEFAULT_DATASET)
    assert isinstance(data, dict)
    case = next(item for item in data["cases"] if item["id"] == "pol-01")
    case["question"] = "When does the kitchen take its last order?"
    changed = parse_dataset(data)

    with pytest.raises(QueryCacheError) as error:
        load_query_cache(cache_dir, changed, index_manifest)

    assert error.value.problem is CacheProblem.STALE
    assert "1 differ" in str(error.value)


def test_the_loaded_cache_is_read_only_and_answers_by_formatted_text(
    cache_dir: Path, dataset: Dataset, index_manifest: IndexManifest, fake: FakeEmbeddings
) -> None:
    built_cache(cache_dir, dataset, index_manifest, fake)

    cache = load_query_cache(cache_dir, dataset, index_manifest)

    first = retrieval_cases(dataset)[0]
    assert cache.vector_for(format_query(first.question)) is not None
    assert cache.vector_for(format_query("A question that was never embedded")) is None
    assert cache.vector_for(first.question) is None  # the raw text is not what was embedded
    with pytest.raises(ValueError, match="read-only"):
        cache.vectors[0, 0] = 0.0
