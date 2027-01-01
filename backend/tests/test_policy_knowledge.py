"""Restaurant policies: the overview for broad questions, each rule's own section otherwise.

Offline, on the shipped corpus by keyword (the embedding index is not needed). The
model router talks to ``FakeProviders``, which fails the test on any request it was
not told to expect: policy answers are quoted, never generated.
"""

from collections.abc import Iterator
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import text

import app.main as main_module
from app.main import create_app
from app.rag.analysis import QueryAnalyzer
from app.rag.answer import KnowledgeAnswer, KnowledgeAnswerer, section_text
from app.rag.corpus import default_corpus
from app.rag.retrieval import POLICY_OVERVIEW_ID, KnowledgeRetriever
from evaluation.frozen import frozen_corpus

from .ai_support import CEREBRAS_KEY, FakeProviders, budget, make_router, run
from .support import SettingsFactory

OVERVIEW = POLICY_OVERVIEW_ID
QUALITY_SENTENCE = (
    "If a dish does not meet quality expectations, guests are encouraged to inform their "
    "server immediately so we can replace it or adjust the bill."
)
BROAD = [
    "What are your restaurant policies?",  # the Try asking guide's example
    "what are your restaurant policies",
    "What are Baratie's policies?",
    "Tell me about your policies",
    "What is your policy?",
    "policies?",
    "What are the house rules?",
    "Do you have any rules I should know?",
    "Which rules do guests need to follow?",
    "Can you summarise your policies?",
    "Give me an overview of the restaurant policies",
    "What are the main restaurant rules?",
    "Any guidelines for guests?",
]
SPECIFIC = [
    ("Are pets allowed inside?", "restaurant_policies#pets"),
    ("Can I bring my dog?", "restaurant_policies#pets"),
    ("What are the rules for dogs?", "restaurant_policies#pets"),
    ("What is your pet policy?", "restaurant_policies#pets"),
    ("What is assistance animals", "restaurant_policies#pets"),
    ("What is an assistance animal?", "restaurant_policies#pets"),
    ("Is a guide dog allowed?", "restaurant_policies#pets"),
    ("Can I bring outside food?", "restaurant_policies#outside-food"),
    ("What is the policy on outside food?", "restaurant_policies#outside-food"),
    ("Can I bring baby food?", "restaurant_policies#outside-food"),
    ("Do you have a cancellation policy?", "restaurant_policies#changing-an-order"),
    ("What is your cancellation policy?", "restaurant_policies#changing-an-order"),
    ("Is smoking allowed inside?", "restaurant_policies#alcohol-and-smoking"),
    ("Can I pay with GPay?", "restaurant_policies#payment"),
    ("What if a dish does not meet quality expectations?", "restaurant_policies#food-quality"),
    ("I have a complaint about my food", "restaurant_policies#food-quality"),
    ("The dish is undercooked", "restaurant_policies#food-quality"),
    ("Can I get a refund if I don't like my food?", "restaurant_policies#food-quality"),
    ("Can I take photos?", "restaurant_policies#photos-and-privacy"),
    ("Can I post pictures of other guests on Instagram?", "restaurant_policies#photos-and-privacy"),
    ("What is your privacy policy?", "restaurant_policies#photos-and-privacy"),
    ("How are staff disciplined?", "restaurant_policies#staff-conduct"),
    ("How do you handle staff misconduct?", "restaurant_policies#staff-conduct"),
    ("What if a waiter is rude?", "restaurant_policies#staff-conduct"),
    ("Do staff share my information?", "restaurant_policies#staff-conduct"),
]  # fmt: skip


@pytest.fixture(scope="module")
def providers() -> FakeProviders:
    return FakeProviders()  # nothing queued: any provider request fails the test


@pytest.fixture(scope="module")
def answerer(providers: FakeProviders) -> KnowledgeAnswerer:
    retriever = KnowledgeRetriever(default_corpus(), semantic_off_reason="disabled")
    return KnowledgeAnswerer(retriever, make_router(providers))


