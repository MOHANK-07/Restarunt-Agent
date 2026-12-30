"""The weather service: scripted, live (mock Open-Meteo) and labelled fallback, with bounds.

Every live request goes to ``FakeWeather`` (an ``httpx2.MockTransport``); nothing
reaches Open-Meteo, and ``conftest`` blocks real sockets as well.
"""

import asyncio

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.orchestration.weather import (
    FAILURE_COOLDOWN_SECONDS,
    LABELS,
    MAX_REPLY_BYTES,
    WeatherService,
    build_weather_service,
    condition_for,
)

from .ai_support import FakeMonotonic, budget, run
from .orchestration_support import FakeWeather, open_meteo
from .support import SettingsFactory


def test_scripted_weather_is_labelled_and_sends_nothing(make_settings: SettingsFactory) -> None:
    service = build_weather_service(make_settings(weather_scenario="cool"))

    info = run(service.current(budget()))

    assert service.mode == "scripted" and service.stats()["requests"] == 0
    assert info == {
        "condition": "cool",
        "source": "scripted",
        "label": "scripted demo weather",
        "description": None,
        "temperature_c": None,
        "observed_at": None,
        "fallback_reason": None,
        "cached": False,
    }
    run(service.aclose())


def test_live_weather_asks_for_the_restaurant_location_only() -> None:
    fake = FakeWeather()
    fake.queue(open_meteo(code=63, temperature=24.3))
    service = fake.service()

    info = run(service.current(budget()))

    assert info["source"] == "live" and info["label"] == LABELS["live"]
    assert (info["condition"], info["description"], info["temperature_c"]) == (
        "rainy",
        "moderate rain",
        24.3,
    )
    [request] = fake.requests
    assert request.method == "GET" and request.url.path == "/v1/forecast"
    assert dict(request.url.params) == {
        "latitude": "9.9252",
        "longitude": "78.1198",
        "current": "temperature_2m,precipitation,weather_code",
        "timezone": "Asia/Kolkata",
        "forecast_days": "1",
    }
    run(service.aclose())


@pytest.mark.parametrize(
    ("code", "temperature", "precipitation", "condition"),
    [
        (0, 32.0, 0.0, "sunny"),
        (1, 30.0, 0.0, "sunny"),
        (2, 29.0, 0.0, "cloudy"),
        (45, 26.0, 0.0, "cloudy"),
        (61, 27.0, 0.4, "rainy"),
        (95, 27.0, 0.0, "rainy"),
        (3, 27.0, 0.5, "rainy"),  # measured rain counts even under an overcast code
        (0, 19.5, 0.0, "cool"),
        (71, 1.0, 0.0, "cool"),
    ],
)
def test_wmo_codes_map_to_conditions(
    code: int, temperature: float, precipitation: float, condition: str
) -> None:
    assert condition_for(code, temperature, precipitation) == condition


def test_a_reading_is_cached_and_expires() -> None:
    fake = FakeWeather()
    fake.queue(open_meteo(code=0, temperature=31.0, precipitation=0.0), open_meteo(code=61))
    clock = FakeMonotonic()
    service = fake.service(clock=clock, cache_seconds=600)

    first = run(service.current(budget()))
    clock.advance(599)
    second = run(service.current(budget()))
    clock.advance(1)
    third = run(service.current(budget()))

    assert (first["condition"], second["condition"], third["condition"]) == (
        "sunny",
        "sunny",
        "rainy",
    )
    assert (first["cached"], second["cached"], third["cached"]) == (False, True, False)
    assert len(fake.requests) == 2 and service.stats()["cacheHits"] == 1
    run(service.aclose())


def test_concurrent_requests_share_one_fetch() -> None:
    fake = FakeWeather()

    async def slow() -> httpx2.Response:
        await asyncio.sleep(0.05)
        return open_meteo()

    fake.queue(slow)
    service = fake.service()

    async def scenario() -> list[str]:
        infos = await asyncio.gather(*(service.current(budget()) for _ in range(5)))
        return [info["source"] for info in infos]

    assert run(scenario()) == ["live"] * 5
    assert len(fake.requests) == 1
    run(service.aclose())


@pytest.mark.parametrize(
    ("reply", "reason"),
    [
        (httpx2.Response(503, json={"error": True}), "http_503"),
        (httpx2.Response(200, content=b"not json"), "invalid_reply"),
        (httpx2.Response(200, json={"current": {"time": "x"}}), "invalid_reply"),
        (httpx2.Response(200, json={"current": {"time": "x", "temperature_2m": 999,
                                                "weather_code": 1}}), "invalid_reply"),
        (httpx2.Response(200, content=b"x" * (MAX_REPLY_BYTES + 1)), "invalid_reply"),
        (httpx2.ConnectError("refused"), "network"),
        (httpx2.ReadTimeout("slow"), "timeout"),
    ],
)  # fmt: skip
def test_failures_give_labelled_fallback_weather_then_a_cooldown(
    reply: httpx2.Response | Exception, reason: str
) -> None:
    fake = FakeWeather()
    fake.queue(reply)
    clock = FakeMonotonic()
    service = fake.service(clock=clock)

    info = run(service.current(budget()))
    again = run(service.current(budget()))  # cooling down: no second request

    assert info["source"] == "fallback" and info["fallback_reason"] == reason
    assert info["label"] == LABELS["fallback"] and "assumption" in info["label"]
    assert again["fallback_reason"] == "cooling_down"
    assert len(fake.requests) == 1
    clock.advance(FAILURE_COOLDOWN_SECONDS)
    fake.queue(open_meteo())
    assert run(service.current(budget()))["source"] == "live"
    run(service.aclose())


def test_a_slow_reply_is_cut_off_by_the_timeout() -> None:
    fake = FakeWeather()

    async def stuck() -> httpx2.Response:
        await asyncio.sleep(30)
        return open_meteo()

    fake.queue(stuck)
    service = fake.service(timeout_seconds=1)

    async def timed() -> tuple[str | None, float]:
        loop = asyncio.get_running_loop()
        started = loop.time()
        info = await service.current(budget())
        return info["fallback_reason"], loop.time() - started

    reason, seconds = run(timed())

    assert reason == "timeout" and seconds < 2
    run(service.aclose())


def test_no_request_starts_without_enough_workflow_time() -> None:
    fake = FakeWeather()
    service = fake.service()
    clock = FakeMonotonic()
    nearly_over = budget(max_seconds=1.0, clock=clock)
    clock.advance(0.6)

    info = run(service.current(nearly_over))

    assert info["fallback_reason"] == "no_time" and fake.requests == []
    run(service.aclose())


def test_live_mode_needs_a_client_and_the_app_closes_it(make_settings: SettingsFactory) -> None:
    with pytest.raises(ValueError, match="client"):
        WeatherService(
            mode="live",
            scenario="sunny",
            latitude=0,
            longitude=0,
            timeout_seconds=1,
            cache_seconds=0,
        )
    live = build_weather_service(make_settings(weather_mode="live"))
    assert live.mode == "live" and live.stats()["requests"] == 0  # nothing sent at startup
    run(live.aclose())
    app = create_app(make_settings(weather_mode="live"))
    with TestClient(app):  # conftest blocks sockets: a request at startup would fail here
        assert app.state.orchestrator is not None
