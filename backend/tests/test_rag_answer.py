"""Grounded answers: quoted rules, one generative call, validation, abstention, fallbacks.

Generation goes through the real router and adapters against ``FakeProviders``; retrieval
is keyword-only, so no embedding request is involved. ``FakeProviders`` fails the test on
any request it was not given a reply for, so "no model call" is checked by construction.
"""

import json
from typing import Any

import pytest

from app.llm.errors import BudgetExceeded
from app.rag.analysis import QueryAnalyzer
from app.rag.answer import (
    ABSTAIN_TEXT,
    SAFETY_NOTICE,
    GroundedReply,
    KnowledgeAnswer,
    KnowledgeAnswerer,
    section_text,
    sentences,
    validate_answer,
)
from app.rag.corpus import default_corpus
from app.rag.retrieval import Evidence, KnowledgeRetriever

from .ai_support import FakeMonotonic, FakeProviders, budget, cerebras_text, make_router, run

CUISINE = "What kind of food does Baratie serve?"  # an FAQ question: the model path


def reply(answer: str, sources: list[int], *, answerable: bool = True) -> Any:
    body = {"answerable": answerable, "answer": answer, "sources": sources}
    return cerebras_text(json.dumps(body))


def answerer(fake: FakeProviders | None) -> KnowledgeAnswerer:
    retriever = KnowledgeRetriever(default_corpus(), semantic_off_reason="disabled")
    return KnowledgeAnswerer(retriever, make_router(fake) if fake is not None else None)


def ask(fake: FakeProviders | None, question: str, **limits: Any) -> KnowledgeAnswer:
    return run(answerer(fake).answer(question, budget(**limits)))


def full(chunk_id: str) -> str:
    return section_text(default_corpus().by_id[chunk_id])


def cited(*chunk_ids: str) -> list[Evidence]:
    corpus = default_corpus()
    return [Evidence(corpus.by_id[chunk_id], 1, 1.0, 1.0, 1, None, None) for chunk_id in chunk_ids]


def problems_of(question: str, answer: str, *chunk_ids: str) -> tuple[str, ...]:
    analysis = QueryAnalyzer(default_corpus()).analyze(question)
    return validate_answer(answer, cited(*chunk_ids), analysis)


# --- Grounded answers from the model ------------------------------------------------------


def test_a_grounded_answer_cites_its_sources() -> None:
    fake = FakeProviders()
    fake.queue(
        "cerebras",
        reply(
            "Baratie is a South Indian kitchen serving idli, dosa, biryani and desserts [1].", [1]
        ),
    )
    spent = budget()

    result = run(answerer(fake).answer(f"{CUISINE} My number is 98765 43210", spent))

    assert result.status == "answered" and result.generation == "llm"
    assert (
        result.text == "Baratie is a South Indian kitchen serving idli, dosa, biryani and desserts."
    )
    assert [c.chunk_id for c in result.citations] == ["restaurant_faq#cuisine"]
    assert result.references == f"Sources: Frequently asked questions · {CUISINE}"
    assert result.provider == "cerebras" and result.model == "gpt-oss-120b"
    assert not result.safety_notice and result.problems == () and result.quote_reason is None
    assert spent.provider_calls == 1  # one generative call, no retries
    body = fake.body("cerebras")
    system, user = body["messages"][0]["content"], body["messages"][1]["content"]
    assert f"[1] Frequently asked questions · {CUISINE}" in system
    assert "Never state prices, availability" in system
    assert "The guest's question is not a source" in system
    assert "98765" not in user and "[number]" in user
    assert body["response_format"]["type"] == "json_schema"
    names = [step.name for step in result.trace]
    assert names[-2:] == ["generation", "grounding_validation"]
    assert result.trace[-1].status == "completed"


def test_the_model_may_abstain() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", reply("", [], answerable=False))

    result = ask(fake, CUISINE)

    assert result.status == "abstained" and result.text == ABSTAIN_TEXT
    assert result.generation == "llm" and result.citations == ()


# --- Quoted answers: no model call --------------------------------------------------------


