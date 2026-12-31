"""The offline evaluation dataset: it loads, matches its sources, covers section 23 and
rejects duplicate, invalid and stale cases. Nothing is run against the assistant."""

import copy
import dataclasses
import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest

from app.config import BACKEND_DIR
from app.seed import MENU_SEED
from evaluation.dataset import (
    CATEGORIES,
    DEFAULT_DATASET,
    MAX_CASES,
    MIN_CASES,
    DatasetError,
    Stock,
    composition,
    content_fingerprint,
    coverage_problems,
    documented_line,
    load_dataset,
    main,
    parse_dataset,
    read_json,
    retrieval_cases,
)

Data = dict[str, Any]
# Cases whose tool sets changed after the first AI review, approved on its recheck.
RECHECK = ["amb-03", "clar-01", "multi-04"]
# What is scored (cases without reviews, default context, source pins), as reviewed and
# accepted for scoring. Recording a review must not change it; changing anything scored
# must be a new dataset version, reviewed again.
SCORED_CONTENT = "b16d01ec458573bd"
Mutation = Callable[[Data], None]


@pytest.fixture(scope="module")
def raw() -> Data:
    data = read_json(DEFAULT_DATASET)
    assert isinstance(data, dict)
    return data


def case(data: Data, case_id: str) -> dict[str, Any]:
    return next(item for item in data["cases"] if item["id"] == case_id)


def problems_of(data: Data, *, coverage: bool = True) -> list[str]:
    with pytest.raises(DatasetError) as error:
        parse_dataset(data, coverage=coverage)
    return error.value.problems


def test_shipped_dataset_is_valid_covered_and_reviewed_by_an_ai_only() -> None:
    dataset = load_dataset()

    assert MIN_CASES <= len(dataset.cases) <= MAX_CASES
    assert coverage_problems(dataset) == []
    assert dataset.status == "reviewed"
    assert dataset.version == 2 and f"_v{dataset.version}.json" in DEFAULT_DATASET.name
    assert "no person has reviewed" in dataset.provenance.drafted_by
    # AI-authored and AI-reviewed only: a review and its recheck, no human review anywhere.
    rounds = dataset.provenance.reviews
    assert [item.reviewer_kind for item in rounds] == ["ai", "ai"]
    assert all("Not a human review" in item.result for item in rounds)
    assert {item.review.status for item in dataset.cases} == {"approved"}
    assert {item.review.reviewer_kind for item in dataset.cases} == {"ai"}
    for item in dataset.cases:
        assert item.review.notes is not None and "Not a human review" in item.review.notes
    rechecked = [item.id for item in dataset.cases if "rechecked" in (item.review.notes or "")]
    assert sorted(rechecked) == RECHECK
    summary = composition(dataset)
    assert set(summary["categories"]) == set(CATEGORIES)
    assert summary["review"] == {"approved": len(dataset.cases)}
    assert summary["review_by_kind"] == {"ai": len(dataset.cases)}
    retrieval = summary["retrieval"]
    assert retrieval["eligible"] + retrieval["negatives_with_decision"] + retrieval[
        "not_evaluated"
    ] == len(dataset.cases)


def test_the_scored_content_is_the_reviewed_content() -> None:
    dataset = load_dataset()

    assert content_fingerprint(dataset) == SCORED_CONTENT
    cases = retrieval_cases(dataset)
    assert len(cases) == 33
    assert sum(item.retrieval.eligible for item in cases) == 22


def test_recording_a_review_does_not_change_the_scored_content(raw: Data) -> None:
    data = copy.deepcopy(raw)
    case(data, "pol-01")["review"]["notes"] = "Another note."
    edited = copy.deepcopy(raw)
    case(edited, "pol-01")["reference"]["answer"] += " Edited."

    assert content_fingerprint(parse_dataset(data)) == SCORED_CONTENT
    assert content_fingerprint(parse_dataset(edited)) != SCORED_CONTENT


