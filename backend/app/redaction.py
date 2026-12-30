"""Exception logging without exception messages.

Exception text can carry anything: SQL parameters, file contents, request data,
session tokens. Logs therefore get the exception type, a few attributes known
to be safe (errno and SQLite error names, SQLAlchemy error codes) and the
file, line and function of each frame. Messages, source lines and local
variables are never written. Exceptions that subclass ``SafeMessageError``
are written by this app with fixed text and keep their message.
"""

import errno
import logging
import traceback
from types import TracebackType
from typing import Any

from uvicorn.logging import DefaultFormatter

REDACTED_TRACEBACK_HEADER = "Traceback (most recent call last; exception messages redacted):"
MAX_FRAMES = 30
MAX_CHAIN = 5
_MAX_SAFE_MESSAGE = 300

ExcInfo = tuple[type[BaseException], BaseException, TracebackType | None]


class SafeMessageError(Exception):
    """An app exception whose message is fixed text without request or database data."""


def describe_exception(exc: BaseException) -> str:
    """One line: the exception type plus attributes that cannot hold submitted data."""
    exc_type = type(exc)
    module = exc_type.__module__
    name = exc_type.__qualname__ if module == "builtins" else f"{module}.{exc_type.__qualname__}"
    facts: list[str] = []
    code = getattr(exc, "code", None)
    if module.startswith("sqlalchemy") and isinstance(code, str) and code.isalnum():
        facts.append(f"sqlalchemy_code={code}")
    sqlite_name = getattr(exc, "sqlite_errorname", None)
    if isinstance(sqlite_name, str) and sqlite_name.replace("_", "").isalnum():
        facts.append(f"sqlite_error={sqlite_name}")
    if isinstance(exc, OSError) and isinstance(exc.errno, int):
        facts.append(f"errno={errno.errorcode.get(exc.errno, exc.errno)}")
    line = name + (f" [{' '.join(facts)}]" if facts else "")
    if isinstance(exc, SafeMessageError):
        message = " ".join(str(exc).split())[:_MAX_SAFE_MESSAGE]
        line += f": {message}"
    return line


def safe_traceback(exc: BaseException) -> str:
    """A traceback with frame locations and exception types, but no messages or values."""
    chain: list[BaseException] = []
    seen: set[int] = set()
    current: BaseException | None = exc
    while current is not None and id(current) not in seen and len(chain) < MAX_CHAIN:
        seen.add(id(current))
        chain.append(current)
        if current.__cause__ is not None:
            current = current.__cause__
        elif current.__context__ is not None and not current.__suppress_context__:
            current = current.__context__
        else:
            current = None

    lines: list[str] = []
    for position, item in enumerate(reversed(chain)):
        if position:
            lines.append("During handling of the above exception, another exception occurred:")
        lines.append(REDACTED_TRACEBACK_HEADER)
        frames = traceback.extract_tb(item.__traceback__)
        if len(frames) > MAX_FRAMES:
            lines.append(f"  ... {len(frames) - MAX_FRAMES} earlier frames omitted")
            frames = frames[-MAX_FRAMES:]
        lines.extend(
            f'  File "{frame.filename}", line {frame.lineno}, in {frame.name}' for frame in frames
        )
        lines.append(describe_exception(item))
    return "\n".join(lines)


class SafeFormatter(DefaultFormatter):
    """Uvicorn's console formatter, with every logged traceback redacted.

    Installed on every handler of the server's log config, so third-party
    loggers that pass ``exc_info`` (Uvicorn, SQLAlchemy's pool) are covered too.
    """

    def formatException(self, ei: ExcInfo | tuple[None, None, None]) -> str:
        exc = ei[1]
        return safe_traceback(exc) if exc is not None else ""

    def format(self, record: logging.LogRecord) -> str:
        # logging caches the formatted traceback on the record. Another handler may
        # have cached an unredacted one, so always format it again here.
        cached = record.exc_text
        record.exc_text = None
        try:
            return super().format(record)
        finally:
            record.exc_text = cached


LIFESPAN_FAILED_TYPES = frozenset({"lifespan.startup.failed", "lifespan.shutdown.failed"})


def redact_lifespan_message(message: dict[str, Any], exc: BaseException | None) -> dict[str, Any]:
    """Replace the raw traceback that Starlette puts in lifespan failure messages.

    Uvicorn logs that text verbatim. ``exc`` is the exception being handled when
    Starlette sends the message, if known.
    """
    if message.get("type") not in LIFESPAN_FAILED_TYPES:
        return message
    detail = safe_traceback(exc) if exc is not None else "(no exception details available)"
    return {**message, "message": f"Application lifespan failed.\n{detail}"}