def ask(answerer: KnowledgeAnswerer, question: str) -> KnowledgeAnswer:
    return run(answerer.answer(question, budget()))


def cited(result: KnowledgeAnswer) -> list[str]:
    return [citation.chunk_id for citation in result.citations]


# Complaints about the food served, and close variants: the food quality policy.
COMPLAINTS = [
    "What if my food is not good?",  # reported: answered with the outside food rule
    "What if my food isn't good?",
    "My food is not good",
    "The food was bad",
    "What happens if the food tastes bad?",
    "the food doesn't taste good",
    "What if I don't like my food?",
    "I don't like the dish",
    "I'm not happy with my meal",
    "The meal was undercooked",
    "What if the dish is not cooked properly?",
    "What should I do if my food is burnt?",
    "It tastes awful",
    "My dosa is cold and tastes bad",
    "The biryani is too salty",
    "My idli is stale",
    "My coffee is cold",
]
# Not complaints: preferences, menu questions, other rules and other things that are bad.
NOT_COMPLAINTS = [
    "Is the food good here?",
    "What's good on the menu?",
    "What is good for breakfast?",
    "Is the biryani good?",
    "Is the food fresh?",
    "I don't like spicy food",
    "I'm looking for something comforting but not too heavy.",
    "Something not too spicy please",
    "Suggest a cold drink",
    "Is the filter coffee hot?",
    "Which dishes are served hot?",
    "Can I bring outside food?",
    "The weather is cold, suggest something",
    "The wifi is bad",
    "The table is dirty",
    "My order is taking too long",
]


# --- The knowledge ------------------------------------------------------------------------


def test_the_overview_covers_guest_rules_quality_privacy_and_staff_separately() -> None:
    text = section_text(default_corpus().by_id[OVERVIEW])

    for rule in (
        "dine-in only",
        "does not take reservations",
        "only after you confirm your order",
        "Outside food and drinks are not allowed, except food for babies and young children.",
        "does not serve alcohol",
        "smoking and vaping are not allowed",
        "Pets are not allowed in the dining room, but assistance animals are welcome.",
        QUALITY_SENTENCE.replace("If a dish", "if a dish"),
        "ask for consent before posting identifiable photos of other guests or staff",
        "staff keep guest information confidential",
    ):
        assert rule in text, rule
    # Staff accountability is its own part, after the guest rules, and states no law.
    guests, team = text.split("For our team:")
    assert "For guests:" in guests and "coaching, a warning or further action" in team
    assert "serious" in team and "repeated" in team
    assert "legal" not in text.lower() and "law" not in text.lower()
    assert len(text) <= 1000


def test_each_topic_has_its_own_section_with_the_required_wording() -> None:
    corpus = default_corpus()
    pets = section_text(corpus.by_id["restaurant_policies#pets"])
    assert pets.startswith(
        "Pets are not allowed in the dining room. Assistance animals are welcome."
    )
    assert "trained to help a person with a disability, such as a guide dog" in pets
    quality = section_text(corpus.by_id["restaurant_policies#food-quality"])
    assert quality.startswith(QUALITY_SENTENCE)
    assert "Aaru cannot replace a dish or change the bill" in quality  # no promise by Aaru
    photos = section_text(corpus.by_id["restaurant_policies#photos-and-privacy"])
    assert "ask for consent before you photograph other guests or staff" in photos
    assert "identifiable photos of them on social media" in photos
    assert "Staff keep guest information confidential" in photos
    staff = section_text(corpus.by_id["restaurant_policies#staff-conduct"])
    assert "Personnel matters are private" in staff
    assert "coaching first, then a warning, and further action" in staff
    assert "how serious the issue is or whether it is repeated" in staff
    assert "legal" not in staff.lower() and "law" not in staff.lower()
    outside = section_text(corpus.by_id["restaurant_policies#outside-food"])
    assert outside == (
        "Outside food and drinks are not allowed, except food for babies and young children."
    )


