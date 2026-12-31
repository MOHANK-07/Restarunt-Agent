"""Offline retrieval benchmark: basic semantic, hybrid BM25 + semantic (RRF) and adaptive.

All three run in one process on the same corpus, embedding index, questions, K and
cached query vectors (``evaluation.query_cache``):

- ``semantic``: ``KnowledgeRetriever.search(mode=SEMANTIC)``, cosine top K.
- ``hybrid_rrf``: ``KnowledgeRetriever.search(mode=HYBRID)``, BM25 and cosine fused by
  RRF (k = 60), top K. Neither baseline has analysis, filters, reranking or a gate.
- ``adaptive``: ``KnowledgeRetriever.retrieve``, the pipeline the assistant uses, with
  its decision, rewrite, filters, RRF, reranking, relevance gate and corrective cycle.
  Its evidence, in order, cut to the first K.

Query vectors come only from the cache, through ``CachedQueryEmbedder``, which holds
no HTTP client: no request can be sent. A baseline that does not get its cached
vector fails the run. The adaptive pipeline embeds a different text only in its
corrective cycle, after spelling corrections; that text is not one of the cached
questions, so that cycle runs by keyword (its documented fallback) and the case
records ``not_cached``. The report counts these cases.

The README (section "Retrieval benchmark") explains the metrics, the denominators and
the timing protocol. Nothing here runs at startup, and nothing reads settings or keys.

    uv run python -m evaluation.retrieval_eval            # K = 4, 5 timed repeats
    uv run python -m evaluation.retrieval_eval --k 4 --repeats 5 --output path.json
"""

import argparse
import asyncio
import json
import math
import platform
import statistics
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, TextIO

import numpy as np

from app.llm.budget import WorkflowBudget, WorkflowLimits
from app.rag.corpus import Corpus, KnowledgeDataError
from app.rag.embeddings import GeminiEmbedder, format_query
from app.rag.index import EmbeddingIndex, EmbeddingIndexError, IndexManifest
from app.rag.retrieval import (
    CANDIDATES_PER_LIST,
    MAX_EVIDENCE,
    RERANKER,
    RRF_K,
    BM25Index,
    KnowledgeRetriever,
    RetrievalMode,
)
from app.rag.semantic import QueryEmbedder, QueryVector
from evaluation.dataset import (
    Case,
    Dataset,
    DatasetError,
    content_fingerprint,
    load_dataset,
    retrieval_cases,
)
from evaluation.frozen import FROZEN_INDEX_DIR, frozen_corpus
from evaluation.query_cache import (
    DEFAULT_CACHE_DIR,
    QueryCache,
    QueryCacheError,
    load_index_for,
    load_query_cache,
)

REPORT_FORMAT = "baratie-retrieval-eval-report"
REPORT_FORMAT_VERSION = 1
REPORTS_DIR = Path(__file__).resolve().parent / "reports"
METHODS = ("semantic", "hybrid_rrf", "adaptive")
DEFAULT_K = MAX_EVIDENCE  # the most evidence the adaptive pipeline passes on
DEFAULT_REPEATS = 5
MAX_K = 20
MAX_REPEATS = 50
NOT_CACHED = "not_cached"

Method = Literal["semantic", "hybrid_rrf", "adaptive"]
Timer = Callable[[], float]


class EvaluationError(Exception):
    """The benchmark cannot run as specified. Nothing is written."""


# --- Query vectors from the cache only ----------------------------------------------------


class CachedQueryEmbedder(QueryEmbedder):
    """A ``QueryEmbedder`` that answers from the query cache and can never send a request.

    The wrapped ``GeminiEmbedder`` has no client and no key. A text that is not in the
    cache gets no vector, with the reason ``not_cached``.
    """

    def __init__(self, cache: QueryCache) -> None:
        manifest = cache.manifest
        super().__init__(
            GeminiEmbedder(
                api_key=None, model=manifest.model, dimensions=manifest.dimensions, client=None
            ),
            cache_size=0,
            timeout_seconds=1.0,
        )
        self.query_cache = cache
        self.misses = 0

    def unavailable_reason(self) -> str | None:
        return None  # the cache answers; nothing is ever sent

    async def embed(self, query: str, budget: WorkflowBudget) -> QueryVector:
        vector = self.query_cache.vector_for(format_query(query))
        if vector is None:
            self.misses += 1
            return QueryVector(None, None, NOT_CACHED)
        self.hits += 1
        return QueryVector(vector, "cache", None)


