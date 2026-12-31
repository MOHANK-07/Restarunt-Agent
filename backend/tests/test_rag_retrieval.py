"""Hybrid and adaptive retrieval: BM25, semantic search on the frozen v2 index
(``evaluation/frozen``), RRF, rerank, relevance, corrective retrieval, cache, budgets and
keyword fallback. All offline."""

import asyncio
import json

import httpx2
import numpy as np
import pytest
from pydantic import SecretStr

from app.llm.budget import WorkflowBudget, WorkflowLimits
from app.llm.errors import BudgetExceeded, ErrorKind, UsageLimitExceeded
from app.rag.embeddings import GeminiEmbedder, format_query
from app.rag.index import EmbeddingIndex
from app.rag.retrieval import (
    SAFETY_CHUNK_IDS,
    BM25Index,
    KnowledgeRetriever,
    RetrievalMode,
    RetrievalResult,
    reciprocal_rank_fusion,
)
from app.rag.semantic import QueryEmbedder
from evaluation.frozen import frozen_corpus

from .ai_support import FakeMonotonic, budget, json_reply, run
from .rag_support import GEMINI_KEY, FakeEmbeddings, frozen_index

STEPS = ["query_analysis", "retrieval_decision", "query_rewrite", "metadata_filter", "bm25"]
STEPS += ["semantic", "rrf", "rerank", "relevance"]


@pytest.fixture(scope="module")
def index() -> EmbeddingIndex:
    return frozen_index()


def keyword_retriever() -> KnowledgeRetriever:
    return KnowledgeRetriever(frozen_corpus(), semantic_off_reason="disabled")


def hybrid_retriever(
    index: EmbeddingIndex, fake: FakeEmbeddings, *, cache_size: int = 16, key: str = GEMINI_KEY
) -> KnowledgeRetriever:
    embedder = GeminiEmbedder(
        api_key=SecretStr(key), model="gemini-embedding-2", dimensions=768, client=fake.client()
    )
    return KnowledgeRetriever(
        index.corpus,
        index=index,
        query_embedder=QueryEmbedder(embedder, cache_size=cache_size, timeout_seconds=5),
    )


def retrieve(retriever: KnowledgeRetriever, question: str, **limits: object) -> RetrievalResult:
    return run(retriever.retrieve(question, budget(**limits)))


def points_at(fake: FakeEmbeddings, index: EmbeddingIndex, question: str, chunk_id: str) -> None:
    """Make the mock return the stored vector of ``chunk_id`` for ``question``."""
    fake.fixed[format_query(question)] = index.vectors[index.corpus.position[chunk_id]]


def ids(result: RetrievalResult) -> list[str]:
    return [item.chunk.id for item in result.evidence]


# --- Building blocks ----------------------------------------------------------------------


def test_bm25_prefers_rare_terms_and_headings() -> None:
    bm25 = BM25Index(frozen_corpus())
    corpus = frozen_corpus()

    scores = bm25.scores(["wifi"])
    assert corpus.chunks[int(np.argmax(scores))].id == "restaurant_services#wifi"
    assert bm25.idf("wifi") > bm25.idf("dish")
    assert bm25.idf("never-used") == bm25.max_idf
    assert not bm25.scores(["parking"]).any()
    assert bm25.scores([]).sum() == 0


def test_reciprocal_rank_fusion_sums_reciprocal_ranks() -> None:
    fused = reciprocal_rank_fusion([[7, 3, 5], [3, 9]], k=60)

    assert fused[3] == pytest.approx(1 / 62 + 1 / 61)
    assert fused[7] == pytest.approx(1 / 61)
    assert fused[9] == pytest.approx(1 / 62)
    assert max(fused, key=fused.__getitem__) == 3


@pytest.mark.parametrize(
    ("term", "expected"),
    [("biriyani", "biryani"), ("reservaton", "reservation"), ("park", None), ("wifi", None)],
)
def test_spelling_correction_is_conservative(term: str, expected: str | None) -> None:
    assert BM25Index(frozen_corpus()).correct(term) == expected


# --- Keyword retrieval (no semantic search) -----------------------------------------------


