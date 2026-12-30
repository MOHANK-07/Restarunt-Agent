"""Offline commands for the knowledge embedding index.

    uv run python -m app.rag build                 # dry run: check the corpus, send nothing
    uv run python -m app.rag build --live          # embed every chunk, write the index
    uv run python -m app.rag check                 # check the written index, offline
    uv run python -m app.rag query --live "Is there Wi-Fi?"   # one query embedding, top 5
    uv run python -m app.rag ask "Can I pay by UPI?"          # offline: keyword + extract
    uv run python -m app.rag ask --live "Can I pay by UPI?"   # hybrid retrieval + one answer

Only ``--live`` sends requests: embeddings to Gemini with ``GEMINI_API_KEY``, and for
``ask`` one generative call through the router (Cerebras or Gemini). It is the
operator's explicit switch for these commands, so ``BARATIE_AI_LIVE_CALLS`` (which
guards customer traffic) does not apply. The server never runs any of this.

Exit codes: 0 done, 1 failed (provider error, invalid index or knowledge), 2 usage
or configuration error. Messages name settings but never print the key.
"""

import argparse
import asyncio
import math
import sys
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import TextIO

import httpx2
import numpy as np

from app.config import ConfigurationError, Settings, load_settings
from app.llm.budget import WorkflowBudget, WorkflowLimits
from app.llm.cerebras import CerebrasAdapter
from app.llm.errors import ProviderError
from app.llm.gemini import GeminiAdapter
from app.llm.router import LLMRouter
from app.rag.answer import KnowledgeAnswer
from app.rag.corpus import Corpus, KnowledgeDataError, build_corpus
from app.rag.embeddings import MAX_BATCH_SIZE, GeminiEmbedder, embedding_client, format_query
from app.rag.index import (
    DEFAULT_BATCH_SIZE,
    EmbeddingIndex,
    EmbeddingIndexError,
    Sleep,
    build_index,
    load_index,
    write_index,
)
from app.rag.service import build_knowledge_services

DEFAULT_BUILD_TIMEOUT_SECONDS = 30
MAX_TOP_K = 20


def _bounded_int(low: int, high: int) -> Callable[[str], int]:
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError("must be a whole number") from None
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be {low} to {high}")
        return value

    return parse


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m app.rag", description="Build and check the knowledge embedding index."
    )
    commands = parser.add_subparsers(dest="command", required=True)
    index_dir = {"type": Path, "help": "index folder (default: BARATIE_RAG_INDEX_DIR)"}
    live = {"action": "store_true", "help": "send requests to Gemini (needs GEMINI_API_KEY)"}

    build = commands.add_parser("build", help="embed the knowledge base and write the index")
    build.add_argument("--live", **live)
    build.add_argument("--index-dir", **index_dir)
    build.add_argument(
        "--batch-size",
        type=_bounded_int(1, MAX_BATCH_SIZE),
        default=DEFAULT_BATCH_SIZE,
        help=f"chunks per request (default {DEFAULT_BATCH_SIZE})",
    )
    build.add_argument(
        "--timeout",
        type=_bounded_int(1, 120),
        default=DEFAULT_BUILD_TIMEOUT_SECONDS,
        help=f"seconds per request (default {DEFAULT_BUILD_TIMEOUT_SECONDS})",
    )

    check = commands.add_parser("check", help="validate the index against the knowledge base")
    check.add_argument("--index-dir", **index_dir)

    query = commands.add_parser("query", help="embed one question and print the closest chunks")
    query.add_argument("text", help="the question")
    query.add_argument("--live", **live)
    query.add_argument("--index-dir", **index_dir)
    query.add_argument("--top-k", type=_bounded_int(1, MAX_TOP_K), default=5)
    query.add_argument(
        "--timeout",
        type=_bounded_int(1, 30),
        help="seconds for the request (default: BARATIE_EMBEDDING_TIMEOUT_SECONDS)",
    )

    ask = commands.add_parser(
        "ask", help="run the adaptive retrieval and answer one question, with its trace"
    )
    ask.add_argument("text", help="the question")
    ask.add_argument(
        "--live", action="store_true", help="send the query embedding and one generative call"
    )
    ask.add_argument("--index-dir", **index_dir)
    return parser


class _Failed(Exception):
    def __init__(self, message: str, code: int = 1) -> None:
        super().__init__(message)
        self.code = code


