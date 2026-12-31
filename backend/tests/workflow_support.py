"""Reading /api/workflow/events over ASGI on the test's own event loop, frame by frame.

``Stream`` sends one GET to the app and parses each Server-Sent Event as the app
sends it, checking every frame against its schema, so a test sees events before
the run that records them has finished. ``running`` runs the app's lifespan on the
loop and ``join`` adds a visitor (an ``httpx2`` client over ASGI with its own
session cookie). Nothing here opens a socket.
"""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Any

import httpx2
from fastapi import FastAPI
from pydantic import TypeAdapter

from app.observability.history import WorkflowHistory
from app.schemas import WorkflowEvent, WorkflowStreamEnd, WorkflowStreamReady, WorkflowStreamReset
from app.sessions import SESSION_COOKIE_NAME

TIMEOUT = 3.0
_EVENT = TypeAdapter(WorkflowEvent)
_CONTROL = {"ready": WorkflowStreamReady, "reset": WorkflowStreamReset, "end": WorkflowStreamEnd}


def history_of(app: FastAPI) -> WorkflowHistory:
    history = app.state.workflow_history
    assert isinstance(history, WorkflowHistory)
    return history


@dataclass
class Frame:
    event: str | None
    id: str | None
    data: dict[str, Any]
    comment: bool = False


class Stream:
    """One GET /api/workflow/events request, read frame by frame as the app sends it."""

    def __init__(
        self,
        app: FastAPI,
        token: str | None,
        *,
        query: str = "",
        headers: dict[str, str] | None = None,
    ) -> None:
        raw = [(b"host", b"testserver"), (b"accept", b"text/event-stream")]
        if token is not None:
            raw.append((b"cookie", f"{SESSION_COOKIE_NAME}={token}".encode()))
        raw += [(name.lower().encode(), value.encode()) for name, value in (headers or {}).items()]
        self._scope = {
            "type": "http",
            "asgi": {"version": "3.0", "spec_version": "2.3"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/workflow/events",
            "raw_path": b"/api/workflow/events",
            "query_string": query.encode(),
            "root_path": "",
            "headers": raw,
            "client": ("127.0.0.1", 50000),
            "server": ("testserver", 80),
            "state": {},
        }
        self._app = app
        self._requested = False
        self._gone = asyncio.Event()
        self._started = asyncio.Event()
        self._frames: asyncio.Queue[Frame | None] = asyncio.Queue()
        self._pending = b""
        self.raw = b""
        self.status: int | None = None
        self.headers: dict[str, str] = {}
        self.finished = False

    async def open(self) -> "Stream":
        self._task = asyncio.create_task(self._app(self._scope, self._receive, self._send))
        await asyncio.wait_for(self._started.wait(), TIMEOUT)
        return self

    async def _receive(self) -> dict[str, Any]:
        if not self._requested:
            self._requested = True
            return {"type": "http.request", "body": b"", "more_body": False}
        await self._gone.wait()
        return {"type": "http.disconnect"}

    async def _send(self, message: dict[str, Any]) -> None:
        if message["type"] == "http.response.start":
            self.status = message["status"]
            self.headers = {k.decode().lower(): v.decode() for k, v in message["headers"]}
            self._started.set()
        elif message["type"] == "http.response.body":
            body = message.get("body", b"")
            self.raw += body
            self._pending += body
            while b"\n\n" in self._pending:
                block, self._pending = self._pending.split(b"\n\n", 1)
                self._frames.put_nowait(self._parse(block.decode()))
            if not message.get("more_body", False):
                self.finished = True
                self._frames.put_nowait(None)

    @staticmethod
    def _parse(block: str) -> Frame:
        fields: dict[str, str] = {}
        comment = False
        for line in block.split("\n"):
            if line.startswith(":"):
                comment = True
                continue
            name, _, value = line.partition(": ")
            fields[name] = value
        data = json.loads(fields["data"]) if "data" in fields else {}
        return Frame(fields.get("event"), fields.get("id"), data, comment)

    async def next(self) -> Frame:
        """The next event, heartbeats skipped. Every event is checked against its schema."""
        while True:
            frame = await asyncio.wait_for(self._frames.get(), TIMEOUT)
            assert frame is not None, "the stream ended"
            if frame.comment and frame.event is None:
                continue
            assert frame.event is not None
            assert frame.data["type"] == frame.event
            if frame.event in _CONTROL:
                _CONTROL[frame.event].model_validate(frame.data)
            else:
                _EVENT.validate_python(frame.data)
                assert frame.id == frame.data["cursor"]
            return frame

    async def events(self, count: int) -> list[Frame]:
        return [await self.next() for _ in range(count)]

    async def ended(self) -> None:
        """The response is complete."""
        assert await asyncio.wait_for(self._frames.get(), TIMEOUT) is None
        await asyncio.wait_for(self._task, TIMEOUT)

    async def json(self) -> dict[str, Any]:
        """An error response: the whole JSON body."""
        await asyncio.wait_for(self._task, TIMEOUT)
        return json.loads(self.raw)

    async def disconnect(self) -> None:
        self._gone.set()
        await asyncio.wait_for(self._task, TIMEOUT)


@dataclass
class Visitor:
    http: httpx2.AsyncClient
    token: str
    public_id: str


@asynccontextmanager
async def running(app: FastAPI) -> AsyncIterator[list[Visitor]]:
    """The app's lifespan on this loop; yields a list that ``join`` adds visitors to."""
    visitors: list[Visitor] = []
    async with app.router.lifespan_context(app):
        try:
            yield visitors
        finally:
            for guest in visitors:
                await guest.http.aclose()


async def join(app: FastAPI, visitors: list[Visitor]) -> Visitor:
    http = httpx2.AsyncClient(
        transport=httpx2.ASGITransport(app=app), base_url="http://testserver", trust_env=False
    )
    response = await http.post("/api/sessions", json={"tableId": "T3"})
    assert response.status_code == 201
    token = http.cookies.get(SESSION_COOKIE_NAME)
    assert token
    guest = Visitor(http, token, response.json()["sessionId"])
    visitors.append(guest)
    return guest


def drive(coroutine: Any) -> None:
    asyncio.run(coroutine)