@pytest.mark.parametrize(
    ("question", "first"),
    [
        ("Can I pay with GPay?", "restaurant_policies#payment"),
        ("Is there Wi-Fi?", "restaurant_services#wifi"),
        ("Can I bring my dog?", "restaurant_policies#pets"),
        ("Do you take reservations?", "restaurant_policies#reservations"),
        ("Can I get a takeaway parcel?", "restaurant_policies#dine-in-only"),
        ("Is there a service charge?", "restaurant_policies#prices-and-charges"),
        ("What time do you open?", "restaurant_policies#opening-hours"),
        ("Do you have high chairs for kids?", "restaurant_services#children"),
        ("Do you have vegan options?", "dietary_information#vegan"),
        ("Is it wheelchair accessible?", "restaurant_services#accessibility"),
        ("What is in the veg meals?", "menu_information#veg-meals"),
        ("Which dishes are spicy?", "menu_information#spice-levels"),
        ("Is there any discount today?", "offers#current-offers"),
    ],
)
def test_keyword_retrieval_finds_the_right_section(question: str, first: str) -> None:
    result = retrieve(keyword_retriever(), question)

    assert result.grade == "sufficient", result.grade_reason
    assert ids(result)[0] == first
    assert result.method == "keyword" and result.semantic == "disabled"
    assert len(result.evidence) <= 4


def test_metadata_filters_drop_contradicting_chunks() -> None:
    result = retrieve(keyword_retriever(), "Which vegetarian desserts do you have?")

    assert result.grade == "sufficient"
    for item in result.evidence:
        assert item.chunk.food_type in (None, "veg")
        assert item.chunk.category in (None, "desserts")
    step = next(step for step in result.trace if step.name == "metadata_filter")
    assert step.status == "completed" and "category=desserts, food_type=veg" in step.detail


def test_a_named_dish_ranks_its_own_section_first() -> None:
    result = retrieve(
        keyword_retriever(), "Is the chicken biryani spicy and how long will it take?"
    )

    assert ids(result)[0] == "menu_information#chicken-biryani"
    assert result.grade_reason == "named dish"
    assert result.analysis.tool_needs == ("wait_time",)


def test_allergy_questions_always_carry_the_safety_sections() -> None:
    result = retrieve(keyword_retriever(), "Does the payasam contain nuts?")
    unrelated = retrieve(keyword_retriever(), "I am allergic to sesame")

    assert ids(result)[:2] == ["menu_information#payasam", "allergens_named_in_menu#tree-nuts"]
    assert set(SAFETY_CHUNK_IDS) <= set(ids(result))
    assert set(SAFETY_CHUNK_IDS) <= set(ids(unrelated))
    assert unrelated.grade == "sufficient"


@pytest.mark.parametrize(
    "question",
    ["Do you have parking?", "Who is the prime minister of India?", "Where is the toilet?"],
)
def test_unsupported_questions_are_insufficient(question: str) -> None:
    result = retrieve(keyword_retriever(), question)

    assert result.grade == "insufficient"
    assert result.evidence == ()


def test_small_talk_and_live_data_questions_search_nothing() -> None:
    hello = retrieve(keyword_retriever(), "hello!")
    price = retrieve(keyword_retriever(), "How much is the masala dosa?")

    assert hello.grade == "not_needed" and hello.method == "none" and hello.cycles == 0
    assert price.decision == "tools_only" and price.evidence == ()
    assert [step.name for step in price.trace] == ["query_analysis", "retrieval_decision"]


# --- Corrective retrieval -----------------------------------------------------------------


def test_one_corrective_cycle_fixes_spelling_and_relaxes_filters() -> None:
    limits = WorkflowLimits(max_corrective_retrieval_retries=1)
    spent = WorkflowBudget(limits)

    result = run(keyword_retriever().retrieve("Is the biriyani spicy?", spent))

    assert result.corrected and result.cycles == 2
    assert result.grade == "sufficient"
    assert "spelling corrected (1)" in result.refinements
    assert "filters relaxed" in result.refinements
    assert ids(result)[0].startswith("menu_information#") and "biryani" in ids(result)[0]
    assert spent.retrieval_retries == 1
    second = [step.name for step in result.trace if step.cycle == 2]
    assert second == ["metadata_filter", "bm25", "semantic", "rrf", "rerank", "relevance"]