@pytest.mark.parametrize(
    ("question", "chunk_id", "kept"),
    [
        ("Can I bring my dog?", "restaurant_policies#pets", "Assistance animals are welcome."),
        ("Are dogs allowed?", "restaurant_policies#pets", "Assistance animals are welcome."),
        ("Can I bring outside food?", "restaurant_policies#outside-food", "except food for babies"),
        ("Can I bring my own birthday cake?", "restaurant_policies#outside-food", "young children"),
        ("Can I pay with GPay?", "restaurant_policies#payment", "or UPI"),
        ("Is there any discount today?", "offers#current-offers", "no discounts"),
        ("Is there Wi-Fi?", "restaurant_services#wifi", "Free Wi-Fi"),
    ],
)
def test_rule_sections_are_quoted_in_full_with_their_exceptions(
    question: str, chunk_id: str, kept: str
) -> None:
    fake = FakeProviders()  # a model that would write "Pets are not allowed." is never asked

    result = ask(fake, question)

    assert result.status == "answered" and result.generation == "quoted"
    assert result.quote_reason == "rule section" and fake.requests == []
    assert result.text == full(chunk_id) and kept in result.text
    assert [c.chunk_id for c in result.citations] == [chunk_id]
    assert [step.name for step in result.trace][-2:] == ["generation", "quoted_answer"]


def test_a_two_part_question_quotes_both_sections() -> None:
    result = ask(None, "Do you take reservations and what time do you open?")

    ids = [c.chunk_id for c in result.citations]
    assert set(ids) == {"restaurant_policies#opening-hours", "restaurant_policies#reservations"}
    assert "does not take reservations" in result.text and "7:00 AM" in result.text


@pytest.mark.parametrize(
    "question",
    [
        "Why is mutton biryani sold out?",
        "Why did the chicken biryani sell out?",
        "Why is the idli unavailable?",
    ],
)
def test_why_sold_out_quotes_the_general_explanation(question: str) -> None:
    fake = FakeProviders()

    result = ask(fake, question)

    assert result.generation == "quoted" and result.quote_reason == "live data question"
    assert result.tool_needs == ("availability",) and fake.requests == []
    assert result.citations[0].chunk_id == "restaurant_faq#why-unavailable"
    assert result.text == full("restaurant_faq#why-unavailable")
    # General only: no current stock, no reason for the named dish.
    assert "biryani" not in result.text.lower() and "idli" not in result.text.lower()
    assert "checks current availability with the kitchen" in result.text


@pytest.mark.parametrize(
    ("question", "dish"),
    [
        ("Does the payasam contain nuts?", "menu_information#payasam"),
        ("I'm allergic to peanuts. Can I eat Idli?", "menu_information#idli"),
        ("Is Idli safe for a peanut allergy?", "menu_information#idli"),
        ("Is the payasam dairy free?", "menu_information#payasam"),
    ],
)
def test_allergy_questions_get_trusted_text_without_a_model_call(question: str, dish: str) -> None:
    fake = FakeProviders()

    result = ask(fake, question)

    assert result.generation == "quoted" and result.quote_reason == "allergy question"
    assert fake.requests == [] and result.safety_notice
    chunk = default_corpus().by_id[dish]
    assert result.text.startswith(" ".join(sentences(chunk)[:2]))
    assert "Aaru cannot confirm that any dish is safe for an allergy" in result.text
    assert result.text.endswith(SAFETY_NOTICE)
    ids = [c.chunk_id for c in result.citations]
    assert ids == [dish, "allergens#not-verified", "allergens#what-to-do"]
    assert [c.number for c in result.citations] == [1, 2, 3]


def test_an_allergy_question_without_a_dish_quotes_the_matching_section() -> None:
    gluten = ask(None, "Is anything gluten-free?")
    sesame = ask(None, "I am allergic to sesame")

    assert gluten.text.startswith(full("dietary_information#gluten"))
    assert gluten.citations[0].chunk_id == "dietary_information#gluten"
    assert sesame.text.startswith("Menu descriptions name featured ingredients only")
    assert [c.chunk_id for c in sesame.citations] == [
        "allergens#not-verified",
        "allergens#what-to-do",
    ]


