"""The restaurant's weather, only for requests about it: live, scripted or labelled fallback.

The graph asks for weather only when the guest does ("something for this weather",
"what's the weather like?"). A condition the guest names ("for rainy weather") is
used as stated, without asking. The location is the restaurant's configured
coordinates (a fictional restaurant in Madurai, Tamil Nadu); the customer's
location is never asked for or used.

- **scripted** (``BARATIE_WEATHER_MODE=scripted``, the default): always
  ``BARATIE_WEATHER_SCENARIO`` (rainy, sunny, cloudy or cool), labelled as
  scripted demo weather. Nothing is sent.
- **live**: Open-Meteo's forecast API, ``current=temperature_2m,precipitation,
  weather_code`` (no key; checked against https://open-meteo.com/en/docs). One GET,
  bounded by ``BARATIE_WEATHER_TIMEOUT_SECONDS`` and the workflow's remaining time,
  no retries or redirects, replies read up to 32 KiB and validated. A reading is
  reused for ``BARATIE_WEATHER_CACHE_SECONDS`` (at most ``CACHE_ENTRIES``
  locations), concurrent requests share one fetch, and after a failure no request
  is sent for ``FAILURE_COOLDOWN_SECONDS``.
- **fallback**: when a live reading cannot be had, ``FALLBACK_CONDITION`` is used
  and labelled as an assumption, with the reason (``timeout``, ``network``,
  ``http_503``, ``invalid_reply``, ``cooling_down``, ``no_time``).

WMO weather codes map to conditions: drizzle, rain, showers and thunderstorms
(51-67, 80-82, 95-99) or more than 0.2 mm of precipitation are rainy; snow
(71-77, 85, 86) or under 22 °C cool; clear or mainly clear (0, 1) sunny; partly
cloudy, overcast and fog (2, 3, 45, 48) cloudy.
"""

import asyncio
import json
import logging
import time
from collections import OrderedDict
from collections.abc import Callable
from dataclasses import dataclass
from typing import Annotated, Literal, TypedDict

import httpx2
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from app.config import Settings
from app.llm.budget import WorkflowBudget

logger = logging.getLogger(__name__)

OPEN_METEO_URL = "https://api.open-meteo.com/v1/forecast"
TIMEZONE = "Asia/Kolkata"
MAX_REPLY_BYTES = 32 * 1024
CACHE_ENTRIES = 4
FAILURE_COOLDOWN_SECONDS = 60.0
# Below this much time left in the workflow, no request is started.
MIN_REQUEST_SECONDS = 0.5
# Typical for the restaurant's area; only ever used with the fallback label.
FALLBACK_CONDITION = "sunny"
COOL_BELOW_CELSIUS = 22.0
RAIN_MM = 0.2

Condition = Literal["rainy", "sunny", "cloudy", "cool"]
Source = Literal["live", "scripted", "fallback"]

LABELS: dict[str, str] = {
    "live": "live weather from Open-Meteo",
    "scripted": "scripted demo weather",
    "fallback": "fallback weather: live weather is unavailable, so this is an assumption",
}
WMO_DESCRIPTIONS: dict[int, str] = {
    0: "clear sky",
    1: "mainly clear",
    2: "partly cloudy",
    3: "overcast",
    45: "fog",
    48: "depositing rime fog",
    51: "light drizzle",
    53: "moderate drizzle",
    55: "dense drizzle",
    56: "light freezing drizzle",
    57: "dense freezing drizzle",
    61: "slight rain",
    63: "moderate rain",
    65: "heavy rain",
    66: "light freezing rain",
    67: "heavy freezing rain",
    71: "slight snowfall",
    73: "moderate snowfall",
    75: "heavy snowfall",
    77: "snow grains",
    80: "slight rain showers",
    81: "moderate rain showers",
    82: "violent rain showers",
    85: "slight snow showers",
    86: "heavy snow showers",
    95: "thunderstorm",
    96: "thunderstorm with slight hail",
    97: "heavy thunderstorm",
    99: "thunderstorm with heavy hail",
}
_RAIN_CODES = frozenset({*range(51, 68), 80, 81, 82, 95, 96, 97, 99})
_SNOW_CODES = frozenset({71, 73, 75, 77, 85, 86})