def test_without_retries_left_there_is_no_second_cycle() -> None:
    result = retrieve(
        keyword_retriever(), "Is the biriyani spicy?", max_corrective_retrieval_retries=0
    )

    assert not result.corrected and result.grade == "insufficient"
    step = next(step for step in result.trace if step.name == "corrective_retrieval")
    assert step.status == "skipped" and step.detail == "retry limit reached"


def test_nothing_to_refine_means_no_second_cycle() -> None:
    spent = budget()

    result = run(keyword_retriever().retrieve("Do you have parking?", spent))

    assert not result.corrected and spent.retrieval_retries == 0
    step = next(step for step in result.trace if step.name == "corrective_retrieval")
    assert step.detail == "nothing to refine"


def test_the_trace_names_each_step_without_question_text() -> None:
    result = retrieve(keyword_retriever(), "Call 98765 43210, can I pay with GPay?")

    assert [step.name for step in result.trace] == STEPS
    summary = json.dumps(result.summary())
    assert "98765" not in summary and "GPay" not in summary
    assert '"reranker": "deterministic-features-v1"' in summary


def test_an_empty_question_is_refused() -> None:
    with pytest.raises(ValueError):
        retrieve(keyword_retriever(), "  ")


def test_a_workflow_out_of_time_stops() -> None:
    clock = FakeMonotonic()
    spent = budget(clock=clock, max_seconds=5)
    clock.advance(6)

    with pytest.raises(BudgetExceeded) as caught:
        run(keyword_retriever().retrieve("Is there Wi-Fi?", spent))
    assert caught.value.limit == "workflow_seconds"


# --- Semantic and hybrid search (shipped index, mock query embeddings) --------------------


def test_hybrid_search_finds_what_keywords_miss(index: EmbeddingIndex) -> None:
    fake = FakeEmbeddings()
    question = "Can my furry friend join me for dinner?"
    points_at(fake, index, question, "restaurant_policies#pets")
    spent = budget()

    result = run(hybrid_retriever(index, fake).retrieve(question, spent))

    assert result.method == "hybrid" and result.semantic == "used"
    assert ids(result)[0] == "restaurant_policies#pets"
    assert result.grade_reason.startswith("semantic z")
    assert fake.texts() == [format_query(question)]
    assert spent.embedding_requests == 1
    (call,) = spent.calls
    assert call.provider == "gemini" and call.model == "gemini-embedding-2"
    assert call.outcome == "ok" and call.usage.input_tokens == 7
    semantic_step = next(step for step in result.trace if step.name == "semantic")
    assert semantic_step.status == "completed"
    assert next(step for step in result.trace if step.name == "rrf").status == "completed"


def test_both_rankings_are_fused(index: EmbeddingIndex) -> None:
    fake = FakeEmbeddings()
    points_at(fake, index, "Is there Wi-Fi?", "restaurant_services#wifi")

    result = retrieve(hybrid_retriever(index, fake), "Is there Wi-Fi?")

    top = result.evidence[0]
    assert top.chunk.id == "restaurant_services#wifi"
    assert top.bm25_rank == 1 and top.semantic_rank == 1
    assert top.semantic_score == pytest.approx(1.0, abs=1e-5)


def test_repeated_questions_use_the_bounded_cache(index: EmbeddingIndex) -> None:
    fake = FakeEmbeddings()
    retriever = hybrid_retriever(index, fake, cache_size=2)
    second_budget = budget()

    retrieve(retriever, "Is there Wi-Fi?")
    again = run(retriever.retrieve("Is there Wi-Fi?", second_budget))

    assert len(fake.requests) == 1
    assert again.semantic == "cache" and second_budget.embedding_requests == 0
    assert second_budget.calls == ()
    for question in ("Do you take reservations?", "Can I pay by card?", "Is there Wi-Fi?"):
        retrieve(retriever, question)
    assert retriever.query_embedder is not None
    assert retriever.query_embedder.cache_len() == 2  # least recently used dropped
    assert len(fake.requests) == 4  # Wi-Fi was evicted and asked again
    assert retriever.query_embedder.stats()["cache_hits"] == 1


