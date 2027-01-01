"""``python -m app.rag``: dry run, live build, check and query, all against a mock API."""

import io
import json
import math
from pathlib import Path

import httpx2
import pytest

from app.rag.__main__ import main
from app.rag.corpus import default_corpus
from app.rag.embeddings import format_document, format_query
from app.rag.index import MANIFEST_FILE, VECTORS_FILE

from .ai_support import json_reply
from .rag_support import GEMINI_KEY, FakeEmbeddings
from .support import SettingsFactory


class Result:
    def __init__(self, code: int, out: str, err: str) -> None:
        self.code, self.out, self.err = code, out, err


class Sleeps:
    def __init__(self) -> None:
        self.calls: list[float] = []

    async def __call__(self, seconds: float) -> None:
        self.calls.append(seconds)


@pytest.fixture
def fake() -> FakeEmbeddings:
    return FakeEmbeddings()


@pytest.fixture
def index_dir(tmp_path: Path) -> Path:
    return tmp_path / "index"


@pytest.fixture
def cli(make_settings: SettingsFactory, fake: FakeEmbeddings, index_dir: Path):
    def call(
        *argv: str,
        key: str | None = GEMINI_KEY,
        transport: httpx2.AsyncBaseTransport | None = None,
        **settings: object,
    ) -> Result:
        options = {"rag_index_dir": index_dir, **settings}
        if key:
            options["GEMINI_API_KEY"] = key
        out, err = io.StringIO(), io.StringIO()
        code = main(
            list(argv),
            settings=make_settings(**options),
            transport=transport or fake.transport,
            sleep=Sleeps(),
            stdout=out,
            stderr=err,
        )
        result = Result(code, out.getvalue(), err.getvalue())
        assert GEMINI_KEY not in result.out + result.err
        return result

    return call


def test_build_without_live_is_a_dry_run(cli, fake: FakeEmbeddings, index_dir: Path) -> None:
    result = cli("build")

    count = len(default_corpus().chunks)
    assert result.code == 0, result.err
    assert f"{count} chunks" in result.out
    assert "gemini-embedding-2, 768 dimensions" in result.out
    assert f"{math.ceil(count / 20)} requests of up to 20 chunks" in result.out
    assert "Dry run: nothing was sent or written" in result.out
    assert fake.requests == [] and not index_dir.exists()


def test_a_dry_run_needs_no_key(cli, fake: FakeEmbeddings) -> None:
    assert cli("build", key=None).code == 0
    assert fake.requests == []


@pytest.mark.parametrize("command", [["build", "--live"], ["query", "--live", "Wi-Fi?"]])
def test_live_commands_need_a_key(cli, fake: FakeEmbeddings, command: list[str]) -> None:
    result = cli(*command, key=None)

    assert result.code == 2
    assert "GEMINI_API_KEY is not set" in result.err
    assert fake.requests == []


def test_build_live_writes_and_checks_the_index(cli, fake: FakeEmbeddings, index_dir: Path) -> None:
    result = cli("build", "--live", "--batch-size", "50")

    count = len(default_corpus().chunks)
    assert result.code == 0, result.err
    assert len(fake.requests) == math.ceil(count / 50)
    assert f"Batch {len(fake.requests)}/{len(fake.requests)} done." in result.out
    assert f"input tokens: {7 * count}" in result.out
    assert "Index OK: " in result.out and "768 dimensions" in result.out
    assert sorted(path.name for path in index_dir.iterdir()) == [VECTORS_FILE, MANIFEST_FILE]
    assert cli("check").code == 0


def test_a_failed_build_writes_nothing(cli, fake: FakeEmbeddings, index_dir: Path) -> None:
    fake.queue(json_reply({"error": {"status": "UNAUTHENTICATED", "message": "detail"}}, 401))

    result = cli("build", "--live")

    assert result.code == 1
    assert "build failed, nothing written: gemini auth, HTTP 401" in result.err
    assert "detail" not in result.err
    assert len(fake.requests) == 1 and not index_dir.exists()


def test_a_failed_rebuild_keeps_the_previous_index(cli, fake: FakeEmbeddings) -> None:
    assert cli("build", "--live").code == 0
    fake.queue(json_reply({}, 200))  # a reply without embeddings

    result = cli("build", "--live")

    assert result.code == 1 and "invalid_output" in result.err
    assert cli("check").code == 0


def test_a_long_rate_limit_is_reported_with_its_delay(cli, fake: FakeEmbeddings) -> None:
    fake.queue(json_reply({}, 429, {"Retry-After": "3600"}))

    result = cli("build", "--live")

    assert result.code == 1
    assert "gemini rate_limited, HTTP 429; retry after 3600 s" in result.err


