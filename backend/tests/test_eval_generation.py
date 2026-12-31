"""The optional generation evaluation against mock providers only: dry run, opt-in, the call
bound, failures and fallbacks, and no judged metric. Nothing reaches a provider."""

import io
import json
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx2
import pytest

import evaluation.generation_eval as generation_eval
from evaluation.dataset import Dataset, load_dataset
from evaluation.frozen import FROZEN_INDEX_DIR, frozen_corpus
from evaluation.generation_eval import HARD_MAX_CALLS, generation_cases, main
from evaluation.query_cache import load_index_for

from .ai_support import CEREBRAS_KEY, GEMINI_KEY, cerebras_text, gemini_error, json_reply
from .eval_support import synthetic_cache
from .support import SettingsFactory

Handler = Callable[[httpx2.Request], Awaitable[httpx2.Response]]


class Providers:
    """A mock for both providers that answers every request with ``handler``."""

    def __init__(self, handler: Handler) -> None:
        self.requests: list[httpx2.Request] = []
        self._handler = handler
        self.transport = httpx2.MockTransport(self._handle)

    async def _handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        assert request.url.host in ("api.cerebras.ai", "generativelanguage.googleapis.com")
        return await self._handler(request)


def abstaining() -> Providers:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        body = {"answerable": False, "answer": "", "sources": []}
        return cerebras_text(json.dumps(body))

    return Providers(handler)


def failing() -> Providers:
    async def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.host == "api.cerebras.ai":
            return json_reply({"error": {"message": "overloaded"}}, 503)
        return gemini_error(503, "UNAVAILABLE")

    return Providers(handler)


@pytest.fixture(scope="module")
def dataset() -> Dataset:
    return load_dataset()


@pytest.fixture(scope="module")
def cache_dir(tmp_path_factory: pytest.TempPathFactory, dataset: Dataset) -> Path:
    manifest = load_index_for(FROZEN_INDEX_DIR, frozen_corpus())[1]
    return synthetic_cache(tmp_path_factory.mktemp("generation") / "cache", dataset, manifest)


def run(
    cache_dir: Path,
    output: Path,
    *argv: str,
    settings: Any = None,
    transport: httpx2.AsyncBaseTransport | None = None,
) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    code = main(
        ["--cache-dir", str(cache_dir), "--output", str(output), *argv],
        settings=settings,
        transport=transport,
        stdout=out,
        stderr=err,
    )
    return code, out.getvalue(), err.getvalue()


def test_without_live_it_reads_no_settings_and_sends_nothing(
    cache_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_settings() -> None:
        raise AssertionError("a dry run must not read settings or keys")

    monkeypatch.setattr(generation_eval, "load_settings", no_settings)
    providers = abstaining()
    output = tmp_path / "generation.json"

    code, out, _ = run(cache_dir, output, transport=providers.transport)

    assert code == 0
    assert "22 of 22 knowledge positives" in out and "at most 22 provider calls" in out
    assert "Dry run: nothing was sent or written" in out
    assert providers.requests == [] and not output.exists()


def test_live_run_records_what_the_model_did_and_measures_no_judged_metric(
    cache_dir: Path, tmp_path: Path, make_settings: SettingsFactory
) -> None:
    providers = abstaining()
    output = tmp_path / "generation.json"
    settings = make_settings(CEREBRAS_API_KEY=CEREBRAS_KEY, GEMINI_API_KEY=GEMINI_KEY)

    code, out, err = run(
        cache_dir, output, "--live", "--max-calls", "44", settings=settings,
        transport=providers.transport,
    )  # fmt: skip

    assert code == 0, err
    text = output.read_text()
    report = json.loads(text)
    summary = report["aggregate"]
    assert summary["cases_run"] == 22 and summary["cases_skipped"] == []
    # Only descriptive topics reach the model; each sent request is one recorded call.
    assert summary["provider_calls"] == len(providers.requests) > 0
    model_rows = [row for row in report["cases"] if row["generation"] == "llm"]
    assert len(model_rows) == len(providers.requests)  # one call each, no fallback needed
    assert all(row["status"] == "abstained" for row in model_rows)
    assert summary["llm_judged"]["answer_relevance"] is None
    assert summary["llm_judged"]["faithfulness"] is None
    for key in (CEREBRAS_KEY, GEMINI_KEY):
        assert key not in text and key not in out and key not in err
    assert "Relevance and faithfulness: not measured" in out


def test_the_call_bound_is_never_exceeded(
    cache_dir: Path, tmp_path: Path, make_settings: SettingsFactory
) -> None:
    providers = failing()  # every call fails, so every model case uses its fallback too
    settings = make_settings(CEREBRAS_API_KEY=CEREBRAS_KEY, GEMINI_API_KEY=GEMINI_KEY)
    output = tmp_path / "generation.json"

    code, _, err = run(
        cache_dir, output, "--live", "--max-calls", "3", settings=settings,
        transport=providers.transport,
    )  # fmt: skip

    assert code == 0, err
    summary = json.loads(output.read_text())["aggregate"]
    assert len(providers.requests) == summary["provider_calls"] <= 3
    assert summary["provider_failures"] == summary["provider_calls"]
    assert summary["fallback_calls"] >= 1
    assert summary["cases_skipped"]  # the bound stopped later cases before they started
    failed_rows = [
        row
        for row in json.loads(output.read_text())["cases"]
        if "skipped" not in row and row["calls"]
    ]
    assert all(row["generation"] == "extractive" for row in failed_rows)


def test_live_needs_a_key_and_valid_bounds(
    cache_dir: Path, tmp_path: Path, make_settings: SettingsFactory
) -> None:
    providers = abstaining()
    output = tmp_path / "generation.json"

    no_key = run(
        cache_dir, output, "--live", settings=make_settings(), transport=providers.transport
    )
    too_many = run(cache_dir, output, "--live", "--max-calls", str(HARD_MAX_CALLS + 1))
    no_cases = run(cache_dir, output, "--max-cases", "0")

    assert no_key[0] == 2 and "needs CEREBRAS_API_KEY or GEMINI_API_KEY" in no_key[2]
    assert too_many[0] == 2 and "--max-calls" in too_many[2]
    assert no_cases[0] == 2
    assert providers.requests == [] and not output.exists()


def test_an_unreviewed_dataset_or_missing_cache_sends_nothing(
    dataset: Dataset, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, cache_dir: Path
) -> None:
    pending = dataset.model_copy(update={"status": "pending_independent_review"})
    monkeypatch.setattr(generation_eval, "load_dataset", lambda: pending)
    output = tmp_path / "generation.json"

    code, _, err = run(cache_dir, output, "--live")
    assert code == 2 and "not reviewed" in err

    monkeypatch.setattr(generation_eval, "load_dataset", lambda: dataset)
    code, _, err = run(tmp_path / "no-cache", output, "--live")
    assert code == 1 and "query cache missing" in err
    assert not output.exists()


def test_the_cases_are_the_22_knowledge_positives(dataset: Dataset) -> None:
    cases = generation_cases(dataset)

    assert len(cases) == 22
    assert all(case.retrieval.eligible for case in cases)
