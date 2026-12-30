from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

import app.__main__ as entrypoint
from app.config import (
    BACKEND_DIR,
    DEFAULT_DATABASE_PATH,
    ConfigurationError,
    Settings,
    env_var_name,
    load_settings,
)

from .support import SECRET


def test_defaults_are_local_and_safe() -> None:
    settings = load_settings()

    assert settings.port == 8000
    assert settings.host == "127.0.0.1"
    assert (
        settings.database_path == DEFAULT_DATABASE_PATH == BACKEND_DIR / "data" / "baratie.sqlite3"
    )
    assert settings.log_level == "info"
    assert settings.max_body_bytes == 64 * 1024
    assert settings.api_docs is True
    assert settings.environment == "development"
    assert settings.secure_cookies is False
    assert settings.session_idle_timeout_minutes == 30
    assert settings.max_active_demo_sessions == 50


def test_environment_overrides_every_setting(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    monkeypatch.setenv("PORT", "10000")
    monkeypatch.setenv("BARATIE_HOST", "0.0.0.0")
    monkeypatch.setenv("BARATIE_DATABASE_PATH", str(tmp_path / "db.sqlite3"))
    monkeypatch.setenv("BARATIE_LOG_LEVEL", " WARNING ")
    monkeypatch.setenv("BARATIE_MAX_BODY_BYTES", "2048")
    monkeypatch.setenv("BARATIE_API_DOCS", "false")
    monkeypatch.setenv("BARATIE_ENVIRONMENT", " Production ")
    monkeypatch.setenv("BARATIE_SESSION_IDLE_TIMEOUT_MINUTES", "5")
    monkeypatch.setenv("BARATIE_MAX_ACTIVE_DEMO_SESSIONS", "3")

    settings = load_settings()

    assert settings.port == 10000
    assert settings.host == "0.0.0.0"
    assert settings.database_path == tmp_path / "db.sqlite3"
    assert settings.log_level == "warning"
    assert settings.max_body_bytes == 2048
    assert settings.api_docs is False
    assert settings.environment == "production"
    assert settings.secure_cookies is True
    assert settings.session_idle_timeout_minutes == 5
    assert settings.max_active_demo_sessions == 3


def test_port_comes_only_from_unprefixed_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BARATIE_PORT", "1234")

    assert load_settings().port == 8000


def test_ai_is_off_by_default_with_spec_limits() -> None:
    settings = load_settings()

    assert settings.ai_live_calls is False
    assert settings.cerebras_api_key is None
    assert settings.gemini_api_key is None
    assert settings.cerebras_model == "gpt-oss-120b"
    assert settings.gemini_model == "gemini-3.5-flash-lite"
    assert settings.ai_request_timeout_seconds == 15
    assert settings.max_output_tokens == 1024
    # Spec section 24 defaults.
    assert settings.max_ai_messages_per_session == 15
    assert settings.max_ai_requests_per_minute_per_ip == 5
    assert settings.max_customer_message_length == 600
    assert settings.max_generative_calls_per_workflow == 4
    assert settings.max_corrective_retrieval_retries == 1
    assert settings.max_provider_fallbacks == 1
    assert settings.max_workflow_seconds == 30
    assert settings.max_concurrent_ai_requests == 4
    assert settings.max_ai_calls_per_day == 200


def test_provider_keys_use_the_providers_own_names(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CEREBRAS_API_KEY", f"  {SECRET}  ")
    monkeypatch.setenv("BARATIE_GEMINI_API_KEY", SECRET)  # prefixed names are not read
    monkeypatch.setenv("BARATIE_AI_LIVE_CALLS", "true")
    monkeypatch.setenv("BARATIE_GEMINI_MODEL", "gemini-3.6-flash")
    monkeypatch.setenv("BARATIE_MAX_AI_CALLS_PER_DAY", "50")

    settings = load_settings()

    assert settings.cerebras_api_key is not None
    assert settings.cerebras_api_key.get_secret_value() == SECRET  # surrounding spaces dropped
    assert settings.gemini_api_key is None
    assert (settings.ai_live_calls, settings.gemini_model) == (True, "gemini-3.6-flash")
    assert settings.max_ai_calls_per_day == 50
    assert SECRET not in repr(settings) + str(settings)
    assert env_var_name("cerebras_api_key") == "CEREBRAS_API_KEY"
    assert env_var_name("gemini_api_key") == "GEMINI_API_KEY"


@pytest.mark.parametrize("value", ["", "   "])
def test_an_empty_key_means_not_configured(monkeypatch: pytest.MonkeyPatch, value: str) -> None:
    monkeypatch.setenv("CEREBRAS_API_KEY", value)
    monkeypatch.setenv("GEMINI_API_KEY", value)

    settings = load_settings()

    assert settings.cerebras_api_key is None
    assert settings.gemini_api_key is None


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("CEREBRAS_API_KEY", f"{SECRET} with spaces"),
        ("GEMINI_API_KEY", "short"),
        ("GEMINI_API_KEY", f"{SECRET}\nX-Injected: 1"),
        ("BARATIE_CEREBRAS_MODEL", "../v2/admin"),
        ("BARATIE_GEMINI_MODEL", "gemini:generate?key=x"),
        ("BARATIE_AI_LIVE_CALLS", "sometimes"),
        ("BARATIE_AI_REQUEST_TIMEOUT_SECONDS", "0"),
        ("BARATIE_MAX_OUTPUT_TOKENS", "100000"),
        ("BARATIE_MAX_PROVIDER_FALLBACKS", "2"),
        ("BARATIE_MAX_AI_MESSAGES_PER_SESSION", "0"),
        ("BARATIE_MAX_CONCURRENT_AI_REQUESTS", "1000"),
    ],
)
def test_invalid_ai_settings_are_rejected_without_their_values(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    message = str(raised.value)
    assert f"  {variable}: " in message
    assert SECRET not in message
    assert raised.value.__cause__ is None


def test_relative_database_path_is_anchored_to_backend(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("BARATIE_DATABASE_PATH", "data/other.sqlite3")

    assert load_settings().database_path == BACKEND_DIR / "data" / "other.sqlite3"


@pytest.mark.parametrize(
    ("variable", "value"),
    [
        ("PORT", "0"),
        ("PORT", "65536"),
        ("PORT", "eighty"),
        ("BARATIE_HOST", "local host"),
        ("BARATIE_DATABASE_PATH", ":memory:"),
        ("BARATIE_DATABASE_PATH", "file:demo?mode=memory"),
        ("BARATIE_LOG_LEVEL", "verbose"),
        ("BARATIE_MAX_BODY_BYTES", "100"),
        ("BARATIE_MAX_BODY_BYTES", "2097152"),
        ("BARATIE_API_DOCS", "maybe"),
        ("BARATIE_ENVIRONMENT", "staging"),
        ("BARATIE_SESSION_IDLE_TIMEOUT_MINUTES", "0"),
        ("BARATIE_SESSION_IDLE_TIMEOUT_MINUTES", "1441"),
        ("BARATIE_MAX_ACTIVE_DEMO_SESSIONS", "0"),
        ("BARATIE_MAX_ACTIVE_DEMO_SESSIONS", "lots"),
    ],
)
def test_invalid_values_are_rejected_by_variable_name(
    monkeypatch: pytest.MonkeyPatch, variable: str, value: str
) -> None:
    monkeypatch.setenv(variable, value)

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    assert f"  {variable}: " in str(raised.value)


def test_configuration_errors_never_echo_values(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PORT", SECRET)
    monkeypatch.setenv("BARATIE_LOG_LEVEL", SECRET)

    with pytest.raises(ConfigurationError) as raised:
        load_settings()

    message = str(raised.value)
    assert "PORT" in message
    assert "BARATIE_LOG_LEVEL" in message
    assert SECRET not in message
    # The original pydantic error (which contains the values) is not chained.
    assert raised.value.__cause__ is None
    assert raised.value.__suppress_context__ is True


def test_env_file_is_read_and_real_environment_wins(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    env_file = tmp_path / ".env"
    env_file.write_text("PORT=9001\nBARATIE_LOG_LEVEL=debug\nUNRELATED=1\n", encoding="utf-8")
    monkeypatch.setenv("PORT", "9002")

    settings = Settings(_env_file=env_file)

    assert settings.port == 9002
    assert settings.log_level == "debug"


def test_env_example_lists_every_setting_with_its_default() -> None:
    example = (BACKEND_DIR / ".env.example").read_text(encoding="utf-8")
    entries = dict(
        line.split("=", 1)
        for line in example.splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    )
    defaults = Settings(_env_file=None)

    from_example = Settings(_env_file=BACKEND_DIR / ".env.example")

    assert set(entries) == {env_var_name(name) for name in Settings.model_fields}
    assert "BARATIE_SESSION_IDLE_TIMEOUT_MINUTES" in entries
    assert "BARATIE_MAX_ACTIVE_DEMO_SESSIONS" in entries
    assert from_example == defaults


def test_entrypoint_runs_one_worker_on_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    calls: list[tuple[Any, dict[str, Any]]] = []
    monkeypatch.setattr(entrypoint.uvicorn, "run", lambda app, **kw: calls.append((app, kw)))
    monkeypatch.setenv("PORT", "10123")
    monkeypatch.setenv("BARATIE_DATABASE_PATH", str(tmp_path / "db.sqlite3"))

    assert entrypoint.main() == 0

    [(app, options)] = calls
    assert isinstance(app, FastAPI)
    assert options["port"] == 10123
    assert options["host"] == "127.0.0.1"
    assert options["workers"] == 1
    assert options["lifespan"] == "on"
    assert options["access_log"] is False
    assert options["server_header"] is False
    assert options["log_config"]["loggers"]["app"]["level"] == "INFO"
    # Every traceback the server logs, from any logger, goes through the redacting formatter.
    assert options["log_config"]["formatters"]["default"]["()"] == "app.redaction.SafeFormatter"
    assert options["log_config"]["root"]["handlers"] == ["default"]


def test_entrypoint_exits_on_invalid_configuration(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(entrypoint.uvicorn, "run", lambda *a, **kw: pytest.fail("server started"))
    monkeypatch.setenv("PORT", SECRET)

    assert entrypoint.main() == 2

    stderr = capsys.readouterr().err
    assert "Invalid configuration" in stderr
    assert "PORT" in stderr
    assert SECRET not in stderr