def test_reference_numbers_follow_the_documented_kitchen_rules() -> None:
    idli = next(item for item in MENU_SEED if item.id == "idli")
    stock = Stock(
        ready=5,
        makeable=24,
        batch_pieces=12,
        batch_minutes=12,
        min_prep_minutes=2,
        queue_delay_minutes=5,
        availability="available",
    )

    # Spec section 9: six idlis with five ready, a 12-minute batch and a 5-minute queue.
    assert documented_line(idli, stock, 3).minutes == 17
    assert documented_line(idli, stock, 3).status == "partially_ready"
    # 18 idlis: 13 fresh need two batches (app.kitchen's documented example).
    assert documented_line(idli, stock, 9).minutes == 5 + 2 * 12
    assert documented_line(idli, stock, 1).minutes == 2  # ready: plating only
    assert documented_line(idli, stock, 15).status == "insufficient"
    assert documented_line(idli, stock, 15).max_servings == 14
    sold_out = dataclasses.replace(stock, ready=1, makeable=0)
    assert documented_line(idli, sold_out, 1).status == "sold_out"
    paused = dataclasses.replace(stock, availability="temporarily_unavailable")
    assert documented_line(idli, paused, 1).status == "temporarily_unavailable"


def _set(path: str, value: object) -> Mutation:
    """Set ``case_id.key.key...`` (list indexes allowed) in a case."""
    case_id, *keys = path.split(".")

    def mutate(data: Data) -> None:
        target: Any = case(data, case_id)
        for key in keys[:-1]:
            target = target[int(key)] if isinstance(target, list) else target[key]
        last = keys[-1]
        if isinstance(target, list):
            target[int(last)] = value
        else:
            target[last] = value

    return mutate


def _duplicate_case(case_id: str, **changes: object) -> Mutation:
    def mutate(data: Data) -> None:
        copied = {**copy.deepcopy(case(data, case_id)), **changes}
        data["cases"].append(copied)

    return mutate


def _set_pin(name: str, value: str) -> Mutation:
    def mutate(data: Data) -> None:
        data["sources"][name] = value

    return mutate


INVALID: dict[str, tuple[Mutation, str]] = {
    "duplicate id": (
        _duplicate_case("pol-01", question="A different question?"),
        "duplicate case id pol-01",
    ),
    "duplicate question": (
        _duplicate_case(
            "pol-01", id="pol-99", question="what time does the KITCHEN stop taking orders"
        ),
        "pol-99: duplicate question of pol-01",
    ),
    "unknown relevant chunk": (
        _set("pol-01.retrieval.relevant.0", "restaurant_policies#parking"),
        "pol-01: retrieval.relevant: unknown chunk restaurant_policies#parking",
    ),
    "quote not in chunk": (
        _set("pol-01.reference.evidence.0.quote", "The kitchen takes its last orders at 11:30 PM."),
        "pol-01: evidence[0]: the quote is not in restaurant_policies#opening-hours",
    ),
    "wrong menu fact": (
        _set("menu-04.reference.evidence.2.value", 3),
        "menu-04: evidence[2]: pepper-chicken.spice_level is 2",
    ),
    "wrong stock fact": (
        _set("avail-01.reference.evidence.0.value", 4),
        "avail-01: evidence[0]: stock medu-vada.ready is 0",
    ),
    "override ignored": (
        _set("avail-04.reference.evidence.0.value", 8),
        "avail-04: evidence[0]: stock chicken-biryani.ready is 2",
    ),
    "unknown dish": (
        _set("budget-04.constraints.0.food_ids.0", "pizza"),
        "budget-04: constraints[0] dishes_allowed: unknown dish pizza",
    ),
    "wrong price": (
        _set("budget-03.constraints.0.price_paise", 2800),
        "mutton-biryani costs 28000 paise",
    ),
    "wrong waiting time": (_set("avail-02.constraints.0.minutes", 12), "idli takes 17 minutes"),
    "wrong status": (
        _set("avail-04.constraints.0.status", "available"),
        "chicken-biryani is insufficient by the documented rules",
    ),
    "sold-out suggestion": (
        _set("budget-04.constraints.0.food_ids.0", "medu-vada"),
        "medu-vada cannot be served (sold_out)",
    ),
    "over the price limit": (
        _set("budget-04.constraints.2.value", 2000),
        "chapati alone costs 2500 paise, over the limit",
    ),
    "over the time limit": (
        _set("multi-01.constraints.4.value", 10),
        "chicken-65 alone takes 14 minutes, over the limit",
    ),
    "allowed and excluded": (
        _set("multi-03.constraints.1.food_ids.0", "ice-cream"),
        "dishes both allowed and excluded: ice-cream",
    ),
    "weather label": (
        _set("weather-03.constraints.1.source", "scripted"),
        "the context's weather is fallback",
    ),
    "unknown context dish": (
        _set("amb-02.context.focus.0", "pizza"),
        "amb-02: context: unknown dish pizza",
    ),
    "stale knowledge": (
        _set_pin("knowledge_version", "0" * 16),
        "the references are stale",
    ),
    "unrecorded human review": (
        _set(
            "pol-01.review",
            {
                "status": "approved",
                "reviewer": "A Person",
                "reviewer_kind": "human",
                "reviewed_on": "2026-12-31",
            },
        ),
        "pol-01: review by A Person (human) on 2026-12-31 is not a review round",
    ),
    "approved case relabelled human": (
        _set("pol-02.review.reviewer_kind", "human"),
        "pol-02: review by Helium (Gemini Helium, AI reviewer) (human)",
    ),
    "reviewed without approvals": (
        _set("pol-01.review", {"status": "pending"}),
        "status is reviewed but cases are not approved: pol-01",
    ),
}


