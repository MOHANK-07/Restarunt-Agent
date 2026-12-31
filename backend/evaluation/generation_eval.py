"""Optional generation evaluation: the knowledge answerer with a live model. Opt-in and bounded.

It runs ``KnowledgeAnswerer.answer`` with the app's model router (Cerebras first,
Gemini as the fallback) on the 22 retrieval positives, with retrieval on the cached
query vectors (no embedding request). Only descriptive topics reach the model; rule
sections, allergy questions and live-data questions are quoted or deflected without a
call, exactly as for customers.

**Opt-in.** Without ``--live`` it is a dry run: it validates the dataset, index and
cache and prints the bound on provider calls. It reads no settings and sends nothing.
``--live`` reads the keys through ``app.config.load_settings`` (``CEREBRAS_API_KEY``,
``GEMINI_API_KEY``), like ``python -m app.rag ask --live``.

**Bounded.** Each case gets at most one generative call plus the configured provider
fallback (``BARATIE_MAX_PROVIDER_FALLBACKS``, 0 or 1), and no embedding request. A case
starts only if its worst case still fits ``--max-calls`` (default 22, at most 44), so the
run never sends more than that. Remaining cases are listed as skipped.

**Measured, deterministically:** how each answer was produced (model, quoted,
extractive, abstained), provider calls, fallbacks and failures, reported tokens, the
answerer's own validation rejections (deterministic heuristics, not a faithfulness
score), citations against the relevant and acceptable labels, and the case's text
constraints (``mentions_*``, ``cites_any``). **Not measured:** answer relevance and
faithfulness, which need a judge; the report says so instead of giving a number.

    uv run python -m evaluation.generation_eval                  # dry run
    uv run python -m evaluation.generation_eval --live --max-calls 22
"""

import argparse
import asyncio
import json
import statistics
import sys
import time
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, TextIO

import httpx2

from app.config import ConfigurationError, Settings, load_settings
from app.llm.budget import WorkflowBudget, WorkflowLimits
from app.llm.cerebras import CerebrasAdapter
from app.llm.gemini import GeminiAdapter
from app.llm.router import LLMRouter
from app.rag.answer import KnowledgeAnswer, KnowledgeAnswerer
from app.rag.corpus import Corpus, KnowledgeDataError
from app.rag.embeddings import embedding_client
from app.rag.index import EmbeddingIndex, EmbeddingIndexError
from app.rag.retrieval import BM25Index, KnowledgeRetriever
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
from evaluation.retrieval_eval import REPORTS_DIR, CachedQueryEmbedder

REPORT_FORMAT = "baratie-generation-eval-report"
REPORT_FORMAT_VERSION = 1
DEFAULT_MAX_CALLS = 22
HARD_MAX_CALLS = 44
NOT_MEASURED = {
    "answer_relevance": None,
    "faithfulness": None,
    "reason": "Not measured: no judge model is run. The answerer's validation problems are "
    "deterministic heuristics, not a faithfulness score.",
}

Timer = Callable[[], float]


class EvaluationError(Exception):
    """The evaluation cannot run as specified. Nothing is sent or written."""


def generation_cases(dataset: Dataset) -> list[Case]:
    return [case for case in retrieval_cases(dataset) if case.retrieval.eligible]


def calls_per_case(fallbacks: int) -> int:
    return 1 + fallbacks


def build_router(settings: Settings, client: httpx2.AsyncClient) -> LLMRouter:
    """The app's router: Cerebras, then Gemini, with the configured models and limits."""
    return LLMRouter(
        (
            CerebrasAdapter(
                api_key=settings.cerebras_api_key, model=settings.cerebras_model, client=client
            ),
            GeminiAdapter(
                api_key=settings.gemini_api_key, model=settings.gemini_model, client=client
            ),
        ),
        request_timeout_seconds=float(settings.ai_request_timeout_seconds),
        max_output_tokens=settings.max_output_tokens,
    )


def _text_checks(case: Case, answer: KnowledgeAnswer) -> list[dict[str, Any]]:
    text = f"{answer.text}\n{answer.references}".casefold()
    cited = {citation.chunk_id for citation in answer.citations}
    results = []
    for constraint in case.constraints:
        if constraint.type == "mentions_all":
            ok = all(value.casefold() in text for value in constraint.values)
        elif constraint.type == "mentions_any":
            ok = any(value.casefold() in text for value in constraint.values)
        elif constraint.type == "cites_any":
            ok = bool(cited & set(constraint.chunks))
        else:
            continue  # the other constraints need the whole turn (routing_eval)
        results.append({"type": constraint.type, "passed": ok})
    return results


