"""The offline retrieval benchmark: metric fixtures, cached vectors only, decisions,
timing, determinism and the command. Query vectors are synthetic (``FakeEmbeddings``):
these tests check the harness, not retrieval quality."""

import asyncio
import io
import itertools
import json
from pathlib import Path
from typing import Any

import httpx2
import numpy as np
import pytest
from pydantic import SecretStr

import evaluation.retrieval_eval as retrieval_eval
from app.llm.budget import WorkflowBudget, WorkflowLimits
from app.llm.errors import ErrorKind
from app.rag.corpus import Corpus
from app.rag.embeddings import GeminiEmbedder, format_query
from app.rag.index import EmbeddingIndex, IndexManifest
from evaluation.dataset import Dataset, load_dataset, retrieval_cases
from evaluation.frozen import FROZEN_INDEX_DIR, frozen_corpus
from evaluation.query_cache import (
    QueryCache,
    build_query_cache,
    load_index_for,
    load_query_cache,
    write_query_cache,
)
from evaluation.retrieval_eval import (
    METHODS,
    NOT_CACHED,
    CachedQueryEmbedder,
    EvaluationError,
    aggregate_negatives,
    aggregate_positives,
    evaluate,
    latency_summary,
    main,
    negative_metrics,
    ranking_metrics,
)

from .rag_support import GEMINI_KEY, FakeEmbeddings

ANCHOR_CASE, ANCHOR_CHUNK = "pol-01", "restaurant_policies#opening-hours"


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return frozen_corpus()


@pytest.fixture(scope="module")
def dataset() -> Dataset:
    return load_dataset()


@pytest.fixture(scope="module")
def index_and_manifest(corpus: Corpus) -> tuple[EmbeddingIndex, IndexManifest]:
    return load_index_for(FROZEN_INDEX_DIR, corpus)


@pytest.fixture(scope="module")
def cache_dir(
    tmp_path_factory: pytest.TempPathFactory,
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
) -> Path:
    """Synthetic vectors, except that pol-01's question gets its relevant chunk's vector."""
    index, manifest = index_and_manifest
    fake = FakeEmbeddings()
    anchor = next(case for case in dataset.cases if case.id == ANCHOR_CASE)
    fake.fixed[format_query(anchor.question)] = index.vectors[corpus.position[ANCHOR_CHUNK]]

    async def run() -> tuple[Any, np.ndarray]:
        async with fake.client() as client:
            embedder = GeminiEmbedder(
                api_key=SecretStr(GEMINI_KEY),
                model=manifest.model,
                dimensions=manifest.dimensions,
                client=client,
            )
            return await build_query_cache(dataset, embedder, manifest, timeout=5.0)

    cache_manifest, vectors = asyncio.run(run())
    directory = tmp_path_factory.mktemp("eval") / "cache"
    write_query_cache(directory, cache_manifest, vectors)
    return directory


@pytest.fixture(scope="module")
def cache(
    cache_dir: Path, dataset: Dataset, index_and_manifest: tuple[EmbeddingIndex, IndexManifest]
) -> QueryCache:
    return load_query_cache(cache_dir, dataset, index_and_manifest[1])


