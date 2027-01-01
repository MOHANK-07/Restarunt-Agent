"""The static export served on the same origin as /api (app.frontend), and the one-service
deployment entry point: cold start on an empty disk, restart, a lost database, a stale
session cookie, and pages, assets and /api from one process.

A small export is written into ``tmp_path`` with the layout ``next build`` produces for
``output: "export"`` (``index.html``, ``menu.html`` beside a ``menu/`` folder of segment
payloads, ``*.txt`` RSC payloads, ``_next/static``). The real export is checked by the
browser journeys (``E2E_LIVE_FRONTEND_DIR``, see the root README).
"""

import os
import signal
import sqlite3
import subprocess
import time
from collections.abc import Iterator
from pathlib import Path

import httpx2
import pytest
from fastapi.testclient import TestClient

from app.config import BACKEND_DIR, Settings
from app.frontend import IMMUTABLE, REVALIDATE, FrontendError, StaticFrontend
from app.main import create_app
from app.sessions import SESSION_COOKIE_NAME

from .support import SettingsFactory
from .test_server import ENTRY_POINT, free_port, server_env, start, wait_until_ready

PAGES = ("index", "menu", "assistant", "experience", "credits", "404", "_not-found")


def write_export(root: Path) -> Path:
    for page in PAGES:
        (root / f"{page}.html").parent.mkdir(parents=True, exist_ok=True)
        (root / f"{page}.html").write_text(f"<!DOCTYPE html><title>{page}</title>", "utf-8")
        (root / f"{page}.txt").write_text(f"0:{page}", "utf-8")
    (root / "menu").mkdir()
    (root / "menu" / "__next._tree.txt").write_text("tree", "utf-8")
    chunks = root / "_next" / "static" / "chunks"
    chunks.mkdir(parents=True)
    (chunks / "app-0abc.js").write_text("console.log('app')", "utf-8")
    (chunks / "app-0abc.css").write_text("body{}", "utf-8")
    (chunks / "app-0abc.js.map").write_text("{}", "utf-8")  # never served
    (root / "food").mkdir()
    (root / "food" / "idli.webp").write_bytes(b"RIFF....WEBP")
    (root / "favicon.ico").write_bytes(b"\x00\x00\x01\x00")
    (root / "icon.svg").write_text("<svg/>", "utf-8")
    (root / ".env").write_text("SECRET=1", "utf-8")  # a dot file: never served
    (root / ".hidden").mkdir()
    (root / ".hidden" / "x.txt").write_text("x", "utf-8")
    return root


@pytest.fixture
def export(tmp_path: Path) -> Path:
    root = write_export(tmp_path / "out")
    # A file beside the export, and a link out of it: neither may be reachable.
    (tmp_path / "private.txt").write_text("private", "utf-8")
    os.symlink(tmp_path / "private.txt", root / "linked.txt")
    return root


@pytest.fixture
def site(make_settings: SettingsFactory, export: Path) -> Iterator[TestClient]:
    app = create_app(make_settings(frontend_dir=export))
    with TestClient(app, follow_redirects=False) as client:
        yield client


# --- Settings and the folder --------------------------------------------------------------


def test_the_frontend_is_off_unless_configured(client: TestClient) -> None:
    assert client.app.state.frontend is None  # type: ignore[attr-defined]
    response = client.get("/")
    assert response.status_code == 404 and response.json()["error"]["code"] == "not_found"


def test_a_relative_frontend_dir_is_anchored_to_the_backend(database_path: Path) -> None:
    settings = Settings(database_path=database_path, frontend_dir="../out")
    assert settings.frontend_dir == BACKEND_DIR / "../out"
    assert Settings(database_path=database_path, frontend_dir="  ").frontend_dir is None


@pytest.mark.parametrize("missing", ["index.html", "404.html", "_next"])
def test_an_unfinished_export_refuses_to_start(export: Path, missing: str) -> None:
    target = export / missing
    if target.is_dir():
        for child in sorted(target.rglob("*"), reverse=True):
            child.unlink() if child.is_file() else child.rmdir()
        target.rmdir()
    else:
        target.unlink()
    with pytest.raises(FrontendError, match="BARATIE_FRONTEND_DIR"):
        StaticFrontend(export)


def test_only_regular_files_inside_the_export_are_indexed(export: Path) -> None:
    files = StaticFrontend(export).files

    assert "/menu" in files and "/" in files and "/menu.html" in files
    assert "/menu/__next._tree.txt" in files and "/_next/static/chunks/app-0abc.js" in files
    assert not [url for url in files if ".env" in url or ".hidden" in url or url.endswith(".map")]
    assert "/linked.txt" not in files  # the symbolic link out of the folder


# --- Pages, payloads and assets -----------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "title"),
    [("/", "index"), ("/menu", "menu"), ("/assistant", "assistant"), ("/experience", "experience"),
     ("/credits", "credits"), ("/menu?table=3", "menu")],
)  # fmt: skip
def test_customer_pages_load_directly_and_on_refresh(
    site: TestClient, path: str, title: str
) -> None:
    response = site.get(path)

    assert response.status_code == 200
    assert response.text == f"<!DOCTYPE html><title>{title}</title>"
    assert response.headers["content-type"] == "text/html; charset=utf-8"
    assert response.headers["cache-control"] == REVALIDATE
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-request-id"]


