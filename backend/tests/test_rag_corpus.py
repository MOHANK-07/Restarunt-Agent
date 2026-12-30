"""The knowledge documents: stable IDs and metadata, menu consistency, no live data."""

import re
from pathlib import Path

import pytest

from app.rag.corpus import (
    KNOWLEDGE_DIR,
    MAX_CHUNK_CHARS,
    TOPICS,
    KnowledgeDataError,
    build_corpus,
    default_corpus,
)
from app.seed import MENU_SEED

from .rag_support import shipped_index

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
    assert doc_ids == DOCUMENTS | {"menu_information", "allergens_named_in_menu"}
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


def test_the_shipped_index_matches_the_knowledge_base() -> None:
    """Fails when a document or the menu changes without rebuilding the index."""
    index = shipped_index()

    assert index.model == "gemini-embedding-2" and index.dimensions == 768
    assert index.vectors.shape == (len(default_corpus().chunks), 768)
