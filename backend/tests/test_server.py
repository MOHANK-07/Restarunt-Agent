"""The real entry point in a subprocess: PORT, cold start, restart, shutdown, fatal startup."""

import os
import signal
import socket
import sqlite3
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import httpx2

from app.config import BACKEND_DIR, ENV_PREFIX, UNPREFIXED_ENV_VARS
from app.sessions import SESSION_COOKIE_NAME, hash_token

from .support import SECRET

STARTUP_TIMEOUT = 20.0
SHUTDOWN_TIMEOUT = 15.0
# The real entry point (app/__main__.py) with backend/.env switched off, so a
# developer's file, which may hold provider keys, is never read by these tests.
ENTRY_POINT = [
    sys.executable,
    "-c",
    "from app.config import Settings; Settings.model_config['env_file'] = None; "
    "import runpy; runpy.run_module('app', run_name='__main__', alter_sys=True)",
]


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def server_env(port: int | str, database_path: Path) -> dict[str, str]:
    # The developer's own settings and keys are dropped; every setting is explicit.
    inherited = {
        name: value
        for name, value in os.environ.items()
        if not name.upper().startswith(ENV_PREFIX) and name.upper() not in UNPREFIXED_ENV_VARS
    }
    return {
        **inherited,
        "PORT": str(port),
        "BARATIE_HOST": "127.0.0.1",
        "BARATIE_DATABASE_PATH": str(database_path),
        "BARATIE_LOG_LEVEL": "info",
        "BARATIE_MAX_BODY_BYTES": "65536",
        "BARATIE_API_DOCS": "true",
        "BARATIE_ENVIRONMENT": "development",
        "BARATIE_SESSION_IDLE_TIMEOUT_MINUTES": "30",
        "BARATIE_MAX_ACTIVE_DEMO_SESSIONS": "50",
        "BARATIE_AI_LIVE_CALLS": "false",
        "CEREBRAS_API_KEY": "",
        "GEMINI_API_KEY": "",
    }


def start(env: dict[str, str], log_path: Path) -> subprocess.Popen[bytes]:
    with log_path.open("ab") as log:
        return subprocess.Popen(
            ENTRY_POINT,
            cwd=BACKEND_DIR,
            env=env,
            stdout=log,
            stderr=subprocess.STDOUT,
        )


def wait_until_ready(process: subprocess.Popen[bytes], base_url: str) -> httpx2.Response:
    deadline = time.monotonic() + STARTUP_TIMEOUT
    while time.monotonic() < deadline:
        if process.poll() is not None:
            raise AssertionError(f"server exited early with {process.returncode}")
        try:
            response = httpx2.get(f"{base_url}/api/ready", timeout=2.0)
        except httpx2.TransportError:
            time.sleep(0.1)
            continue
        if response.status_code == 200:
            return response
        time.sleep(0.1)
    raise AssertionError("server did not become ready in time")


@contextmanager
def running_server(env: dict[str, str], log_path: Path) -> Iterator[str]:
    process = start(env, log_path)
    base_url = f"http://127.0.0.1:{env['PORT']}"
    try:
        wait_until_ready(process, base_url)
        yield base_url
        process.send_signal(signal.SIGTERM)
        # Uvicorn shuts down gracefully, then re-raises SIGTERM so the exit status shows it.
        assert process.wait(timeout=SHUTDOWN_TIMEOUT) in (0, -signal.SIGTERM)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_serves_on_port_then_restarts_on_the_same_database(tmp_path: Path) -> None:
    database_path = tmp_path / "empty-disk" / "baratie.sqlite3"
    log_path = tmp_path / "server.log"
    env = server_env(free_port(), database_path)

    with running_server(env, log_path) as base_url:
        health = httpx2.get(f"{base_url}/api/health")
        assert health.status_code == 200
        assert health.json() == {"status": "ok"}
        assert "server" not in health.headers
        assert health.headers["x-request-id"]
    assert database_path.is_file()

    with running_server(env, log_path) as base_url:
        ready = httpx2.get(f"{base_url}/api/ready")
        assert ready.json() == {"status": "ready", "checks": {"database": "ok"}}

    log = log_path.read_text(encoding="utf-8")
    assert log.count("Database ready at") == 2
    assert log.count("Database connections closed") == 2
    assert log.count("Application shutdown complete") == 2
    assert f"Uvicorn running on http://127.0.0.1:{env['PORT']}" in log
    assert "Traceback" not in log


