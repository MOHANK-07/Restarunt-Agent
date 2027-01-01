"""An isolated backend for the live browser journeys (``npm run test:e2e:live``).

    python scripts/e2e_server.py --port 8123 --root /tmp/baratie-e2e-live-XXXX

- Never reads ``backend/.env`` or ``backend/data``: settings are explicit and the
  dotenv file is switched off. Every ``BARATIE_*``, provider key and tracing variable
  is removed from the environment first.
- The database lives in a fresh directory created inside ``--root``. The resolved
  path is asserted to be inside it before the app starts, and the directory is
  removed on exit.
- No outbound network: live AI calls, semantic search (query embeddings) and live
  weather are off, and any socket to a non-loopback address is refused.
- One Uvicorn worker on 127.0.0.1. Stops on SIGTERM or SIGINT.
- ``--frontend-dir out`` also serves a static export of the app (``npm run build:static``)
  on the same origin, as the single Render service does (``BARATIE_FRONTEND_DIR``).
- Service hours run on a test clock the journeys set, never on the machine's clock:
  ``PUT /__e2e/service-clock`` with ``{"schedule": "baratie" | "all_day" | "day_only",
  "at": ISO 8601 with an offset | null}`` (``at`` null: the machine's clock). It starts
  as ``all_day``, so journeys written before service hours behave as they did at any
  time of day; the service-hours journeys choose Baratie's real schedule (with the
  overnight demo hours) and a fixed restaurant time, and ``day_only`` (tests only: no
  overnight hours, closed at night) for the closed-kitchen journeys.
  The route is outside ``/api``: the app's proxy never forwards it, so only the test
  runner (told this backend's own URL) can reach it. Sessions and order reviews keep
  the real clock.
"""

import argparse
import contextlib
import ipaddress
import os
import shutil
import signal
import socket
import sys
import tempfile
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
_PROVIDER_VARS = {"PORT", "CEREBRAS_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENAI_API_KEY"}
_SCRUBBED_PREFIXES = ("BARATIE_", "LANGSMITH_", "LANGCHAIN_", "LANGGRAPH_")


def scrub_environment() -> None:
    for name in list(os.environ):
        upper = name.upper()
        if upper.startswith(_SCRUBBED_PREFIXES) or upper in _PROVIDER_VARS:
            del os.environ[name]
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"


def _loopback(host: object) -> bool:
    if isinstance(host, bytes):
        host = host.decode("ascii", "replace")
    if not isinstance(host, str):
        return False
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host.split("%")[0]).is_loopback
    except ValueError:
        return False


class OutboundBlocked(OSError):
    pass


def block_outbound_network() -> None:
    """Loopback only, as in the backend tests: nothing can reach a provider or the internet."""
    real_getaddrinfo = socket.getaddrinfo
    real_connect = socket.socket.connect
    real_connect_ex = socket.socket.connect_ex

    def getaddrinfo(host: Any, *args: Any, **kwargs: Any) -> Any:
        if host is not None and not _loopback(host):
            raise OutboundBlocked(f"e2e backend: refused to resolve {host!r}")
        return real_getaddrinfo(host, *args, **kwargs)

    def check(sock: socket.socket, address: Any) -> None:
        if sock.family in (socket.AF_INET, socket.AF_INET6):
            host = address[0] if isinstance(address, tuple) else address
            if not _loopback(host):
                raise OutboundBlocked("e2e backend: refused an outbound connection")

    def connect(self: socket.socket, address: Any) -> None:
        check(self, address)
        return real_connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        check(self, address)
        return real_connect_ex(self, address)

    socket.getaddrinfo = getaddrinfo  # type: ignore[assignment]
    socket.socket.connect = connect  # type: ignore[method-assign]
    socket.socket.connect_ex = connect_ex  # type: ignore[method-assign]


