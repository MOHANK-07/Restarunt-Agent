"""Entry point: ``uv run python -m app`` serves one Uvicorn worker on ``$PORT``."""

import copy
import sys
from typing import Any

import uvicorn
from uvicorn.config import LOGGING_CONFIG

from app.config import ConfigurationError, LogLevel, load_settings
from app.frontend import FrontendError
from app.main import create_app

SAFE_FORMATTER = "app.redaction.SafeFormatter"


def build_log_config(level: LogLevel) -> dict[str, Any]:
    """Uvicorn's logging setup with redacted tracebacks, plus the ``app`` loggers.

    The console formatter becomes ``SafeFormatter`` and the root logger uses the
    same handler, so tracebacks from any library are logged without messages.
    (Access logging is off, and access records never carry tracebacks.)
    """
    config = copy.deepcopy(LOGGING_CONFIG)
    config["formatters"]["default"]["()"] = SAFE_FORMATTER
    config["loggers"]["app"] = {"handlers": ["default"], "level": level.upper(), "propagate": False}
    config["root"] = {"handlers": ["default"], "level": "WARNING"}
    return config


def main() -> int:
    try:
        settings = load_settings()
    except ConfigurationError as exc:
        print(exc, file=sys.stderr)
        return 2

    try:
        app = create_app(settings)
    except FrontendError as exc:
        print(exc, file=sys.stderr)
        return 2

    uvicorn.run(
        app,
        host=settings.host,
        port=settings.port,
        workers=1,  # one process: SQLite file, and Render Free has 0.1 CPU and 512 MB
        lifespan="on",  # a failed database bootstrap stops the server instead of serving
        log_config=build_log_config(settings.log_level),
        log_level=settings.log_level,
        access_log=False,  # RequestContextMiddleware logs requests without query strings
        server_header=False,
        timeout_graceful_shutdown=10,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