def test_exits_when_the_database_cannot_be_created(tmp_path: Path) -> None:
    blocker = tmp_path / "not-a-folder"
    blocker.write_text("a file where the data folder should be", encoding="utf-8")
    port = free_port()

    result = subprocess.run(
        ENTRY_POINT,
        cwd=BACKEND_DIR,
        env=server_env(port, blocker / "baratie.sqlite3"),
        capture_output=True,
        text=True,
        timeout=STARTUP_TIMEOUT,
        check=False,
    )

    assert result.returncode != 0
    assert "Database initialisation failed" in result.stderr
    assert "Application startup failed" in result.stderr


def test_exits_with_a_clear_message_on_invalid_configuration(tmp_path: Path) -> None:
    result = subprocess.run(
        ENTRY_POINT,
        cwd=BACKEND_DIR,
        env=server_env(SECRET, tmp_path / "baratie.sqlite3"),
        capture_output=True,
        text=True,
        timeout=STARTUP_TIMEOUT,
        check=False,
    )

    assert result.returncode == 2
    assert "Invalid configuration" in result.stderr
    assert "PORT" in result.stderr
    assert SECRET not in result.stderr
    assert "Traceback" not in result.stderr


def test_startup_failure_is_logged_without_exception_text(tmp_path: Path) -> None:
    # The blocked path holds a synthetic secret, so the raw OSError message would leak it.
    blocker = tmp_path / f"blocked-{SECRET}"
    blocker.write_text("a file where the data folder should be", encoding="utf-8")

    result = subprocess.run(
        ENTRY_POINT,
        cwd=BACKEND_DIR,
        env=server_env(free_port(), blocker / "baratie.sqlite3"),
        capture_output=True,
        text=True,
        timeout=STARTUP_TIMEOUT,
        check=False,
    )

    assert result.returncode != 0
    assert "Database initialisation failed" in result.stderr
    assert "Application startup failed" in result.stderr
    # Safe diagnostics stay: the exception type, errno name and frame locations.
    assert "FileExistsError [errno=EEXIST]" in result.stderr
    assert "in initialize" in result.stderr
    assert SECRET not in result.stderr


def test_runtime_database_errors_are_logged_without_tokens_or_values(tmp_path: Path) -> None:
    database_path = tmp_path / "baratie.sqlite3"
    log_path = tmp_path / "server.log"
    env = server_env(free_port(), database_path)

    with running_server(env, log_path) as base_url, httpx2.Client(base_url=base_url) as browser:
        created = browser.post("/api/sessions", json={"tableId": "T3", "guestCount": 2})
        assert created.status_code == 201
        token = browser.cookies[SESSION_COOKIE_NAME]
        # Simulate a damaged database while the server runs.
        with sqlite3.connect(database_path) as connection:
            connection.execute("DROP TABLE session_inventory")
        connection.close()
        failed = browser.get(
            "/api/sessions/current/inventory", headers={"X-Request-ID": "qa-server-redact-1"}
        )

    assert failed.status_code == 500
    assert failed.json()["error"]["code"] == "internal_error"
    log = log_path.read_text(encoding="utf-8")
    assert "Unhandled error request_id=qa-server-redact-1" in log
    assert "sqlalchemy.exc.OperationalError [sqlalchemy_code=e3q8]" in log
    assert token not in log
    assert hash_token(token) not in log
    assert "session_inventory" not in log  # neither the SQL nor SQLite's message is logged
