"""Backend memory during representative visits, measured on the isolated e2e backend.

    uv run python scripts/measure_memory.py [--visitors 24] [--threads 4] [--per-thread 6]
                                            [--max-rss-mib 512] [--output report.json]
                                            [--frontend-dir ../out]

- Starts ``scripts/e2e_server.py`` (one Uvicorn worker on 127.0.0.1, a fresh temporary
  database, no ``backend/.env``, no provider keys, live AI, semantic search, live
  weather or tracing, outbound network refused) with a minimal environment.
- Each visit is a whole customer journey over HTTP, as the browser makes it: a session
  at Table 3, the menu, a cart quote, chat turns (suggestions, an allergy, a stale
  choice, a policy question, scripted weather, an unclear message, a chat edit), the
  draft, a streamed kitchen review, its decisions, a confirmation, the order status,
  the recorded workflow runs and a table service.
- ``--visitors`` visits run one after another, then ``--threads`` x ``--per-thread``
  visits run concurrently. Sessions stay open (as visitors who have not left), so the
  last phase holds every visit's sessions, drafts, orders and workflow history.
- With ``--frontend-dir`` the server also serves that static export (the single Render
  service), and every visit first loads it as a browser would: the pages, their RSC
  payloads, every script, style sheet and font the welcome and menu pages reference, and
  the dish photos.
- Reads the server's VmRSS every 50 ms from /proc and its VmHWM (kernel peak) at the
  end; prints a JSON report. With ``--max-rss-mib`` it exits 1 if the peak is higher.

Linux only (/proc). It measures the backend process only, never the Next.js server.
"""

import argparse
import concurrent.futures
import contextlib
import http.cookiejar
import json
import os
import re
import shutil
import signal
import socket
import statistics
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from itertools import count
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
HOST = "127.0.0.1"
_KEEP_ENV = ("PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TERM", "USER")
_keys = count(1)


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


def proc_status(pid: int) -> dict[str, int]:
    """VmRSS and VmHWM in KiB."""
    values: dict[str, int] = {}
    with open(f"/proc/{pid}/status", encoding="ascii") as status:
        for line in status:
            name, _, rest = line.partition(":")
            if name in ("VmRSS", "VmHWM"):
                values[name] = int(rest.split()[0])
    return values


def child_pids(pid: int) -> list[int]:
    found: list[int] = []
    for task in Path(f"/proc/{pid}/task").iterdir():
        with contextlib.suppress(OSError):
            found += [int(p) for p in (task / "children").read_text().split()]
    return found


class Sampler(threading.Thread):
    """VmRSS of the server every 50 ms, tagged with the current phase."""

    def __init__(self, pid: int) -> None:
        super().__init__(daemon=True)
        self.pid = pid
        self.phase = "startup"
        self.samples: list[tuple[str, int]] = []
        self.stopping = threading.Event()

    def run(self) -> None:
        while not self.stopping.is_set():
            with contextlib.suppress(OSError):
                self.samples.append((self.phase, proc_status(self.pid)["VmRSS"]))
            self.stopping.wait(0.05)

    def peak(self, phase: str | None = None) -> int:
        return max((kib for p, kib in self.samples if phase in (None, p)), default=0)


class Visitor:
    """One browser: its own cookie jar, same-origin /api requests."""

    def __init__(self, base: str) -> None:
        self.base = base
        self.opener = urllib.request.build_opener(
            urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar())
        )

    def call(
        self, method: str, path: str, body: Any = None, *, sse: bool = False
    ) -> tuple[int, Any]:
        data = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if sse:
            headers["Accept"] = "text/event-stream"
        request = urllib.request.Request(self.base + path, data, headers, method=method)
        try:
            with self.opener.open(request, timeout=30) as response:
                status, raw = response.status, response.read()
        except urllib.error.HTTPError as failed:
            status, raw = failed.code, failed.read()
        text = raw.decode()
        if sse:
            return status, text
        return status, json.loads(text) if text else None

    def ok(self, method: str, path: str, body: Any = None, *, sse: bool = False) -> Any:
        status, answer = self.call(method, path, body, sse=sse)
        if status not in (200, 201):
            raise RuntimeError(f"{method} {path} answered {status}: {str(answer)[:200]}")
        return answer

    def say(self, message: str | None = None, action: dict[str, Any] | None = None) -> Any:
        body: dict[str, Any] = {"requestKey": f"memory-{next(_keys):012d}"}
        if message is not None:
            body["message"] = message
        if action is not None:
            body["action"] = action
        return self.ok("POST", "/api/assistant/message", body)


