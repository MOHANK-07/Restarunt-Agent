"""Run the Render web service locally, as render.yaml configures it, optionally within
Render Free's limits.

    bash scripts/render-build.sh                    # first, from the repository root
    backend/.venv/bin/python backend/scripts/render_local.py [--port 8400] [--limits]
                                                    [--check] [--output report.json]

- Environment: only the runtime variables of render.yaml (the toolchain and build-only
  ones are skipped, credentials are never set), plus ``PORT``. The host is 127.0.0.1
  unless ``--public`` (render.yaml's 0.0.0.0). The database goes into a fresh temporary
  folder, like Render Free's ephemeral disk, which is deleted afterwards. No ``.env``
  file is read: the start command runs with ``BARATIE_*`` settings only from here.
- Command: render.yaml's start command (``cd backend && exec .venv/bin/python -m app``).
- ``--limits``: inside a systemd user scope with ``CPUQuota=10%``, ``MemoryMax=512M`` and
  no swap, the Free instance's 0.1 CPU and 512 MB (needs systemd with delegated cpu and
  memory controllers; Linux only).
- Reports the time from start to a 200 from ``/api/ready`` (the health check), and the
  service's resident memory (VmRSS, and the kernel's peak VmHWM) from /proc.
- ``--check``: loads the pages and /api once (a session, the menu, a quote, a chat turn,
  a streamed review), prints the JSON report and stops. Otherwise it serves until Ctrl+C.
"""

import argparse
import contextlib
import http.cookiejar
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

BACKEND_DIR = Path(__file__).resolve().parent.parent
REPO_DIR = BACKEND_DIR.parent
RENDER_YAML = REPO_DIR / "render.yaml"
HOST = "127.0.0.1"
# Set for the build or the platform's toolchain, not read by the service.
BUILD_ONLY = {
    "PYTHON_VERSION",
    "NODE_VERSION",
    "NEXT_PUBLIC_BARATIE_MODE",
    "NEXT_TELEMETRY_DISABLED",
}
_KEEP_ENV = (
    "PATH",
    "HOME",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "TERM",
    "USER",
    "XDG_RUNTIME_DIR",
    "DBUS_SESSION_BUS_ADDRESS",
)
_ENTRY = re.compile(r"^\s*-\s*key:\s*(\S+)\s*\n\s*(value|sync):\s*(.+?)\s*$", re.MULTILINE)


def render_env() -> dict[str, str]:
    """render.yaml's envVars with a value (``sync: false`` credentials are left out)."""
    found: dict[str, str] = {}
    for key, kind, value in _ENTRY.findall(RENDER_YAML.read_text(encoding="utf-8")):
        if kind == "value" and key not in BUILD_ONLY:
            found[key] = value.strip().strip('"').strip("'")
    return found


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind((HOST, 0))
        return int(probe.getsockname()[1])


def status(pid: int) -> dict[str, int]:
    values: dict[str, int] = {}
    with open(f"/proc/{pid}/status", encoding="ascii") as file:
        for line in file:
            name, _, rest = line.partition(":")
            if name in ("VmRSS", "VmHWM"):
                values[name] = int(rest.split()[0])
    return values


