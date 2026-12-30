"""Query analysis: retrieval decision, live-data needs, dishes, filters, safety and rewrite."""

import pytest

from app.rag.analysis import MetadataFilter, QueryAnalyzer
from app.rag.corpus import default_corpus
from app.rag.embeddings import MAX_QUERY_CHARS


@pytest.fixture(scope="module")
def analyzer() -> QueryAnalyzer:
    return QueryAnalyzer(default_corpus())


@pytest.mark.parametrize(
    ("question", "decision", "needs"),
    [
        ("Can I pay with GPay?", "retrieve", ()),
        ("Is Wi-Fi available?", "retrieve", ()),  # availability of a service, not stock
        ("Are prices inclusive of tax?", "retrieve", ()),  # a policy, not a dish price
        ("Hi!", "not_needed", ()),
        ("thank you so much", "not_needed", ()),
        ("what is it?", "not_needed", ()),
        ("How much is the masala dosa?", "tools_only", ("menu_price",)),
        ("Is chicken biryani available?", "tools_only", ("availability",)),
        ("Where is my order?", "tools_only", ("order_status",)),
        ("What's the status of my water request?", "tools_only", ("service_status",)),
        ("Is it raining outside?", "tools_only", ("weather",)),
        ("How long is the wait?", "tools_only", ("wait_time",)),
        ("Is the chicken biryani spicy and how long will it take?", "retrieve", ("wait_time",)),
        ("Why is the idli sold out?", "retrieve", ("availability",)),
    ],
)
def test_retrieval_decision_and_live_data(
    analyzer: QueryAnalyzer, question: str, decision: str, needs: tuple[str, ...]
) -> None:
    analysis = analyzer.analyze(question)

    assert analysis.decision == decision
    assert analysis.tool_needs == needs


@pytest.mark.parametrize(
    ("question", "dishes"),
    [
        ("Is the Paneer Butter Masala spicy?", ("paneer-butter-masala",)),
        ("idli or medu vada for breakfast?", ("idli", "medu-vada")),
        ("tell me about the ghee roast", ("ghee-roast",)),
        ("Which dosa is best?", ()),  # several dishes are dosas
        ("Do you use milk in desserts?", ()),  # an ingredient, not Badam Milk
        ("Any dessert?", ()),  # a menu section, not one dish
    ],
)
def test_dishes_are_found_by_name_only(
    analyzer: QueryAnalyzer, question: str, dishes: tuple[str, ...]
) -> None:
    assert analyzer.analyze(question).dish_ids == dishes


def test_section_and_veg_mark_become_hard_filters_without_a_dish(analyzer: QueryAnalyzer) -> None:
    analysis = analyzer.analyze("Which vegetarian desserts do you have?")

    assert analysis.filters == MetadataFilter(category="desserts", food_type="veg")
    corpus = default_corpus()
    assert not analysis.filters.allows(corpus.by_id["menu_information#chicken-biryani"])
    assert analysis.filters.allows(corpus.by_id["menu_information#payasam"])
    assert analysis.filters.allows(corpus.by_id["restaurant_faq#vegetarian-restaurant"])
    # A named dish replaces the filters, so "Is chicken biryani veg?" can find the dish.
    named = analyzer.analyze("Is chicken biryani veg?")
    assert named.dish_ids == ("chicken-biryani",) and not named.filters.active
    assert analyzer.analyze("veg or non-veg?").filters == MetadataFilter()


@pytest.mark.parametrize(
    ("question", "safety"),
    [
        ("Does the payasam contain nuts?", True),
        ("I am allergic to peanuts", True),
        ("Is anything gluten-free?", True),
        ("Is there any dairy in the dosa?", True),
        ("Do you have fish curry?", False),  # a dish, not an allergy question
        ("Do veg dishes have fish?", False),
        ("Can I pay by card?", False),
    ],
)
def test_allergy_questions_are_flagged(
    analyzer: QueryAnalyzer, question: str, safety: bool
) -> None:
    analysis = analyzer.analyze(question)

    assert analysis.safety is safety
    if safety:
        assert "allergen" in analysis.topics