def main(
    argv: Sequence[str] | None = None,
    *,
    settings: Settings | None = None,
    transport: httpx2.AsyncBaseTransport | None = None,
    sleep: Sleep = asyncio.sleep,
    stdout: TextIO | None = None,
    stderr: TextIO | None = None,
) -> int:
    """``settings`` and ``transport`` replace the environment and the network in tests."""
    out, err = stdout or sys.stdout, stderr or sys.stderr
    args = _parser().parse_args(argv)
    try:
        if settings is None:
            try:
                settings = load_settings()
            except ConfigurationError as exc:
                raise _Failed(str(exc), 2) from None
        directory = args.index_dir.expanduser() if args.index_dir else settings.rag_index_dir
        try:
            corpus = build_corpus()
        except KnowledgeDataError as exc:
            raise _Failed(f"knowledge base is invalid: {exc}") from None
        if args.command == "build":
            _build(args, settings, corpus, directory, transport, sleep, out)
        elif args.command == "check":
            _check(settings, corpus, directory, out)
        elif args.command == "query":
            _query(args, settings, corpus, directory, transport, out)
        else:
            _ask(args, settings, corpus, directory, transport, out)
    except _Failed as exc:
        print(exc, file=err)
        return exc.code
    return 0


def _embedder(settings: Settings, client: httpx2.AsyncClient | None) -> GeminiEmbedder:
    return GeminiEmbedder(
        api_key=settings.gemini_api_key,
        model=settings.gemini_embedding_model,
        dimensions=settings.embedding_dimensions,
        client=client,
    )


def _require_key(settings: Settings, command: str) -> None:
    if settings.gemini_api_key is None:
        raise _Failed(f"GEMINI_API_KEY is not set; {command} --live needs a Gemini key", 2)


def _build(
    args: argparse.Namespace,
    settings: Settings,
    corpus: Corpus,
    directory: Path,
    transport: httpx2.AsyncBaseTransport | None,
    sleep: Sleep,
    out: TextIO,
) -> None:
    requests = math.ceil(len(corpus.chunks) / args.batch_size)
    print(
        f"Knowledge {corpus.version}: {len(corpus.chunks)} chunks. "
        f"Model {settings.gemini_embedding_model}, {settings.embedding_dimensions} dimensions, "
        f"{requests} requests of up to {args.batch_size} chunks.",
        file=out,
    )
    if not args.live:
        print("Dry run: nothing was sent or written. Add --live to build.", file=out)
        return
    _require_key(settings, "build")

    async def run() -> EmbeddingIndex:
        async with embedding_client(timeout=args.timeout, transport=transport) as client:
            return await build_index(
                corpus,
                _embedder(settings, client),
                batch_size=args.batch_size,
                timeout=float(args.timeout),
                sleep=sleep,
                on_batch=lambda number, total: print(f"Batch {number}/{total} done.", file=out),
            )

    try:
        index = asyncio.run(run())
    except ProviderError as exc:
        raise _Failed(f"build failed, nothing written: {_describe(exc)}") from None
    try:
        write_index(index, directory)
    except OSError as exc:
        raise _Failed(
            f"could not write {directory}: {exc.strerror or type(exc).__name__}"
        ) from None
    tokens = "not reported" if index.prompt_tokens is None else str(index.prompt_tokens)
    print(f"Wrote {directory} (input tokens: {tokens}).", file=out)
    _check(settings, corpus, directory, out)


def _load(settings: Settings, corpus: Corpus, directory: Path) -> EmbeddingIndex:
    try:
        return load_index(
            directory,
            corpus,
            model=settings.gemini_embedding_model,
            dimensions=settings.embedding_dimensions,
        )
    except EmbeddingIndexError as exc:
        raise _Failed(f"{exc} ({directory})") from None


def _check(settings: Settings, corpus: Corpus, directory: Path, out: TextIO) -> None:
    index = _load(settings, corpus, directory)
    print(
        f"Index OK: {len(corpus.chunks)} chunks, knowledge {corpus.version}, "
        f"{index.model}, {index.dimensions} dimensions, built {index.built_at}.",
        file=out,
    )