def test_the_cache_keeps_no_question_text(index: EmbeddingIndex) -> None:
    retriever = hybrid_retriever(index, FakeEmbeddings())
    retrieve(retriever, "Is there Wi-Fi for table seven?")

    assert retriever.query_embedder is not None
    keys = list(retriever.query_embedder._cache)
    assert len(keys) == 1 and len(keys[0]) == 64 and "Wi-Fi" not in keys[0]


@pytest.mark.parametrize(
    ("reply", "reason", "requests"),
    [
        (json_reply({"error": {"status": "UNAVAILABLE"}}, 503), "unavailable", 1),
        (json_reply({}, 429, {"Retry-After": "20"}), "rate_limited", 1),
        (httpx2.ConnectError("refused"), "network", 1),
        (json_reply({"embeddings": []}), "invalid_output", 1),
    ],
)
def test_provider_failures_fall_back_to_keywords(
    index: EmbeddingIndex, reply: object, reason: str, requests: int
) -> None:
    fake = FakeEmbeddings()
    fake.queue(reply)  # type: ignore[arg-type]
    spent = budget()

    result = run(hybrid_retriever(index, fake).retrieve("Is there Wi-Fi?", spent))

    assert result.method == "keyword" and result.semantic == reason
    assert ids(result)[0] == "restaurant_services#wifi"  # keyword search still answers
    assert len(fake.requests) == requests
    assert [call.outcome for call in spent.calls] == [ErrorKind(reason)]
    step = next(step for step in result.trace if step.name == "semantic")
    assert step.status == "fallback" and "keyword only" in step.detail


def test_a_failure_cools_the_endpoint_down_for_every_request(index: EmbeddingIndex) -> None:
    fake = FakeEmbeddings()
    fake.queue(json_reply({}, 503))
    retriever = hybrid_retriever(index, fake)

    retrieve(retriever, "Is there Wi-Fi?")
    later = retrieve(retriever, "Do you take reservations?")

    assert len(fake.requests) == 1
    assert later.semantic == "cooling_down" and later.method == "keyword"
    assert retriever.semantic_status == "cooling_down"


def test_a_slow_embedding_times_out_into_keywords(index: EmbeddingIndex) -> None:
    fake = FakeEmbeddings()

    async def stall(_request: httpx2.Request) -> httpx2.Response:
        await asyncio.sleep(5)
        raise AssertionError("not reached")

    fake.queue(stall)
    retriever = hybrid_retriever(index, fake)
    assert retriever.query_embedder is not None
    retriever.query_embedder.timeout_seconds = 0.05

    result = retrieve(retriever, "Is there Wi-Fi?")

    assert result.semantic == "timeout" and ids(result)[0] == "restaurant_services#wifi"


def test_the_embedding_budget_is_respected(index: EmbeddingIndex) -> None:
    fake = FakeEmbeddings()

    result = retrieve(hybrid_retriever(index, fake), "Is there Wi-Fi?", max_embedding_requests=0)

    assert result.semantic == "embedding_budget" and fake.requests == []


def test_the_daily_cap_is_respected(index: EmbeddingIndex) -> None:
    class Exhausted:
        async def reserve_call(self) -> None:
            raise UsageLimitExceeded("daily_calls")

    fake = FakeEmbeddings()
    spent = WorkflowBudget(WorkflowLimits(), quota=Exhausted())

    result = run(hybrid_retriever(index, fake).retrieve("Is there Wi-Fi?", spent))

    assert result.semantic == "daily_limit" and fake.requests == []


def test_without_a_key_or_index_nothing_is_sent(index: EmbeddingIndex) -> None:
    fake = FakeEmbeddings()
    embedder = GeminiEmbedder(api_key=None, model="gemini-embedding-2", dimensions=768, client=None)
    no_client = KnowledgeRetriever(
        index.corpus,
        index=index,
        query_embedder=QueryEmbedder(embedder, cache_size=4, timeout_seconds=5),
    )
    stale = KnowledgeRetriever(index.corpus, semantic_off_reason="index_stale")

    assert retrieve(no_client, "Is there Wi-Fi?").semantic == "disabled"
    assert no_client.semantic_status == "disabled"
    result = retrieve(stale, "Is there Wi-Fi?")
    assert result.semantic == "index_stale" and result.method == "keyword"
    step = next(step for step in result.trace if step.name == "semantic")
    assert step.status == "fallback"
    assert fake.requests == []


