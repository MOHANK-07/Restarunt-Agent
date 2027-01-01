#!/usr/bin/env node
/**
 * The whole app on this machine with one command, from a fresh clone: `npm run local`.
 *
 *   npm run local                      # http://127.0.0.1:8000
 *   npm run local -- --port 8400       # another port
 *   npm run local -- --rebuild         # rebuild the static app even if it is current
 *   npm run local -- --reinstall       # run npm ci even if node_modules is current
 *
 * 1. Checks Node.js (20.9+) and uv, and refuses root .env files: `next build` would load
 *    them into the browser build. Only their names are checked; no .env file is read.
 * 2. `npm ci` from package-lock.json, skipped while node_modules matches the lock file.
 * 3. `uv sync --locked --python 3.12` in backend/: the locked backend environment on a
 *    uv-managed Python 3.12 (uv installs it if missing; the system Python is not used
 *    and pip is never run).
 * 4. `npm run build:static` in live mode into out/, skipped while the app's sources are
 *    unchanged since the last build. The build gets a minimal environment, so no
 *    backend setting or key can reach the browser bundle.
 * 5. One FastAPI worker (`python -m app` in backend/) on 127.0.0.1, serving out/ and /api
 *    on the same origin. It reads backend/.env, the one file for local settings; this
 *    script only sets PORT, BARATIE_HOST=127.0.0.1 and BARATIE_FRONTEND_DIR=../out.
 *    The SQLite database (backend/data/baratie.sqlite3 by default) is created and
 *    seeded when missing and kept across restarts.
 *
 * Ctrl+C (or SIGTERM) stops the server. Exit codes: 0 stopped, 1 a step failed, 2 usage
 * or prerequisites.
 */
import { spawn, spawnSync } from "node:child_process";
import { createHash } from "node:crypto";
import { existsSync, readdirSync, readFileSync, statSync, writeFileSync } from "node:fs";
import { createServer } from "node:net";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const BACKEND = join(ROOT, "backend");
const OUT = join(ROOT, "out");
const HOST = "127.0.0.1";
const INSTALL_MARKER = join(ROOT, "node_modules", ".baratie-local-install");
// A dot file: app/frontend.py never serves dot files.
const BUILD_MARKER = join(OUT, ".baratie-local-build");
// What the static app is built from (directories are walked).
const BUILD_INPUTS = ["src", "public", "next.config.ts", "package.json", "package-lock.json", "tsconfig.json", "postcss.config.mjs"];
// Root files `next build` loads in production (names only; never opened).
const ROOT_ENV_FILES = [".env", ".env.local", ".env.production", ".env.production.local"];
// Variables passed to the frontend build; nothing else from the shell reaches it.
const BUILD_ENV_KEEP = ["PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TERM", "USER", "SHELL", "npm_config_cache"];

function log(message) {
  process.stdout.write(`[local] ${message}\n`);
}

function fail(message, code = 1) {
  process.stderr.write(`[local] ${message}\n`);
  process.exit(code);
}

function parseArgs(argv) {
  const options = { port: 8000, rebuild: false, reinstall: false };
  for (let i = 0; i < argv.length; i++) {
    const arg = argv[i];
    if (arg === "--rebuild") options.rebuild = true;
    else if (arg === "--reinstall") options.reinstall = true;
    else if (arg === "--port" || arg.startsWith("--port=")) {
      const value = arg.includes("=") ? arg.split("=")[1] : argv[++i];
      const port = Number(value);
      if (!Number.isInteger(port) || port < 1024 || port > 65535) fail("--port must be a number from 1024 to 65535", 2);
      options.port = port;
    } else if (arg === "--help" || arg === "-h") {
      process.stdout.write(readFileSync(fileURLToPath(import.meta.url), "utf8").split("*/")[0] + "*/\n");
      process.exit(0);
    } else fail(`unknown option ${arg} (see --help)`, 2);
  }
  return options;
}

function run(command, args, { cwd = ROOT, env = process.env } = {}) {
  return new Promise((resolveRun, reject) => {
    const child = spawn(command, args, { cwd, env, stdio: "inherit" });
    child.once("error", reject);
    child.once("exit", (code, signal) => resolveRun(code ?? (signal ? 1 : 0)));
  });
}

function sha256(...parts) {
  const hash = createHash("sha256");
  for (const part of parts) hash.update(part);
  return hash.digest("hex");
}

function* files(path) {
  if (!existsSync(path)) return;
  if (statSync(path).isFile()) {
    yield path;
    return;
  }
  for (const entry of readdirSync(path, { withFileTypes: true }).sort((a, b) => a.name.localeCompare(b.name))) {
    if (entry.name.startsWith(".")) continue;
    const child = join(path, entry.name);
    if (entry.isDirectory()) yield* files(child);
    else if (entry.isFile()) yield child;
  }
}

function buildFingerprint() {
  const hash = createHash("sha256");
  hash.update("mode=live;static=1\n");
  for (const input of BUILD_INPUTS) {
    for (const path of files(join(ROOT, input))) {
      hash.update(relative(ROOT, path));
      hash.update("\0");
      hash.update(readFileSync(path));
      hash.update("\0");
    }
  }
  return hash.digest("hex");
}

