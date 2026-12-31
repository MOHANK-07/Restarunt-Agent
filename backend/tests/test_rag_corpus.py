"""The knowledge documents: stable IDs and metadata, menu consistency, no live data."""

import re
from pathlib import Path

import pytest

from app.config import DEFAULT_RAG_INDEX_DIR
from app.rag.corpus import (
    KNOWLEDGE_DIR,
    MAX_CHUNK_CHARS,
    TOPICS,
    KnowledgeDataError,
    build_corpus,
    default_corpus,
)
from app.rag.index import EmbeddingIndexError, IndexProblem, load_index, read_manifest
from app.seed import MENU_SEED
from app.service_hours import SERVICE_SCHEDULE
from evaluation.frozen import FROZEN_KNOWLEDGE_VERSION, frozen_corpus

from .rag_support import frozen_index

DOCUMENTS = {
    "allergens",
    "dietary_information",
    "ingredients",
    "offers",
    "restaurant_faq",
    "restaurant_history",
    "restaurant_policies",
    "restaurant_services",
}


def test_every_document_loads_with_stable_ids_and_metadata() -> None:
    corpus = default_corpus()
    doc_ids = set(corpus.doc_ids)

    assert {path.stem for path in KNOWLEDGE_DIR.glob("*.md")} == DOCUMENTS
    assert doc_ids == DOCUMENTS | {"menu_information", "allergens_named_in_menu", "service_hours"}
    assert len({chunk.id for chunk in corpus.chunks}) == len(corpus.chunks)
    for chunk in corpus.chunks:
        assert re.fullmatch(r"[a-z][a-z0-9_]+#[a-z0-9][a-z0-9-]*", chunk.id)
        assert chunk.topic in TOPICS
        assert 0 < len(chunk.text) <= MAX_CHUNK_CHARS
        assert chunk.label == f"{chunk.doc_title} · {chunk.section}"
    assert build_corpus().version == corpus.version  # deterministic


def test_safety_documents_are_flagged() -> None:
    corpus = default_corpus()
    safety = {chunk.doc_id for chunk in corpus.chunks if chunk.safety}

    assert safety == {"allergens", "allergens_named_in_menu"}
    for chunk_id in ("allergens#not-verified", "allergens#what-to-do"):
        assert corpus.by_id[chunk_id].safety


def test_menu_knowledge_matches_the_menu_seed() -> None:
    corpus = default_corpus()

    for item in MENU_SEED:
        chunk = corpus.by_id[f"menu_information#{item.id}"]
        assert chunk.food_ids == (item.id,)
        assert chunk.category == item.category and chunk.food_type == item.food_type
        assert item.name in chunk.text and item.description in chunk.text
    menu_ids = {item.id for item in MENU_SEED}
    for chunk in corpus.chunks:
        assert set(chunk.food_ids) <= menu_ids


_LIVE_DATA = [
    re.compile(r"₹|\brs\.?\s*\d|\b\d+\s*(rupees?|paise)\b", re.IGNORECASE),  # prices
    re.compile(r"\b\d+\s*(minutes?|mins?)\b", re.IGNORECASE),  # waiting times
    re.compile(r"\b\d+\s*(pieces?|portions?|servings?)\s+(left|ready|in stock)\b", re.I),
]


def test_knowledge_holds_no_prices_waiting_times_or_stock() -> None:
    for chunk in default_corpus().chunks:
        for pattern in _LIVE_DATA:
            assert not pattern.search(chunk.text), chunk.id


def test_every_allergen_section_says_it_is_not_verified() -> None:
    allergen = [chunk for chunk in default_corpus().chunks if chunk.topic == "allergen"]

    assert len(allergen) >= 3
    for chunk in allergen:
        assert re.search(r"not verified|not been assessed|cannot (confirm|rule)", chunk.text), (
            chunk.id
        )


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        ("no front matter\n", "missing front matter"),
        ("---\nid: broken\ntitle: T\nversion: 1\ntopic: faq\n", "unterminated"),
        ("---\nid: other\ntitle: T\nversion: 1\ntopic: faq\n---\n## A {#a}\nx\n", "file name"),
        ("---\nid: broken\ntitle: T\nversion: 1\ntopic: weather\n---\n## A {#a}\nx\n", "topic"),
        ("---\nid: broken\ntitle: T\nversion: 1\ntopic: faq\n---\n## No anchor\nx\n", "headings"),
        (
            "---\nid: broken\ntitle: T\nversion: 1\ntopic: faq\n---\n## A {#a}\nx\n## B {#a}\ny\n",
            "duplicate",
        ),
        (
            f"---\nid: broken\ntitle: T\nversion: 1\ntopic: faq\n---\n## A {{#a}}\n{'x ' * 700}\n",
            "longer than",
        ),
    ],
    ids=["front-matter", "unterminated", "id", "topic", "heading", "duplicate", "too-long"],
)
def test_malformed_documents_are_refused(tmp_path: Path, content: str, problem: str) -> None:
    (tmp_path / "broken.md").write_text(content, encoding="utf-8")

    with pytest.raises(KnowledgeDataError, match=problem):
        build_corpus(tmp_path)


