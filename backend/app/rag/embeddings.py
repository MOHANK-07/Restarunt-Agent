"""Gemini Embedding 2 over REST: the text formats and one bounded request per batch.

Wire format, from https://aistudio.google.com/docs/embeddings,
https://aistudio.google.com/api-reference/embeddings/batch-embed-contents and the v1beta
discovery document (checked for Phase 5):

- ``POST https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents``
  with the key in the ``x-goog-api-key`` header, never in the URL.
- Body ``{"requests": [{"model": "models/{model}", "content": {"parts": [{"text": ...}]},
  "embedContentConfig": {"outputDimensionality": 768}}, ...]}``: one request per text,
  because ``gemini-embedding-2`` merges several parts of one ``content`` into a single
  embedding. The top-level ``outputDimensionality`` is deprecated in favour of
  ``embedContentConfig``.
- ``gemini-embedding-2`` does not support ``taskType``; the task goes into the text.
  Retrieval is asymmetric (question answering): documents are
  ``title: {title} | text: {content}`` and queries
  ``task: question answering | query: {content}``. Both formats are recorded in the
  index, so a change here makes an old index incompatible.
- Reply ``{"embeddings": [{"values": [...]}, ...], "usageMetadata": {"promptTokenCount"}}``,
  in request order. Google normalises sizes below 3072; vectors are normalised here
  again, so cosine similarity is a dot product.

Like the generative adapters, an embedder sends exactly one HTTP request per call and
never retries. The request is bounded by ``timeout`` from connecting to the last byte,
and the reply by size. Errors are ``ProviderError`` and never carry the response body.
"""

import asyncio
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, ClassVar

import httpx2
import numpy as np
from pydantic import SecretStr

from app.config import MODEL_ID_PATTERN
from app.llm.base import post_json, token_count
from app.llm.errors import ErrorKind, ProviderError
from app.llm.types import ProviderName
from app.rag.corpus import Chunk
from app.rag.text import clean_text, scrub_private

GEMINI_BATCH_EMBED_URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:batchEmbedContents"
)
DOCUMENT_FORMAT = "title: {title} | text: {text}"
QUERY_FORMAT = "task: question answering | query: {query}"
MIN_DIMENSIONS, MAX_DIMENSIONS = 128, 3072  # gemini-embedding-2 output sizes
# A conservative cap on texts per request; the API reference states no limit.
MAX_BATCH_SIZE = 100
# Far below the model's 8,192 input tokens; knowledge chunks are at most 1,200 characters.
MAX_TEXT_CHARS = 8000
MAX_QUERY_CHARS = 1000
_REPLY_OVERHEAD_BYTES = 64 * 1024
_REPLY_BYTES_PER_VALUE = 32  # a JSON float such as "-0.0123456789, " with room to spare


def format_document(chunk: Chunk) -> str:
    """The text embedded for one knowledge chunk."""
    return DOCUMENT_FORMAT.format(title=chunk.embedding_title or "none", text=chunk.text)


def format_query(query: str) -> str:
    """The text embedded for a question: cleaned, private data removed, at most 1,000 chars.

    Raises ``ValueError`` when nothing is left to embed.
    """
    text = scrub_private(clean_text(query))[:MAX_QUERY_CHARS].strip()
    if not text:
        raise ValueError("the query is empty")
    return QUERY_FORMAT.format(query=text)


def unit_vectors(matrix: np.ndarray) -> np.ndarray:
    """Rows scaled to length 1, as float32. Raises ``ValueError`` for non-finite or zero rows."""
    values = np.asarray(matrix, dtype=np.float64)
    if values.ndim != 2 or values.shape[0] == 0 or values.shape[1] == 0:
        raise ValueError("expected a non-empty matrix")
    if not np.isfinite(values).all():
        raise ValueError("vector values must be finite")
    norms = np.linalg.norm(values, axis=1, keepdims=True)
    if (norms < 1e-12).any():
        raise ValueError("vectors must not be zero")
    return (values / norms).astype(np.float32)


@dataclass(frozen=True, slots=True)
class EmbeddingBatch:
    """Unit-length float32 rows, one per input text, in input order."""

    vectors: np.ndarray
    prompt_tokens: int | None  # as reported by Google; None when not reported