def test_the_query_is_rewritten_only_when_useful(analyzer: QueryAnalyzer) -> None:
    gpay = analyzer.analyze("Can I pay with GPay?")
    dog = analyzer.analyze("Can I bring my dog?")
    plain = analyzer.analyze("Is there Wi-Fi?")

    assert gpay.rewritten and set(gpay.expansions) == {"payment", "bill"}
    assert dog.rewritten and {"pet", "animal"} <= set(dog.expansions)
    assert dog.synonyms["dog"] >= {"pet", "animal"}
    assert not plain.rewritten and plain.search_terms == plain.terms == ("wifi",)


def test_filler_and_live_data_words_are_not_key_terms(analyzer: QueryAnalyzer) -> None:
    analysis = analyzer.analyze("Can I bring my dog?")
    mixed = analyzer.analyze("Is the chicken biryani spicy and how long will it take?")

    assert analysis.key_terms == ("dog",)
    assert "bring" in analysis.terms
    assert "long" not in mixed.key_terms and "spic" in mixed.key_terms


def test_private_data_is_removed_and_the_query_is_bounded(analyzer: QueryAnalyzer) -> None:
    analysis = analyzer.analyze("Call me on 98765 43210 or mail guest@example.com about UPI")
    long = analyzer.analyze("wifi " * 400)

    assert "98765" not in analysis.text and "example" not in analysis.text
    assert "[number]" in analysis.text and "[email]" in analysis.text
    assert len(long.text) <= MAX_QUERY_CHARS


@pytest.mark.parametrize("question", ["", "   ", "\u200b\u200b", None, 42])
def test_empty_or_non_text_questions_are_refused(analyzer: QueryAnalyzer, question: object) -> None:
    with pytest.raises(ValueError):
        analyzer.analyze(question)  # type: ignore[arg-type]


def test_the_summary_has_no_question_text(analyzer: QueryAnalyzer) -> None:
    summary = analyzer.analyze("My table number is secret-value, is there Wi-Fi?").summary()

    assert "secret" not in str(summary)
    assert summary["decision"] == "retrieve" and "service" in summary["topics"]


@pytest.mark.parametrize(
    ("question", "groups"),
    [
        ("I'm allergic to peanuts. Can I eat Idli?", set()),  # no menu description names peanuts
        ("Does the payasam contain nuts?", {"tree-nuts"}),
        ("Is the payasam dairy free?", {"milk"}),
        ("Is chicken 65 gluten free?", {"wheat"}),
        ("I have a shellfish allergy", {"shellfish"}),
        ("Do you have fish curry?", set()),  # not an allergen question
    ],
)
def test_allergen_lists_follow_the_allergens_named(
    analyzer: QueryAnalyzer, question: str, groups: set[str]
) -> None:
    assert analyzer.analyze(question).allergen_groups == groups


def test_why_questions_about_live_data_explain_instead_of_answering(
    analyzer: QueryAnalyzer,
) -> None:
    why = analyzer.analyze("Why is mutton biryani sold out?")
    status = analyzer.analyze("Is mutton biryani sold out?")

    assert why.decision == "retrieve" and why.explains
    assert why.tool_needs == ("availability",) and why.dish_ids == ("mutton-biryani",)
    assert "sold" in why.key_terms and "mutton" not in why.key_terms
    assert "unavailabl" in why.search_terms and "faq" in why.topics
    assert status.decision == "tools_only" and not status.explains


def test_numbers_and_contraction_letters_are_not_key_terms(analyzer: QueryAnalyzer) -> None:
    assert analyzer.analyze("Do you have 500 tables?").key_terms == ("tabl",)
    assert "65" in analyzer.analyze("Is chicken 65 spicy?").key_terms  # part of a dish name
    assert "m" not in analyzer.analyze("I'm hungry, is there Wi-Fi?").terms