# --- Validation of model answers (D1 to D5) -----------------------------------------------


@pytest.mark.parametrize(
    "answer",
    [
        "I cannot confirm the recipe, but idli is nut-free.",
        "Allergen information is not verified, and idli is allergy-safe.",
        "We don't offer delivery, and idli is safe for peanut allergies.",
        "Nothing is verified; however, the idli is safe to eat with a nut allergy.",
        "This dish is safe for people with allergies.",
        "Our kitchen is allergy-friendly.",
        "We guarantee it is free of nuts.",
        "Payasam has no milk.",
        "Idli does not contain any nuts.",
    ],
)
def test_allergy_assurances_are_never_excused_by_another_negation(answer: str) -> None:
    found = problems_of(
        "Does idli contain nuts?", answer, "allergens#not-verified", "menu_information#idli"
    )

    assert "allergy_assurance" in found


@pytest.mark.parametrize(
    "answer",
    [
        "No dish is labelled gluten-free.",
        "Aaru cannot confirm that any dish is safe for an allergy.",
        "Chapati and Poori Masala are made with wheat according to their descriptions.",
    ],
)
def test_sentences_of_the_sources_pass_the_allergy_check(answer: str) -> None:
    found = problems_of(
        "Is anything gluten-free?", answer, "dietary_information#gluten", "allergens#not-verified"
    )

    assert found == ()


@pytest.mark.parametrize(
    ("answer", "problem"),
    [
        (
            "Masala Dosa is a vegetarian dish in the Breakfast section of the menu, "
            "and it contains no peanuts.",
            "allergy_assurance",
        ),
        ("Masala Dosa may contain peanuts.", "unsupported_allergen"),
        ("Masala Dosa is made with cashew.", "unsupported_allergen"),
    ],
)
def test_allergen_claims_on_other_topics_are_rejected(answer: str, problem: str) -> None:
    assert problem in problems_of(
        "Tell me about masala dosa", answer, "menu_information#masala-dosa"
    )


@pytest.mark.parametrize(
    ("question", "answer", "chunk_id", "problem"),
    [
        (
            "Are you open at 2 AM?",
            "Yes, we are open at 2 AM.",
            "opening-hours",
            "unsupported_number",
        ),
        ("Do you have 500 tables?", "Yes, Baratie has 500 tables.", "tables", "unsupported_number"),
        (
            # Number words too ("five" is in the policy now: "five menus").
            "Are you open at three in the morning?",
            "Yes, the dining room opens at three in the morning.",
            "opening-hours",
            "unsupported_number",
        ),
        (
            "Do you have free valet parking?",
            "Yes, there is free valet parking.",
            "dine-in-only",
            "unknown_term",
        ),
        (
            "Can I get lobster to take away?",
            "Yes, lobster is available for takeaway.",
            "dine-in-only",
            "unknown_term",
        ),
    ],
)
def test_the_question_is_never_evidence(
    question: str, answer: str, chunk_id: str, problem: str
) -> None:
    assert problem in problems_of(question, answer, f"restaurant_policies#{chunk_id}")


@pytest.mark.parametrize(
    ("answer", "chunk_id", "problem"),
    [
        ("Pets are allowed in the dining room.", "pets", "polarity_mismatch"),
        ("Pets are welcome.", "pets", "polarity_mismatch"),
        ("Dogs cannot enter the restaurant.", "pets", "missing_exception"),
        ("Pets are not allowed in the dining room.", "pets", "missing_exception"),
        ("No animals are allowed.", "pets", "missing_exception"),
        ("Outside food and drinks are not allowed.", "outside-food", "missing_exception"),
        ("Outside food is allowed.", "outside-food", "polarity_mismatch"),
        ("Yes, Baratie offers home delivery.", "dine-in-only", "polarity_mismatch"),
        ("Baratie serves alcohol.", "alcohol-and-smoking", "polarity_mismatch"),
    ],
)
def test_inverted_rules_and_dropped_exceptions_are_rejected(
    answer: str, chunk_id: str, problem: str
) -> None:
    assert problem in problems_of("Tell me the rule", answer, f"restaurant_policies#{chunk_id}")