class GeminiEmbedder:
    """``client`` is None when no request may be sent."""

    provider: ClassVar[ProviderName] = "gemini"

    def __init__(
        self,
        *,
        api_key: SecretStr | None,
        model: str,
        dimensions: int,
        client: httpx2.AsyncClient | None,
    ) -> None:
        if re.fullmatch(MODEL_ID_PATTERN, model) is None:
            raise ValueError("invalid model id")
        if not MIN_DIMENSIONS <= dimensions <= MAX_DIMENSIONS:
            raise ValueError("unsupported embedding size")
        self._api_key = api_key
        self.model = model
        self.dimensions = dimensions
        self._client = client

    def __repr__(self) -> str:  # never shows the key
        state = self.unavailable_reason() or "ready"
        return f"GeminiEmbedder(model={self.model!r}, dimensions={self.dimensions}, {state})"

    def unavailable_reason(self) -> ErrorKind | None:
        if self._client is None:
            return ErrorKind.DISABLED
        if self._api_key is None:
            return ErrorKind.NOT_CONFIGURED
        return None

    def url(self) -> str:
        return GEMINI_BATCH_EMBED_URL.format(model=self.model)

    def build_payload(self, texts: Sequence[str]) -> dict[str, Any]:
        config = {"outputDimensionality": self.dimensions}
        return {
            "requests": [
                {
                    "model": f"models/{self.model}",
                    "content": {"parts": [{"text": text}]},
                    "embedContentConfig": config,
                }
                for text in texts
            ]
        }

    async def embed(self, texts: Sequence[str], *, timeout: float) -> EmbeddingBatch:
        """Embed already formatted texts with one request. Raises ``ProviderError``."""
        if not 1 <= len(texts) <= MAX_BATCH_SIZE:
            raise ValueError(f"embed 1 to {MAX_BATCH_SIZE} texts per request")
        for text in texts:
            if not isinstance(text, str) or not text.strip() or len(text) > MAX_TEXT_CHARS:
                raise ValueError(f"each text must be 1 to {MAX_TEXT_CHARS} characters")
        if not timeout > 0:
            raise ValueError("timeout must be positive")
        reason = self.unavailable_reason()
        if reason is not None or self._client is None or self._api_key is None:
            raise ProviderError(self.provider, reason or ErrorKind.DISABLED)
        max_bytes = _REPLY_OVERHEAD_BYTES + len(texts) * self.dimensions * _REPLY_BYTES_PER_VALUE
        try:
            # The transport timeout applies per read; this bounds the whole request.
            async with asyncio.timeout(timeout):
                data = await post_json(
                    self._client,
                    self.provider,
                    self.url(),
                    headers={"x-goog-api-key": self._api_key.get_secret_value()},
                    payload=self.build_payload(texts),
                    timeout=timeout,
                    max_bytes=max_bytes,
                )
        except TimeoutError:
            raise ProviderError(self.provider, ErrorKind.TIMEOUT) from None
        return EmbeddingBatch(vectors=self._vectors(data, len(texts)), prompt_tokens=_tokens(data))

    async def embed_query(self, query: str, *, timeout: float) -> np.ndarray:
        """One question, formatted for question answering: a unit-length float32 vector."""
        batch = await self.embed([format_query(query)], timeout=timeout)
        return batch.vectors[0]

    def _vectors(self, data: Mapping[str, Any], count: int) -> np.ndarray:
        embeddings = data.get("embeddings")
        if not isinstance(embeddings, list) or len(embeddings) != count:
            raise self._invalid("wrong number of embeddings")
        rows: list[list[float]] = []
        for item in embeddings:
            values = item.get("values") if isinstance(item, dict) else None
            if not isinstance(values, list) or len(values) != self.dimensions:
                raise self._invalid("embedding has the wrong size")
            # bool is an int subclass; JSON true/false are not numbers here.
            if not all(type(value) in (int, float) for value in values):
                raise self._invalid("embedding values are not numbers")
            rows.append(values)
        try:
            return unit_vectors(np.asarray(rows, dtype=np.float64))
        except (OverflowError, ValueError):
            raise self._invalid("embedding values are not finite or are all zero") from None

    def _invalid(self, detail: str) -> ProviderError:
        return ProviderError(self.provider, ErrorKind.INVALID_OUTPUT, detail=detail)


def _tokens(data: Mapping[str, Any]) -> int | None:
    meta = data.get("usageMetadata")
    return token_count(meta.get("promptTokenCount")) if isinstance(meta, dict) else None


def embedding_client(
    *, timeout: float, transport: httpx2.AsyncBaseTransport | None = None
) -> httpx2.AsyncClient:
    """A small client for the offline commands: no retries, redirects, proxies or ``.netrc``.

    Only ``python -m app.rag`` creates one, and only with ``--live``. ``transport``
    replaces the network in tests.
    """
    return httpx2.AsyncClient(
        transport=transport
        or httpx2.AsyncHTTPTransport(
            retries=0,
            trust_env=False,
            limits=httpx2.Limits(
                max_connections=2, max_keepalive_connections=1, keepalive_expiry=30.0
            ),
        ),
        timeout=httpx2.Timeout(timeout),
        follow_redirects=False,
        trust_env=False,
    )
