"""The customer app's static export, served on the same origin as ``/api``.

Only when ``BARATIE_FRONTEND_DIR`` names the folder ``npm run build:static`` wrote (the
repository's ``out/``): then this one process is the whole web service (the Render Free
deployment). Without it, nothing here runs and the API behaves as before.

- **What is served.** At startup the folder is read once into a table of URL paths:
  every regular file, with its path inside the folder, plus each page without its
  ``.html`` (``/menu`` is ``menu.html``, ``/`` is ``index.html``). A request is answered
  only if its decoded path is a key of that table, so nothing outside the folder (the
  source, ``backend/``, ``.env``) can be reached, whatever the path contains. Dot files,
  symbolic links and source maps are left out.
- **Routing.** ``/api`` and everything under it stays the API's: an unknown API path is
  the API's JSON 404, and API routes keep their own 405s. Other paths: ``GET``/``HEAD``
  of a known file, a page with a trailing slash redirected to the page (308), and
  otherwise the export's ``404.html`` with status 404. Other methods get a JSON 405.
- **Caching.** ``/_next/static/`` is content-hashed: cached for a year, immutable.
  Pages and the RSC payloads (``.txt``) are revalidated on every load (``no-cache``,
  with an ETag and 304); other files (photos, icons) are cached for an hour.
- **Headers.** ``nosniff`` and a referrer policy on every file; pages may not be framed.

It is the router's fallback (``Router.default``), so it runs only for requests no API
route matched at all.
"""

import hashlib
import mimetypes
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Final

from starlette.exceptions import HTTPException
from starlette.responses import FileResponse, RedirectResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from app.errors import error_response
from app.request_id import get_request_id

API_PREFIX: Final = "/api"
# What the export must contain; anything else is a wrong folder or an unfinished build.
REQUIRED_FILES: Final = ("index.html", "404.html")
REQUIRED_DIRS: Final = ("_next/static",)
MAX_FILES: Final = 5000
NOT_FOUND_PAGE: Final = "/404.html"

IMMUTABLE: Final = "public, max-age=31536000, immutable"
REVALIDATE: Final = "no-cache"
SHORT: Final = "public, max-age=3600"

_TYPES: Final = {
    ".html": "text/html; charset=utf-8",
    # Next fetches these as RSC payloads; a static export accepts text/plain.
    ".txt": "text/plain; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".json": "application/json",
    ".svg": "image/svg+xml",
    ".ico": "image/x-icon",
    ".woff2": "font/woff2",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".png": "image/png",
    ".webp": "image/webp",
}
_SECURITY_HEADERS: Final = {
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
}
_PAGE_HEADERS: Final = {**_SECURITY_HEADERS, "X-Frame-Options": "DENY"}


class FrontendError(Exception):
    """The configured folder is not a usable export. The message names no file content."""


@dataclass(frozen=True, slots=True)
class StaticFile:
    path: Path
    media_type: str
    cache_control: str
    etag: str
    page: bool


def _media_type(name: str) -> str:
    suffix = Path(name).suffix.lower()
    return _TYPES.get(suffix) or mimetypes.guess_type(name)[0] or "application/octet-stream"


def _cache_control(url: str) -> str:
    if url.startswith("/_next/static/"):
        return IMMUTABLE
    if url.endswith((".html", ".txt")):
        return REVALIDATE
    return SHORT


def _etag(path: Path, size: int, mtime_ns: int) -> str:
    digest = hashlib.sha256(f"{path.name}:{size}:{mtime_ns}".encode()).hexdigest()[:20]
    return f'"{digest}"'


