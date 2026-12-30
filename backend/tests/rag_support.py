"""A mock Gemini embedding endpoint. Nothing here reaches a provider; the key is a dummy.

``FakeEmbeddings`` answers ``batchEmbedContents`` with deterministic vectors: the
same text always gets the same direction, so a query can be made to match a
chunk exactly through ``same_as``. Replies can also be queued (responses,
exceptions or async handlers) to test failures; every request is recorded.
"""

import hashlib
import json
from collections import deque
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx2
import numpy as np

from app.config import DEFAULT_RAG_INDEX_DIR
from app.rag.corpus import default_corpus
from app.rag.index import MANIFEST_FILE, VECTORS_FILE, EmbeddingIndex, load_index

from .ai_support import GEMINI_KEY, json_reply

__all__ = [
    "GEMINI_KEY",
    "FakeEmbeddings",
    "fake_vector",
    "rewrite_manifest",
    "rewrite_vectors",
    "shipped_index",
]

GEMINI_HOST = "generativelanguage.googleapis.com"

Reply = httpx2.Response | BaseException | Callable[[httpx2.Request], Awaitable[httpx2.Response]]


def fake_vector(text: str, dimensions: int) -> np.ndarray:
    """A deterministic direction per text, deliberately not of unit length."""
    seed = int.from_bytes(hashlib.sha256(text.encode()).digest()[:8], "big")
    return np.random.default_rng(seed).normal(size=dimensions) * 3.0


class FakeEmbeddings:
    def __init__(self, *, tokens_per_text: int | None = 7) -> None:
        self.requests: list[httpx2.Request] = []
        self.same_as: dict[str, str] = {}  # embedded text -> text whose vector it gets
        self.fixed: dict[str, np.ndarray] = {}  # embedded text -> exact vector to return
        self.tokens_per_text = tokens_per_text
        self._replies: deque[Reply] = deque()
        self.transport = httpx2.MockTransport(self._handle)

    def queue(self, *replies: Reply) -> None:
        self._replies.extend(replies)

    def body(self, index: int = -1) -> dict[str, Any]:
        return json.loads(self.requests[index].content)

    def texts(self, index: int = -1) -> list[str]:
        return [item["content"]["parts"][0]["text"] for item in self.body(index)["requests"]]

    def client(self) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=self.transport, trust_env=False)

    async def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        assert request.url.host == GEMINI_HOST, "request to an unknown host"
        if self._replies:
            reply = self._replies.popleft()
            if isinstance(reply, BaseException):
                raise reply
            if isinstance(reply, httpx2.Response):
                return reply
            return await reply(request)
        items = json.loads(request.content)["requests"]
        embeddings = []
        for item in items:
            text = item["content"]["parts"][0]["text"]
            size = item["embedContentConfig"]["outputDimensionality"]
            fixed = self.fixed.get(text)
            vector = fixed if fixed is not None else fake_vector(self.same_as.get(text, text), size)
            embeddings.append({"values": vector.tolist()})
        body: dict[str, Any] = {"embeddings": embeddings}
        if self.tokens_per_text is not None:
            body["usageMetadata"] = {"promptTokenCount": self.tokens_per_text * len(items)}
        return json_reply(body)


def rewrite_manifest(directory: Path, **changes: Any) -> None:
    path = directory / MANIFEST_FILE
    manifest = json.loads(path.read_text())
    manifest.update(changes)
    path.write_text(json.dumps(manifest))


def rewrite_vectors(directory: Path, array: np.ndarray, *, allow_pickle: bool = False) -> None:
    """Replace the vectors and record their hash, so only the content checks can fail."""
    path = directory / VECTORS_FILE
    with path.open("wb") as file:
        np.save(file, array, allow_pickle=allow_pickle)
    manifest = json.loads((directory / MANIFEST_FILE).read_text())
    manifest["vectors"]["sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    (directory / MANIFEST_FILE).write_text(json.dumps(manifest))


def shipped_index() -> EmbeddingIndex:
    """The shipped index in knowledge/index (gemini-embedding-2, 768), read only."""
    return load_index(
        DEFAULT_RAG_INDEX_DIR, default_corpus(), model="gemini-embedding-2", dimensions=768
    )