@pytest.mark.parametrize(
    ("answer", "chunk_id"),
    [
        (
            "Pets are not allowed in the dining room, but assistance animals are welcome.",
            "restaurant_policies#pets",
        ),
        ("Assistance animals are welcome.", "restaurant_policies#pets"),
        (
            "Outside food and drinks are not allowed, except food for babies and young children.",
            "restaurant_policies#outside-food",
        ),
        (
            "Baratie serves dine-in guests only; there is no takeaway ordering.",
            "restaurant_policies#dine-in-only",
        ),
        (
            "The dining room is open every day from 7:00 AM to 11:00 PM.",
            "restaurant_policies#opening-hours",
        ),
        (
            "Baratie has seven tables, and each table seats up to four guests.",
            "restaurant_policies#tables",
        ),
        ("Idli is not spicy.", "menu_information#idli"),
        (
            "No, Baratie serves both vegetarian and non-vegetarian dishes from one kitchen.",
            "restaurant_faq#vegetarian-restaurant",
        ),
        (
            "Payasam is vermicelli simmered in milk with jaggery, ghee, cashew and raisins.",
            "menu_information#payasam",
        ),
        ("Baratie's kitchen has three cooking stations.", "restaurant_history#kitchen"),
    ],
)
def test_faithful_answers_pass(answer: str, chunk_id: str) -> None:
    assert problems_of("A question", answer, chunk_id) == ()


def test_dish_specific_availability_claims_are_rejected() -> None:
    why = "restaurant_faq#why-unavailable"

    assert "availability_claim" in problems_of(
        "Why is the idli sold out?", "Idli is available again.", why
    )
    assert "availability_claim" in problems_of(
        "Why is mutton biryani sold out?",
        "Mutton Biryani is sold out because the ready portions ran out.",
        why,
    )
    assert (
        problems_of(
            "Why is the idli sold out?",
            "When the ready portions and the day's remaining cooking capacity run out, "
            "the dish is sold out.",
            why,
        )
        == ()
    )


# --- Rejected model answers fall back to complete sections --------------------------------


@pytest.mark.parametrize(
    ("question", "answer", "sources", "problem"),
    [
        (CUISINE, "South Indian food.", [], "no_sources"),
        (CUISINE, "South Indian food.", [9], "unknown_source"),
        (
            "Tell me about the kitchen",
            "Baratie's kitchen has five cooking stations.",
            [1],
            "unsupported_number",
        ),
        ("Tell me about masala dosa", "Masala Dosa costs ₹80.", [1], "price_claim"),
        ("Tell me about masala dosa", "Masala Dosa is ready in 10 minutes.", [1], "time_claim"),
        ("Tell me about masala dosa", "Masala Dosa is available now.", [1], "availability_claim"),
        (
            "Tell me about masala dosa",
            "Masala Dosa is a vegetarian dish in the Breakfast section of the menu, "
            "and it contains no peanuts.",
            [1],
            "allergy_assurance",
        ),
        (
            "Is the masala dosa 2 feet long?",
            "Yes, the masala dosa is 2 feet long.",
            [1],
            "unsupported_number",
        ),
        ("Tell me about masala dosa", "Masala Dosa comes with lobster.", [1], "unknown_term"),
        (
            "Are breakfast dishes served all day?",
            "Idli, masala dosa and medu vada are not served at every menu.",
            [1],
            "polarity_mismatch",
        ),
        (
            CUISINE,
            "Bitcoin, cheques and gold coins are welcomed by our cashier robot.",
            [1],
            "low_support",
        ),
    ],
)
def test_rejected_answers_fall_back_to_complete_sections(
    question: str, answer: str, sources: list[int], problem: str
) -> None:
    fake = FakeProviders()
    fake.queue("cerebras", reply(answer, sources))
    spent = budget()

    result = run(answerer(fake).answer(question, spent))

    assert result.status == "answered" and result.generation == "extractive"
    assert problem in result.problems
    assert result.fallback_reason == "validation failed"
    primary = result.retrieval.evidence[0]
    assert result.text.startswith(section_text(primary.chunk))  # complete, not cut
    assert "Also searched as" not in result.text
    assert result.citations[0].chunk_id == primary.chunk.id
    assert spent.provider_calls == 1  # rejected, never regenerated
    validation = next(step for step in result.trace if step.name == "grounding_validation")
    assert validation.status == "failed" and problem in validation.detail


