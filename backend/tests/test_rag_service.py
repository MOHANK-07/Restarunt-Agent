"""Startup wiring of the knowledge services: index checks, no network, keyword fallback."""

import json
import logging
import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app.config import DEFAULT_RAG_INDEX_DIR
from app.main import create_app
from app.rag.index import MANIFEST_FILE
from app.rag.service import KnowledgeServices, build_knowledge_services

from .ai_support import GEMINI_KEY, budget, run
from .support import SettingsFactory


def started(make_settings: SettingsFactory, **settings: object) -> KnowledgeServices:
    app = create_app(make_settings(**settings))
    with TestClient(app):
        knowledge = app.state.knowledge
        assert isinstance(knowledge, KnowledgeServices)
    assert app.state.knowledge is None  # cleared on shutdown
    return knowledge


def test_startup_loads_the_shipped_index_without_live_calls(
    make_settings: SettingsFactory, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.INFO, logger="app.main")

    knowledge = started(make_settings)

    assert knowledge.status() == {
        "chunks": len(knowledge.corpus.chunks),
        "knowledgeVersion": knowledge.corpus.version,
        "index": "ok",
        "semantic": "disabled",  # BARATIE_AI_LIVE_CALLS is off
        "embeddings": {"cache_entries": 0, "cache_hits": 0, "requests": 0, "failures": 0},
    }
    assert any(
        "embedding index ok; semantic search disabled" in record.getMessage()
        for record in caplog.records
    )


def test_with_live_calls_semantic_search_is_ready_and_nothing_is_sent(
    make_settings: SettingsFactory,
) -> None:
    # conftest blocks every outbound connection: a request at startup would fail here.
    knowledge = started(make_settings, ai_live_calls=True, GEMINI_API_KEY=GEMINI_KEY)

    assert knowledge.retriever.semantic_status == "ready"
    assert knowledge.status()["embeddings"] == {
        "cache_entries": 0,
        "cache_hits": 0,
        "requests": 0,
        "failures": 0,
    }
    assert knowledge.answerer.router is not None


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