# --- Analysis and retrieval ---------------------------------------------------------------


@pytest.mark.parametrize("question", BROAD)
def test_broad_policy_questions_are_recognised(question: str) -> None:
    analysis = QueryAnalyzer(default_corpus()).analyze(question)

    assert analysis.overview and analysis.decision == "retrieve" and "policy" in analysis.topics


@pytest.mark.parametrize("question", [q for q, _ in SPECIFIC] + ["Is the idli spicy?", "Hello"])
def test_specific_questions_are_not_overview_questions(question: str) -> None:
    assert not QueryAnalyzer(default_corpus()).analyze(question).overview


@pytest.mark.parametrize("question", BROAD)
def test_a_broad_question_gets_the_cited_overview_alone_without_a_model(
    answerer: KnowledgeAnswerer, providers: FakeProviders, question: str
) -> None:
    result = ask(answerer, question)

    assert result.status == "answered" and result.generation == "quoted"
    assert cited(result) == [OVERVIEW]
    assert result.text == section_text(default_corpus().by_id[OVERVIEW])
    assert result.references == "Sources: Restaurant policies · Policies at a glance"
    assert result.retrieval.grade_reason == "policy overview"
    assert providers.requests == []


@pytest.mark.parametrize(("question", "chunk_id"), SPECIFIC)
def test_a_specific_question_gets_its_own_section_and_never_the_overview(
    answerer: KnowledgeAnswerer, providers: FakeProviders, question: str, chunk_id: str
) -> None:
    result = ask(answerer, question)

    assert result.status == "answered" and result.generation == "quoted"
    assert cited(result)[0] == chunk_id and OVERVIEW not in cited(result)
    assert result.text.startswith(section_text(default_corpus().by_id[chunk_id]))
    assert providers.requests == []


@pytest.mark.parametrize("question", COMPLAINTS)
def test_food_complaints_are_recognised(question: str) -> None:
    analysis = QueryAnalyzer(default_corpus()).analyze(question)

    assert analysis.complaint and "policy" in analysis.topics
    assert analysis.key_terms == ("quality",) and not analysis.overview


@pytest.mark.parametrize("question", NOT_COMPLAINTS)
def test_preferences_menu_questions_and_other_rules_are_not_complaints(question: str) -> None:
    assert not QueryAnalyzer(default_corpus()).analyze(question).complaint


@pytest.mark.parametrize("question", COMPLAINTS)
def test_a_food_complaint_gets_the_food_quality_policy_not_outside_food(
    answerer: KnowledgeAnswerer, providers: FakeProviders, question: str
) -> None:
    result = ask(answerer, question)

    assert result.status == "answered" and result.generation == "quoted"
    assert cited(result) == ["restaurant_policies#food-quality"]
    assert result.text.startswith(QUALITY_SENTENCE)
    assert "Outside food" not in result.text and providers.requests == []


@pytest.mark.parametrize(
    ("question", "first"),
    [
        ("Can I bring outside food?", "restaurant_policies#outside-food"),
        ("Can I bring baby food?", "restaurant_policies#outside-food"),
        ("Can I bring my own birthday cake?", "restaurant_policies#outside-food"),
        ("What is good for breakfast?", "menu_information#section-breakfast"),
        ("Is the idli spicy?", "menu_information#idli"),
    ],
)
def test_outside_food_and_menu_questions_keep_their_answers(question: str, first: str) -> None:
    # No model: menu sections would otherwise go to one generative call.
    retriever = KnowledgeRetriever(default_corpus(), semantic_off_reason="disabled")
    result = run(KnowledgeAnswerer(retriever, None).answer(question, budget()))

    assert cited(result)[0] == first
    assert "restaurant_policies#food-quality" not in cited(result)
    if first == "restaurant_policies#outside-food":
        assert "except food for babies and young children" in result.text


