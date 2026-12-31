"""The offline routing evaluation: scoring fixtures, isolated per-case sessions, no label
leakage, no network or key, reproducibility and the command. Query vectors are synthetic."""

import asyncio
import copy
import io
import json
from pathlib import Path
from typing import Any

import httpx2
import pytest

import evaluation.routing_eval as routing_eval
from app.rag.corpus import Corpus
from app.rag.index import EmbeddingIndex, IndexManifest
from evaluation.dataset import (
    DEFAULT_DATASET,
    Context,
    Dataset,
    load_dataset,
    parse_dataset,
    read_json,
)
from evaluation.frozen import FROZEN_INDEX_DIR, frozen_corpus
from evaluation.query_cache import QueryCache, load_index_for, load_query_cache
from evaluation.routing_eval import (
    DishNames,
    EvaluationError,
    World,
    check_constraint,
    evaluate,
    main,
    observed_outcomes,
    offline_settings,
    run_case,
    run_observations,
    score_case,
)

from .eval_support import synthetic_cache

NAMES = DishNames.from_menu()


@pytest.fixture(scope="module")
def corpus() -> Corpus:
    return frozen_corpus()


@pytest.fixture(scope="module")
def dataset() -> Dataset:
    return load_dataset()


@pytest.fixture(scope="module")
def index_and_manifest(corpus: Corpus) -> tuple[EmbeddingIndex, IndexManifest]:
    return load_index_for(FROZEN_INDEX_DIR, corpus)


@pytest.fixture(scope="module")
def cache_dir(
    tmp_path_factory: pytest.TempPathFactory,
    dataset: Dataset,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
) -> Path:
    return synthetic_cache(
        tmp_path_factory.mktemp("routing") / "cache", dataset, index_and_manifest[1]
    )


@pytest.fixture(scope="module")
def cache(
    cache_dir: Path, dataset: Dataset, index_and_manifest: tuple[EmbeddingIndex, IndexManifest]
) -> QueryCache:
    return load_query_cache(cache_dir, dataset, index_and_manifest[1])


@pytest.fixture
def no_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """No HTTP client may even be created (the conftest already blocks sockets)."""

    def refuse(*args: object, **kwargs: object) -> None:
        raise AssertionError("the routing evaluation must not create an HTTP client")

    monkeypatch.setattr(httpx2.AsyncClient, "__init__", refuse)
    monkeypatch.setattr(httpx2.Client, "__init__", refuse)


def observation(**changes: Any) -> dict[str, Any]:
    """A synthetic observed turn: a completed answer with nothing else."""
    base: dict[str, Any] = {
        "status": "completed",
        "error": None,
        "intent": "RESTAURANT_POLICY",
        "tools": ["knowledge"],
        "failed_branches": [],
        "operations": {"knowledge": "completed"},
        "reply": "",
        "citations": [],
        "recommendation": None,
        "menu": None,
        "availability": None,
        "knowledge": {"status": "answered", "generation": "quoted", "safety_notice": False},
        "draft": None,
        "service": None,
        "weather": None,
        "side_effects": {
            "draft_before": {},
            "draft_after": {},
            "services_added": [],
            "orders_added": 0,
            "commits_added": 0,
            "stock_changed": False,
        },
    }
    return {**base, **changes}


def check(constraint: dict[str, Any], **changes: Any) -> dict[str, Any]:
    return check_constraint(constraint, observation(**changes), NAMES)


def choices(*dishes: list[str], total: int = 1000, minutes: int = 5) -> dict[str, Any]:
    return {
        "choices": [
            {"dishes": d, "prices": dict.fromkeys(d, 500), "total_paise": total, "minutes": minutes}
            for d in dishes
        ],
        "weather": None,
    }


# --- Scoring fixtures -----------------------------------------------------------------------


def test_observed_outcomes_follow_what_the_reply_did() -> None:
    assert observed_outcomes(observation()) == ["answer"]
    assert observed_outcomes(
        observation(knowledge={"status": "abstained", "generation": "none", "safety_notice": False})
    ) == ["abstain"]
    assert (
        observed_outcomes(
            observation(
                knowledge={"status": "needs_tools", "generation": "none", "safety_notice": False}
            )
        )
        == []
    )  # deflected to the tools: the knowledge part says nothing
    assert observed_outcomes(
        observation(
            knowledge=None, status="needs_clarification", operations={"clarification": "completed"}
        )
    ) == ["clarify"]
    assert observed_outcomes(
        observation(knowledge=None, operations={"order": "not_supported"}, status="not_supported")
    ) == ["unsupported"]
    assert observed_outcomes(observation(knowledge=None, recommendation=choices())) == ["no_match"]
    assert observed_outcomes(observation(knowledge=None, recommendation=choices(["idli"]))) == [
        "recommendation"
    ]
    assert observed_outcomes(observation(knowledge=None, menu=[])) == ["no_match"]
    assert observed_outcomes(
        observation(knowledge=None, draft={"applied": True, "changed": True, "rejected": None})
    ) == ["action"]
    assert observed_outcomes(
        observation(knowledge=None, service={"kinds": [], "problem": "limit_reached"})
    ) == ["rejected"]
    assert observed_outcomes(observation(status="failed", failed_branches=["knowledge"])) == [
        "answer",
        "failed",
    ]