def _query(
    args: argparse.Namespace,
    settings: Settings,
    corpus: Corpus,
    directory: Path,
    transport: httpx2.AsyncBaseTransport | None,
    out: TextIO,
) -> None:
    if not args.live:
        raise _Failed("query sends one embedding request; add --live to send it", 2)
    _require_key(settings, "query")
    try:
        format_query(args.text)
    except ValueError:
        raise _Failed("the question is empty", 2) from None
    index = _load(settings, corpus, directory)  # before the request, so none is wasted
    timeout = float(args.timeout or settings.embedding_timeout_seconds)

    async def run() -> np.ndarray:
        async with embedding_client(timeout=timeout, transport=transport) as client:
            return await _embedder(settings, client).embed_query(args.text, timeout=timeout)

    try:
        vector = asyncio.run(run())
    except ProviderError as exc:
        raise _Failed(f"query failed: {_describe(exc)}") from None
    for hit in index.search(vector, top_k=args.top_k):
        print(f"{hit.rank:2d}. {hit.score:.4f}  {hit.chunk.id}  ({hit.chunk.label})", file=out)


def _ask(
    args: argparse.Namespace,
    settings: Settings,
    corpus: Corpus,
    directory: Path,
    transport: httpx2.AsyncBaseTransport | None,
    out: TextIO,
) -> None:
    if args.live and settings.gemini_api_key is None and settings.cerebras_api_key is None:
        raise _Failed("ask --live needs GEMINI_API_KEY or CEREBRAS_API_KEY", 2)
    settings = settings.model_copy(update={"rag_index_dir": directory})

    async def run() -> KnowledgeAnswer:
        client = None
        if args.live:
            client = embedding_client(
                timeout=float(settings.ai_request_timeout_seconds), transport=transport
            )
        try:
            router = None
            if client is not None:
                router = LLMRouter(
                    (
                        CerebrasAdapter(
                            api_key=settings.cerebras_api_key,
                            model=settings.cerebras_model,
                            client=client,
                        ),
                        GeminiAdapter(
                            api_key=settings.gemini_api_key,
                            model=settings.gemini_model,
                            client=client,
                        ),
                    ),
                    request_timeout_seconds=float(settings.ai_request_timeout_seconds),
                    max_output_tokens=settings.max_output_tokens,
                )
            services = build_knowledge_services(
                settings, client=client, router=router, corpus=corpus
            )
            budget = WorkflowBudget(WorkflowLimits.from_settings(settings))
            return await services.answerer.answer(args.text, budget)
        finally:
            if client is not None:
                await client.aclose()

    try:
        answer = asyncio.run(run())
    except ValueError:
        raise _Failed("the question is empty", 2) from None
    _print_answer(answer, out)


def _print_answer(answer: KnowledgeAnswer, out: TextIO) -> None:
    retrieval = answer.retrieval
    analysis = retrieval.analysis
    topics = ", ".join(sorted(analysis.topics)) or "none"
    needs = ", ".join(analysis.tool_needs) or "none"
    filters = ", ".join(f"{k}={v}" for k, v in analysis.filters.describe().items()) or "none"
    allergy = "yes" if analysis.safety else "no"
    rewritten = "yes" if analysis.rewritten else "no"
    print(
        f"Decision: {analysis.decision} ({analysis.reason}). Topics: {topics}. "
        f"Filters: {filters}. Live data needed: {needs}. Allergy: {allergy}. "
        f"Rewritten: {rewritten}.",
        file=out,
    )
    if analysis.decision == "retrieve":
        print(
            f"Retrieval: {retrieval.method}, semantic {retrieval.semantic}, "
            f"{retrieval.grade} ({retrieval.grade_reason}), "
            f"corrective {'yes' if retrieval.corrected else 'no'}.",
            file=out,
        )
        for item in retrieval.evidence:
            flag = " (allergy safety)" if item.forced else ""
            print(
                f"{item.rank:2d}. {item.score:.4f}  {item.chunk.id}  ({item.chunk.label}){flag}",
                file=out,
            )
    source = answer.generation
    if answer.provider:
        source += f", {answer.provider} {answer.model}"
    if answer.problems:
        source += f", rejected: {', '.join(answer.problems)}"
    elif answer.fallback_reason or answer.quote_reason:
        source += f", {answer.fallback_reason or answer.quote_reason}"
    print(f"Answer [{answer.status}; {source}]: {answer.text or '-'}", file=out)
    if answer.references:
        print(answer.references, file=out)
    steps = "; ".join(
        f"{step.name}{'' if step.cycle == 1 else ' #2'} {step.status} {step.duration_ms} ms"
        for step in answer.trace
    )
    print(f"Steps: {steps}", file=out)


def _describe(exc: ProviderError) -> str:
    text = str(exc)  # fixed text: provider, kind, status, error code
    if exc.retry_after_seconds is not None:
        text += f"; retry after {math.ceil(exc.retry_after_seconds)} s"
    return text


if __name__ == "__main__":
    sys.exit(main())
