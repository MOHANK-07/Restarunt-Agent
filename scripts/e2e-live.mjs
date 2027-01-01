#!/usr/bin/env node
/**
 * Live browser journeys against the real backend: `npm run test:e2e:live [-- playwright args]`.
 *
 * 1. Picks two free loopback ports (or E2E_LIVE_API_PORT / E2E_LIVE_PORT, which must be free).
 * 2. Starts one isolated FastAPI backend (backend/scripts/e2e_server.py): a fresh
 *    temporary database, no backend/.env, no provider keys, tracing, live AI or live
 *    weather, no outbound network.
 * 3. Builds the app once in live mode into .next-e2e-live (never the developer's .next;
 *    E2E_LIVE_DIST_DIR=.next-e2e-<name> picks another, for example to leave a preview
 *    served from .next-e2e-live untouched) with the /api proxy pointing at that
 *    backend, then serves it with `next start`.
 * 4. Runs Playwright (playwright.live.config.ts: one worker, installed Chrome). It is
 *    told the backend's own URL (E2E_LIVE_API_URL) for the test-only service clock
 *    (`/__e2e/service-clock`, never proxied), so journeys never depend on the time of day.
 * 5. Always stops both servers and deletes the temporary directory, also on failure
 *    or Ctrl+C.
 *
 * Env: E2E_LIVE_PYTHON (default backend/.venv/bin/python), E2E_LIVE_API_PORT, E2E_LIVE_PORT,
 * E2E_LIVE_DIST_DIR (default .next-e2e-live).
 *
 * Static export (the single Render service): E2E_LIVE_FRONTEND_DIR=<path to out/> skips
 * steps 3's build and `next start`. The backend serves that finished export
 * (`npm run build:static`) on its own origin beside /api, and the journeys run against
 * the backend's URL. Nothing is built here, so the developer's .next is never touched.
 */