@pytest.mark.parametrize(
    "argv",
    [
        ["build", "--batch-size", "0"],
        ["build", "--batch-size", "101"],
        ["build", "--timeout", "0"],
        ["query", "x", "--top-k", "21"],
        ["unknown"],
    ],
)
def test_invalid_arguments_exit_with_2(cli, fake: FakeEmbeddings, argv: list[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        cli(*argv)
    assert caught.value.code == 2
    assert fake.requests == []


def test_check_reports_a_missing_or_incompatible_index(cli, index_dir: Path) -> None:
    missing = cli("check")
    assert missing.code == 1
    assert "embedding index missing: manifest.json not found" in missing.err
    assert str(index_dir) in missing.err

    assert cli("build", "--live").code == 0
    other = cli("check", embedding_dimensions=1536)
    assert other.code == 1 and "embedding index incompatible" in other.err


def test_query_without_live_sends_nothing(cli, fake: FakeEmbeddings) -> None:
    result = cli("query", "Is there Wi-Fi?")

    assert result.code == 2 and "add --live" in result.err
    assert fake.requests == []


def test_query_checks_the_index_before_sending(cli, fake: FakeEmbeddings) -> None:
    result = cli("query", "--live", "Is there Wi-Fi?")

    assert result.code == 1 and "embedding index missing" in result.err
    assert fake.requests == []


def test_an_empty_query_is_refused_before_sending(cli, fake: FakeEmbeddings) -> None:
    assert cli("build", "--live").code == 0
    sent = len(fake.requests)

    result = cli("query", "--live", "   ")

    assert result.code == 2 and "empty" in result.err
    assert len(fake.requests) == sent


def test_query_live_embeds_one_question_and_prints_the_top_chunks(
    cli, fake: FakeEmbeddings
) -> None:
    assert cli("build", "--live").code == 0
    built = len(fake.requests)
    target = default_corpus().by_id["restaurant_services#wifi"]
    question = "Is there Wi-Fi? My number is 98765 43210"
    fake.same_as[format_query(question)] = format_document(target)

    result = cli("query", "--live", question, "--top-k", "3")

    assert result.code == 0, result.err
    assert len(fake.requests) == built + 1
    assert fake.texts() == [
        "task: question answering | query: Is there Wi-Fi? My number is [number]"
    ]
    lines = result.out.splitlines()
    assert len(lines) == 3
    assert lines[0] == f" 1. 1.0000  restaurant_services#wifi  ({target.label})"
    assert lines[1].startswith(" 2. ")


def test_query_reports_a_provider_failure(cli, fake: FakeEmbeddings) -> None:
    assert cli("build", "--live").code == 0
    fake.queue(json_reply({}, 503))

    result = cli("query", "--live", "Is there Wi-Fi?")

    assert result.code == 1 and "query failed: gemini unavailable, HTTP 503" in result.err


# --- ask ----------------------------------------------------------------------------------


def test_ask_offline_retrieves_and_quotes_without_sending(cli, fake: FakeEmbeddings) -> None:
    result = cli("ask", "Can I pay with GPay?", key=None)

    assert result.code == 0, result.err
    assert "Decision: retrieve (knowledge question)" in result.out
    assert "Retrieval: keyword, semantic index_missing, sufficient" in result.out
    assert " 1. " in result.out and "restaurant_policies#payment" in result.out
    assert "Answer [answered; quoted, rule section]: Ask for the bill" in result.out
    assert "Sources: Restaurant policies · Paying the bill" in result.out
    assert "Steps: query_analysis completed" in result.out
    assert fake.requests == []


def test_ask_reports_abstentions_and_live_data(cli) -> None:
    parking = cli("ask", "Do you have parking?", key=None)
    price = cli("ask", "How much is the masala dosa?", key=None)

    assert "Answer [abstained; none]: I couldn't find that" in parking.out
    assert "Decision: tools_only (live data only)" in price.out
    assert "Live data needed: menu_price" in price.out
    assert "Answer [needs_tools; none]: -" in price.out


def test_ask_live_needs_a_key_and_a_question(cli, fake: FakeEmbeddings) -> None:
    no_key = cli("ask", "--live", "Is there Wi-Fi?", key=None)
    empty = cli("ask", "   ", key=None)

    assert no_key.code == 2 and "GEMINI_API_KEY or CEREBRAS_API_KEY" in no_key.err
    assert empty.code == 2 and "empty" in empty.err
    assert fake.requests == []


def test_ask_live_uses_the_index_and_one_generative_call(cli, fake: FakeEmbeddings) -> None:
    assert cli("build", "--live").code == 0
    built = len(fake.requests)
    answer = {
        "answerable": True,
        "answer": "Baratie serves South Indian favourites.",
        "sources": [1],
    }
    generate = {
        "candidates": [
            {
                "content": {"role": "model", "parts": [{"text": json.dumps(answer)}]},
                "finishReason": "STOP",
            }
        ],
        "usageMetadata": {"promptTokenCount": 300, "candidatesTokenCount": 20},
        "modelVersion": "gemini-3.5-flash-lite",
    }

    async def route(request: httpx2.Request) -> httpx2.Response:
        if request.url.path.endswith(":generateContent"):
            return json_reply(generate)
        return await fake._handle(request)

    question = "What kind of food does Baratie serve?"
    # The mock's vectors are arbitrary: point the question at the section it is about, so
    # the test does not depend on where an unrelated section happens to land.
    cuisine = default_corpus().by_id["restaurant_faq#cuisine"]
    fake.same_as[format_query(question)] = format_document(cuisine)
    result = cli("ask", "--live", question, transport=httpx2.MockTransport(route))

    assert result.code == 0, result.err
    assert "Retrieval: hybrid, semantic used" in result.out
    assert (
        "Answer [answered; llm, gemini gemini-3.5-flash-lite]: Baratie serves South" in result.out
    )
    assert f"Sources: Frequently asked questions · {question}" in result.out
    assert len(fake.requests) == built + 1  # one query embedding


def test_ask_live_quotes_rules_without_a_generative_call(cli, fake: FakeEmbeddings) -> None:
    assert cli("build", "--live").code == 0
    built = len(fake.requests)

    result = cli("ask", "--live", "Can I bring my dog?")  # fake has no generateContent reply

    assert result.code == 0, result.err
    assert "Answer [answered; quoted, rule section]: Pets are not allowed" in result.out
    assert "Assistance animals are welcome." in result.out
    assert len(fake.requests) == built + 1  # the query embedding only
