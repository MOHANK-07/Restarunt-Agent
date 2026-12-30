"""The Gemini embedding client against a mock transport: wire format, bounds and errors."""

import asyncio
import json

import httpx2
import numpy as np
import pytest
from pydantic import SecretStr

from app.llm.errors import ErrorKind, ProviderError
from app.rag.corpus import default_corpus
from app.rag.embeddings import (
    MAX_BATCH_SIZE,
    MAX_QUERY_CHARS,
    MAX_TEXT_CHARS,
    EmbeddingBatch,
    GeminiEmbedder,
    format_document,
    format_query,
    unit_vectors,
)

from .ai_support import json_reply, run
from .rag_support import GEMINI_KEY, FakeEmbeddings, fake_vector

DIMENSIONS = 768
URL = (
    "https://generativelanguage.googleapis.com/v1beta/models/gemini-embedding-2:batchEmbedContents"
)


def embedder(
    fake: FakeEmbeddings | None, *, key: str | None = GEMINI_KEY, dimensions: int = DIMENSIONS
) -> GeminiEmbedder:
    return GeminiEmbedder(
        api_key=SecretStr(key) if key else None,
        model="gemini-embedding-2",
        dimensions=dimensions,
        client=fake.client() if fake else None,
    )


def embed(
    fake: FakeEmbeddings, texts: list[str], *, dimensions: int = DIMENSIONS
) -> EmbeddingBatch:
    return run(embedder(fake, dimensions=dimensions).embed(texts, timeout=5))


def failure(fake: FakeEmbeddings, texts: list[str] | None = None) -> ProviderError:
    with pytest.raises(ProviderError) as caught:
        embed(fake, texts or ["title: none | text: hello"])
    return caught.value


# --- Text formats (Gemini Embedding 2 asymmetric retrieval, question answering) ---------------


def test_documents_use_the_title_and_text_format() -> None:
    chunk = default_corpus().by_id["restaurant_policies#payment"]

    text = format_document(chunk)

    assert text == f"title: {chunk.doc_title}: {chunk.section} | text: {chunk.text}"
    assert text.startswith("title: Restaurant policies: ")


def test_queries_use_the_question_answering_task_format() -> None:
    assert (
        format_query("  Is there\tWi-Fi?\u200b ")
        == "task: question answering | query: Is there Wi-Fi?"
    )


def test_queries_are_scrubbed_and_bounded_before_embedding() -> None:
    text = format_query("Mail me at guest@example.com or call +91 98765 43210, upi me@okbank")

    assert "example.com" not in text and "98765" not in text and "okbank" not in text
    assert "[email]" in text and "[number]" in text and "[upi id]" in text
    long = format_query("a" * (MAX_QUERY_CHARS + 500))
    assert len(long) == len("task: question answering | query: ") + MAX_QUERY_CHARS


@pytest.mark.parametrize("query", ["", "   ", "\u200b\u200b"])
def test_empty_queries_are_refused(query: str) -> None:
    with pytest.raises(ValueError):
        format_query(query)


# --- Request -----------------------------------------------------------------------------


def test_one_batch_is_one_request_with_the_key_in_a_header() -> None:
    fake = FakeEmbeddings()

    batch = embed(fake, ["title: A | text: one", "title: B | text: two"])

    assert len(fake.requests) == 1
    request = fake.requests[0]
    assert request.method == "POST"
    assert str(request.url) == URL  # no query string: the key is never in the URL
    assert request.headers["x-goog-api-key"] == GEMINI_KEY
    assert "authorization" not in request.headers
    assert request.headers["accept"] == "application/json"
    assert fake.body() == {
        "requests": [
            {
                "model": "models/gemini-embedding-2",
                "content": {"parts": [{"text": "title: A | text: one"}]},
                "embedContentConfig": {"outputDimensionality": 768},
            },
            {
                "model": "models/gemini-embedding-2",
                "content": {"parts": [{"text": "title: B | text: two"}]},
                "embedContentConfig": {"outputDimensionality": 768},
            },
        ]
    }
    # gemini-embedding-2 rejects taskType; the task is in the text instead.
    assert "taskType" not in request.content.decode() and '"title"' not in request.content.decode()
    assert batch.vectors.shape == (2, 768)
    assert batch.prompt_tokens == 14