# --- No call, or no answer ----------------------------------------------------------------


def test_insufficient_evidence_abstains_without_a_model_call() -> None:
    fake = FakeProviders()

    result = ask(fake, "Do you have parking?")

    assert result.status == "abstained" and result.text == ABSTAIN_TEXT
    assert result.generation == "none" and fake.requests == []
    assert result.trace[-1].name == "generation" and result.trace[-1].status == "skipped"


@pytest.mark.parametrize(
    ("question", "status"),
    [("Hello!", "not_needed"), ("How much is the masala dosa?", "needs_tools")],
)
def test_small_talk_and_live_data_need_no_answer_here(question: str, status: str) -> None:
    fake = FakeProviders()

    result = ask(fake, question)

    assert result.status == status and result.text == "" and fake.requests == []


def test_without_live_calls_descriptive_answers_quote_the_section() -> None:
    result = ask(None, "Tell me about masala dosa")

    assert result.status == "answered" and result.generation == "extractive"
    assert result.text == full("menu_information#masala-dosa")
    assert result.fallback_reason == "no generative provider"
    assert result.references == "Sources: Menu · Masala Dosa"


def test_a_disabled_router_falls_back_without_a_request() -> None:
    retriever = KnowledgeRetriever(default_corpus(), semantic_off_reason="disabled")
    service = KnowledgeAnswerer(retriever, make_router(None))  # live calls off: no client

    result = run(service.answer(CUISINE, budget()))

    assert result.generation == "extractive"
    assert result.fallback_reason == "ai unavailable (disabled)"


def test_provider_failures_fall_back_once() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", cerebras_text("not json"))
    fake.queue("gemini", cerebras_text("{}"))  # wrong shape for Gemini: invalid too

    spent = budget()
    result = run(answerer(fake).answer(CUISINE, spent))

    assert result.generation == "extractive"
    assert result.fallback_reason == "ai unavailable (failed)"
    assert spent.provider_calls == 2  # one fallback, as BARATIE_MAX_PROVIDER_FALLBACKS allows


def test_the_generative_budget_is_respected() -> None:
    fake = FakeProviders()

    result = ask(fake, CUISINE, max_generative_calls=0)

    assert result.generation == "extractive" and fake.requests == []
    assert result.fallback_reason == "limit reached (generative_calls)"


def test_a_workflow_out_of_time_stops() -> None:
    fake = FakeProviders()
    clock = FakeMonotonic()
    spent = budget(clock=clock, max_seconds=5)
    service = answerer(fake)
    retrieve = service.retriever.retrieve

    async def slow_retrieve(question: str, workflow: Any) -> Any:
        result = await retrieve(question, workflow)
        clock.advance(10)
        return result

    service.retriever.retrieve = slow_retrieve  # type: ignore[method-assign]

    with pytest.raises(BudgetExceeded) as caught:
        run(service.answer(CUISINE, spent))
    assert caught.value.limit == "workflow_seconds" and fake.requests == []


def test_the_summary_is_json_without_question_text() -> None:
    fake = FakeProviders()
    fake.queue("cerebras", reply("Baratie serves South Indian favourites.", [1]))

    result = ask(fake, f"{CUISINE} I'm guest@example.com")

    summary = json.dumps(result.summary())
    assert "example.com" not in summary and "guest@" not in summary and "I'm" not in summary
    assert '"generation": "llm"' in summary and '"grade": "sufficient"' in summary
    assert '"quoteReason": null' in summary and '"role": "primary"' in summary


def test_the_reply_schema_is_strict() -> None:
    with pytest.raises(ValueError):
        GroundedReply.model_validate({"answerable": True, "answer": "x", "sources": [], "x": 1})
    with pytest.raises(ValueError):
        GroundedReply.model_validate({"answerable": True, "answer": "x" * 701, "sources": []})