def review_result(stream: str) -> dict[str, Any]:
    """The ``result`` event of a finished review stream."""
    for block in stream.split("\n\n"):
        fields = dict(line.split(": ", 1) for line in block.splitlines() if ": " in line)
        if fields.get("event") == "result":
            return dict(json.loads(fields["data"]))
    raise RuntimeError("the review stream ended without a result")


_ASSET = re.compile(r'(?:src|href)="(/(?:_next/static|food)/[^"?#]+)')


def static_assets(base: str) -> list[str]:
    """What a browser downloads for the welcome and menu pages of the export."""
    found: list[str] = []
    for page in ("/", "/menu"):
        with urllib.request.urlopen(base + page, timeout=30) as response:
            found += _ASSET.findall(response.read().decode())
    return sorted(set(found))


def load_app(base: str, assets: list[str]) -> None:
    paths = ["/", "/index.txt", "/menu", "/menu.txt", "/assistant", "/assistant.txt"]
    paths += ["/experience", "/experience.txt", *assets]
    for path in paths:
        with urllib.request.urlopen(base + path, timeout=30) as response:
            if response.status != 200:
                raise RuntimeError(f"GET {path} answered {response.status}")
            response.read()


def journey(base: str, assets: list[str] | None = None) -> float:
    """One whole visit; returns its duration in seconds."""
    started = time.perf_counter()
    if assets is not None:
        load_app(base, assets)
    v = Visitor(base)
    v.ok("POST", "/api/sessions", {"tableId": "T3", "guestCount": 4})
    v.ok("GET", "/api/menu")
    cart = [{"foodId": "idli", "quantity": 3}, {"foodId": "filter-coffee", "quantity": 1}]
    v.ok("POST", "/api/cart/quote", {"items": cart})
    v.ok(
        "PUT",
        "/api/assistant/draft",
        {
            "requestKey": f"memory-draft-{next(_keys):012d}",
            "items": cart,
            "specialInstructions": "",
        },
    )

    dessert = v.say("Suggest a dessert")
    v.say("I'm allergic to cashews.")
    old = dessert["recommendation"]
    stale = v.say(
        action={
            "type": "select_choice",
            "recommendationId": old["recommendationId"],
            "choiceId": old["choices"][0]["choiceId"],
        }
    )
    assert stale["operations"].get("draft") == "rejected", "an old choice must be refused"
    fresh = v.say("Suggest a dessert")["recommendation"]
    v.say(
        action={
            "type": "select_choice",
            "recommendationId": fresh["recommendationId"],
            "choiceId": fresh["choices"][0]["choiceId"],
        }
    )
    v.say("Can I bring my dog?")
    v.say("Suggest a drink that suits today's weather")
    v.say("Recommend something spicy and non-vegetarian under ₹300")
    v.say("what?")
    v.say("please add 1 masala dosa")
    v.ok("GET", "/api/assistant/draft")

    draft = v.ok("GET", "/api/assistant/draft")
    items = [{"foodId": line["foodId"], "quantity": line["quantity"]} for line in draft["lines"]]
    stream = v.ok(
        "POST",
        "/api/orders/review",
        {"requestKey": f"memory-review-{next(_keys):012d}", "items": items},
        sse=True,
    )
    current = review_result(stream)["review"]
    for _ in range(6):
        if current["status"] == "ready_to_confirm" or not current.get("pending"):
            break
        pending = current["pending"][0]
        decision: dict[str, Any]
        if pending["kind"] == "serving":
            decision = {"kind": "serve", "foodId": pending["foodId"], "mode": "split"}
        elif pending["kind"] == "busy":
            decision = {"kind": "continue"}
        else:
            decision = {"kind": "remove", "foodId": pending["foodId"]}
        current = v.ok(
            "POST",
            "/api/orders/decision",
            {"reviewId": current["reviewId"], "version": current["version"], "decision": decision},
        )["review"]
    placed = v.ok(
        "POST",
        "/api/orders/confirm",
        {
            "reviewId": current["reviewId"],
            "version": current["version"],
            "idempotencyKey": f"memory-confirm-{next(_keys):012d}",
        },
    )
    v.ok("GET", f"/api/orders/{placed['orderId']}")
    runs = v.ok("GET", f"/api/workflow/runs?orderId={placed['orderId']}")["runs"]
    for run in runs[:3]:
        v.ok("GET", f"/api/workflow/runs/{run['runId']}")
    v.ok("GET", "/api/workflow/runs")
    v.ok(
        "POST",
        "/api/services/request",
        {"requestKey": f"memory-svc-{next(_keys):012d}", "request": "water"},
    )
    return time.perf_counter() - started