async def run_generation(
    dataset: Dataset,
    corpus: Corpus,
    index: EmbeddingIndex,
    cache: QueryCache,
    router: LLMRouter,
    *,
    max_cases: int,
    max_calls: int,
    fallbacks: int,
    timer: Timer = time.perf_counter,
) -> list[dict[str, Any]]:
    retriever = KnowledgeRetriever(
        corpus, index=index, query_embedder=CachedQueryEmbedder(cache), bm25=BM25Index(corpus)
    )
    answerer = KnowledgeAnswerer(retriever, router)
    rows: list[dict[str, Any]] = []
    spent = 0
    for case in generation_cases(dataset)[:max_cases]:
        if spent + calls_per_case(fallbacks) > max_calls:
            rows.append({"id": case.id, "skipped": "call bound reached"})
            continue
        budget = WorkflowBudget(
            WorkflowLimits(
                # Every provider call counts, the fallback included.
                max_generative_calls=calls_per_case(fallbacks),
                max_provider_fallbacks=fallbacks,
                max_embedding_requests=0,
            )
        )
        started = timer()
        answer = await answerer.answer(case.question, budget)
        elapsed = (timer() - started) * 1000
        spent += budget.provider_calls
        cited = [citation.chunk_id for citation in answer.citations]
        relevant, acceptable = set(case.retrieval.relevant), set(case.retrieval.acceptable)
        rows.append(
            {
                "id": case.id,
                "category": case.category,
                "question": case.question,
                "status": answer.status,
                "generation": answer.generation,
                "provider": answer.provider,
                "model": answer.model,
                "problems": list(answer.problems),
                "fallback_reason": answer.fallback_reason,
                "quote_reason": answer.quote_reason,
                "answer": answer.text,
                "cited": cited,
                "cited_relevant": [chunk for chunk in cited if chunk in relevant],
                "cited_acceptable": [chunk for chunk in cited if chunk in acceptable],
                "text_checks": _text_checks(case, answer),
                "calls": [
                    {
                        "provider": call.provider,
                        "model": call.model,
                        "outcome": str(call.outcome),
                        "fallback": call.fallback,
                        "duration_ms": call.duration_ms,
                        "input_tokens": call.usage.input_tokens,
                        "output_tokens": call.usage.output_tokens,
                    }
                    for call in budget.calls
                ],
                "elapsed_ms": round(elapsed, 3),
            }
        )
    return rows


def _tokens(calls: Sequence[Mapping[str, Any]], field: str) -> int | None:
    values = [call[field] for call in calls]
    return None if any(value is None for value in values) else sum(values)