def test_vectors_are_float32_unit_rows_in_request_order() -> None:
    fake = FakeEmbeddings()
    texts = ["title: A | text: one", "title: B | text: two", "title: C | text: three"]

    batch = embed(fake, texts)

    assert batch.vectors.dtype == np.float32
    np.testing.assert_allclose(np.linalg.norm(batch.vectors, axis=1), 1.0, atol=1e-6)
    for row, text in zip(batch.vectors, texts, strict=True):
        expected = fake_vector(text, DIMENSIONS)
        np.testing.assert_allclose(row, expected / np.linalg.norm(expected), atol=1e-6)


def test_the_query_is_formatted_before_it_is_sent() -> None:
    fake = FakeEmbeddings()

    vector = run(embedder(fake).embed_query("Do you take UPI?", timeout=5))

    assert fake.texts() == ["task: question answering | query: Do you take UPI?"]
    assert vector.shape == (768,) and vector.dtype == np.float32


def test_another_size_is_requested_and_checked() -> None:
    fake = FakeEmbeddings()

    batch = embed(fake, ["title: none | text: x"], dimensions=1536)

    assert fake.body()["requests"][0]["embedContentConfig"] == {"outputDimensionality": 1536}
    assert batch.vectors.shape == (1, 1536)


def test_missing_usage_is_unknown_not_zero() -> None:
    assert (
        embed(FakeEmbeddings(tokens_per_text=None), ["title: none | text: x"]).prompt_tokens is None
    )


@pytest.mark.parametrize(
    "texts",
    [
        [],
        ["title: none | text: x"] * (MAX_BATCH_SIZE + 1),
        [""],
        ["   "],
        ["x" * (MAX_TEXT_CHARS + 1)],
    ],
    ids=["empty", "too-many", "blank", "spaces", "too-long"],
)
def test_invalid_batches_are_refused_before_sending(texts: list[str]) -> None:
    fake = FakeEmbeddings()

    with pytest.raises(ValueError):
        embed(fake, texts)
    assert fake.requests == []


def test_invalid_settings_are_refused() -> None:
    with pytest.raises(ValueError):
        GeminiEmbedder(api_key=None, model="models/../x", dimensions=768, client=None)
    for size in (127, 3073):
        with pytest.raises(ValueError):
            GeminiEmbedder(api_key=None, model="gemini-embedding-2", dimensions=size, client=None)


# --- Availability and secrets ------------------------------------------------------------


def test_without_a_client_or_key_nothing_is_sent() -> None:
    fake = FakeEmbeddings()
    no_client = embedder(None)
    no_key = embedder(fake, key=None)

    assert no_client.unavailable_reason() is ErrorKind.DISABLED
    assert no_key.unavailable_reason() is ErrorKind.NOT_CONFIGURED
    for item in (no_client, no_key):
        with pytest.raises(ProviderError) as caught:
            run(item.embed(["title: none | text: x"], timeout=5))
        assert caught.value.kind is item.unavailable_reason()
    assert fake.requests == []


def test_the_key_is_never_shown() -> None:
    fake = FakeEmbeddings()
    echo = {"error": {"code": 403, "status": "PERMISSION_DENIED", "message": f"key {GEMINI_KEY}"}}
    fake.queue(json_reply(echo, 403))
    item = embedder(fake)

    assert GEMINI_KEY not in repr(item)
    error = failure(fake)
    assert GEMINI_KEY not in str(error) and GEMINI_KEY not in repr(error)
    assert error.kind is ErrorKind.AUTH and error.provider_code == "PERMISSION_DENIED"


# --- Failures ----------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("status", "kind"),
    [
        (400, ErrorKind.BAD_REQUEST),
        (401, ErrorKind.AUTH),
        (404, ErrorKind.BAD_REQUEST),
        (429, ErrorKind.RATE_LIMITED),
        (500, ErrorKind.UNAVAILABLE),
        (503, ErrorKind.UNAVAILABLE),
    ],
)
def test_http_errors_are_classified_without_the_body(status: int, kind: ErrorKind) -> None:
    fake = FakeEmbeddings()
    body = {"error": {"code": status, "status": "SOME_STATUS", "message": "private detail"}}
    fake.queue(json_reply(body, status, headers={"Retry-After": "7"}))

    error = failure(fake)

    assert error.kind is kind and error.status_code == status
    assert error.retry_after_seconds == 7
    assert "private detail" not in str(error)