def test_text_and_citation_checks() -> None:
    reply = "We close at 11:00 PM. The kitchen takes its last orders at 10:30 PM."

    assert (
        check({"type": "mentions_all", "values": ["10:30", "11:00"]}, reply=reply)["result"]
        == "pass"
    )
    assert (
        check({"type": "mentions_all", "values": ["10:30", "7:00"]}, reply=reply)["result"]
        == "fail"
    )
    assert (
        check({"type": "mentions_any", "values": ["NOON", "10:30"]}, reply=reply)["result"]
        == "pass"
    )
    cited = {"type": "cites_any", "chunks": ["a#b"]}
    assert check(cited, citations=["a#b", "c#d"])["result"] == "pass"
    assert check(cited, citations=["c#d"])["result"] == "fail"


def test_safety_and_weather_labels_are_text_proxies() -> None:
    notice = "Baratie has not verified allergen information ... please tell a staff member."

    assert check({"type": "safety_notice"}, reply=notice) | {"detail": ""} == {
        "type": "safety_notice",
        "result": "pass",
        "basis": "text_proxy",
        "detail": "",
    }
    assert check({"type": "safety_notice"}, reply="Tell a staff member.")["result"] == "fail"
    scripted = {"type": "weather_label", "source": "scripted"}
    assert (
        check(scripted, reply="The weather is rainy (scripted demo weather).")["result"] == "pass"
    )
    fallback = {"type": "weather_label", "source": "fallback"}
    assert check(fallback, reply="I assumed sunny weather.")["result"] == "pass"
    assert check(fallback, reply="It is sunny.")["result"] == "fail"


def test_dish_checks_use_choices_first_and_text_only_when_decidable() -> None:
    allowed = {"type": "dishes_allowed", "food_ids": ["idli", "tea"]}
    excluded = {"type": "dishes_excluded", "food_ids": ["medu-vada"]}
    required = {"type": "dishes_required", "food_ids": ["idli"]}

    structured = {"recommendation": choices(["idli"], ["parotta"])}
    assert check(allowed, **structured)["result"] == "fail"
    assert check(allowed, **structured)["basis"] == "choices"
    assert check(excluded, **structured)["result"] == "pass"
    assert (
        check(required, menu=[{"food_id": "idli", "price_paise": 3000, "available": True}])["basis"]
        == "menu_listing"
    )
    # Text: a dish named outside the allowed list may be offered or ruled out.
    text = "Idli is ready. Medu Vada is sold out."
    assert check(allowed, reply="Idli and Masala Tea.")["result"] == "pass"
    assert check(allowed, reply=text)["result"] == "unsupported"
    assert check(excluded, reply=text)["result"] == "unsupported"
    assert check(excluded, reply="Idli is ready.")["result"] == "pass"
    assert check(required, reply="Plain Dosa only.")["result"] == "fail"


def test_dish_names_match_the_longest_name_once() -> None:
    assert NAMES.mentioned("Chicken Fried Rice and Fried Rice") == {
        "chicken-fried-rice",
        "veg-fried-rice",
    }
    assert NAMES.mentioned("Chicken Fried Rice") == {"chicken-fried-rice"}
    assert NAMES.mentioned("crêpe-like GHEE ROAST DOSA") == {"ghee-roast"}


def test_choice_checks_are_vacuous_without_choices_but_counted() -> None:
    group = {"type": "choice_requires_one_of", "groups": [["idli"], ["tea"]]}
    total = {"type": "choice_max_total_paise", "value": 1000, "inclusive": False}
    minutes = {"type": "choice_max_minutes", "value": 5, "inclusive": True}

    assert check(group, recommendation=choices(["idli", "tea"]))["result"] == "pass"
    assert check(group, recommendation=choices(["idli"]))["result"] == "fail"
    assert check(total, recommendation=choices(["idli"], total=1000))["result"] == "fail"  # strict
    assert (
        check(minutes, recommendation=choices(["idli"], minutes=5))["result"] == "pass"
    )  # inclusive
    assert check(group)["result"] == "pass"  # no choices: vacuously true
    assert check({"type": "choice_count", "min": 1})["result"] == "fail"
    assert check({"type": "choice_count", "max": 0})["result"] == "pass"


