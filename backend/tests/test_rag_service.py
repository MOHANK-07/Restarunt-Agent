"""Startup wiring of the knowledge services: index checks, no network, keyword fallback."""

import json
import logging
import shutil
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.config import DEFAULT_RAG_INDEX_DIR
from app.main import create_app
from app.rag.index import MANIFEST_FILE
from app.rag.service import KnowledgeServices, build_knowledge_services
from evaluation.frozen import FROZEN_INDEX_DIR, frozen_corpus

from .ai_support import GEMINI_KEY, budget, run
from .support import SettingsFactory


def started(make_settings: SettingsFactory, **settings: object) -> KnowledgeServices:
    app = create_app(make_settings(**settings))
    with TestClient(app):
        knowledge = app.state.knowledge
        assert isinstance(knowledge, KnowledgeServices)
    assert app.state.knowledge is None  # cleared on shutdown
    return knowledge


def test_startup_with_the_index_pending_its_rebuild_uses_keywords_and_sends_nothing(
    make_settings: SettingsFactory, caplog: pytest.LogCaptureFixture
) -> None:
    # The shipped index predates the service-hours knowledge (tests/test_rag_corpus.py):
    # until it is rebuilt, startup reports it stale and retrieval runs by keyword.
    caplog.set_level(logging.INFO, logger="app.main")

    knowledge = started(make_settings, ai_live_calls=True, GEMINI_API_KEY=GEMINI_KEY)

    status = knowledge.status()
    if status["index"] == "ok":  # rebuilt since: the usual startup
        assert knowledge.retriever.semantic_status == "ready"
        return
    assert status == {
        "chunks": len(knowledge.corpus.chunks),
        "knowledgeVersion": knowledge.corpus.version,
        "index": "stale",
        "semantic": "index_stale",
        "embeddings": None,  # no usable index: no query embedder, nothing to send
    }
    assert any(
        "embedding index stale; semantic search index_stale" in record.getMessage()
        for record in caplog.records
    )
    result = run(knowledge.retriever.retrieve("What is on the morning menu?", budget()))
    assert result.method == "keyword" and result.semantic == "index_stale"
    assert result.evidence[0].chunk.id == "service_hours#morning-menu"


def test_an_index_that_matches_its_corpus_loads_without_live_calls(
    make_settings: SettingsFactory,
) -> None:
    knowledge = build_knowledge_services(
        make_settings(rag_index_dir=FROZEN_INDEX_DIR), corpus=frozen_corpus()
    )

    assert knowledge.status()["index"] == "ok"
    assert knowledge.status()["semantic"] == "disabled"  # BARATIE_AI_LIVE_CALLS is off


def test_with_live_calls_semantic_search_is_ready_and_nothing_is_sent(
    make_settings: SettingsFactory,
) -> None:
    # conftest blocks every outbound connection: a request at startup would fail here.
    settings = make_settings(
        ai_live_calls=True, GEMINI_API_KEY=GEMINI_KEY, rag_index_dir=FROZEN_INDEX_DIR
    )
    client = httpx2.AsyncClient()  # the app shares the AI layer's client the same way
    try:
        knowledge = build_knowledge_services(settings, client=client, corpus=frozen_corpus())
    finally:
        run(client.aclose())

    assert knowledge.retriever.semantic_status == "ready"
    assert knowledge.status()["embeddings"] == {
        "cache_entries": 0,
        "cache_hits": 0,
        "requests": 0,
        "failures": 0,
    }


def test_semantic_search_can_be_turned_off(make_settings: SettingsFactory) -> None:
    knowledge = started(make_settings, rag_semantic_search=False)

    assert knowledge.index_status == "off" and knowledge.retriever.semantic_status == "off"
    assert knowledge.retriever.index is None


def _stale_copy(tmp_path: Path) -> Path:
    directory = tmp_path / "index"
    shutil.copytree(DEFAULT_RAG_INDEX_DIR, directory)
    manifest = json.loads((directory / MANIFEST_FILE).read_text())
    manifest["chunks"][0]["sha256"] = "0" * 64
    (directory / MANIFEST_FILE).write_text(json.dumps(manifest))
    return directory


@pytest.mark.parametrize("problem", ["missing", "stale", "incompatible"])
def test_an_unusable_index_falls_back_to_keywords(
    make_settings: SettingsFactory,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
    problem: str,
) -> None:
    caplog.set_level(logging.WARNING, logger="app.rag.service")
    settings: dict[str, object] = {"ai_live_calls": True, "GEMINI_API_KEY": GEMINI_KEY}
    if problem == "missing":
        settings["rag_index_dir"] = tmp_path / "nowhere"
    elif problem == "stale":
        settings["rag_index_dir"] = _stale_copy(tmp_path)
    else:
        settings["embedding_dimensions"] = 1536

    knowledge = started(make_settings, **settings)

    assert knowledge.index_status == problem
    assert knowledge.retriever.semantic_status == f"index_{problem}"
    assert f"embedding index {problem}" in caplog.text
    result = run(knowledge.retriever.retrieve("Is there Wi-Fi?", budget()))
    assert result.method == "keyword" and result.semantic == f"index_{problem}"
    assert result.evidence[0].chunk.id == "restaurant_services#wifi"


def test_the_services_answer_offline(make_settings: SettingsFactory) -> None:
    knowledge = build_knowledge_services(make_settings())

    answer = run(knowledge.answerer.answer("Do you take reservations?", budget()))

    assert answer.status == "answered" and answer.generation == "quoted"
    assert answer.citations[0].chunk_id == "restaurant_policies#reservations"


def test_no_route_exposes_the_knowledge_services(make_settings: SettingsFactory) -> None:
    app = create_app(make_settings())
    paths = set(app.openapi()["paths"])

    assert paths  # the schema lists the real routes
    assert not any("chat" in path or "knowledge" in path or "rag" in path for path in paths)
