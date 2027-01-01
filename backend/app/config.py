"""Validated runtime configuration.

Values come from real environment variables first, then from ``backend/.env``
(see ``.env.example``), then from the safe defaults below.

Provider and LangSmith API keys are ``SecretStr``: their repr and str are masked,
and only the adapters in ``app.llm`` and the LangSmith exporter
(``app.observability.tracing``) read the value, to put it in a request header.
"""

import re
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, ValidationError, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parent.parent
ENV_PREFIX = "BARATIE_"
DEFAULT_DATABASE_PATH = BACKEND_DIR / "data" / "baratie.sqlite3"
# Precomputed knowledge-base embeddings, written by ``python -m app.rag build``.
DEFAULT_RAG_INDEX_DIR = BACKEND_DIR / "knowledge" / "index"
# Read without the prefix: PORT is set by hosting platforms, and the key names are
# the providers' own (LangSmith's are its SDK's).
UNPREFIXED_ENV_VARS = (
    "PORT",
    "CEREBRAS_API_KEY",
    "GEMINI_API_KEY",
    "LANGSMITH_API_KEY",
    "LANGSMITH_ENDPOINT",
    "LANGSMITH_PROJECT",
)

# Verified in the providers' documentation (Phase 4): Cerebras lists gpt-oss-120b
# on its free trial at 5 requests per minute; Google lists gemini-3.5-flash-lite as
# stable with a free tier, which depends on the Google Cloud project's eligibility.
DEFAULT_CEREBRAS_MODEL = "gpt-oss-120b"
DEFAULT_GEMINI_MODEL = "gemini-3.5-flash-lite"
# Verified for Phase 5: Google lists gemini-embedding-2 as stable with a free tier.
# 768 is one of its recommended output sizes (128 to 3072 are supported).
DEFAULT_GEMINI_EMBEDDING_MODEL = "gemini-embedding-2"
DEFAULT_EMBEDDING_DIMENSIONS = 768

# Model IDs go into request bodies and, for Gemini, the URL path: no '/', '?' or ':'.
MODEL_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$"
_API_KEY = re.compile(r"[\x21-\x7e]{8,512}")  # printable ASCII without spaces
# LangSmith (app.observability.tracing). HTTPS, except plain HTTP to this machine.
DEFAULT_LANGSMITH_ENDPOINT = "https://api.smith.langchain.com"
DEFAULT_LANGSMITH_PROJECT = "baratie"
_LANGSMITH_ENDPOINT = re.compile(
    r"(?:https://[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?"
    r"|http://(?:localhost|127\.0\.0\.1|\[::1\]))"
    r"(?::[0-9]{1,5})?(?:/[A-Za-z0-9._~-]+)*"
)
_LANGSMITH_PROJECT = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]{0,99}")

LogLevel = Literal["debug", "info", "warning", "error", "critical"]
WeatherMode = Literal["scripted", "live"]
WeatherScenario = Literal["rainy", "sunny", "cloudy", "cool"]
# A fictional restaurant location in Madurai, Tamil Nadu. Never the customer's location.
DEFAULT_RESTAURANT_LATITUDE = 9.9252
DEFAULT_RESTAURANT_LONGITUDE = 78.1198
Environment = Literal["development", "production"]
ModelId = Annotated[str, Field(pattern=MODEL_ID_PATTERN)]