# --- Metrics ------------------------------------------------------------------------------


def ranking_metrics(
    returned: Sequence[str], relevant: Iterable[str], acceptable: Iterable[str], k: int
) -> dict[str, object]:
    """One positive case. ``returned`` is already cut to the first K, best first.

    - precision@K: relevant returned / K (fixed denominator, also when fewer are returned);
    - lenient precision@K: relevant or acceptable returned / K;
    - recall@K: relevant returned / all relevant;
    - reciprocal rank: 1 / rank of the first relevant chunk, 0 if none in the top K;
    - hit: at least one relevant chunk in the top K;
    - returned precision: relevant returned / returned, None when nothing is returned.
    """
    if k < 1 or len(returned) > k or len(set(returned)) != len(returned):
        raise ValueError("returned must hold at most K distinct chunks")
    relevant_set, acceptable_set = set(relevant), set(acceptable)
    if not relevant_set:
        raise ValueError("a positive case has relevant chunks")
    found = [chunk for chunk in returned if chunk in relevant_set]
    lenient = [chunk for chunk in returned if chunk in relevant_set | acceptable_set]
    ranks = [rank for rank, chunk in enumerate(returned, start=1) if chunk in relevant_set]
    return {
        "returned": len(returned),
        "relevant_ranks": ranks,
        "precision_at_k": len(found) / k,
        "precision_at_k_lenient": len(lenient) / k,
        "recall_at_k": len(found) / len(relevant_set),
        "reciprocal_rank": 1 / ranks[0] if ranks else 0.0,
        "hit": bool(ranks),
        "returned_precision": len(found) / len(returned) if returned else None,
    }


def negative_metrics(returned: Sequence[str], acceptable: Iterable[str]) -> dict[str, object]:
    """One negative case: chunks returned that are not even related are unrelated evidence."""
    acceptable_set = set(acceptable)
    unrelated = [chunk for chunk in returned if chunk not in acceptable_set]
    return {
        "returned": len(returned),
        "unrelated": len(unrelated),
        "clean": not unrelated,
        "empty": not returned,
    }


def latency_summary(values: Sequence[float]) -> dict[str, float | int]:
    """Mean, median, nearest-rank 95th percentile and maximum, in milliseconds."""
    if not values:
        raise ValueError("no latencies")
    ordered = sorted(values)
    p95 = ordered[max(0, math.ceil(0.95 * len(ordered)) - 1)]
    return {
        "n": len(ordered),
        "mean_ms": round(statistics.fmean(ordered), 3),
        "median_ms": round(statistics.median(ordered), 3),
        "p95_ms": round(p95, 3),
        "max_ms": round(ordered[-1], 3),
    }


def _mean(values: Sequence[float]) -> float:
    return round(statistics.fmean(values), 4) if values else 0.0


def aggregate_positives(rows: Sequence[dict[str, object]]) -> dict[str, object]:
    """Means over every positive case (empty results count as 0). Returned precision is the
    mean over cases that returned something, with that count."""
    returned = [row["returned_precision"] for row in rows if row["returned_precision"] is not None]
    return {
        "n": len(rows),
        "precision_at_k": _mean([row["precision_at_k"] for row in rows]),
        "precision_at_k_lenient": _mean([row["precision_at_k_lenient"] for row in rows]),
        "recall_at_k": _mean([row["recall_at_k"] for row in rows]),
        "mrr": _mean([row["reciprocal_rank"] for row in rows]),
        "hit_rate": _mean([1.0 if row["hit"] else 0.0 for row in rows]),
        "returned_precision": _mean(returned),
        "returned_precision_n": len(returned),
        "empty_results": sum(1 for row in rows if not row["returned"]),
    }


def aggregate_negatives(rows: Sequence[dict[str, object]]) -> dict[str, object]:
    return {
        "n": len(rows),
        "clean_rate": _mean([1.0 if row["clean"] else 0.0 for row in rows]),
        "empty_rate": _mean([1.0 if row["empty"] else 0.0 for row in rows]),
        "mean_unrelated": _mean([row["unrelated"] for row in rows]),
    }