def aggregate(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    run = [row for row in rows if "skipped" not in row]
    calls = [call for row in run for call in row["calls"]]
    cited = [chunk for row in run for chunk in row["cited"]]
    lenient = sum(len(row["cited_relevant"]) + len(row["cited_acceptable"]) for row in run)
    checks = [check for row in run for check in row["text_checks"]]
    model_rows = [row for row in run if row["generation"] == "llm"]
    return {
        "cases_run": len(run),
        "cases_skipped": [row["id"] for row in rows if "skipped" in row],
        "provider_calls": len(calls),
        "provider_failures": sum(1 for call in calls if call["outcome"] != "ok"),
        "fallback_calls": sum(1 for call in calls if call["fallback"]),
        "input_tokens": _tokens(calls, "input_tokens"),
        "output_tokens": _tokens(calls, "output_tokens"),
        "generation": dict(Counter(row["generation"] for row in run)),
        "status": dict(Counter(row["status"] for row in run)),
        "model_answers_accepted": sum(
            1 for row in model_rows if row["status"] == "answered" and not row["problems"]
        ),
        "validation_rejections": sum(1 for row in run if row["problems"]),
        "validation_problems": dict(Counter(p for row in run for p in row["problems"])),
        "fallback_reasons": dict(
            Counter(row["fallback_reason"] for row in run if row["fallback_reason"])
        ),
        "citations": {
            "cited": len(cited),
            "relevant_share": round(sum(len(r["cited_relevant"]) for r in run) / len(cited), 4)
            if cited
            else None,
            "relevant_or_acceptable_share": round(lenient / len(cited), 4) if cited else None,
            "cases_citing_relevant": sum(1 for row in run if row["cited_relevant"]),
        },
        "text_constraints": {
            "n": len(checks),
            "passed": sum(1 for check in checks if check["passed"]),
        },
        "model_call_latency_ms": {
            "n": len(calls),
            "median": statistics.median([c["duration_ms"] for c in calls]) if calls else None,
            "max": max((c["duration_ms"] for c in calls), default=None),
        },
        "llm_judged": NOT_MEASURED,
    }


def report_for(
    dataset: Dataset,
    corpus: Corpus,
    rows: Sequence[Mapping[str, Any]],
    *,
    settings: Settings,
    max_calls: int,
    now: Callable[[], datetime] = lambda: datetime.now(UTC),
) -> dict[str, Any]:
    return {
        "format": REPORT_FORMAT,
        "format_version": REPORT_FORMAT_VERSION,
        "generated_at": now().isoformat(timespec="seconds").replace("+00:00", "Z"),
        "dataset": {
            "name": dataset.name,
            "version": dataset.version,
            "content_fingerprint": content_fingerprint(dataset),
        },
        "corpus": {"knowledge_version": corpus.version},
        "settings": {
            "providers": ["cerebras", "gemini"],
            "cerebras_model": settings.cerebras_model,
            "gemini_model": settings.gemini_model,
            "configured": {
                "cerebras": settings.cerebras_api_key is not None,
                "gemini": settings.gemini_api_key is not None,
            },
            "max_calls": max_calls,
            "max_provider_fallbacks": settings.max_provider_fallbacks,
            "embedding_requests": 0,
        },
        "aggregate": aggregate(rows),
        "cases": list(rows),
    }


def default_output(dataset: Dataset) -> Path:
    return REPORTS_DIR / f"generation_{dataset.name}_v{dataset.version}.json"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m evaluation.generation_eval",
        description="Optional, bounded generation evaluation. A dry run without --live.",
    )
    parser.add_argument("--live", action="store_true", help="send model requests (needs a key)")
    parser.add_argument("--max-cases", type=int, default=None, help="default: all 22 positives")
    parser.add_argument(
        "--max-calls",
        type=int,
        default=DEFAULT_MAX_CALLS,
        help=f"provider calls for the whole run (default {DEFAULT_MAX_CALLS}, "
        f"at most {HARD_MAX_CALLS})",
    )
    parser.add_argument("--cache-dir", type=Path, default=DEFAULT_CACHE_DIR)
    parser.add_argument("--index-dir", type=Path, default=FROZEN_INDEX_DIR)
    parser.add_argument("--output", type=Path, help="report path (default: evaluation/reports)")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    timer: Timer = time.perf_counter,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """``settings`` and ``transport`` replace the environment and the network in tests."""
    out, err = stdout or sys.stdout, stderr or sys.stderr
    args = _parser().parse_args(argv)
    try:
        dataset = load_dataset()
        if dataset.status != "reviewed":
            raise EvaluationError("the dataset is not reviewed; it cannot be scored yet")
        cases = generation_cases(dataset)
        max_cases = len(cases) if args.max_cases is None else args.max_cases
        if not 1 <= max_cases <= len(cases):
            raise EvaluationError(f"--max-cases must be 1 to {len(cases)}")
        if not 1 <= args.max_calls <= HARD_MAX_CALLS:
            raise EvaluationError(f"--max-calls must be 1 to {HARD_MAX_CALLS}")
        corpus = frozen_corpus()
        index, index_manifest = load_index_for(args.index_dir.expanduser(), corpus)
        cache = load_query_cache(args.cache_dir.expanduser(), dataset, index_manifest)
    except QueryCacheError as exc:
        print(f"{exc}. Build it with: python -m evaluation.query_cache build --live", file=err)
        return 1
    except (DatasetError, KnowledgeDataError, EmbeddingIndexError, EvaluationError) as exc:
        print(f"evaluation not run, nothing sent: {exc}", file=err)
        return 1 if not isinstance(exc, EvaluationError) else 2
    print(
        f"{dataset.name} v{dataset.version}: {max_cases} of {len(cases)} knowledge positives. "
        f"At most 1 generative call plus the provider fallback per case, and at most "
        f"{args.max_calls} provider calls in total. No embedding request (cached vectors).",
        file=out,
    )
    if not args.live:
        print("Dry run: nothing was sent or written. Add --live to run it.", file=out)
        return 0
    if settings is None:
        try:
            settings = load_settings()
        except ConfigurationError as exc:
            print(str(exc), file=err)
            return 2
    if settings.cerebras_api_key is None and settings.gemini_api_key is None:
        print("--live needs CEREBRAS_API_KEY or GEMINI_API_KEY", file=err)
        return 2

    async def run() -> list[dict[str, Any]]:
        timeout = float(settings.ai_request_timeout_seconds)
        async with embedding_client(timeout=timeout, transport=transport) as client:
            return await run_generation(
                dataset,
                corpus,
                index,
                cache,
                build_router(settings, client),
                max_cases=max_cases,
                max_calls=args.max_calls,
                fallbacks=settings.max_provider_fallbacks,
                timer=timer,
            )

    rows = asyncio.run(run())
    report = report_for(dataset, corpus, rows, settings=settings, max_calls=args.max_calls)
    path = (args.output or default_output(dataset)).expanduser()
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp")
    temporary.write_text(json.dumps(report, indent=1, ensure_ascii=False) + "\n", "utf-8")
    temporary.replace(path)
    summary = report["aggregate"]
    print(
        f"Ran {summary['cases_run']} cases with {summary['provider_calls']} provider calls "
        f"({summary['provider_failures']} failed). Generation: {summary['generation']}. "
        f"Model answers accepted: {summary['model_answers_accepted']}; validation "
        f"rejections: {summary['validation_rejections']}. Relevance and faithfulness: not "
        f"measured.",
        file=out,
    )
    print(f"Wrote {path}.", file=out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