def flat(index: EmbeddingIndex) -> np.ndarray:
    """A direction close to every chunk alike: semantic search finds nothing that stands out."""
    mean = index.vectors.mean(axis=0)
    return mean / np.linalg.norm(mean)


def test_correction_reembeds_only_a_changed_question(index: EmbeddingIndex) -> None:
    fake = FakeEmbeddings()
    fake.fixed[format_query("Is the biriyani spicy?")] = flat(index)
    fake.fixed[format_query("Do you have parking?")] = flat(index)
    spent, parking = budget(), budget()

    result = run(hybrid_retriever(index, fake).retrieve("Is the biriyani spicy?", spent))
    unchanged = run(hybrid_retriever(index, fake).retrieve("Do you have parking?", parking))

    assert result.corrected and result.grade == "sufficient"
    assert spent.embedding_requests == 2  # the corrected text is embedded once more
    assert fake.texts(0) == [format_query("Is the biriyani spicy?")]
    assert fake.texts(1) == [format_query("Is the biriyani spicy? (biryani)")]
    assert not unchanged.corrected and unchanged.grade == "insufficient"
    assert parking.embedding_requests == 1


def test_a_flat_semantic_match_is_not_enough(index: EmbeddingIndex) -> None:
    fake = FakeEmbeddings()
    fake.fixed[format_query("Where is the toilet?")] = flat(index)

    result = retrieve(hybrid_retriever(index, fake), "Where is the toilet?")

    assert result.method == "hybrid" and result.grade == "insufficient"


def test_the_index_must_belong_to_the_corpus(index: EmbeddingIndex) -> None:
    other = frozen_corpus().__class__(
        chunks=index.corpus.chunks, catalog_version=index.corpus.catalog_version
    )
    with pytest.raises(ValueError):
        KnowledgeRetriever(other, index=index)


# --- Plain baselines for the offline evaluation -------------------------------------------


def test_plain_modes_for_baselines(index: EmbeddingIndex) -> None:
    fake = FakeEmbeddings()
    question = "Can my furry friend join me for dinner?"
    points_at(fake, index, question, "restaurant_policies#pets")
    points_at(fake, index, "Is there Wi-Fi?", "restaurant_services#wifi")
    retriever = hybrid_retriever(index, fake)

    keyword = run(retriever.search(question, budget(), mode=RetrievalMode.KEYWORD, top_k=3))
    semantic = run(retriever.search(question, budget(), mode=RetrievalMode.SEMANTIC, top_k=3))
    hybrid = run(retriever.search("Is there Wi-Fi?", budget(), mode=RetrievalMode.HYBRID))

    assert keyword.semantic == "not_used" and len(fake.requests) == 2
    assert all(hit.chunk.id != "restaurant_policies#pets" for hit in keyword.hits)
    assert semantic.hits[0].chunk.id == "restaurant_policies#pets" and semantic.semantic == "used"
    assert [hit.rank for hit in semantic.hits] == [1, 2, 3]
    assert hybrid.hits[0].chunk.id == "restaurant_services#wifi" and len(hybrid.hits) == 5
    offline = run(keyword_retriever().search(question, budget(), mode=RetrievalMode.SEMANTIC))
    assert offline.hits == () and offline.semantic == "disabled"


def test_with_under_a_second_left_semantic_search_is_skipped(index: EmbeddingIndex) -> None:
    fake = FakeEmbeddings()
    clock = FakeMonotonic()
    spent = budget(clock=clock, max_seconds=5)
    clock.advance(4.5)

    result = run(hybrid_retriever(index, fake).retrieve("Is there Wi-Fi?", spent))

    assert result.semantic == "no_time" and result.method == "keyword"
    assert fake.requests == [] and result.evidence[0].chunk.id == "restaurant_services#wifi"