function portIsFree(port) {
  return new Promise((resolveFree) => {
    const server = createServer();
    server.once("error", () => resolveFree(false));
    server.listen(port, HOST, () => server.close(() => resolveFree(true)));
  });
}

function checkPrerequisites() {
  const [major, minor] = process.versions.node.split(".").map(Number);
  if (major < 20 || (major === 20 && minor < 9)) fail(`Node.js 20.9 or newer is needed (found ${process.versions.node})`, 2);
  const uv = spawnSync("uv", ["--version"], { encoding: "utf8" });
  if (uv.error || uv.status !== 0) fail("uv is needed: https://docs.astral.sh/uv/getting-started/installation/", 2);
  log(`node ${process.versions.node}, ${uv.stdout.trim()}`);
  const found = ROOT_ENV_FILES.filter((name) => existsSync(join(ROOT, name)));
  if (found.length > 0) {
    fail(
      `refusing to build: ${found.join(", ")} in the repository root would be loaded by next build. ` +
        "Local settings belong in backend/.env; move the root file aside (its contents are not read).",
      2,
    );
  }
}

async function installFrontend(reinstall) {
  const lock = sha256(readFileSync(join(ROOT, "package-lock.json")));
  const current = existsSync(INSTALL_MARKER) && readFileSync(INSTALL_MARKER, "utf8").trim() === lock;
  if (current && !reinstall) {
    log("node_modules matches package-lock.json; skipping npm ci");
    return;
  }
  log("npm ci (locked frontend dependencies)");
  if ((await run("npm", ["ci", "--no-audit", "--no-fund"])) !== 0) fail("npm ci failed");
  writeFileSync(INSTALL_MARKER, `${lock}\n`);
}

async function syncBackend() {
  log("uv sync --locked --python 3.12 (backend environment from backend/uv.lock)");
  if ((await run("uv", ["sync", "--locked", "--python", "3.12"], { cwd: BACKEND })) !== 0) {
    fail("uv sync failed. It needs Python 3.12, which uv installs itself (uv python install 3.12).");
  }
}

async function buildFrontend(rebuild) {
  const fingerprint = buildFingerprint();
  const current =
    existsSync(join(OUT, "index.html")) && existsSync(BUILD_MARKER) && readFileSync(BUILD_MARKER, "utf8").trim() === fingerprint;
  if (current && !rebuild) {
    log("out/ is current; skipping the static build (use --rebuild to force it)");
    return;
  }
  log("npm run build:static (live app, static export into out/)");
  const env = {};
  for (const name of BUILD_ENV_KEEP) if (process.env[name] !== undefined) env[name] = process.env[name];
  Object.assign(env, { NEXT_TELEMETRY_DISABLED: "1", NEXT_PUBLIC_BARATIE_MODE: "live" });
  // `next build` may rewrite these; keep whatever the checkout had.
  const kept = ["next-env.d.ts", "tsconfig.json"]
    .map((name) => join(ROOT, name))
    .filter((path) => existsSync(path))
    .map((path) => [path, readFileSync(path, "utf8")]);
  const built = await run("npm", ["run", "build:static"], { env });
  for (const [path, text] of kept) if (readFileSync(path, "utf8") !== text) writeFileSync(path, text);
  if (built !== 0 || !existsSync(join(OUT, "index.html"))) fail("the static build failed");
  writeFileSync(BUILD_MARKER, `${fingerprint}\n`);
}

async function serve(port) {
  if (!(await portIsFree(port))) fail(`port ${port} on ${HOST} is in use (is the app already running?). Use --port.`, 2);
  const python = join(BACKEND, ".venv", "bin", "python");
  // backend/.env and the shell supply every other setting; these three make it this service.
  const env = { ...process.env, PORT: String(port), BARATIE_HOST: HOST, BARATIE_FRONTEND_DIR: "../out" };
  log(`starting one FastAPI worker: http://${HOST}:${port} (Ctrl+C stops it)`);
  log(existsSync(join(BACKEND, ".env")) ? "settings: backend/.env, then the defaults" : "settings: the defaults (no backend/.env)");
  // Its own process group: Ctrl+C reaches npm and this script, which forward one signal,
  // so Uvicorn gets exactly one and shuts down gracefully (a second would force it).
  const server = spawn(python, ["-m", "app"], { cwd: BACKEND, env, stdio: "inherit", detached: true });
  let stopping = false;
  const stop = (signal) => {
    if (stopping || server.exitCode !== null || server.signalCode !== null) return;
    stopping = true;
    server.kill(signal);
  };
  process.on("SIGINT", () => stop("SIGINT"));
  process.on("SIGTERM", () => stop("SIGTERM"));
  process.on("SIGHUP", () => stop("SIGTERM"));
  const [code, signal] = await new Promise((resolveExit) => server.once("exit", (c, s) => resolveExit([c, s])));
  if (signal || code === 0) {
    log("server stopped");
    return 0;
  }
  return code ?? 1;
}

const options = parseArgs(process.argv.slice(2));
checkPrerequisites();
await installFrontend(options.reinstall);
await syncBackend();
await buildFrontend(options.rebuild);
process.exit(await serve(options.port));