import { spawn } from "node:child_process";
import { existsSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { tmpdir } from "node:os";
import { dirname, join, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const DIST_DIR = process.env.E2E_LIVE_DIST_DIR?.trim() || ".next-e2e-live";
if (!/^\.next-e2e-[a-z0-9]+(-[a-z0-9]+)*$/.test(DIST_DIR)) {
  throw new Error('E2E_LIVE_DIST_DIR must be ".next-e2e-<name>", such as ".next-e2e-hours" (never the developer\'s .next).');
}
const HOST = "127.0.0.1";
const FRONTEND_DIR = process.env.E2E_LIVE_FRONTEND_DIR?.trim() ? resolve(process.env.E2E_LIVE_FRONTEND_DIR.trim()) : null;
if (FRONTEND_DIR && !existsSync(join(FRONTEND_DIR, "index.html"))) {
  throw new Error("E2E_LIVE_FRONTEND_DIR must be a finished static export (npm run build:static writes out/).");
}
const children = [];
let foreground = null;
let tempRoot = null;
let cleaning = null;
// `next build` points next-env.d.ts and tsconfig.json at its build directory; the developer's
// .next stays the reference, so both are restored as they were.
const RESTORED = ["next-env.d.ts", "tsconfig.json"].map((name) => join(ROOT, name));
const before = new Map(RESTORED.filter((path) => existsSync(path)).map((path) => [path, readFileSync(path, "utf8")]));

function restoreNextEnv() {
  for (const [path, text] of before) {
    if (!existsSync(path) || readFileSync(path, "utf8") !== text) writeFileSync(path, text);
  }
}

function log(message) {
  process.stdout.write(`[e2e-live] ${message}\n`);
}

function freePort() {
  return new Promise((resolvePort, reject) => {
    const server = createServer();
    server.unref();
    server.on("error", reject);
    server.listen(0, HOST, () => {
      const { port } = server.address();
      server.close(() => resolvePort(port));
    });
  });
}

function portIsFree(port) {
  return new Promise((resolveFree) => {
    const server = createServer();
    server.once("error", () => resolveFree(false));
    server.listen(port, HOST, () => server.close(() => resolveFree(true)));
  });
}

async function choosePort(variable) {
  const wanted = process.env[variable];
  if (!wanted) return freePort();
  const port = Number(wanted);
  if (!Number.isInteger(port) || port < 1 || port > 65535) throw new Error(`${variable} must be a port number`);
  if (!(await portIsFree(port))) throw new Error(`${variable}=${port} is already in use`);
  return port;
}

/** A minimal environment: no provider keys or app settings leak in from the shell. */
function baseEnv(extra) {
  const keep = ["PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TERM", "USER", "SHELL", "DISPLAY", "XDG_RUNTIME_DIR"];
  const env = {};
  for (const name of keep) if (process.env[name] !== undefined) env[name] = process.env[name];
  return { ...env, ...extra };
}

function start(name, command, args, env, cwd = ROOT) {
  // Its own process group, so stopping it also stops anything it started.
  const child = spawn(command, args, { cwd, env, stdio: ["ignore", "pipe", "pipe"], detached: true });
  const prefix = (chunk) =>
    chunk
      .toString()
      .split("\n")
      .filter(Boolean)
      .map((line) => `[${name}] ${line}\n`)
      .join("");
  child.stdout.on("data", (chunk) => process.stdout.write(prefix(chunk)));
  child.stderr.on("data", (chunk) => process.stderr.write(prefix(chunk)));
  child.exited = new Promise((resolveExit) => child.once("exit", (code, signal) => resolveExit({ code, signal })));
  children.push({ name, child });
  return child;
}

async function waitFor(url, child, name, timeoutMs) {
  const deadline = Date.now() + timeoutMs;
  let exited = null;
  child.exited.then((result) => (exited = result));
  while (Date.now() < deadline) {
    if (exited) throw new Error(`${name} exited before it was ready (${JSON.stringify(exited)})`);
    try {
      const response = await fetch(url, { signal: AbortSignal.timeout(2000) });
      if (response.ok) return;
    } catch {
      // not up yet
    }
    await new Promise((resolveWait) => setTimeout(resolveWait, 250));
  }
  throw new Error(`${name} was not ready at ${url} within ${timeoutMs / 1000} s`);
}

/** Runs a step in the foreground (build, Playwright); resolves with its exit status. */
function run(command, args, env) {
  return new Promise((resolveRun, reject) => {
    const child = spawn(command, args, { cwd: ROOT, env, stdio: "inherit" });
    foreground = child;
    child.once("error", reject);
    child.once("exit", (code, signal) => {
      foreground = null;
      resolveRun(code ?? (signal ? 1 : 0));
    });
  });
}

async function stopAll() {
  for (const { name, child } of children.reverse()) {
    if (child.exitCode !== null || child.signalCode !== null) continue;
    try {
      process.kill(-child.pid, "SIGTERM");
    } catch {
      continue;
    }
    const stopped = await Promise.race([child.exited.then(() => true), new Promise((r) => setTimeout(() => r(false), 8000))]);
    if (!stopped) {
      log(`${name} did not stop; killing it`);
      try {
        process.kill(-child.pid, "SIGKILL");
      } catch {
        // already gone
      }
    }
  }
}

/** Stops everything and removes the temporary data. Every caller waits for the same run. */
function cleanup() {
  cleaning ??= (async () => {
    if (foreground && foreground.exitCode === null) foreground.kill("SIGTERM");
    await stopAll();
    restoreNextEnv();
    if (tempRoot) {
      rmSync(tempRoot, { recursive: true, force: true });
      log(`removed ${tempRoot}`);
    }
  })();
  return cleaning;
}

for (const signal of ["SIGINT", "SIGTERM", "SIGHUP"]) {
  process.on(signal, () => {
    log(`received ${signal}, cleaning up`);
    void cleanup().then(() => process.exit(130));
  });
}

async function main() {
  const python = process.env.E2E_LIVE_PYTHON ?? join(ROOT, "backend", ".venv", "bin", "python");
  if (!existsSync(python)) throw new Error(`No Python at ${python}. Run \`cd backend && uv sync\` first, or set E2E_LIVE_PYTHON.`);
  const apiPort = await choosePort("E2E_LIVE_API_PORT");
  const webPort = FRONTEND_DIR ? apiPort : await choosePort("E2E_LIVE_PORT");
  if (!FRONTEND_DIR && apiPort === webPort) throw new Error("The backend and app ports must differ");
  tempRoot = mkdtempSync(join(tmpdir(), "baratie-e2e-live-"));
  log(
    FRONTEND_DIR
      ? `one service on ${HOST}:${apiPort}: the backend serves the static export ${FRONTEND_DIR}; temporary data in ${tempRoot}`
      : `backend on ${HOST}:${apiPort}, app on ${HOST}:${webPort} (build in ${DIST_DIR}), temporary data in ${tempRoot}`,
  );

  const backend = start(
    "backend",
    python,
    ["scripts/e2e_server.py", "--port", String(apiPort), "--root", tempRoot, ...(FRONTEND_DIR ? ["--frontend-dir", FRONTEND_DIR] : [])],
    baseEnv({ PYTHONDONTWRITEBYTECODE: "1" }),
    join(ROOT, "backend"),
  );
  await waitFor(`http://${HOST}:${apiPort}/api/ready`, backend, "backend", 60_000);
  log("backend ready");
  if (FRONTEND_DIR) {
    await waitFor(`http://${HOST}:${apiPort}/`, backend, "the static app", 15_000);
    log("static app ready; running the live journeys");
    return await runPlaywright(apiPort, apiPort);
  }

  // Explicit values win over any .env file Next would load.
  const nextEnv = baseEnv({
    NODE_ENV: "production",
    NEXT_TELEMETRY_DISABLED: "1",
    NEXT_PUBLIC_BARATIE_MODE: "live",
    BARATIE_API_ORIGIN: `http://${HOST}:${apiPort}`,
    BARATIE_DIST_DIR: DIST_DIR,
  });
  const nextBin = join(ROOT, "node_modules", ".bin", "next");
  log("building the app in live mode (one build)");
  const built = await run(nextBin, ["build"], nextEnv);
  restoreNextEnv();
  if (built !== 0) throw new Error("next build failed");

  const web = start("app", nextBin, ["start", "--hostname", HOST, "--port", String(webPort)], nextEnv);
  await waitFor(`http://${HOST}:${webPort}/`, web, "app", 60_000);
  await waitFor(`http://${HOST}:${webPort}/api/health`, web, "the app's /api proxy", 15_000);
  log("app ready; running the live journeys");
  return await runPlaywright(webPort, apiPort);
}

function runPlaywright(webPort, apiPort) {
  const playwright = join(ROOT, "node_modules", ".bin", "playwright");
  return run(playwright, ["test", "--config", "playwright.live.config.ts", ...process.argv.slice(2)], {
    ...process.env,
    E2E_LIVE_BASE_URL: `http://${HOST}:${webPort}`,
    E2E_LIVE_API_URL: `http://${HOST}:${apiPort}`,
    ...(FRONTEND_DIR ? { E2E_LIVE_STATIC: "1" } : {}),
  });
}

let status = 1;
try {
  status = await main();
} catch (error) {
  process.stderr.write(`[e2e-live] ${error instanceof Error ? error.message : String(error)}\n`);
  status = 1;
} finally {
  await cleanup();
}
process.exit(status);