# --- Focused evidence (QA fix pass 1: D5 and D6) ------------------------------------------


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Can I bring my own birthday cake?", ["restaurant_policies#outside-food"]),
        ("Can I bring a cake from outside?", ["restaurant_policies#outside-food"]),
        ("Can I pay with GPay?", ["restaurant_policies#payment"]),
        ("Do you accept Paytm?", ["restaurant_policies#payment"]),
        ("Is there any discount today?", ["offers#current-offers"]),
        ("Do you have any offers?", ["offers#current-offers"]),
        ("Any coupons or deals?", ["offers#current-offers"]),
        (
            "Do you take reservations and what time do you open?",
            ["restaurant_policies#opening-hours", "restaurant_policies#reservations"],
        ),
    ],
)
def test_evidence_stays_on_the_question(question: str, expected: list[str]) -> None:
    """Sections that only share a broad word ("offer", "food", "pay") stay out; a section
    that adds a part of the question the first one lacks comes in."""
    assert ids(retrieve(keyword_retriever(), question)) == expected


@pytest.mark.parametrize(
    "question",
    ["I'm allergic to peanuts. Can I eat Idli?", "Is Idli safe for a peanut allergy?"],
)
def test_a_named_dish_comes_first_without_unrelated_allergen_lists(question: str) -> None:
    result = retrieve(keyword_retriever(), question)

    assert ids(result)[0] == "menu_information#idli"
    assert result.evidence[0].role == "primary" and result.grade_reason == "named dish"
    assert set(ids(result)) == {"menu_information#idli", *SAFETY_CHUNK_IDS}
    step = next(step for step in result.trace if step.name == "metadata_filter")
    assert "allergen lists: none" in step.detail


@pytest.mark.parametrize(
    ("question", "dish", "allergen_list"),
    [
        ("Does idli contain coconut?", "idli", "coconut"),
        (
            "I have a shellfish allergy, is the prawn pepper fry ok?",
            "prawn-pepper-fry",
            "shellfish",
        ),
        ("Is the payasam dairy free?", "payasam", "milk"),
    ],
)
def test_the_list_of_a_named_allergen_is_used(question: str, dish: str, allergen_list: str) -> None:
    found = ids(retrieve(keyword_retriever(), question))

    assert found[0] == f"menu_information#{dish}"
    assert f"allergens_named_in_menu#{allergen_list}" in found
    assert [i for i in found if i.startswith("allergens_named_in_menu#")] == [
        f"allergens_named_in_menu#{allergen_list}"
    ]


def test_why_sold_out_puts_the_explanation_first() -> None:
    result = retrieve(keyword_retriever(), "Why is mutton biryani sold out?")

    assert ids(result)[0] == "restaurant_faq#why-unavailable"
    assert not any(i.startswith("menu_information#") for i in ids(result))
    assert result.analysis.tool_needs == ("availability",)
    assert result.analysis.dish_ids == ("mutton-biryani",)  # kept for the stock tool


def test_focus_holds_in_hybrid_mode(index: EmbeddingIndex) -> None:
    """Semantic search ranks an unrelated section first; it still does not become evidence."""
    fake = FakeEmbeddings()
    points_at(
        fake, index, "Is Idli safe for a peanut allergy?", "allergens_named_in_menu#shellfish"
    )
    points_at(fake, index, "Can I pay with GPay?", "dietary_information#jain")
    points_at(fake, index, "Why is mutton biryani sold out?", "menu_information#mutton-biryani")
    retriever = hybrid_retriever(index, fake)

    peanut = retrieve(retriever, "Is Idli safe for a peanut allergy?")
    gpay = retrieve(retriever, "Can I pay with GPay?")
    sold_out = retrieve(retriever, "Why is mutton biryani sold out?")

    assert all(result.method == "hybrid" for result in (peanut, gpay, sold_out))
    assert set(ids(peanut)) == {"menu_information#idli", *SAFETY_CHUNK_IDS}
    assert ids(gpay) == ["restaurant_policies#payment"]
    assert ids(sold_out)[0] == "restaurant_faq#why-unavailable"
