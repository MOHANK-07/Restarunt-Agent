"""render.yaml, the single Render Free web service: its settings load, are production-safe
and match the entry point, the build script and the local runner (scripts/render_local.py).
"""

import importlib.util
import re
from pathlib import Path

from fastapi.testclient import TestClient

from app.config import BACKEND_DIR, Settings

REPO_DIR = BACKEND_DIR.parent
RENDER_YAML = (REPO_DIR / "render.yaml").read_text(encoding="utf-8")
BUILD_SCRIPT = (REPO_DIR / "scripts" / "render-build.sh").read_text(encoding="utf-8")


def _render_local():  # type: ignore[no-untyped-def]
    spec = importlib.util.spec_from_file_location(
        "render_local", BACKEND_DIR / "scripts" / "render_local.py"
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def field(name: str) -> str:
    match = re.search(rf"^    {name}: (.+)$", RENDER_YAML, re.MULTILINE)
    assert match, name
    return match.group(1).strip()


def test_one_free_python_web_service_with_a_readiness_check() -> None:
    assert RENDER_YAML.count("- type: web") == 1
    assert field("runtime") == "python" and field("plan") == "free"
    assert field("healthCheckPath") == "/api/ready"
    assert field("buildCommand") == "bash scripts/render-build.sh"
    # One Uvicorn worker (app/__main__.py) on $PORT; exec so SIGTERM reaches Python.
    assert field("startCommand") == "cd backend && exec .venv/bin/python -m app"
    assert "keepalive" not in RENDER_YAML.lower() and "cron" not in RENDER_YAML


def test_the_runtime_settings_load_and_are_production_safe(tmp_path: Path) -> None:
    env = _render_local().render_env()

    assert "PORT" not in env  # Render assigns it
    assert {"PYTHON_VERSION", "NODE_VERSION"}.isdisjoint(env)  # toolchain only
    settings = Settings(
        _env_file=None,  # type: ignore[call-arg]
        PORT=10000,
        database_path=tmp_path / "db.sqlite3",
        **{key.removeprefix("BARATIE_").lower(): value for key, value in env.items()
           if key.startswith("BARATIE_")},
    )  # fmt: skip
    assert settings.host == "0.0.0.0" and settings.port == 10000
    assert settings.environment == "production" and settings.secure_cookies
    assert settings.api_docs is False
    assert settings.ai_live_calls is False and settings.langsmith_tracing is False
    assert settings.weather_mode == "scripted"
    assert settings.trusted_proxy_hops == 1
    assert settings.frontend_dir is not None
    assert settings.frontend_dir.resolve() == (REPO_DIR / "out").resolve()
    assert env["OPENBLAS_NUM_THREADS"] == "1"


def test_credentials_are_named_only_never_given_a_value() -> None:
    for key in ("CEREBRAS_API_KEY", "GEMINI_API_KEY", "LANGSMITH_API_KEY"):
        assert re.search(rf"- key: {key}\n\s+sync: false\n", RENDER_YAML), key
    assert "generateValue" not in RENDER_YAML
    assert not re.search(r"(AIza|csk-|lsv2_|sk-)[0-9A-Za-z_-]{8,}", RENDER_YAML)


def test_the_build_is_locked_and_pinned() -> None:
    assert "npm ci" in BUILD_SCRIPT and "npm install" not in BUILD_SCRIPT
    assert "npm run build:static" in BUILD_SCRIPT
    assert "uv sync --project backend --locked --no-dev --compile-bytecode" in BUILD_SCRIPT
    assert 'UV_VERSION="0.13.14"' in BUILD_SCRIPT and "UV_PYTHON_DOWNLOADS=never" in BUILD_SCRIPT
    assert ".env" not in BUILD_SCRIPT.replace("no .env file", "")
    version = re.search(r"key: PYTHON_VERSION\n\s+value: (\S+)", RENDER_YAML)
    assert version and re.fullmatch(r"3\.12\.\d+", version.group(1))  # pyproject: >=3.12,<3.13
    assert re.search(r"key: NODE_VERSION\n\s+value: \d+\.\d+\.\d+", RENDER_YAML)


def test_the_health_check_path_answers_within_the_app(client: TestClient) -> None:
    response = client.get(field("healthCheckPath"))

    assert response.status_code == 200 and response.json()["status"] == "ready"