class WeatherInfo(TypedDict):
    condition: str  # Condition
    source: str  # Source
    label: str  # how the reply names the source
    description: str | None  # the WMO description, for live readings
    temperature_c: float | None
    observed_at: str | None  # local time of the reading, as Open-Meteo gives it
    fallback_reason: str | None
    cached: bool  # a live reading reused from the cache: no request was sent


class _Current(BaseModel):
    model_config = ConfigDict(extra="ignore")

    time: Annotated[str, Field(min_length=1, max_length=32)]
    temperature_2m: Annotated[float, Field(ge=-90, le=70)]
    precipitation: Annotated[float, Field(ge=0, le=1000)] = 0.0
    weather_code: Annotated[int, Field(ge=0, le=99)]


class _Reply(BaseModel):
    model_config = ConfigDict(extra="ignore")

    current: _Current


class WeatherFailure(Exception):
    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


def condition_for(code: int, temperature_c: float, precipitation_mm: float) -> Condition:
    if code in _RAIN_CODES or precipitation_mm > RAIN_MM:
        return "rainy"
    if code in _SNOW_CODES or temperature_c < COOL_BELOW_CELSIUS:
        return "cool"
    if code in (0, 1):
        return "sunny"
    return "cloudy"


def scripted(condition: str) -> WeatherInfo:
    return WeatherInfo(
        condition=condition,
        source="scripted",
        label=LABELS["scripted"],
        description=None,
        temperature_c=None,
        observed_at=None,
        fallback_reason=None,
        cached=False,
    )


def fallback(reason: str) -> WeatherInfo:
    return WeatherInfo(
        condition=FALLBACK_CONDITION,
        source="fallback",
        label=LABELS["fallback"],
        description=None,
        temperature_c=None,
        observed_at=None,
        fallback_reason=reason,
        cached=False,
    )


@dataclass(slots=True)
class _Cached:
    at: float
    info: WeatherInfo