# Knowledge changed for service hours (Phase A) after the shipped index was built. Until
# the index is rebuilt with ``python -m app.rag build --live``, it is stale: startup
# uses keyword retrieval and sends nothing. Every other difference is a mistake.
PENDING_REBUILD_CHANGED = {
    # Version 2 of these documents: every section's hash changes with the version.
    *(f"restaurant_faq#{a}" for a in ("vegetarian-restaurant", "cuisine", "why-unavailable",
      "waiting-times", "spice-levels", "breakfast-all-day", "no-account", "privacy")),
    *(f"restaurant_history#{a}" for a in ("about", "location", "kitchen")),
    *(f"restaurant_policies#{a}" for a in ("opening-hours", "dine-in-only", "tables",
      "reservations", "ordering", "changing-an-order", "kitchen-notes", "serving-choices",
      "unavailable-dishes", "prices-and-charges", "payment", "outside-food",
      "alcohol-and-smoking", "pets")),
}  # fmt: skip
PENDING_REBUILD_ADDED = {
    "restaurant_faq#menus-by-time",
    *(f"restaurant_history#{a}" for a in ("story", "dining-room", "name", "special-dishes")),
    "service_hours#service-times",
    "service_hours#every-service",
    *(f"service_hours#{period}-menu" for period in ("morning", "afternoon", "evening", "night")),
}


def test_the_shipped_index_is_current_or_only_pending_the_service_hours_rebuild() -> None:
    """Fails when a document or the menu changes in any other way without a rebuild."""
    corpus = default_corpus()
    manifest = read_manifest(DEFAULT_RAG_INDEX_DIR)
    current = {chunk.id: chunk.sha256 for chunk in corpus.chunks}
    indexed = {chunk.id: chunk.sha256 for chunk in manifest.chunks}

    if manifest.knowledge_version == corpus.version:  # rebuilt: everything must match
        index = load_index(
            DEFAULT_RAG_INDEX_DIR, corpus, model="gemini-embedding-2", dimensions=768
        )
        assert index.vectors.shape == (len(corpus.chunks), 768)
        return
    assert manifest.knowledge_version == FROZEN_KNOWLEDGE_VERSION
    changed = {key for key, digest in current.items() if indexed.get(key, digest) != digest}
    assert changed == PENDING_REBUILD_CHANGED
    assert current.keys() - indexed.keys() == PENDING_REBUILD_ADDED
    assert indexed.keys() - current.keys() == set()
    with pytest.raises(EmbeddingIndexError) as raised:
        load_index(DEFAULT_RAG_INDEX_DIR, corpus, model="gemini-embedding-2", dimensions=768)
    assert raised.value.problem is IndexProblem.STALE


def test_the_frozen_benchmark_corpus_and_index_are_the_v2_ones() -> None:
    """The v2 benchmark and the retrieval tests use the knowledge the index was built for."""
    corpus = frozen_corpus()
    index = frozen_index()

    assert corpus.version == FROZEN_KNOWLEDGE_VERSION
    assert "service_hours" not in corpus.doc_ids
    assert index.model == "gemini-embedding-2" and index.dimensions == 768
    assert index.vectors.shape == (len(corpus.chunks), 768) == (103, 768)


def test_breakfast_and_opening_hours_agree_with_the_schedule() -> None:
    """The FAQ and the policy no longer say breakfast is served all day; the generated
    sections list exactly the schedule's dishes."""
    corpus = default_corpus()
    faq = corpus.by_id["restaurant_faq#breakfast-all-day"].text
    policy = corpus.by_id["restaurant_policies#opening-hours"].text

    assert faq.startswith("Not all of them.") and "morning menu, from 7:00 AM to 11:00 AM" in faq
    assert "served all day" not in policy and "open around the clock" in policy
    assert "overnight from 10:30 PM to 7:00 AM" in policy and "demo hours" in policy
    # No closing claims left: the overnight demo hours take orders around the clock.
    for chunk in corpus.chunks:
        if chunk.doc_id in ("restaurant_policies", "restaurant_faq", "service_hours"):
            assert not re.search(r"last orders|closes at|11:00 PM", chunk.text), chunk.id
    times = corpus.by_id["service_hours#service-times"].text
    assert "the overnight menu from 10:30 PM to 7:00 AM" in times
    assert "around the clock" in times and "exactly the night menu" in times
    overnight = corpus.by_id["service_hours#overnight-menu"].text
    assert overnight.startswith("The overnight menu (10:30 PM to 7:00 AM) is demo hours")
    names = {item.id: item.name for item in MENU_SEED}
    for period in SERVICE_SCHEDULE.periods:
        chunk = corpus.by_id[f"service_hours#{period.id}-menu"]
        assert set(chunk.food_ids) == set(SERVICE_SCHEDULE.served_in(period.id))
        for food_id in SERVICE_SCHEDULE.served_in(period.id):
            assert names[food_id] in chunk.text
    assert set(corpus.by_id["service_hours#every-service"].food_ids) == set(
        SERVICE_SCHEDULE.every_service()
    )
    history = corpus.by_id["restaurant_history#special-dishes"].text
    assert "signature" in history and "fictional" in corpus.by_id["restaurant_history#about"].text