class StepTimer:
    """Every reading is 1 ms after the previous one, so each timed call takes exactly 1 ms."""

    def __init__(self) -> None:
        self._ticks = itertools.count()

    def __call__(self) -> float:
        return next(self._ticks) / 1000


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """No HTTP client may even be created (the conftest already blocks sockets)."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the benchmark must not create an HTTP client")

    monkeypatch.setattr(httpx2.AsyncClient, "__init__", refuse)
    monkeypatch.setattr(httpx2.Client, "__init__", refuse)


def run_evaluation(
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
    **options: Any,
) -> dict[str, Any]:
    index, manifest = index_and_manifest
    return evaluate(dataset, corpus, index, manifest, cache, timer=StepTimer(), **options)


# --- Metric fixtures ----------------------------------------------------------------------


def test_ranking_metrics_by_hand() -> None:
    metrics = ranking_metrics(["x", "a", "y", "b"], {"a", "b", "c"}, {"y"}, 4)

    assert metrics["relevant_ranks"] == [2, 4]
    assert metrics["precision_at_k"] == pytest.approx(2 / 4)
    assert metrics["precision_at_k_lenient"] == pytest.approx(3 / 4)  # y is acceptable
    assert metrics["recall_at_k"] == pytest.approx(2 / 3)
    assert metrics["reciprocal_rank"] == pytest.approx(1 / 2)
    assert metrics["hit"] is True
    assert metrics["returned_precision"] == pytest.approx(2 / 4)


def test_fewer_than_k_keeps_k_as_the_precision_denominator() -> None:
    short = ranking_metrics(["a"], {"a", "b"}, set(), 4)
    empty = ranking_metrics([], {"a"}, {"z"}, 4)

    assert short["precision_at_k"] == pytest.approx(1 / 4)
    assert short["returned_precision"] == pytest.approx(1.0)
    assert short["recall_at_k"] == pytest.approx(1 / 2)
    assert empty["precision_at_k"] == 0.0 and empty["recall_at_k"] == 0.0
    assert empty["reciprocal_rank"] == 0.0 and empty["hit"] is False
    assert empty["returned_precision"] is None


def test_acceptable_chunks_never_count_as_hits() -> None:
    metrics = ranking_metrics(["z"], {"a"}, {"z"}, 1)

    assert metrics["hit"] is False and metrics["reciprocal_rank"] == 0.0
    assert metrics["precision_at_k"] == 0.0 and metrics["precision_at_k_lenient"] == 1.0


@pytest.mark.parametrize(
    ("returned", "k", "relevant"),
    [(["a", "b"], 1, {"a"}), (["a", "a"], 2, {"a"}), (["a"], 0, {"a"}), (["a"], 1, set())],
)
def test_ranking_metrics_refuse_invalid_input(
    returned: list[str], k: int, relevant: set[str]
) -> None:
    with pytest.raises(ValueError):
        ranking_metrics(returned, relevant, set(), k)


def test_negative_metrics_count_chunks_outside_the_acceptable_list() -> None:
    assert negative_metrics([], {"a"}) == {
        "returned": 0,
        "unrelated": 0,
        "clean": True,
        "empty": True,
    }
    assert negative_metrics(["a"], {"a"})["clean"] is True
    assert negative_metrics(["a", "b", "c"], {"a"}) == {
        "returned": 3,
        "unrelated": 2,
        "clean": False,
        "empty": False,
    }


def test_aggregates_average_over_every_case_of_the_block() -> None:
    rows = [
        ranking_metrics(["a"], {"a"}, set(), 2),  # P 0.5, R 1, RR 1
        ranking_metrics([], {"a"}, set(), 2),  # empty: 0 everywhere
    ]
    positives = aggregate_positives(rows)
    negatives = aggregate_negatives([negative_metrics([], set()), negative_metrics(["x"], set())])

    assert positives["n"] == 2
    assert positives["precision_at_k"] == pytest.approx(0.25)
    assert positives["recall_at_k"] == pytest.approx(0.5)
    assert positives["mrr"] == pytest.approx(0.5)
    assert positives["hit_rate"] == pytest.approx(0.5)
    assert positives["returned_precision"] == pytest.approx(1.0)
    assert positives["returned_precision_n"] == 1
    assert positives["empty_results"] == 1
    assert negatives == {"n": 2, "clean_rate": 0.5, "empty_rate": 0.5, "mean_unrelated": 0.5}


def test_latency_summary_uses_the_nearest_rank_percentile() -> None:
    summary = latency_summary([float(value) for value in range(1, 21)])

    assert summary == {"n": 20, "mean_ms": 10.5, "median_ms": 10.5, "p95_ms": 19.0, "max_ms": 20.0}
    with pytest.raises(ValueError):
        latency_summary([])


# --- Cached vectors only ------------------------------------------------------------------


def test_the_cached_embedder_answers_from_the_cache_and_cannot_send(
    cache: QueryCache, dataset: Dataset
) -> None:
    embedder = CachedQueryEmbedder(cache)
    budget = WorkflowBudget(WorkflowLimits())
    question = retrieval_cases(dataset)[0].question

    hit = asyncio.run(embedder.embed(question, budget))
    miss = asyncio.run(embedder.embed("A corrected question that was never cached", budget))

    assert hit.source == "cache" and hit.vector is not None
    assert miss.vector is None and miss.reason == NOT_CACHED
    assert (embedder.hits, embedder.misses) == (1, 1)
    assert embedder.embedder.unavailable_reason() is ErrorKind.DISABLED  # no client, no key
    assert budget.calls == ()  # nothing was sent or counted


def test_the_semantic_baseline_ranks_by_the_cached_vector(
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
    no_network: None,
) -> None:
    report = run_evaluation(dataset, corpus, index_and_manifest, cache, repeats=1)

    anchor = next(case for case in report["cases"] if case["id"] == ANCHOR_CASE)
    assert anchor["methods"]["semantic"]["chunks"][0] == ANCHOR_CHUNK
    assert anchor["methods"]["semantic"]["reciprocal_rank"] == 1.0


# --- The run ------------------------------------------------------------------------------


def test_report_separates_22_positives_from_11_negatives_on_the_same_queries(
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
    no_network: None,
) -> None:
    report = run_evaluation(dataset, corpus, index_and_manifest, cache, k=4, repeats=2)

    assert report["dataset"]["positives"] == 22 and report["dataset"]["negatives"] == 11
    assert [case["id"] for case in report["cases"]] == [c.id for c in retrieval_cases(dataset)]
    assert report["settings"]["k"] == 4 and report["settings"]["repeats"] == 2
    assert report["query_cache"]["questions"] == 33
    for method in METHODS:
        block = report["aggregate"][method]
        assert block["positives"]["n"] == 22 and block["negatives"]["n"] == 11
        # Each timed call is exactly 1 ms on the step timer: the timing covers one call.
        assert block["positives"]["latency"]["median_ms"] == 1.0
        assert block["positives"]["latency"]["n"] == 22
    for case in report["cases"]:
        for method in METHODS:
            result = case["methods"][method]
            assert len(result["chunks"]) <= 4
            if method != "adaptive":
                assert len(result["chunks"]) == 4  # the baselines always return K
        if case["role"] == "positive":
            assert set(case["methods"]["semantic"]) >= {"precision_at_k", "reciprocal_rank"}
        else:
            assert "precision_at_k" not in case["methods"]["semantic"]


def test_negative_decisions_are_scored_against_the_accepted_decisions(
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
) -> None:
    report = run_evaluation(dataset, corpus, index_and_manifest, cache, repeats=1)

    negatives = [case for case in report["cases"] if case["role"] == "negative"]
    accepted = 0
    for case in negatives:
        adaptive = case["methods"]["adaptive"]
        assert adaptive["decision_accepted"] == (adaptive["decision"] in case["accepted_decisions"])
        if adaptive["decision"] != "retrieve":
            assert adaptive["chunks"] == [] and adaptive["clean"] is True
        accepted += adaptive["decision_accepted"]
    block = report["aggregate"]["adaptive"]["negatives"]
    assert block["decision_accuracy"] == pytest.approx(round(accepted / 11, 4))
    assert report["aggregate"]["semantic"]["negatives"]["decision_accuracy"] is None
    assert report["aggregate"]["hybrid_rrf"]["positives"]["decision_accuracy"] is None


def test_uncached_corrective_texts_are_reported_not_hidden(
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
) -> None:
    report = run_evaluation(dataset, corpus, index_and_manifest, cache, repeats=1)

    listed = report["aggregate"]["adaptive"]["uncached_corrective_embeddings"]
    for case in report["cases"]:
        adaptive = case["methods"]["adaptive"]
        assert (case["id"] in listed) == (adaptive["uncached_embeddings"] > 0)
        if adaptive["uncached_embeddings"]:
            assert adaptive["corrected"] is True and adaptive["semantic"] == NOT_CACHED


def test_rankings_are_reproducible_across_runs(
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
) -> None:
    def rankings(report: dict[str, Any]) -> list[object]:
        return [
            (case["id"], method, case["methods"][method]["chunks"])
            for case in report["cases"]
            for method in METHODS
        ]

    first = run_evaluation(dataset, corpus, index_and_manifest, cache, repeats=1)
    second = run_evaluation(dataset, corpus, index_and_manifest, cache, repeats=1)

    assert rankings(first) == rankings(second)
    assert first["aggregate"] == second["aggregate"]  # the step timer makes latency equal too


def test_changing_rankings_between_passes_fail_the_run(
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    real = retrieval_eval._run
    calls = itertools.count()

    async def unstable(*args: Any) -> Any:
        run = await real(*args)
        if next(calls) == 200:  # in a timed pass
            run.ids = (*reversed(run.ids), "extra")
        return run

    monkeypatch.setattr(retrieval_eval, "_run", unstable)

    with pytest.raises(EvaluationError, match="rankings differ between passes"):
        run_evaluation(dataset, corpus, index_and_manifest, cache, repeats=2)


def test_an_unreviewed_dataset_or_bad_settings_are_refused(
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
) -> None:
    pending = dataset.model_copy(update={"status": "pending_independent_review"})

    with pytest.raises(EvaluationError, match="not reviewed"):
        run_evaluation(pending, corpus, index_and_manifest, cache)
    with pytest.raises(EvaluationError, match="K must be"):
        run_evaluation(dataset, corpus, index_and_manifest, cache, k=0)
    with pytest.raises(EvaluationError, match="repeats"):
        run_evaluation(dataset, corpus, index_and_manifest, cache, repeats=0)


# --- The command --------------------------------------------------------------------------


def test_command_writes_the_report_without_network_or_settings(
    cache_dir: Path, tmp_path: Path, no_network: None
) -> None:
    output = tmp_path / "report.json"
    out = io.StringIO()

    code = main(
        ["--cache-dir", str(cache_dir), "--output", str(output), "--repeats", "1"],
        timer=StepTimer(),
        stdout=out,
    )

    assert code == 0
    report = json.loads(output.read_text())
    assert report["format"] == "baratie-retrieval-eval-report"
    assert report["dataset"]["status"] == "reviewed"
    assert "Positives (n=22), K=4" in out.getvalue()
    assert f"Wrote {output}" in out.getvalue()
    assert not hasattr(retrieval_eval, "load_settings")  # never reads settings or keys


def test_command_without_a_valid_cache_fails_closed(tmp_path: Path) -> None:
    output = tmp_path / "report.json"
    err = io.StringIO()

    code = main(["--cache-dir", str(tmp_path / "none"), "--output", str(output)], stderr=err)

    assert code == 1
    assert "query cache missing" in err.getvalue()
    assert "python -m evaluation.query_cache build --live" in err.getvalue()
    assert not output.exists()
