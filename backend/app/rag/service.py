"""Builds the knowledge services at startup: no network request and no index build.

The corpus is parsed from ``knowledge/docs`` and the menu seed, BM25 is built in
memory (about a hundred chunks), and the precomputed embedding index is loaded
and checked against the corpus and settings. An index that is missing, stale,
incompatible or corrupt is not used: retrieval runs by keyword and the reason is
logged and reported. Query embeddings share the AI layer's HTTP client, which
exists only when ``BARATIE_AI_LIVE_CALLS=true`` and a key is set; otherwise
semantic search reports ``disabled`` and no request can be sent.
"""

import logging
from dataclasses import dataclass

import httpx2

from app.config import Settings
from app.llm.router import LLMRouter
from app.rag.answer import KnowledgeAnswerer
from app.rag.corpus import Corpus, default_corpus
from app.rag.embeddings import GeminiEmbedder
from app.rag.index import EmbeddingIndex, EmbeddingIndexError, load_index
from app.rag.retrieval import BM25Index, KnowledgeRetriever
from app.rag.semantic import QueryEmbedder

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class KnowledgeServices:
    corpus: Corpus
    retriever: KnowledgeRetriever
    answerer: KnowledgeAnswerer
    index_status: str  # ok, off, missing, stale, incompatible or corrupt

    def status(self) -> dict[str, object]:
        """Safe operational facts: no secrets, no question text."""
        embedder = self.retriever.query_embedder
        return {
            "chunks": len(self.corpus.chunks),
            "knowledgeVersion": self.corpus.version,
            "index": self.index_status,
            "semantic": self.retriever.semantic_status,
            "embeddings": embedder.stats() if embedder is not None else None,
        }


def build_knowledge_services(
    settings: Settings,
    *,
    client: httpx2.AsyncClient | None = None,
    router: LLMRouter | None = None,
    corpus: Corpus | None = None,
) -> KnowledgeServices:
    """Raises ``KnowledgeDataError`` if the shipped knowledge documents are malformed."""
    corpus = corpus or default_corpus()
    index: EmbeddingIndex | None = None
    index_status = "off"
    if settings.rag_semantic_search:
        try:
            index = load_index(
                settings.rag_index_dir,
                corpus,
                model=settings.gemini_embedding_model,
                dimensions=settings.embedding_dimensions,
            )
            index_status = "ok"
        except EmbeddingIndexError as exc:
            index_status = exc.problem.value
            logger.warning("Knowledge retrieval runs by keyword only: %s", exc)
    query_embedder = None
    if index is not None:
        query_embedder = QueryEmbedder(
            GeminiEmbedder(
                api_key=settings.gemini_api_key,
                model=settings.gemini_embedding_model,
                dimensions=settings.embedding_dimensions,
                client=client,
            ),
            cache_size=settings.embedding_cache_size,
            timeout_seconds=float(settings.embedding_timeout_seconds),
        )
    off_reason = "off" if index_status == "off" else f"index_{index_status}"
    retriever = KnowledgeRetriever(
        corpus,
        index=index,
        query_embedder=query_embedder,
        semantic_off_reason=None if index is not None else off_reason,
        bm25=BM25Index(corpus),
    )
    return KnowledgeServices(
        corpus=corpus,
        retriever=retriever,
        answerer=KnowledgeAnswerer(retriever, router),
        index_status=index_status,
    )