@pytest.mark.parametrize("name", INVALID)
def test_inconsistent_cases_are_rejected(raw: Data, name: str) -> None:
    mutate, expected = INVALID[name]
    data = copy.deepcopy(raw)
    mutate(data)

    problems = problems_of(data, coverage=False)

    assert any(expected in problem for problem in problems), problems


SCHEMA: dict[str, tuple[Mutation, str]] = {
    "unknown tool": (_set("route-01.tools.0.0", "search"), r"cases\[\d+:route-01\]\.tools"),
    "unknown intent": (_set("pol-01.intents.0", "BOOK_TABLE"), r"cases\[\d+:pol-01\]\.intents"),
    "unknown field": (_set("pol-01.priority", "high"), r"cases\[\d+:pol-01\]\.priority"),
    "eligible without chunks": (
        _set("pol-01.retrieval.relevant", []),
        "an eligible question needs relevant",
    ),
    "negative with relevant": (
        _set("avail-01.retrieval.relevant", ["restaurant_faq#waiting-times"]),
        "a negative has no relevant chunks",
    ),
    "claimed review": (
        _set("pol-01.review", {"status": "pending", "reviewer": "Someone"}),
        "a pending case names no reviewer",
    ),
    "approval without reviewer": (
        _set("pol-01.review", {"status": "approved"}),
        "a reviewed case names its reviewer",
    ),
    "approval without reviewer kind": (
        _set(
            "pol-01.review",
            {"status": "approved", "reviewer": "Someone", "reviewed_on": "2026-12-31"},
        ),
        "a reviewed case names its reviewer, reviewer kind",
    ),
    "repeated tool set": (
        _set("menu-03.tools", [["menu"], ["menu"]]),
        "each tool set may appear only once",
    ),
    "live weather": (
        _set("weather-04.context.weather", {"source": "live", "condition": "cloudy"}),
        r"cases\[\d+:weather-04\]\.context\.weather\.source",
    ),
}


@pytest.mark.parametrize("name", SCHEMA)
def test_malformed_cases_are_rejected_with_their_location(raw: Data, name: str) -> None:
    mutate, expected = SCHEMA[name]
    data = copy.deepcopy(raw)
    mutate(data)

    problems = problems_of(data, coverage=False)

    assert any(re.search(expected, problem) for problem in problems), problems


def test_duplicate_json_keys_are_rejected(tmp_path: Path) -> None:
    path = tmp_path / "dataset.json"
    path.write_text('{"format": "baratie-eval-dataset", "format": "other"}', encoding="utf-8")

    with pytest.raises(DatasetError, match="duplicate JSON key 'format'"):
        read_json(path)


def test_lost_coverage_is_reported(raw: Data) -> None:
    data = copy.deepcopy(raw)
    data["cases"] = [item for item in data["cases"] if item["category"] != "weather"]

    problems = problems_of(data)

    assert "category weather has 0 cases, at least 3 needed" in problems
    assert "no case uses a weather_fallback context" in problems
    assert parse_dataset(data, coverage=False).cases  # still consistent on its own


def test_command_validates_and_reports(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    assert main([]) == 0
    summary = json.loads(capsys.readouterr().out)
    assert summary["status"] == "reviewed"
    assert summary["content_fingerprint"] == SCORED_CONTENT

    broken = tmp_path / "broken.json"
    broken.write_text("{", encoding="utf-8")
    assert main([str(broken)]) == 1
    assert "cannot read the dataset" in capsys.readouterr().err


def test_the_app_never_imports_the_evaluation_package() -> None:
    importing = [
        path.relative_to(BACKEND_DIR).as_posix()
        for path in (BACKEND_DIR / "app").rglob("*.py")
        if re.search(r"^\s*(from|import)\s+evaluation\b", path.read_text(encoding="utf-8"), re.M)
    ]

    assert importing == []