def test_a_slow_reply_is_cut_off_by_the_total_timeout() -> None:
    fake = FakeEmbeddings()

    async def stall(_request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(5)
        raise AssertionError("not reached")

    fake.queue(stall)

    with pytest.raises(ProviderError) as caught:
        run(embedder(fake).embed(["title: none | text: x"], timeout=0.05))
    assert caught.value.kind is ErrorKind.TIMEOUT
    assert caught.value.__cause__ is None and caught.value.__suppress_context__


@pytest.mark.parametrize(
    ("exception", "kind"),
    [
        (httpx2.ReadTimeout("slow"), ErrorKind.TIMEOUT),
        (httpx2.ConnectError("refused"), ErrorKind.NETWORK),
    ],
)
def test_transport_errors_are_classified(exception: Exception, kind: ErrorKind) -> None:
    fake = FakeEmbeddings()
    fake.queue(exception)

    assert failure(fake).kind is kind


def _values(*rows: object) -> httpx2.Response:
    return json_reply({"embeddings": [{"values": row} for row in rows]})


def _raw(values: bytes) -> httpx2.Response:
    """JSON numbers Python reads but would not write (NaN, out of range)."""
    return httpx2.Response(200, content=b'{"embeddings": [{"values": [' + values + b"]}]}")


@pytest.mark.parametrize(
    "reply",
    [
        json_reply({}),
        json_reply({"embeddings": {}}),
        json_reply({"embeddings": ["x"]}),
        _values([0.1] * 768, [0.1] * 768),  # two embeddings for one text
        _values([0.1] * 767),
        _values([0.1] * 3072),  # the size was ignored
        _values(["0.1"] * 768),
        _values([True] * 768),
        _values([None] * 768),
        _values([0.0] * 768),
        _raw(b"1e400" + b", 0.1" * 767),  # parses as infinity
        _values([10**400] * 768),
        _raw(b"NaN" + b", 0.1" * 767),
        httpx2.Response(200, content=b"not json"),
        httpx2.Response(200, content=b"[]"),
    ],
    ids=[
        "no-embeddings",
        "not-a-list",
        "not-an-object",
        "wrong-count",
        "too-short",
        "too-long",
        "strings",
        "booleans",
        "nulls",
        "zero",
        "infinite",
        "huge-integer",
        "nan",
        "not-json",
        "not-an-object-reply",
    ],
)
def test_malformed_replies_are_invalid(reply: httpx2.Response) -> None:
    fake = FakeEmbeddings()
    fake.queue(reply)

    error = failure(fake)

    assert error.kind is ErrorKind.INVALID_OUTPUT
    assert error.__cause__ is None


def test_oversized_replies_are_refused() -> None:
    fake = FakeEmbeddings()
    fake.queue(httpx2.Response(200, content=b"x" * (64 * 1024 + 768 * 32 + 1)))

    error = failure(fake)

    assert error.kind is ErrorKind.INVALID_OUTPUT and error.detail == "reply is too large"


def test_a_full_batch_reply_fits_the_size_limit() -> None:
    fake = FakeEmbeddings()
    row = [-0.012345678901234567] * 768  # the longest float repr Python writes
    fake.queue(json_reply({"embeddings": [{"values": row}] * MAX_BATCH_SIZE}))

    batch = embed(fake, ["title: none | text: x"] * MAX_BATCH_SIZE)

    assert batch.vectors.shape == (MAX_BATCH_SIZE, 768)
    assert len(json.dumps(row)) < 768 * 32


def test_unit_vectors_refuses_bad_rows() -> None:
    np.testing.assert_allclose(unit_vectors(np.array([[3.0, 4.0]])), [[0.6, 0.8]])
    for bad in (np.zeros((1, 2)), np.array([[np.nan, 1.0]]), np.zeros((0, 2)), np.ones(2)):
        with pytest.raises(ValueError):
            unit_vectors(bad)