def test_the_old_answer_was_only_the_pets_rule_and_is_gone(answerer: KnowledgeAnswerer) -> None:
    result = ask(answerer, "What are your restaurant policies?")

    assert "restaurant_policies#pets" not in cited(result)
    assert result.text != "Pets are not allowed in the dining room. Assistance animals are welcome."


def test_the_frozen_benchmark_corpus_has_no_overview_and_is_unaffected() -> None:
    corpus = frozen_corpus()
    retriever = KnowledgeRetriever(corpus, semantic_off_reason="disabled")

    assert OVERVIEW not in corpus.by_id
    result = run(retriever.retrieve("What are your restaurant policies?", budget()))
    assert result.grade_reason != "policy overview"


# --- The chat: POST /api/assistant/message, offline ----------------------------------------


@pytest.fixture
def chat(
    make_settings: SettingsFactory, monkeypatch: pytest.MonkeyPatch, request: pytest.FixtureRequest
) -> Iterator[tuple[TestClient, FastAPI, FakeProviders]]:
    fake = FakeProviders()
    real = main_module.build_ai_services

    def build(settings: Any, database: Any, sessions: Any, *, clock: Any) -> Any:
        return real(settings, database, sessions, clock=clock, transport=fake.transport)

    monkeypatch.setattr(main_module, "build_ai_services", build)
    live = getattr(request, "param", False)
    settings = {"ai_live_calls": True, "CEREBRAS_API_KEY": CEREBRAS_KEY} if live else {}
    app = create_app(make_settings(**settings))
    with TestClient(app) as client:
        created = client.post("/api/sessions", json={"tableId": "T3", "guestCount": 2})
        assert created.status_code == 201
        yield client, app, fake


_keys = iter(range(1, 10_000))


def say(client: TestClient, message: str) -> dict[str, Any]:
    response = client.post(
        "/api/assistant/message",
        json={"requestKey": f"policy-test-{next(_keys):08d}", "message": message},
    )
    assert response.status_code == 200, response.text
    return response.json()


def count(app: FastAPI, table: str) -> int:
    with app.state.database.read() as db:
        return int(db.execute(text(f"SELECT COUNT(*) FROM {table}")).scalar_one())


@pytest.mark.parametrize("chat", [False, True], indirect=True, ids=["ai-off", "ai-on"])
def test_the_chat_answers_the_guide_prompt_with_the_overview_and_changes_nothing(
    chat: tuple[TestClient, FastAPI, FakeProviders],
) -> None:
    client, app, fake = chat

    body = say(client, "What are your restaurant policies?")

    assert (body["route"], body["status"], body["intent"]) == (
        "rules",
        "completed",
        "RESTAURANT_POLICY",
    )
    reply = body["reply"]["text"]
    assert reply.startswith("These are Baratie's main policies and house rules in brief.")
    assert QUALITY_SENTENCE.replace("If a dish", "if a dish") in reply
    assert "assistance animals are welcome" in reply and "For our team:" in reply
    assert reply.endswith("Sources: Restaurant policies · Policies at a glance")
    assert [c["id"] for c in body["reply"]["citations"]] == [OVERVIEW]
    assert body["execution"]["providerCalls"] == 0 and fake.requests == []
    assert body["suggestedActions"] == [] and body["recommendation"] is None
    # Nothing was changed, requested or placed.
    assert client.get("/api/assistant/draft").json()["lines"] == []
    assert count(app, "service_requests") == 0 and count(app, "orders") == 0