class TestServiceHours:
    """Builds the ``ServiceHours`` whose schedule and clock the journeys set (module docstring)."""

    def __new__(cls) -> Any:
        import threading
        from datetime import UTC, datetime

        from app.service_hours import ALL_DAY_SCHEDULE, SERVICE_SCHEDULE, ServiceHours
        from tests.hours_support import DAY_ONLY_SCHEDULE

        lock = threading.Lock()
        state: dict[str, Any] = {"at": None}

        def clock() -> datetime:
            with lock:
                at = state["at"]
            return at if at is not None else datetime.now(UTC)

        schedules = {
            "baratie": SERVICE_SCHEDULE,
            "all_day": ALL_DAY_SCHEDULE,
            "day_only": DAY_ONLY_SCHEDULE,
        }

        class Controlled(ServiceHours):
            def set(self, schedule: str, at: datetime | None) -> None:
                with lock:
                    self.schedule = schedules[schedule]
                    state["at"] = at

            def describe(self) -> dict[str, Any]:
                with lock:
                    at = state["at"]
                return {"schedule": self.schedule.name, "at": at.isoformat() if at else None}

        return Controlled(ALL_DAY_SCHEDULE, clock=clock)


def install_clock_control(app: Any, hours: Any) -> None:
    """``GET``/``PUT /__e2e/service-clock`` on this test backend only (never under /api)."""
    from typing import Literal

    from pydantic import AwareDatetime, BaseModel, ConfigDict

    from app.service_hours import clock_data

    class ClockSetting(BaseModel):
        model_config = ConfigDict(extra="forbid")
        schedule: Literal["baratie", "all_day", "day_only"]
        at: AwareDatetime | None = None

    def current() -> dict[str, Any]:
        return {**hours.describe(), "clock": clock_data(hours.now())}

    def put(setting: ClockSetting) -> dict[str, Any]:
        hours.set(setting.schedule, setting.at)
        return current()

    app.add_api_route("/__e2e/service-clock", current, methods=["GET"], include_in_schema=False)
    app.add_api_route("/__e2e/service-clock", put, methods=["PUT"], include_in_schema=False)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--root", type=Path, required=True, help="An existing temporary directory")
    parser.add_argument(
        "--frontend-dir", type=Path, default=None, help="A static export to serve (out/)"
    )
    args = parser.parse_args()

    scrub_environment()
    block_outbound_network()
    sys.path.insert(0, str(BACKEND_DIR))

    root = args.root.resolve(strict=True)
    data_dir = Path(tempfile.mkdtemp(prefix="db-", dir=root)).resolve()
    try:
        from app.config import Settings

        assert not any(data_dir.iterdir()), "the database directory must be fresh"
        settings = Settings(
            _env_file=None,  # type: ignore[call-arg]
            database_path=data_dir / "baratie.sqlite3",
            PORT=args.port,
            host="127.0.0.1",
            environment="development",
            log_level="warning",
            ai_live_calls=False,
            rag_semantic_search=False,
            weather_mode="scripted",
            frontend_dir=args.frontend_dir.resolve(strict=True) if args.frontend_dir else None,
            # One browser runs many short visits from 127.0.0.1.
            max_active_demo_sessions=1000,
            max_ai_requests_per_minute_per_ip=600,
            max_ai_messages_per_session=200,
        )
        database = settings.database_path.resolve()
        assert database.is_relative_to(data_dir), "the database must be inside the fresh directory"
        assert not database.exists(), "the database must not exist yet"
        assert settings.ai_live_calls is False and settings.weather_mode == "scripted"
        assert settings.cerebras_api_key is None and settings.gemini_api_key is None
        print(f"e2e backend: database in {data_dir}", flush=True)

        import uvicorn

        from app.main import create_app

        hours = TestServiceHours()

        def stop(signum: int, _frame: Any) -> None:
            raise KeyboardInterrupt(signum)

        # Uvicorn installs its own handlers while serving; this covers start-up.
        signal.signal(signal.SIGTERM, stop)
        with contextlib.suppress(KeyboardInterrupt):
            app = create_app(settings, service_hours=hours)
            install_clock_control(app, hours)
            uvicorn.run(
                app,
                host="127.0.0.1",
                port=args.port,
                workers=1,
                log_level="warning",
                access_log=False,
            )
        return 0
    finally:
        shutil.rmtree(data_dir, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())