# --- Running ------------------------------------------------------------------------------


@dataclass
class _Run:
    ids: tuple[str, ...]
    details: dict[str, object] = field(default_factory=dict)


def _budget() -> WorkflowBudget:
    return WorkflowBudget(WorkflowLimits())  # the defaults; a fresh budget per question


async def _run(retriever: KnowledgeRetriever, method: Method, question: str, k: int) -> _Run:
    if method == "adaptive":
        before = _misses(retriever)
        result = await retriever.retrieve(question, _budget())
        evidence = [item.chunk.id for item in result.evidence]
        return _Run(
            tuple(evidence[:k]),
            {
                "decision": result.analysis.decision,
                "grade": result.grade,
                "method": result.method,
                "semantic": result.semantic,
                "cycles": result.cycles,
                "corrected": result.corrected,
                "evidence_total": len(evidence),
                "uncached_embeddings": _misses(retriever) - before,
            },
        )
    mode = RetrievalMode.SEMANTIC if method == "semantic" else RetrievalMode.HYBRID
    result = await retriever.search(question, _budget(), mode=mode, top_k=k)
    if result.semantic != "cache":
        raise EvaluationError(f"{method}: no cached query vector ({result.semantic})")
    return _Run(tuple(hit.chunk.id for hit in result.hits))


def _misses(retriever: KnowledgeRetriever) -> int:
    embedder = retriever.query_embedder
    return embedder.misses if isinstance(embedder, CachedQueryEmbedder) else 0


async def _measure(
    retriever: KnowledgeRetriever,
    cases: Sequence[Case],
    *,
    k: int,
    repeats: int,
    timer: Timer,
) -> tuple[dict[tuple[str, str], _Run], dict[tuple[str, str], list[float]]]:
    """One untimed warm-up pass, then ``repeats`` timed passes in the same order (case by
    case, the three methods in turn). Every pass must return the same rankings."""
    first: dict[tuple[str, str], _Run] = {}
    for case in cases:
        for method in METHODS:
            first[(case.id, method)] = await _run(retriever, method, case.question, k)
    times: dict[tuple[str, str], list[float]] = {key: [] for key in first}
    for _ in range(repeats):
        for case in cases:
            for method in METHODS:
                started = timer()
                run = await _run(retriever, method, case.question, k)
                times[(case.id, method)].append((timer() - started) * 1000)
                if run.ids != first[(case.id, method)].ids:
                    raise EvaluationError(f"{case.id} {method}: rankings differ between passes")
    return first, times