@pytest.mark.parametrize(
    ("message", "chunk_id", "kept"),
    [
        ("What is assistance animals", "restaurant_policies#pets", "such as a guide dog"),
        ("Are pets allowed inside?", "restaurant_policies#pets", "Assistance animals are welcome."),
        ("Can I bring baby food?", "restaurant_policies#outside-food", "except food for babies"),
        ("The dish is undercooked, what can I do?", "restaurant_policies#food-quality",
         "inform their server immediately"),
        ("Can I post photos of other guests?", "restaurant_policies#photos-and-privacy",
         "ask for consent"),
        ("How are staff disciplined?", "restaurant_policies#staff-conduct", "coaching first"),
        ("Do you have a cancellation policy?", "restaurant_policies#changing-an-order",
         "cancel the order, at no cost"),
    ],
)  # fmt: skip
def test_the_chat_answers_a_specific_policy_directly_with_its_source(
    chat: tuple[TestClient, FastAPI, FakeProviders], message: str, chunk_id: str, kept: str
) -> None:
    client, app, fake = chat

    body = say(client, message)

    assert body["route"] == "rules" and body["status"] == "completed"
    ids = [c["id"] for c in body["reply"]["citations"]]
    assert ids[0] == chunk_id and OVERVIEW not in ids
    assert kept in body["reply"]["text"]
    assert fake.requests == [] and body["suggestedActions"] == []
    assert client.get("/api/assistant/draft").json()["lines"] == []
    assert count(app, "service_requests") == 0 and count(app, "orders") == 0


def test_a_quality_complaint_is_answered_never_acted_on(
    chat: tuple[TestClient, FastAPI, FakeProviders],
) -> None:
    client, app, _ = chat

    body = say(client, "My food is undercooked, I have a complaint")

    reply = body["reply"]["text"]
    assert QUALITY_SENTENCE in reply and "Aaru cannot replace a dish or change the bill" in reply
    assert body["suggestedActions"] == [] and body["recommendation"] is None
    assert body["draft"] is None and body["serviceRequests"] == []
    assert client.get("/api/assistant/draft").json()["lines"] == []
    assert count(app, "service_requests") == 0 and count(app, "orders") == 0


@pytest.mark.parametrize(
    "message",
    ["What if my food is not good?", "My dosa is cold and tastes bad", "The biryani is too salty"],
)
def test_the_chat_answers_a_food_complaint_with_the_quality_policy_and_changes_nothing(
    chat: tuple[TestClient, FastAPI, FakeProviders], message: str
) -> None:
    client, app, fake = chat

    body = say(client, message)

    assert (body["route"], body["status"], body["intent"]) == (
        "rules",
        "completed",
        "RESTAURANT_POLICY",
    )
    reply = body["reply"]["text"]
    assert reply.startswith(QUALITY_SENTENCE) and "Outside food" not in reply
    assert [c["id"] for c in body["reply"]["citations"]] == ["restaurant_policies#food-quality"]
    assert body["suggestedActions"] == [] and body["recommendation"] is None
    assert body["draft"] is None and body["serviceRequests"] == []
    assert fake.requests == [] and body["execution"]["providerCalls"] == 0
    assert client.get("/api/assistant/draft").json()["lines"] == []
    assert count(app, "service_requests") == 0 and count(app, "orders") == 0


def test_the_chat_still_answers_outside_food_with_its_exception(
    chat: tuple[TestClient, FastAPI, FakeProviders],
) -> None:
    client, _, _ = chat

    body = say(client, "Can I bring outside food?")

    assert [c["id"] for c in body["reply"]["citations"]] == ["restaurant_policies#outside-food"]
    assert "except food for babies and young children" in body["reply"]["text"]


# --- QA misses: each through the chat, offline, without side effects --------------------