def test_navigation_payloads_assets_images_and_icons(site: TestClient) -> None:
    payload = site.get("/menu.txt", params={"_rsc": "abc"})
    assert payload.status_code == 200 and payload.text == "0:menu"
    assert payload.headers["content-type"].startswith("text/plain")  # what an export accepts
    assert site.get("/index.txt").text == "0:index"
    assert site.get("/menu/__next._tree.txt").text == "tree"

    script = site.get("/_next/static/chunks/app-0abc.js")
    assert script.headers["content-type"] == "text/javascript; charset=utf-8"
    assert script.headers["cache-control"] == IMMUTABLE
    assert (
        site.get("/_next/static/chunks/app-0abc.css").headers["content-type"].startswith("text/css")
    )
    image = site.get("/food/idli.webp")
    assert image.headers["content-type"] == "image/webp"
    assert image.headers["cache-control"] == "public, max-age=3600"
    assert site.get("/favicon.ico").headers["content-type"] == "image/x-icon"
    assert site.get("/icon.svg").headers["content-type"] == "image/svg+xml"


def test_revalidation_head_and_a_trailing_slash(site: TestClient) -> None:
    first = site.get("/menu")
    again = site.get("/menu", headers={"If-None-Match": first.headers["etag"]})
    assert again.status_code == 304 and again.content == b""

    head = site.head("/menu")
    assert head.status_code == 200 and head.content == b""
    assert head.headers["content-length"] == str(len(first.content))

    slash = site.get("/menu/", params={"x": "1"})
    assert slash.status_code == 308 and slash.headers["location"] == "/menu?x=1"


@pytest.mark.parametrize(
    "path",
    [
        "/nope",
        "/menu/extra",
        "/404",
        "/.env",
        "/.hidden/x.txt",
        "/linked.txt",
        "/private.txt",
        "/../private.txt",
        "/%2e%2e/private.txt",
        "/_next/static/chunks/app-0abc.js.map",
        "/_next/static/chunks/../../../../private.txt",
        "/app/main.py",
        "/backend/.env",
        "/package.json",
        "/_next/",
    ],
)
def test_unknown_and_private_paths_get_the_404_page(site: TestClient, path: str) -> None:
    response = site.get(path)

    assert response.status_code == 404
    assert response.text == "<!DOCTYPE html><title>404</title>"
    assert response.headers["cache-control"] == REVALIDATE
    assert "private" not in response.text and "SECRET" not in response.text


# --- /api stays the API's -----------------------------------------------------------------


def test_the_api_keeps_its_routes_errors_and_methods(site: TestClient) -> None:
    assert site.get("/api/health").json() == {"status": "ok"}
    assert site.get("/api/ready").json()["status"] == "ready"
    for path in ("/api", "/api/nope", "/api/menu/nope/nope"):
        response = site.get(path)
        assert response.status_code == 404
        assert response.json()["error"]["code"] == "not_found"
    assert site.post("/api/menu").status_code == 405  # the route's own 405
    assert site.post("/api/nope").status_code == 404
    created = site.post("/api/sessions", json={"tableId": "T3", "guestCount": 2})
    assert created.status_code == 201
    assert site.get("/api/sessions/current").json()["tableId"] == "T3"


def test_other_methods_on_pages_are_refused(site: TestClient) -> None:
    response = site.post("/menu", json={})

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"
    assert response.headers["allow"] == "GET, HEAD"


# --- The deployment entry point: one process, empty disk, restart, lost database ----------


def production_env(port: int, database_path: Path, export: Path) -> dict[str, str]:
    return {
        **server_env(port, database_path),
        "BARATIE_ENVIRONMENT": "production",
        "BARATIE_API_DOCS": "false",
        "BARATIE_LANGSMITH_TRACING": "false",
        "BARATIE_FRONTEND_DIR": str(export),
    }


def stop(process: subprocess.Popen[bytes]) -> None:
    process.send_signal(signal.SIGTERM)
    try:
        process.wait(timeout=15)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()


