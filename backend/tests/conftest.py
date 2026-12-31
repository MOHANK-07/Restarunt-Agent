import ipaddress
import os
import socket
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

import app.service_hours as service_hours
from app.config import ENV_PREFIX, UNPREFIXED_ENV_VARS, Settings
from app.main import create_app
from app.service_hours import ALL_DAY_SCHEDULE, ServiceHours, utc_now

from .support import (
    FakeClock,
    OutboundNetworkBlocked,
    ProbeCalls,
    SettingsFactory,
    add_probe_routes,
)

_LOCAL_NAMES = frozenset({"localhost", "testserver", "testserver.local"})


@pytest.fixture(autouse=True)
def isolated_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never read the developer's variables, API keys or ``backend/.env``."""
    for name in list(os.environ):
        if name.upper().startswith(ENV_PREFIX) or name.upper() in UNPREFIXED_ENV_VARS:
            monkeypatch.delenv(name)
    monkeypatch.setitem(Settings.model_config, "env_file", None)


def pytest_configure(config: pytest.Config) -> None:
    config.addinivalue_line(
        "markers",
        "service_hours: keep Baratie's real service schedule as the default (no all-day "
        "fixture); the test injects its own clock",
    )


@pytest.fixture(autouse=True)
def legacy_all_day_service(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Regression tests that are not about service hours run as before they existed: the
    default ``ServiceHours`` serves every dish at any time, so their results never depend
    on the time of day the suite runs. Tests about hours are marked ``service_hours`` and
    pass their own ``ServiceHours`` with a fake clock (``tests/test_service_hours*.py``);
    a component handed one explicitly never uses this default."""
    if request.node.get_closest_marker("service_hours") is not None:
        return

    def all_day(clock: service_hours.Clock = utc_now) -> ServiceHours:
        return ServiceHours(ALL_DAY_SCHEDULE, clock=clock)

    monkeypatch.setattr(service_hours, "default_service_hours", all_day)


def _is_local(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    if host in _LOCAL_NAMES:
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


@pytest.fixture(autouse=True)
def no_outbound_network(monkeypatch: pytest.MonkeyPatch) -> None:
    """Loopback only (the subprocess server tests). No test can reach a provider."""
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and not _is_local(host):
            raise OutboundNetworkBlocked("tests must not resolve external hosts")
        return real_getaddrinfo(host, *args, **kwargs)

    def check(sock: socket.socket, address: Any) -> None:
        inet = sock.family in (socket.AF_INET, socket.AF_INET6)
        if inet and not _is_local(address[0] if isinstance(address, tuple) else address):
            raise OutboundNetworkBlocked("tests must not open external connections")

    def connect(self: socket.socket, address: Any) -> None:
        check(self, address)
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        check(self, address)
        return real_connect_ex(self, address)

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)


@pytest.fixture
def database_path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "baratie.sqlite3"


@pytest.fixture
def make_settings(database_path: Path) -> SettingsFactory:
    def factory(**overrides: object) -> Settings:
        return Settings(**{"database_path": database_path, **overrides})

    return factory


@pytest.fixture
def settings(make_settings: SettingsFactory) -> Settings:
    return make_settings()


@pytest.fixture
def clock() -> FakeClock:
    return FakeClock()


@pytest.fixture
def app(settings: Settings, clock: FakeClock) -> FastAPI:
    return create_app(settings, clock=clock)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    with TestClient(app) as test_client:
        yield test_client


@pytest.fixture
def probe(app: FastAPI) -> ProbeCalls:
    return add_probe_routes(app)