@pytest.mark.parametrize(
    ("message", "chunk_id", "starts"),
    [
        ("What rules apply at Baratie?", OVERVIEW,
         "These are Baratie's main policies and house rules in brief."),
        ("What is your confidentiality and privacy policy?",
         "restaurant_policies#photos-and-privacy", "You are welcome to take photos"),
        ("My paneer tastes sour", "restaurant_policies#food-quality", QUALITY_SENTENCE),
        ("The soup is lukewarm", "restaurant_policies#food-quality", QUALITY_SENTENCE),
        ("I found a hair in my food", "restaurant_policies#food-quality", QUALITY_SENTENCE),
        ("Explain progressive discipline for staff", "restaurant_policies#staff-conduct",
         "Baratie expects every staff member to be courteous"),
    ],
)  # fmt: skip
def test_qa_misses_are_answered_with_the_right_cited_policy(
    chat: tuple[TestClient, FastAPI, FakeProviders], message: str, chunk_id: str, starts: str
) -> None:
    client, app, fake = chat

    body = say(client, message)

    assert (body["route"], body["status"], body["intent"]) == (
        "rules",
        "completed",
        "RESTAURANT_POLICY",
    )
    reply = body["reply"]["text"]
    # Only the one section is cited and quoted: no unrelated text (Aaru, menu, outside food).
    assert [c["id"] for c in body["reply"]["citations"]] == [chunk_id]
    assert reply.startswith(starts)
    assert "Aaru is Baratie's AI dining assistant" not in reply
    if chunk_id != OVERVIEW:  # the overview lists the outside food rule among the others
        assert "Outside food" not in reply
    assert "I couldn't find that" not in reply
    if chunk_id == "restaurant_policies#food-quality":
        assert "inform their server immediately" in reply
    if chunk_id == "restaurant_policies#staff-conduct":
        assert "coaching first, then a warning, and further action" in reply
    assert body["suggestedActions"] == [] and body["recommendation"] is None
    assert body["draft"] is None and body["serviceRequests"] == []
    assert fake.requests == [] and body["execution"]["providerCalls"] == 0
    assert client.get("/api/assistant/draft").json()["lines"] == []
    assert count(app, "service_requests") == 0 and count(app, "orders") == 0


@pytest.mark.parametrize(
    "question",
    [
        "What rules apply at Baratie?",
        "What rules apply here?",
    ],
)
def test_rules_that_apply_are_an_overview_question(question: str) -> None:
    assert QueryAnalyzer(default_corpus()).analyze(question).overview


@pytest.mark.parametrize(
    "question",
    [
        "My paneer tastes sour",
        "The soup is lukewarm",
        "I found a hair in my food",
        "There is an insect in my soup",
        "The rasam is too sour",
        "The bread is dry",
    ],
)
def test_more_food_complaints_are_recognised(question: str) -> None:
    analysis = QueryAnalyzer(default_corpus()).analyze(question)

    assert analysis.complaint and analysis.key_terms == ("quality",)


@pytest.mark.parametrize(
    "question",
    [
        "Does the paneer taste sour?",  # a taste question about a dish
        "Is the filter coffee bitter?",
        "Is the chapati dry?",
        "I like sour food, suggest something",  # a preference
        "Is the soup hot?",
        "I found a nut in my food and I'm allergic",  # allergy safeguards first
        "My paneer tastes sour and I have a nut allergy",
    ],
)
def test_taste_questions_preferences_and_allergies_are_not_complaints(question: str) -> None:
    assert not QueryAnalyzer(default_corpus()).analyze(question).complaint


def test_a_taste_question_still_gets_the_dish_and_an_allergy_the_safeguards(
    chat: tuple[TestClient, FastAPI, FakeProviders],
) -> None:
    client, app, _ = chat

    taste = say(client, "Does the paneer taste sour?")
    allergy = say(client, "I found a nut in my food and I'm allergic")

    taste_ids = [c["id"] for c in taste["reply"]["citations"]]
    assert taste["intent"] == "MENU_QUERY"
    assert taste_ids == ["menu_information#paneer-butter-masala"]
    allergy_ids = [c["id"] for c in allergy["reply"]["citations"]]
    assert "allergens#not-verified" in allergy_ids and "allergens#what-to-do" in allergy_ids
    assert "restaurant_policies#food-quality" not in allergy_ids
    assert "please tell a staff member about any allergy" in allergy["reply"]["text"]
    assert count(app, "service_requests") == 0 and count(app, "orders") == 0


def test_explain_is_not_a_subject_so_aarus_section_is_not_added() -> None:
    analysis = QueryAnalyzer(default_corpus()).analyze("Explain progressive discipline for staff")

    assert "explain" not in analysis.key_terms