def test_one_process_serves_pages_and_api_through_restart_and_a_lost_database(
    tmp_path: Path, export: Path
) -> None:
    database_path = tmp_path / "ephemeral" / "data" / "baratie.sqlite3"  # folder does not exist
    port = free_port()
    env = production_env(port, database_path, export)
    base = f"http://127.0.0.1:{port}"
    log = tmp_path / "server.log"

    # Cold start on an empty disk: the database is created and the menu seeded.
    started = time.monotonic()
    process = start(env, log)
    try:
        wait_until_ready(process, base)
        startup_seconds = time.monotonic() - started
        assert httpx2.get(f"{base}/").text.endswith("<title>index</title>")
        assert httpx2.get(f"{base}/menu").status_code == 200
        assert httpx2.get(f"{base}/api/docs").status_code == 404  # docs off in production
        assert len(httpx2.get(f"{base}/api/menu").json()["items"]) == 36
        created = httpx2.post(f"{base}/api/sessions", json={"tableId": "T3", "guestCount": 2})
        assert created.status_code == 201
        cookie = created.cookies[SESSION_COOKIE_NAME]
        assert "secure" in created.headers["set-cookie"].lower()  # production: HTTPS only
    finally:
        stop(process)
    with sqlite3.connect(database_path) as db:
        assert db.execute("SELECT COUNT(*) FROM menu_items").fetchone() == (36,)
        assert db.execute("SELECT COUNT(*) FROM demo_sessions").fetchone() == (1,)

    # A restart on the same disk keeps the session.
    process = start(env, log)
    try:
        wait_until_ready(process, base)
        kept = httpx2.get(f"{base}/api/sessions/current", cookies={SESSION_COOKIE_NAME: cookie})
        assert kept.status_code == 200 and kept.json()["tableId"] == "T3"
    finally:
        stop(process)

    # The disk is wiped (a Render Free restart or redeploy): a fresh, seeded database, and
    # the browser's old cookie is a clean "session expired", from which a new visit starts.
    for path in database_path.parent.iterdir():
        path.unlink()
    database_path.parent.rmdir()
    process = start(env, log)
    try:
        wait_until_ready(process, base)
        stale = httpx2.get(f"{base}/api/sessions/current", cookies={SESSION_COOKIE_NAME: cookie})
        assert stale.status_code == 401
        assert stale.json()["error"]["code"] == "session_expired"
        assert len(httpx2.get(f"{base}/api/menu").json()["items"]) == 36
        again = httpx2.post(
            f"{base}/api/sessions",
            json={"tableId": "T3", "guestCount": 2},
            cookies={SESSION_COOKIE_NAME: cookie},
        )
        assert again.status_code == 201
        assert again.cookies[SESSION_COOKIE_NAME] != cookie
        assert httpx2.get(f"{base}/assistant").status_code == 200
    finally:
        stop(process)

    text = log.read_text("utf-8")
    assert text.count("Database created with schema version") == 2  # cold start, lost disk
    assert "Traceback" not in text
    assert startup_seconds < 20


def test_the_entry_point_refuses_an_unbuilt_export(tmp_path: Path) -> None:
    result = subprocess.run(
        ENTRY_POINT,
        cwd=BACKEND_DIR,
        env=production_env(free_port(), tmp_path / "db.sqlite3", tmp_path / "missing"),
        capture_output=True,
        text=True,
        timeout=20,
        check=False,
    )

    assert result.returncode == 2
    assert "BARATIE_FRONTEND_DIR is not a folder; run npm run build:static" in result.stderr
    assert "Traceback" not in result.stderr


# --- The visitor's address behind a proxy (app.client_address) ----------------------------


def _request(peer: str, *forwarded: str) -> object:
    from starlette.requests import Request

    headers = [(b"x-forwarded-for", value.encode()) for value in forwarded]
    return Request({"type": "http", "client": (peer, 1234), "headers": headers})


@pytest.mark.parametrize(
    ("hops", "forwarded", "expected"),
    [
        (0, ("203.0.113.9",), "10.0.0.1"),  # no proxy trusted: the header is ignored
        (1, (), "10.0.0.1"),  # no header: the peer
        (1, ("203.0.113.9",), "203.0.113.9"),
        (1, ("198.51.100.66, 203.0.113.9",), "203.0.113.9"),  # the client's own entry is not used
        (1, ("198.51.100.66", "203.0.113.9"), "203.0.113.9"),  # several header lines
        (2, ("198.51.100.66, 203.0.113.9, 10.1.1.1",), "203.0.113.9"),
        (2, ("203.0.113.9",), "10.0.0.1"),  # too short: the peer
        (1, ("not-an-address",), "10.0.0.1"),
        (1, ("2001:db8::1",), "2001:db8::1"),
    ],
)
def test_the_visitor_address_uses_only_entries_added_by_trusted_proxies(
    hops: int, forwarded: tuple[str, ...], expected: str
) -> None:
    from app.client_address import client_address

    assert client_address(_request("10.0.0.1", *forwarded), hops) == expected  # type: ignore[arg-type]


def test_behind_one_proxy_each_visitor_has_its_own_ai_rate_limit(
    make_settings: SettingsFactory,
) -> None:
    app = create_app(make_settings(trusted_proxy_hops=1, max_ai_requests_per_minute_per_ip=1))
    with TestClient(app) as client:
        client.post("/api/sessions", json={"tableId": "T3", "guestCount": 2})

        def ask(address: str, key: str) -> int:
            return client.post(
                "/api/assistant/message",
                json={"requestKey": f"proxy-test-{key}-00000000", "message": "Do you allow pets?"},
                headers={"X-Forwarded-For": f"198.51.100.1, {address}"},
            ).status_code

        assert ask("203.0.113.1", "a") == 200
        assert ask("203.0.113.1", "b") == 429  # the same visitor, over the limit
        assert ask("203.0.113.2", "c") == 200  # another visitor behind the same proxy