class WeatherService:
    def __init__(
        self,
        *,
        mode: Literal["scripted", "live"],
        scenario: str,
        latitude: float,
        longitude: float,
        timeout_seconds: float,
        cache_seconds: float,
        client: httpx2.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if mode == "live" and client is None:
            raise ValueError("live weather needs an HTTP client")
        self.mode = mode
        self._scenario = scenario
        self._location = (round(latitude, 4), round(longitude, 4))
        self._timeout = timeout_seconds
        self._cache_seconds = cache_seconds
        self._client = client
        self._clock = clock
        self._cache: OrderedDict[tuple[float, float], _Cached] = OrderedDict()
        self._lock = asyncio.Lock()
        self._cooldown_until = 0.0
        self.requests = 0
        self.failures = 0
        self.cache_hits = 0

    async def aclose(self) -> None:
        if self._client is not None:
            await self._client.aclose()

    def stats(self) -> dict[str, object]:
        return {
            "mode": self.mode,
            "requests": self.requests,
            "failures": self.failures,
            "cacheHits": self.cache_hits,
            "cacheEntries": len(self._cache),
        }

    async def current(self, budget: WorkflowBudget) -> WeatherInfo:
        """The weather for the restaurant now. Never raises for a provider problem."""
        if self.mode == "scripted":
            return scripted(self._scenario)
        if (cached := self._fresh()) is not None:
            return cached
        if self._clock() < self._cooldown_until:
            return fallback("cooling_down")
        timeout = min(self._timeout, budget.remaining_seconds() - MIN_REQUEST_SECONDS)
        if timeout < MIN_REQUEST_SECONDS:
            return fallback("no_time")
        try:
            async with asyncio.timeout(timeout):
                async with self._lock:  # one fetch at a time; the others reuse its reading
                    if (cached := self._fresh()) is not None:
                        return cached
                    if self._clock() < self._cooldown_until:
                        return fallback("cooling_down")
                    info = await self._fetch(timeout)
        except TimeoutError:
            self._failed("timeout")
            return fallback("timeout")
        except WeatherFailure as exc:
            self._failed(exc.reason)
            return fallback(exc.reason)
        self._store(info)
        return info

    def _fresh(self) -> WeatherInfo | None:
        entry = self._cache.get(self._location)
        if entry is None or self._clock() - entry.at >= self._cache_seconds:
            return None
        self.cache_hits += 1
        return WeatherInfo(**{**entry.info, "cached": True})

    def _store(self, info: WeatherInfo) -> None:
        if self._cache_seconds <= 0:
            return
        self._cache[self._location] = _Cached(at=self._clock(), info=info)
        self._cache.move_to_end(self._location)
        while len(self._cache) > CACHE_ENTRIES:
            self._cache.popitem(last=False)

    def _failed(self, reason: str) -> None:
        self.failures += 1
        self._cooldown_until = self._clock() + FAILURE_COOLDOWN_SECONDS
        logger.warning("Live weather unavailable (%s); using the labelled fallback", reason)

    async def _fetch(self, timeout: float) -> WeatherInfo:
        assert self._client is not None
        latitude, longitude = self._location
        request = self._client.build_request(
            "GET",
            OPEN_METEO_URL,
            params={
                "latitude": f"{latitude:.4f}",
                "longitude": f"{longitude:.4f}",
                "current": "temperature_2m,precipitation,weather_code",
                "timezone": TIMEZONE,
                "forecast_days": "1",
            },
            headers={"Accept": "application/json"},
            timeout=httpx2.Timeout(timeout),
        )
        self.requests += 1
        try:
            response = await self._client.send(request, stream=True)
        except httpx2.TimeoutException:
            raise WeatherFailure("timeout") from None
        except httpx2.RequestError:
            raise WeatherFailure("network") from None
        try:
            body = await _read_limited(response)
        finally:
            await response.aclose()
        if response.status_code != 200:
            raise WeatherFailure(f"http_{response.status_code}")
        try:
            current = _Reply.model_validate(json.loads(body)).current
        except (ValueError, ValidationError):
            raise WeatherFailure("invalid_reply") from None
        return WeatherInfo(
            condition=condition_for(
                current.weather_code, current.temperature_2m, current.precipitation
            ),
            source="live",
            label=LABELS["live"],
            description=WMO_DESCRIPTIONS.get(current.weather_code),
            temperature_c=round(current.temperature_2m, 1),
            observed_at=current.time,
            fallback_reason=None,
            cached=False,
        )


async def _read_limited(response: httpx2.Response) -> bytes:
    chunks: list[bytes] = []
    size = 0
    try:
        async for chunk in response.aiter_bytes():
            size += len(chunk)
            if size > MAX_REPLY_BYTES:
                raise WeatherFailure("invalid_reply")
            chunks.append(chunk)
    except httpx2.TimeoutException:
        raise WeatherFailure("timeout") from None
    except (httpx2.DecodingError, httpx2.RequestError):
        raise WeatherFailure("network") from None
    return b"".join(chunks)


def build_weather_service(
    settings: Settings, *, transport: httpx2.AsyncBaseTransport | None = None
) -> WeatherService:
    """An HTTP client exists only in live mode. ``transport`` replaces the network in tests."""
    client = None
    if settings.weather_mode == "live":
        client = httpx2.AsyncClient(
            transport=transport
            or httpx2.AsyncHTTPTransport(
                retries=0,
                trust_env=False,
                limits=httpx2.Limits(max_connections=2, max_keepalive_connections=1),
            ),
            timeout=httpx2.Timeout(float(settings.weather_timeout_seconds)),
            follow_redirects=False,
            trust_env=False,
        )
    return WeatherService(
        mode=settings.weather_mode,
        scenario=settings.weather_scenario,
        latitude=settings.restaurant_latitude,
        longitude=settings.restaurant_longitude,
        timeout_seconds=float(settings.weather_timeout_seconds),
        cache_seconds=float(settings.weather_cache_seconds),
        client=client,
    )