def wait_ready(base: str, server: subprocess.Popen[bytes], timeout: float = 60) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if server.poll() is not None:
            raise RuntimeError(f"the backend exited early ({server.returncode})")
        with (
            contextlib.suppress(OSError),
            urllib.request.urlopen(base + "/api/ready", timeout=2) as response,
        ):
            if response.status == 200:
                return
        time.sleep(0.25)
    raise RuntimeError("the backend was not ready in time")


def mib(kib: int) -> float:
    return round(kib / 1024, 1)


def summary(durations: list[float]) -> dict[str, float]:
    ordered = sorted(durations)
    p95 = ordered[max(0, round(0.95 * len(ordered)) - 1)]
    return {
        "visits": len(ordered),
        "median_s": round(statistics.median(ordered), 3),
        "p95_s": round(p95, 3),
        "max_s": round(ordered[-1], 3),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--visitors", type=int, default=24, help="visits one after another")
    parser.add_argument("--threads", type=int, default=4, help="concurrent visitors")
    parser.add_argument("--per-thread", type=int, default=6, help="visits per concurrent visitor")
    parser.add_argument("--max-rss-mib", type=float, default=None, help="fail above this peak")
    parser.add_argument("--output", type=Path, default=None, help="also write the report here")
    parser.add_argument(
        "--frontend-dir", type=Path, default=None, help="also serve and load this static export"
    )
    args = parser.parse_args()
    frontend = (
        ["--frontend-dir", str(args.frontend_dir.resolve(strict=True))] if args.frontend_dir else []
    )

    root = Path(tempfile.mkdtemp(prefix="baratie-memory-")).resolve()
    port = free_port()
    base = f"http://{HOST}:{port}"
    env = {name: os.environ[name] for name in _KEEP_ENV if name in os.environ}
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    server = subprocess.Popen(
        [
            sys.executable,
            "scripts/e2e_server.py",
            "--port",
            str(port),
            "--root",
            str(root),
            *frontend,
        ],
        cwd=BACKEND_DIR,
        env=env,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        start_new_session=True,
    )
    sampler = Sampler(server.pid)
    try:
        sampler.start()
        wait_ready(base, server)
        time.sleep(1)
        ready_kib = proc_status(server.pid)["VmRSS"]
        assets = static_assets(base) if frontend else None

        sampler.phase = "sequential"
        sequential = [journey(base, assets) for _ in range(args.visitors)]
        after_sequential = proc_status(server.pid)["VmRSS"]

        sampler.phase = "concurrent"
        with concurrent.futures.ThreadPoolExecutor(args.threads) as pool:
            futures = [
                pool.submit(lambda: [journey(base, assets) for _ in range(args.per_thread)])
                for _ in range(args.threads)
            ]
            concurrent_durations = [d for f in futures for d in f.result()]
        after_concurrent = proc_status(server.pid)["VmRSS"]

        sampler.phase = "settled"
        time.sleep(2)
        final = proc_status(server.pid)
        children = child_pids(server.pid)
    finally:
        sampler.stopping.set()
        sampler.join(timeout=2)
        if server.poll() is None:
            os.killpg(server.pid, signal.SIGTERM)
            try:
                server.wait(timeout=10)
            except subprocess.TimeoutExpired:
                os.killpg(server.pid, signal.SIGKILL)
                server.wait()
        stderr = server.stderr.read().decode(errors="replace") if server.stderr else ""
        shutil.rmtree(root, ignore_errors=True)

    sessions = args.visitors + args.threads * args.per_thread
    report = {
        "scope": "backend process only (scripts/e2e_server.py, one Uvicorn worker)",
        "static_export": {"served": bool(frontend), "assets_per_visit": len(assets or [])},
        "configuration": "AI model calls, semantic search, live weather and tracing off",
        "visits": {
            "sequential": args.visitors,
            "concurrent": f"{args.threads} x {args.per_thread}",
            "open_sessions_at_end": sessions,
        },
        "rss_mib": {
            "ready": mib(ready_kib),
            "after_sequential": mib(after_sequential),
            "after_concurrent": mib(after_concurrent),
            "settled": mib(final["VmRSS"]),
            "peak_sampled": mib(sampler.peak()),
            "peak_kernel_vmhwm": mib(final["VmHWM"]),
        },
        "child_processes": len(children),
        "timings": {"sequential": summary(sequential), "concurrent": summary(concurrent_durations)},
        "server_warnings": [line for line in stderr.splitlines() if line.strip()][-5:],
    }
    text = json.dumps(report, indent=2)
    print(text)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    if args.max_rss_mib is not None and final["VmHWM"] / 1024 > args.max_rss_mib:
        print(
            f"peak RSS {mib(final['VmHWM'])} MiB is above {args.max_rss_mib} MiB", file=sys.stderr
        )
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