class ConfigurationError(Exception):
    """Invalid configuration. The message names variables but never their values."""


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix=ENV_PREFIX,
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    # Hosting platforms such as Render inject PORT without a prefix. It is the only
    # name for this setting (BARATIE_PORT is not read); pass PORT= to Settings().
    port: Annotated[int, Field(ge=1, le=65535, validation_alias="PORT")] = 8000
    host: Annotated[str, Field(min_length=1, max_length=255, pattern=r"^\S+$")] = "127.0.0.1"
    database_path: Path = DEFAULT_DATABASE_PATH
    log_level: LogLevel = "info"
    max_body_bytes: Annotated[int, Field(ge=1024, le=1024 * 1024)] = 64 * 1024
    api_docs: bool = True
    # The customer app's static export (``npm run build:static`` writes ``out/``), served on
    # the same origin as /api (app.frontend). Unset: the API only. Relative paths are
    # anchored to backend/, so ``../out`` is the repository's export.
    frontend_dir: Path | None = None
    # "production" marks the session cookie Secure, so it is only sent over HTTPS.
    environment: Environment = "development"
    # Proxies in front of the service that append to X-Forwarded-For (app.client_address):
    # 0 uses the TCP peer; behind one load balancer (Render) 1. Only for the per-address
    # AI limit.
    trusted_proxy_hops: Annotated[int, Field(ge=0, le=4)] = 0
    # A demo session ends after this many minutes without a request.
    session_idle_timeout_minutes: Annotated[int, Field(ge=1, le=24 * 60)] = 30
    # Sessions active at once across all visitors; new visitors get a 503 beyond it.
    max_active_demo_sessions: Annotated[int, Field(ge=1, le=10_000)] = 50

    # --- Generative AI providers (app.llm) ---
    # Off by default: no request reaches a provider, even with keys, until this is true.
    ai_live_calls: bool = False
    # Empty or unset means "not configured".
    cerebras_api_key: Annotated[SecretStr | None, Field(validation_alias="CEREBRAS_API_KEY")] = None
    gemini_api_key: Annotated[SecretStr | None, Field(validation_alias="GEMINI_API_KEY")] = None
    cerebras_model: ModelId = DEFAULT_CEREBRAS_MODEL
    gemini_model: ModelId = DEFAULT_GEMINI_MODEL
    # One provider attempt, from connecting to the last byte. Never longer than the
    # time left in the workflow.
    ai_request_timeout_seconds: Annotated[int, Field(ge=1, le=60)] = 15
    # Output tokens per provider call, including reasoning tokens.
    max_output_tokens: Annotated[int, Field(ge=64, le=8192)] = 1024

    # --- Usage protection (spec section 24) ---
    max_ai_messages_per_session: Annotated[int, Field(ge=1, le=1000)] = 15
    max_ai_requests_per_minute_per_ip: Annotated[int, Field(ge=1, le=600)] = 5
    max_customer_message_length: Annotated[int, Field(ge=1, le=4000)] = 600
    max_generative_calls_per_workflow: Annotated[int, Field(ge=1, le=20)] = 4
    # Two providers, so at most one fallback is meaningful.
    max_provider_fallbacks: Annotated[int, Field(ge=0, le=1)] = 1
    max_workflow_seconds: Annotated[int, Field(ge=5, le=120)] = 30
    max_tool_calls_per_workflow: Annotated[int, Field(ge=0, le=50)] = 6
    max_workflow_steps: Annotated[int, Field(ge=1, le=100)] = 12
    max_embedding_requests_per_workflow: Annotated[int, Field(ge=0, le=20)] = 2
    max_corrective_retrieval_retries: Annotated[int, Field(ge=0, le=3)] = 1
    max_concurrent_ai_requests: Annotated[int, Field(ge=1, le=64)] = 4
    # Provider calls per UTC day across all visitors, stored in the database.
    max_ai_calls_per_day: Annotated[int, Field(ge=1, le=100_000)] = 200

    # --- Knowledge retrieval (app.rag) ---
    # Query embeddings use GEMINI_API_KEY and only run when live calls are on. The
    # index must have been built with the same model and dimensions.
    gemini_embedding_model: ModelId = DEFAULT_GEMINI_EMBEDDING_MODEL
    embedding_dimensions: Annotated[int, Field(ge=128, le=3072)] = DEFAULT_EMBEDDING_DIMENSIONS
    # One query embedding request; never longer than the workflow has left.
    embedding_timeout_seconds: Annotated[int, Field(ge=1, le=30)] = 5
    # Query embeddings kept in memory (about 3 KB each at 768 dimensions). 0 turns it off.
    embedding_cache_size: Annotated[int, Field(ge=0, le=4096)] = 256
    # Off: keyword and metadata retrieval only, and no embedding request is sent.
    rag_semantic_search: bool = True
    # Folder of the precomputed index; relative paths are anchored to backend/.
    rag_index_dir: Path = DEFAULT_RAG_INDEX_DIR

    # --- Table service requests (app.table_service) ---
    # Simulated service requests one session may send in all.
    max_service_requests_per_session: Annotated[int, Field(ge=1, le=500)] = 20
    # The same request (say, water) again within this many seconds returns the open one.
    service_request_repeat_seconds: Annotated[int, Field(ge=0, le=3600)] = 60

    # --- Weather (app.orchestration.weather), only for requests that ask about it ---
    # scripted: always BARATIE_WEATHER_SCENARIO, labelled as scripted, no request sent.
    # live: Open-Meteo current weather at the restaurant's coordinates (no key); when it
    # fails or times out, a labelled fallback is used instead.
    weather_mode: WeatherMode = "scripted"
    weather_scenario: WeatherScenario = "sunny"
    restaurant_latitude: Annotated[float, Field(ge=-90, le=90)] = DEFAULT_RESTAURANT_LATITUDE
    restaurant_longitude: Annotated[float, Field(ge=-180, le=180)] = DEFAULT_RESTAURANT_LONGITUDE
    # One Open-Meteo request; never longer than the workflow has left.
    weather_timeout_seconds: Annotated[int, Field(ge=1, le=10)] = 3
    # How long a live reading is reused, in seconds. 0 asks again for every request.
    weather_cache_seconds: Annotated[int, Field(ge=0, le=3600)] = 600

    # --- Workflow history (app.observability, /api/workflow) ---
    # Recorded runs kept per session; the oldest finished run goes first. Events per run
    # and bytes per session have fixed caps (app.observability.history).
    workflow_history_runs: Annotated[int, Field(ge=1, le=200)] = 30
    # A finished run is dropped this many minutes after it ended, or with its session.
    workflow_history_minutes: Annotated[int, Field(ge=1, le=24 * 60)] = 30
    # A live event stream ends after this many seconds; the client reconnects with its
    # Last-Event-ID and misses nothing that is still held.
    workflow_stream_seconds: Annotated[int, Field(ge=5, le=3600)] = 300
    # Live event streams open at once across all visitors (at most 2 per session).
    max_workflow_streams: Annotated[int, Field(ge=1, le=256)] = 20

    # --- LangSmith export (app.observability.tracing) ---
    # Off by default: nothing is exported and no LangSmith client exists, even with a key,
    # until this is true. Only allowlisted operations and metrics of finished workflow
    # runs are sent. LangGraph's automatic tracing stays off whatever LANGSMITH_TRACING says.
    langsmith_tracing: bool = False
    # The SDK's own variable names. Empty or unset means "not configured" (endpoint:
    # DEFAULT_LANGSMITH_ENDPOINT, project: DEFAULT_LANGSMITH_PROJECT). Checked only while
    # the export is on, so values set for other tools never stop the app.
    langsmith_api_key: Annotated[SecretStr | None, Field(validation_alias="LANGSMITH_API_KEY")] = (
        None
    )
    langsmith_endpoint: Annotated[str | None, Field(validation_alias="LANGSMITH_ENDPOINT")] = None
    langsmith_project: Annotated[str | None, Field(validation_alias="LANGSMITH_PROJECT")] = None

    @property
    def secure_cookies(self) -> bool:
        return self.environment == "production"

    @field_validator("log_level", "environment", "weather_mode", "weather_scenario", mode="before")
    @classmethod
    def _normalise_choice(cls, value: object) -> object:
        return value.strip().lower() if isinstance(value, str) else value

    @field_validator("cerebras_api_key", "gemini_api_key", mode="before")
    @classmethod
    def _check_api_key(cls, value: object) -> object:
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if not isinstance(value, str):
            return value
        key = value.strip()
        if key == "":
            return None  # an empty placeholder means "not configured"
        if _API_KEY.fullmatch(key) is None:
            raise ValueError("must be 8 to 512 printable characters without spaces")
        return SecretStr(key)

    @field_validator("langsmith_api_key", "langsmith_endpoint", "langsmith_project", mode="before")
    @classmethod
    def _blank_is_unset(cls, value: object) -> object:
        if isinstance(value, SecretStr):
            value = value.get_secret_value()
        if isinstance(value, str):
            return value.strip() or None
        return value

    @model_validator(mode="after")
    def _check_langsmith(self) -> "Settings":
        """Only while the export is on. Messages name the variable, never its value."""
        if not self.langsmith_tracing:
            return self
        key = self.langsmith_api_key
        if key is not None and _API_KEY.fullmatch(key.get_secret_value()) is None:
            raise ValueError(
                "LANGSMITH_API_KEY must be 8 to 512 printable characters without spaces"
            )
        endpoint = self.langsmith_endpoint
        if endpoint is not None and (
            len(endpoint) > 2048 or _LANGSMITH_ENDPOINT.fullmatch(endpoint.rstrip("/")) is None
        ):
            raise ValueError(
                "LANGSMITH_ENDPOINT must be an https:// URL without credentials, query or "
                "fragment (http:// only for localhost)"
            )
        project = self.langsmith_project
        if project is not None and _LANGSMITH_PROJECT.fullmatch(project) is None:
            raise ValueError(
                "LANGSMITH_PROJECT must be 1 to 100 letters, digits, spaces, '.', '_' or '-'"
            )
        return self

    @field_validator("rag_index_dir", mode="after")
    @classmethod
    def _resolve_index_dir(cls, value: Path) -> Path:
        if str(value).strip() in {"", "."}:
            raise ValueError("must be a folder path")
        path = value.expanduser()
        return path if path.is_absolute() else BACKEND_DIR / path

    @field_validator("frontend_dir", mode="before")
    @classmethod
    def _blank_frontend_is_unset(cls, value: object) -> object:
        return None if isinstance(value, str) and value.strip() == "" else value

    @field_validator("frontend_dir", mode="after")
    @classmethod
    def _resolve_frontend_dir(cls, value: Path | None) -> Path | None:
        if value is None:
            return None
        if str(value).strip() == ".":
            raise ValueError("must be the export folder, such as ../out")
        path = value.expanduser()
        return path if path.is_absolute() else BACKEND_DIR / path

    @field_validator("database_path", mode="after")
    @classmethod
    def _resolve_database_path(cls, value: Path) -> Path:
        text = str(value).strip()
        if text in {"", "."} or text.startswith((":memory:", "file:")):
            raise ValueError("must be a file path; in-memory and URI databases are not supported")
        path = value.expanduser()
        # Relative paths are anchored to backend/, so the working directory does not matter.
        return path if path.is_absolute() else BACKEND_DIR / path


def env_var_name(name: str) -> str:
    """Environment variable for a settings field name or alias."""
    for field_name, field in Settings.model_fields.items():
        alias = field.validation_alias if isinstance(field.validation_alias, str) else None
        if name in (field_name, alias):
            return alias or f"{ENV_PREFIX}{field_name.upper()}"
    return name


def load_settings(**overrides: object) -> Settings:
    """Build settings, turning validation errors into a message without input values."""
    try:
        return Settings(**overrides)
    except ValidationError as exc:
        problems = []
        for error in exc.errors(include_input=False, include_url=False, include_context=False):
            location = error["loc"]
            name = env_var_name(str(location[0])) if location else "configuration"
            problems.append(f"  {name}: {error['msg']}")
        # `from None` keeps pydantic's message, which includes the raw values, out of tracebacks.
        raise ConfigurationError("Invalid configuration:\n" + "\n".join(problems)) from None