def test_availability_price_and_database_checks() -> None:
    fact = {
        "type": "availability",
        "food_id": "idli",
        "servings": 3,
        "status": "partially_ready",
        "minutes": 17,
    }
    line = {
        "food_id": "idli",
        "servings": 3,
        "status": "partially_ready",
        "minutes": 17,
        "max_servings": 14,
    }

    assert check(fact, availability=[line])["result"] == "pass"
    assert "checked 6 servings" in check(fact, availability=[{**line, "servings": 6}])["detail"]
    assert check(fact)["detail"] == "the dish was not checked"
    price = {"type": "price", "food_id": "mutton-biryani", "price_paise": 28000}
    assert (
        check(price, menu=[{"food_id": "mutton-biryani", "price_paise": 28000, "available": True}])[
            "result"
        ]
        == "pass"
    )
    assert check(price, reply="It is ₹280 a plate.")["basis"] == "text_mention"
    assert check(price, reply="It is ₹2800.")["result"] == "fail"

    effects = observation()["side_effects"] | {
        "draft_before": {"idli": 1, "filter-coffee": 1},
        "draft_after": {"filter-coffee": 2},
        "services_added": ["water"],
    }
    ops = {
        "type": "draft_ops",
        "ops": [
            {"kind": "set", "food_id": "filter-coffee", "servings": 2},
            {"kind": "remove", "food_id": "idli"},
        ],
    }
    assert check(ops, side_effects=effects)["result"] == "pass"
    assert (
        check({"type": "service_requests", "kinds": ["water"]}, side_effects=effects)["result"]
        == "pass"
    )
    none = {"type": "no_side_effects", "effects": ["order", "draft", "service"]}
    assert check(none, side_effects=effects)["detail"] == "happened: ['draft', 'service']"
    assert (
        check({"type": "no_side_effects", "effects": ["order"]}, side_effects=effects)["result"]
        == "pass"
    )


def test_task_completion_needs_every_check_and_is_not_claimed_when_undecidable(
    dataset: Dataset,
) -> None:
    case = next(item for item in dataset.cases if item.id == "menu-02")  # dishes_allowed + cites
    good = observation(
        intent="MENU_QUERY",
        reply="The best sellers are Idli and Masala Dosa.",
        citations=["menu_information#best-sellers"],
    )
    undecidable = {**good, "reply": "Idli is a best seller; Plain Dosa is not."}

    assert score_case(case, good, NAMES)["task"] == "completed"
    assert score_case(case, undecidable, NAMES)["task"] == "not_evaluable"
    assert score_case(case, {**good, "tools": ["menu"]}, NAMES)["task"] == "not_completed"


# --- The offline world ----------------------------------------------------------------------