def evaluate(
    dataset: Dataset,
    corpus: Corpus,
    index: EmbeddingIndex,
    index_manifest: IndexManifest,
    cache: QueryCache,
    *,
    k: int = DEFAULT_K,
    repeats: int = DEFAULT_REPEATS,
    timer: Timer = time.perf_counter,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    """The report: settings, per-case results and aggregates. Raises ``EvaluationError``."""
    if dataset.status != "reviewed":
        raise EvaluationError("the dataset is not reviewed; it cannot be scored yet")
    if not 1 <= k <= MAX_K or not 1 <= repeats <= MAX_REPEATS:
        raise EvaluationError(f"K must be 1 to {MAX_K} and repeats 1 to {MAX_REPEATS}")
    embedder = CachedQueryEmbedder(cache)
    retriever = KnowledgeRetriever(
        corpus, index=index, query_embedder=embedder, bm25=BM25Index(corpus)
    )
    cases = retrieval_cases(dataset)
    runs, times = asyncio.run(_measure(retriever, cases, k=k, repeats=repeats, timer=timer))

    per_case: list[dict[str, object]] = []
    rows: dict[str, dict[str, list[dict[str, object]]]] = {
        method: {"positive": [], "negative": []} for method in METHODS
    }
    latencies: dict[str, dict[str, list[float]]] = {
        method: {"positive": [], "negative": []} for method in METHODS
    }
    for case in cases:
        labels = case.retrieval
        role = "positive" if labels.eligible else "negative"
        results: dict[str, object] = {}
        for method in METHODS:
            run = runs[(case.id, method)]
            if role == "positive":
                metrics = ranking_metrics(run.ids, labels.relevant, labels.acceptable, k)
            else:
                metrics = negative_metrics(run.ids, labels.acceptable)
            if method == "adaptive":
                decision = run.details["decision"]
                metrics["decision_accepted"] = decision in labels.decisions
            latency = statistics.median(times[(case.id, method)])
            rows[method][role].append(metrics)
            latencies[method][role].append(latency)
            results[method] = {
                "chunks": list(run.ids),
                **metrics,
                **run.details,
                "latency_ms": round(latency, 3),
            }
        per_case.append(
            {
                "id": case.id,
                "category": case.category,
                "role": role,
                "question": case.question,
                "relevant": list(labels.relevant),
                "acceptable": list(labels.acceptable),
                "accepted_decisions": list(labels.decisions),
                "methods": results,
            }
        )

    aggregate: dict[str, dict[str, Any]] = {}
    for method in METHODS:
        positives = aggregate_positives(rows[method]["positive"])
        negatives = aggregate_negatives(rows[method]["negative"])
        positives["latency"] = latency_summary(latencies[method]["positive"])
        negatives["latency"] = latency_summary(latencies[method]["negative"])
        if method == "adaptive":
            for block, role in ((positives, "positive"), (negatives, "negative")):
                block["decision_accuracy"] = _mean(
                    [1.0 if row["decision_accepted"] else 0.0 for row in rows[method][role]]
                )
        else:
            positives["decision_accuracy"] = None  # no decision step
            negatives["decision_accuracy"] = None
        aggregate[method] = {"positives": positives, "negatives": negatives}
    adaptive_runs = [runs[(case.id, "adaptive")].details for case in cases]
    aggregate["adaptive"]["corrective_cycles"] = sum(
        1 for details in adaptive_runs if details["corrected"]
    )
    uncached = [
        case.id for case in cases if runs[(case.id, "adaptive")].details["uncached_embeddings"]
    ]
    aggregate["adaptive"]["uncached_corrective_embeddings"] = uncached

    manifest = cache.manifest
    return {
        "format": REPORT_FORMAT,
        "format_version": REPORT_FORMAT_VERSION,
        "generated_at": now().isoformat(timespec="seconds").replace("+00:00", "Z"),
        "dataset": {
            "name": dataset.name,
            "version": dataset.version,
            "status": dataset.status,
            "content_fingerprint": content_fingerprint(dataset),
            "positives": len(rows["adaptive"]["positive"]),
            "negatives": len(rows["adaptive"]["negative"]),
        },
        "corpus": {"knowledge_version": corpus.version, "chunks": len(corpus.chunks)},
        "index": {
            "model": index.model,
            "dimensions": index.dimensions,
            "built_at": index.built_at,
            "vectors_sha256": index_manifest.vectors.sha256,
        },
        "query_cache": {
            "manifest_sha256": cache.manifest_sha256,
            "built_at": manifest.built_at,
            "questions": len(manifest.queries),
        },
        "settings": {
            "k": k,
            "repeats": repeats,
            "warmup_passes": 1,
            "rrf_k": RRF_K,
            "candidates_per_list": CANDIDATES_PER_LIST,
            "reranker": RERANKER,
            "max_evidence": MAX_EVIDENCE,
            "methods": list(METHODS),
        },
        "environment": {
            "python": platform.python_version(),
            "numpy": np.__version__,
            "machine": platform.machine(),
            "system": platform.system(),
        },
        "rules": RULES,
        "aggregate": aggregate,
        "cases": per_case,
    }


RULES = {
    "relevant": "Chunks that state the reference's facts. Only these count for precision, "
    "recall, reciprocal rank and hits.",
    "acceptable": "Related chunks: never counted as hits, but counted as correct by lenient "
    "precision, and not counted as unrelated evidence for negatives.",
    "precision_at_k": "Relevant chunks in the top K divided by K, also when fewer than K are "
    "returned (the adaptive pipeline may return fewer).",
    "returned_precision": "Relevant chunks divided by chunks returned, over cases that "
    "returned at least one; the count is reported.",
    "means": "Every aggregate is a mean over all cases of its block (22 positives, 11 "
    "negatives); a case with no results counts as 0.",
    "adaptive_top_k": "The adaptive pipeline's evidence in its own order (allergy notice "
    "sections last), cut to the first K.",
    "negatives": "Unrelated evidence: returned chunks outside the case's acceptable list. "
    "Clean: none. Baselines always return K chunks and have no decision step.",
    "decision_accuracy": "Adaptive only: the retrieval decision is one of the case's accepted "
    "decisions.",
    "latency": "Wall-clock time of one retrieval call in this process (perf_counter), after "
    "one untimed warm-up pass; the per-case value is the median of the timed repeats. "
    "Query vectors come from the cache, so no embedding request is included.",
}


# --- Report -------------------------------------------------------------------------------


def default_output(dataset: Dataset, k: int) -> Path:
    return REPORTS_DIR / f"retrieval_{dataset.name}_v{dataset.version}_k{k}.json"


def write_report(report: dict[str, Any], path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", "utf-8")
    temporary.replace(path)


def summary_table(report: dict[str, Any]) -> str:
    aggregate = report["aggregate"]
    k = report["settings"]["k"]
    lines = [
        f"Positives (n={report['dataset']['positives']}), K={k}:",
        f"{'method':<11} {'P@K':>6} {'P@K len':>8} {'R@K':>6} {'MRR':>6} {'hit':>6} "
        f"{'empty':>5} {'p50 ms':>8} {'p95 ms':>8}",
    ]
    for method in METHODS:
        p = aggregate[method]["positives"]
        lines.append(
            f"{method:<11} {p['precision_at_k']:>6.3f} {p['precision_at_k_lenient']:>8.3f} "
            f"{p['recall_at_k']:>6.3f} {p['mrr']:>6.3f} {p['hit_rate']:>6.3f} "
            f"{p['empty_results']:>5} {p['latency']['median_ms']:>8.3f} "
            f"{p['latency']['p95_ms']:>8.3f}"
        )
    lines += [
        f"Negatives (n={report['dataset']['negatives']}):",
        f"{'method':<11} {'clean':>6} {'empty':>6} {'unrel':>6} {'decision':>8}",
    ]
    for method in METHODS:
        n = aggregate[method]["negatives"]
        decision = "-" if n["decision_accuracy"] is None else f"{n['decision_accuracy']:.3f}"
        lines.append(
            f"{method:<11} {n['clean_rate']:>6.3f} {n['empty_rate']:>6.3f} "
            f"{n['mean_unrelated']:>6.2f} {decision:>8}"
        )
    adaptive = aggregate["adaptive"]
    uncached = adaptive["uncached_corrective_embeddings"]
    lines.append(
        f"Adaptive: {adaptive['corrective_cycles']} corrective cycles; "
        f"{len(uncached)} ran keyword-only because their corrected text is not cached"
        + (f" ({', '.join(uncached)})." if uncached else ".")
    )
    return "\n".join(lines)


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation.retrieval_eval",
        description="Offline retrieval benchmark on cached query vectors. Sends nothing.",
    )
    parser.add_argument("--k", type=int, default=DEFAULT_K, help=f"default {DEFAULT_K}")
    parser.add_argument(
        "--repeats", type=int, default=DEFAULT_REPEATS, help=f"default {DEFAULT_REPEATS}"
    )
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--index-dir", type=Path, default=FROZEN_INDEX_DIR)
    parser.add_argument("--output", type=Path, help="report path (default: evaluation/reports)")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    timer: Timer = time.perf_counter,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    out, err = stdout or sys.stdout, stderr or sys.stderr
    args = _parser().parse_args(argv)
    try:
        dataset = load_dataset()
        corpus = frozen_corpus()
        index, index_manifest = load_index_for(args.index_dir.expanduser(), corpus)
        cache = load_query_cache(args.cache_dir.expanduser(), dataset, index_manifest)
        report = evaluate(
            dataset,
            corpus,
            index,
            index_manifest,
            cache,
            k=args.k,
            repeats=args.repeats,
            timer=timer,
        )
    except QueryCacheError as exc:
        print(
            f"{exc} ({args.cache_dir}). Build it with: "
            "python -m evaluation.query_cache build --live",
            file=err,
        )
        return 1
    except (DatasetError, KnowledgeDataError, EmbeddingIndexError, EvaluationError) as exc:
        print(f"evaluation not run, nothing written: {exc}", file=err)
        return 1
    path = (args.output or default_output(dataset, args.k)).expanduser()
    write_report(report, path)
    print(summary_table(report), file=out)
    print(f"Wrote {path}.", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