class StaticFrontend:
    """The export's files by URL path, read once; see the module docstring."""

    def __init__(self, root: Path) -> None:
        root = root.resolve()
        hint = "run npm run build:static"
        if not root.is_dir():
            raise FrontendError(f"BARATIE_FRONTEND_DIR is not a folder; {hint}")
        for name in REQUIRED_FILES:
            if not (root / name).is_file():
                raise FrontendError(f"BARATIE_FRONTEND_DIR has no {name}; {hint}")
        for name in REQUIRED_DIRS:
            if not (root / name).is_dir():
                raise FrontendError(f"BARATIE_FRONTEND_DIR has no {name}/; {hint}")
        self.root = root
        self.files: dict[str, StaticFile] = {}
        for directory, subdirectories, names in os.walk(root, followlinks=False):
            # Never descend into dot folders or through symbolic links.
            subdirectories[:] = [
                name
                for name in subdirectories
                if not name.startswith(".") and not os.path.islink(os.path.join(directory, name))
            ]
            for name in names:
                path = Path(directory, name)
                if name.startswith(".") or name.endswith(".map") or path.is_symlink():
                    continue
                if not path.is_file():
                    continue
                if len(self.files) >= MAX_FILES:
                    raise FrontendError(f"BARATIE_FRONTEND_DIR has more than {MAX_FILES} files")
                self._add(path)

    def _add(self, path: Path) -> None:
        relative = path.relative_to(self.root).as_posix()
        stat = path.stat()
        url = f"/{relative}"
        page = relative.endswith(".html")
        entry = StaticFile(
            path=path,
            media_type=_media_type(relative),
            cache_control=_cache_control(url),
            etag=_etag(path, stat.st_size, stat.st_mtime_ns),
            page=page,
        )
        self.files[url] = entry
        if page and relative not in ("404.html", "_not-found.html"):
            clean = "/" if relative == "index.html" else url.removesuffix(".html")
            self.files.setdefault(clean, entry)

    @property
    def pages(self) -> list[str]:
        return sorted(url for url, entry in self.files.items() if entry.page)

    def lookup(self, path: str) -> StaticFile | None:
        return self.files.get(path)

    def _respond(self, entry: StaticFile, scope: Scope, *, status_code: int = 200) -> Response:
        headers = {
            **(_PAGE_HEADERS if entry.page else _SECURITY_HEADERS),
            "Cache-Control": REVALIDATE if status_code != 200 else entry.cache_control,
            "ETag": entry.etag,
        }
        if status_code == 200 and _matches(scope, entry.etag):
            return Response(status_code=304, headers=headers)
        return FileResponse(
            entry.path, status_code=status_code, media_type=entry.media_type, headers=headers
        )

    def fallback(self, api_default: ASGIApp) -> ASGIApp:
        """The router's fallback: API paths keep the API's 404, the rest is the export."""

        async def serve(scope: Scope, receive: Receive, send: Send) -> None:
            if scope["type"] != "http":
                await api_default(scope, receive, send)
                return
            path: str = scope["path"]
            if path == API_PREFIX or path.startswith(f"{API_PREFIX}/"):
                await api_default(scope, receive, send)
                return
            method = scope["method"]
            if method not in ("GET", "HEAD"):
                response: Response = error_response(
                    405,
                    "method_not_allowed",
                    "Method not allowed.",
                    get_request_id(scope),
                    headers={"Allow": "GET, HEAD"},
                )
                await response(scope, receive, send)
                return
            entry = self.lookup(path)
            if entry is None and len(path) > 1 and path.endswith("/"):
                page = path.rstrip("/") or "/"
                target_entry = self.lookup(page)
                if target_entry is not None and target_entry.page:
                    query = scope.get("query_string", b"").decode("latin-1")
                    target = page + (f"?{query}" if query else "")
                    await RedirectResponse(target, status_code=308)(scope, receive, send)
                    return
            if entry is None:
                missing = self.lookup(NOT_FOUND_PAGE)
                if missing is None:  # checked at startup; only if the file vanished since
                    raise HTTPException(status_code=404)
                response = self._respond(missing, scope, status_code=404)
            else:
                response = self._respond(entry, scope)
            await response(scope, receive, send)

        return serve


def _matches(scope: Scope, etag: str) -> bool:
    for name, value in scope.get("headers", ()):
        if name == b"if-none-match":
            tags = {tag.strip() for tag in value.decode("latin-1").split(",")}
            return etag in tags or "*" in tags
    return False