def cpu_seconds(pid: int) -> float:
    """User and system CPU time the process has used."""
    fields = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()
    return round((int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK"), 2)


def service_pid(root_pid: int) -> int:
    """The Python process: the start command's shell execs it, systemd-run forks it."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        for pid in [root_pid, *_descendants(root_pid)]:
            with contextlib.suppress(OSError):
                if "-m\0app" in Path(f"/proc/{pid}/cmdline").read_text():
                    return pid
        time.sleep(0.05)
    raise RuntimeError("the service process did not start")


def _descendants(pid: int) -> list[int]:
    found: list[int] = []
    for task in Path(f"/proc/{pid}/task").glob("*"):
        with contextlib.suppress(OSError):
            for child in (task / "children").read_text().split():
                found += [int(child), *_descendants(int(child))]
    return found


def get(url: str, opener: urllib.request.OpenerDirector | None = None, **kwargs: Any) -> Any:
    request = urllib.request.Request(url, **kwargs)
    with (opener or urllib.request.build_opener()).open(request, timeout=120) as response:
        return response.status, response.read()


def wait_ready(base: str, process: subprocess.Popen[bytes], timeout: float) -> float:
    started = time.monotonic()
    while time.monotonic() - started < timeout:
        if process.poll() is not None:
            raise RuntimeError(f"the service exited early ({process.returncode})")
        with contextlib.suppress(OSError, urllib.error.URLError):
            if get(base + "/api/ready")[0] == 200:
                return time.monotonic() - started
        time.sleep(0.1)
    raise RuntimeError("the service was not ready in time")


class LoopbackIsSecure(http.cookiejar.DefaultCookiePolicy):
    """Sends the service's Secure session cookie to 127.0.0.1 over plain HTTP, as browsers
    do for loopback addresses (production marks the cookie Secure for HTTPS on Render)."""

    def return_ok_secure(self, cookie: http.cookiejar.Cookie, request: Any) -> bool:
        return (
            True
            if urllib.request.urlparse(request.full_url).hostname == HOST
            else (super().return_ok_secure(cookie, request))
        )


def check(base: str) -> dict[str, Any]:
    opener = urllib.request.build_opener(
        urllib.request.HTTPCookieProcessor(http.cookiejar.CookieJar(LoopbackIsSecure()))
    )
    timings: dict[str, float] = {}

    def timed(
        name: str, path: str, body: Any = None, method: str = "GET", *, sse: bool = False
    ) -> Any:
        data = None if body is None else json.dumps(body).encode()
        headers = {"Content-Type": "application/json"} if data is not None else {}
        if sse:
            headers["Accept"] = "text/event-stream"
        started = time.monotonic()
        code, raw = get(base + path, opener, data=data, headers=headers, method=method)
        timings[name] = round(time.monotonic() - started, 3)
        if code not in (200, 201):
            raise RuntimeError(f"{method} {path} answered {code}")
        return raw

    timed("first_page", "/")
    for page in ("/menu", "/assistant", "/experience", "/menu.txt"):
        timed(page, page)
    timed("session", "/api/sessions", {"tableId": "T3", "guestCount": 2}, "POST")
    menu = json.loads(timed("menu", "/api/menu"))
    # Filter coffee is on every service's menu, so the check works at any hour.
    dish = next(item["id"] for item in menu["items"] if item["id"] == "filter-coffee")
    items = [{"foodId": dish, "quantity": 1}]
    timed("quote", "/api/cart/quote", {"items": items}, "POST")
    message = {"requestKey": "render-local-check-0001", "message": "Do you allow pets?"}
    timed("chat", "/api/assistant/message", message, "POST")
    review = {"requestKey": "render-local-review-0001", "items": items}
    stream = timed("review_stream", "/api/orders/review", review, "POST", sse=True).decode()
    if "event: result" not in stream:
        raise RuntimeError("the review stream ended without a result")
    return timings


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--port", type=int, default=None)
    parser.add_argument("--public", action="store_true", help="bind 0.0.0.0 as on Render")
    parser.add_argument("--limits", action="store_true", help="0.1 CPU and 512 MB, no swap")
    parser.add_argument("--check", action="store_true", help="one smoke visit, then stop")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()

    def stop(signum: int, _frame: Any) -> None:
        raise KeyboardInterrupt(signum)

    # Ctrl+C, or SIGTERM from a supervisor (a background job ignores SIGINT): both stop
    # the service and remove its temporary disk.
    signal.signal(signal.SIGINT, stop)
    signal.signal(signal.SIGTERM, stop)

    if not (BACKEND_DIR / ".venv" / "bin" / "python").exists() or not (REPO_DIR / "out").is_dir():
        print("Run bash scripts/render-build.sh first (backend/.venv and out/).", file=sys.stderr)
        return 2
    port = args.port or free_port()
    data = Path(tempfile.mkdtemp(prefix="baratie-render-disk-")).resolve()
    env = {name: os.environ[name] for name in _KEEP_ENV if name in os.environ}
    env.update(render_env())
    env.update(
        {
            "PORT": str(port),
            "BARATIE_HOST": "0.0.0.0" if args.public else HOST,
            "BARATIE_DATABASE_PATH": str(data / "baratie.sqlite3"),
        }
    )
    command = ["bash", "-c", "cd backend && exec .venv/bin/python -m app"]
    if args.limits:
        command = [
            "systemd-run", "--user", "--scope", "--quiet",
            "-p", "CPUQuota=10%", "-p", "MemoryMax=512M", "-p", "MemorySwapMax=0",
            *command,
        ]  # fmt: skip
    process = subprocess.Popen(command, cwd=REPO_DIR, env=env, start_new_session=True)
    base = f"http://{HOST}:{port}"
    report: dict[str, Any] = {"url": base, "limits": args.limits, "host": env["BARATIE_HOST"]}
    try:
        pid = service_pid(process.pid)
        report["ready_seconds"] = round(wait_ready(base, process, 600), 2)
        report["cpu_seconds_to_ready"] = cpu_seconds(pid)
        report["rss_mib_ready"] = round(status(pid)["VmRSS"] / 1024, 1)
        if args.check:
            report["check_seconds"] = check(base)
            final = status(pid)
            report["rss_mib_after_check"] = round(final["VmRSS"] / 1024, 1)
            report["rss_mib_peak_vmhwm"] = round(final["VmHWM"] / 1024, 1)
            report["cpu_seconds_after_check"] = cpu_seconds(pid)
        else:
            print(f"Serving {base} (Ctrl+C or SIGTERM stops it)", file=sys.stderr)
            with contextlib.suppress(KeyboardInterrupt):
                process.wait()
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGTERM)
            try:
                process.wait(timeout=30)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                process.wait()
        shutil.rmtree(data, ignore_errors=True)
    text = json.dumps(report, indent=2)
    print(text)
    if args.output:
        args.output.write_text(text + "\n", encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main())