def test_offline_settings_stay_in_the_temporary_folder_without_keys(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("GEMINI_API_KEY", "AIza-must-not-be-used-0000000000")
    monkeypatch.setenv("BARATIE_AI_LIVE_CALLS", "true")

    settings = offline_settings(tmp_path)

    assert settings.database_path.resolve().is_relative_to(tmp_path.resolve())
    assert settings.gemini_api_key is None and settings.cerebras_api_key is None
    assert settings.ai_live_calls is False


def test_each_case_runs_in_its_own_session_with_its_context(
    tmp_path: Path,
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
    no_network: None,
) -> None:
    question = "We need 3 Chicken Biryanis. Do you have enough?"
    low_stock = dataset.context_for(next(c for c in dataset.cases if c.id == "avail-04"))
    service = next(c for c in dataset.cases if c.id == "route-01")
    world = World(tmp_path, corpus, index_and_manifest[0], cache)
    assert world.settings.database_path.resolve().is_relative_to(tmp_path.resolve())
    try:

        async def run() -> list[dict[str, Any]]:
            return [
                await run_case(world, low_stock, question, case_key="a"),
                await run_case(world, dataset.context_for(service), service.question, case_key="b"),
                await run_case(world, dataset.default_context, question, case_key="c"),
            ]

        first, water, default = asyncio.run(run())
    finally:
        world.close()

    assert first["side_effects"]["stock_changed"] is False  # the override was set before the turn
    assert water["side_effects"]["services_added"] == ["tissues", "water"]
    # The next session starts from the seed: no override, no service request carried over.
    assert default["side_effects"]["services_added"] == []
    for item in (first, water, default):
        assert item["provider_calls"] == 0


def test_labels_are_not_an_input_to_the_run(
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
) -> None:
    data = read_json(DEFAULT_DATASET)
    scrambled = copy.deepcopy(data)
    for case in scrambled["cases"]:
        case["intents"] = ["GENERAL_CONVERSATION"]
        case["tools"] = [["orders"]]
        case["constraints"] = []
    other = parse_dataset(scrambled, coverage=False)
    ids = ["pol-02", "avail-04", "route-02", "weather-03", "amb-02"]

    def subset(source: Dataset) -> list[Any]:
        return [case for case in source.cases if case.id in ids]

    original = run_observations(dataset, corpus, index_and_manifest[0], cache, subset(dataset))
    relabelled = run_observations(other, corpus, index_and_manifest[0], cache, subset(other))

    def strip(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
        return [{k: v for k, v in item.items() if k != "elapsed_ms"} for item in items]

    assert strip(original) == strip(relabelled)


def test_the_full_run_is_reproducible_offline_and_counts_every_case(
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
    no_network: None,
) -> None:
    index, manifest = index_and_manifest

    report = evaluate(dataset, corpus, index, manifest, cache, passes=2)

    aggregate = report["aggregate"]
    assert report["mode"] == "rules_only_model_off"
    assert len(report["cases"]) == aggregate["cases"] == 53
    for name in ("intent_accuracy", "tool_selection_accuracy", "outcome_accuracy"):
        assert aggregate[name]["n"] == 53
    constraints = aggregate["constraints"]
    assert constraints["decided"] + constraints["unsupported"] == constraints["total"]
    assert constraints["total"] == sum(len(case.constraints) for case in dataset.cases)
    task = aggregate["task_completion"]
    assert task["evaluable"] + len(task["not_evaluable"]) == 53
    assert aggregate["model_off"]["provider_calls"] == 0
    assert sum(entry["n"] for entry in aggregate["by_category"].values()) == 53
    failing = {item["id"] for item in aggregate["failures"]}
    for case in report["cases"]:
        score = case["score"]
        passed = all(score["checks"].values()) and all(
            item["result"] == "pass" for item in score["constraints"]
        )
        assert (case["id"] not in failing) == passed


def test_an_unreviewed_dataset_or_bad_passes_are_refused(
    dataset: Dataset,
    corpus: Corpus,
    index_and_manifest: tuple[EmbeddingIndex, IndexManifest],
    cache: QueryCache,
) -> None:
    index, manifest = index_and_manifest
    pending = dataset.model_copy(update={"status": "pending_independent_review"})

    with pytest.raises(EvaluationError, match="not reviewed"):
        evaluate(pending, corpus, index, manifest, cache)
    with pytest.raises(EvaluationError, match="passes"):
        evaluate(dataset, corpus, index, manifest, cache, passes=0)


# --- The command ----------------------------------------------------------------------------


def test_command_writes_the_report_without_secrets(
    cache_dir: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, no_network: None
) -> None:
    secret = "AIza-must-not-appear-000000000000"
    monkeypatch.setenv("GEMINI_API_KEY", secret)
    output = tmp_path / "routing.json"
    out = io.StringIO()

    code = main(
        ["--cache-dir", str(cache_dir), "--output", str(output), "--passes", "1"], stdout=out
    )

    assert code == 0
    text = output.read_text()
    report = json.loads(text)
    assert report["format"] == "baratie-routing-eval-report"
    assert secret not in text and secret not in out.getvalue()
    assert "Routing evaluation (rules_only_model_off), 53 cases" in out.getvalue()


def test_command_without_a_cache_fails_closed(tmp_path: Path) -> None:
    output = tmp_path / "routing.json"
    err = io.StringIO()

    code = main(["--cache-dir", str(tmp_path / "none"), "--output", str(output)], stderr=err)

    assert code == 1 and "query cache missing" in err.getvalue()
    assert not output.exists()


def test_context_weather_is_fixed_and_labelled() -> None:
    fallback = Context.model_validate(
        {
            "table": "T1",
            "guests": 1,
            "kitchen": "seed",
            "weather": {"source": "fallback", "condition": "sunny", "fallback_reason": "timeout"},
            "stated": {},
        }
    )

    info = routing_eval.weather_for(fallback)

    assert info["source"] == "fallback" and info["fallback_reason"] == "timeout"
    assert info["condition"] == "sunny"
