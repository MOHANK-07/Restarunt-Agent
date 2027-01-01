#!/usr/bin/env node
/**
 * Production browser assets hold no server credentials: `npm run scan:bundle`.
 *
 * 1. Refuses to run when a root .env file that `next build` would load exists
 *    (.env, .env.local, .env.production, .env.production.local). Only their names are
 *    checked; no file is opened. backend/.env is never touched.
 * 2. Builds the app once in live mode into .next-bundle-scan (never the developer's
 *    .next) with a minimal environment plus fake canary values for every provider and
 *    tracing credential (and the server-only /api proxy origin). No real secret is in
 *    the build's environment.
 * 3. Scans everything a browser can download: <distDir>/static/**, the prerendered
 *    pages and RSC payloads under <distDir>/server/app and public/**. Fails on any
 *    canary or credential-shaped string; reports only the file and the pattern name,
 *    never the matched text.
 * 4. Controls: the scan must find the app's own client text (it read real client
 *    code); a canary in NEXT_PUBLIC_MOCK_KITCHEN_SCENARIO, which the client code reads
 *    and Next inlines, must be found (the scan detects an inlined value); and the
 *    proxy-origin canary must reach the server's routes manifest (the canary
 *    environment really reached the build).
 * 5. Always restores next-env.d.ts and tsconfig.json and deletes the build directory (--keep keeps it).
 *
 * --static: the static export instead (`npm run build:static`, the single Render service).
 * It builds in .next and writes out/, so it refuses to run where either exists (run it in a
 * clean checkout, such as the Render build's). It scans every file of out/, which is what
 * the backend serves, and there is no proxy origin to check: the control is that the
 * build really was an export.
 *
 * Exit 0: clean. 1: a leak or a failed control. 2: refused to run or the build failed.
 */
import { spawn } from "node:child_process";
import { randomBytes } from "node:crypto";
import { existsSync, readdirSync, readFileSync, rmSync, statSync, writeFileSync } from "node:fs";
import { dirname, join, relative, resolve } from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = resolve(dirname(fileURLToPath(import.meta.url)), "..");
const KEEP = process.argv.includes("--keep");
const STATIC = process.argv.includes("--static");
const DIST_DIR = STATIC ? ".next" : ".next-bundle-scan";
const DIST = join(ROOT, DIST_DIR);
const OUT = join(ROOT, "out");
// `next build` points next-env.d.ts and tsconfig.json at its build directory; keep the developer's.
const RESTORED = ["next-env.d.ts", "tsconfig.json"].map((name) => join(ROOT, name));
const before = new Map(RESTORED.filter((path) => existsSync(path)).map((path) => [path, readFileSync(path, "utf8")]));

/** Server-side credentials and settings that must never reach the browser. */
const SECRET_VARIABLES = [
  "CEREBRAS_API_KEY",
  "GEMINI_API_KEY",
  "GOOGLE_API_KEY",
  "OPENAI_API_KEY",
  "LANGSMITH_API_KEY",
  "LANGCHAIN_API_KEY",
  "LANGSMITH_ENDPOINT",
];
/** Credential shapes, in case a real value ever reached the build some other way. */
const CREDENTIAL_PATTERNS = {
  google_api_key: /AIza[0-9A-Za-z_-]{35}/,
  cerebras_api_key: /\bcsk-[0-9a-z]{32,}/,
  langsmith_api_key: /\blsv2_(?:pt|sk)_[0-9a-f]{32}/,
  openai_style_key: /\bsk-(?:proj-)?[A-Za-z0-9_-]{32,}/,
  private_key_block: /-----BEGIN [A-Z ]*PRIVATE KEY-----/,
  bearer_header: /Bearer [A-Za-z0-9._-]{24,}/,
};
/** Client code always contains these; finding them proves the scan read the bundle. */
const CLIENT_CONTROLS = ["Message Aaru", "Conversation with Aaru"];

function log(message) {
  process.stdout.write(`[scan-bundle] ${message}\n`);
}

function restoreBuildFiles() {
  for (const [path, text] of before) {
    if (!existsSync(path) || readFileSync(path, "utf8") !== text) writeFileSync(path, text);
  }
}

function* files(directory) {
  if (!existsSync(directory)) return;
  for (const entry of readdirSync(directory, { withFileTypes: true })) {
    const path = join(directory, entry.name);
    if (entry.isDirectory()) yield* files(path);
    else if (entry.isFile()) yield path;
  }
}

/** Files a browser can download from the production server. */
function browserAssets() {
  if (STATIC) return [...files(OUT)];
  const found = [...files(join(DIST, "static")), ...files(join(ROOT, "public"))];
  for (const path of files(join(DIST, "server", "app"))) {
    if (/\.(html|rsc|body|txt)$/.test(path)) found.push(path);
  }
  return found;
}

function run(command, args, env) {
  return new Promise((resolveRun, reject) => {
    const child = spawn(command, args, { cwd: ROOT, env, stdio: "inherit" });
    child.once("error", reject);
    child.once("exit", (code, signal) => resolveRun(code ?? (signal ? 1 : 0)));
  });
}

async function main() {
  const loaded = [".env", ".env.local", ".env.production", ".env.production.local"].filter((name) => existsSync(join(ROOT, name)));
  if (loaded.length > 0) {
    log(`refusing to build: ${loaded.join(", ")} would be loaded by next build. Move it aside first (its contents are not read).`);
    return 2;
  }
  if (STATIC && (existsSync(DIST) || existsSync(OUT))) {
    log("refusing to build: --static builds in .next and writes out/, and one of them exists here. Run it in a clean checkout.");
    return 2;
  }

  const canaries = Object.fromEntries(SECRET_VARIABLES.map((name) => [name, `BARATIE_CANARY_${name}_${randomBytes(12).toString("hex")}`]));
  canaries.LANGSMITH_ENDPOINT = `https://baratie-canary-${randomBytes(8).toString("hex")}.invalid`;
  const originCanary = `http://baratie-canary-${randomBytes(8).toString("hex")}.invalid:8000`;
  // Public by design: inlined into the client, so the scan must find it.
  const inlinedCanary = `baratie-public-canary-${randomBytes(8).toString("hex")}`;

  const keep = ["PATH", "HOME", "LANG", "LC_ALL", "TMPDIR", "TERM", "USER", "SHELL"];
  const env = {};
  for (const name of keep) if (process.env[name] !== undefined) env[name] = process.env[name];
  Object.assign(env, canaries, {
    NODE_ENV: "production",
    NEXT_TELEMETRY_DISABLED: "1",
    NEXT_PUBLIC_BARATIE_MODE: "live",
    BARATIE_API_ORIGIN: originCanary,
    NEXT_PUBLIC_MOCK_KITCHEN_SCENARIO: inlinedCanary,
    ...(STATIC ? { BARATIE_STATIC_EXPORT: "1" } : { BARATIE_API_ORIGIN: originCanary, BARATIE_DIST_DIR: DIST_DIR }),
  });
  if (STATIC) delete env.BARATIE_API_ORIGIN;

  log(`building the live app ${STATIC ? "as a static export into out/" : `into ${DIST_DIR}`} with fake canary credentials`);
  const built = await run(join(ROOT, "node_modules", ".bin", "next"), ["build"], env);
  restoreBuildFiles();
  if (built !== 0) {
    log("next build failed");
    return 2;
  }

  const needles = [...Object.entries(canaries), ["BARATIE_API_ORIGIN", originCanary]];
  const leaks = [];
  const controls = new Set();
  let inlinedFound = false;
  let bytes = 0;
  const assets = browserAssets();
  for (const path of assets) {
    const text = readFileSync(path, "latin1");
    bytes += statSync(path).size;
    const where = relative(ROOT, path);
    for (const [name, value] of needles) if (text.includes(value)) leaks.push(`${where}: canary of ${name}`);
    for (const [name, pattern] of Object.entries(CREDENTIAL_PATTERNS)) if (pattern.test(text)) leaks.push(`${where}: ${name}-shaped string`);
    for (const control of CLIENT_CONTROLS) if (text.includes(control)) controls.add(control);
    if (text.includes(inlinedCanary)) inlinedFound = true;
  }

  const manifest = join(DIST, "routes-manifest.json");
  const originReachedBuild = STATIC
    ? existsSync(join(DIST, "export-detail.json")) && existsSync(join(OUT, "index.html"))
    : existsSync(manifest) && readFileSync(manifest, "utf8").includes(originCanary);
  const scripts = assets.filter((path) => path.endsWith(".js")).length;
  log(`scanned ${assets.length} browser files (${scripts} scripts, ${(bytes / 1024 / 1024).toFixed(1)} MiB)`);
  log(`canary variables: ${needles.map(([name]) => name).join(", ")}`);

  let status = 0;
  if (leaks.length > 0) {
    for (const leak of leaks) log(`LEAK ${leak}`);
    status = 1;
  } else {
    log("no canary or credential-shaped string in any browser file");
  }
  for (const control of CLIENT_CONTROLS) {
    if (!controls.has(control)) {
      log(`CONTROL FAILED: client text "${control}" not found, so the scan did not read the client code`);
      status = 1;
    }
  }
  if (!inlinedFound) {
    log("CONTROL FAILED: the inlined NEXT_PUBLIC_ canary was not found, so the scan would miss an inlined value");
    status = 1;
  } else {
    log("control: the inlined NEXT_PUBLIC_ canary was found in the browser files, as expected");
  }
  if (STATIC) {
    if (!originReachedBuild) {
      log("CONTROL FAILED: the build was not a static export (no export-detail.json or out/index.html)");
      status = 1;
    } else {
      log("control: the build was a static export, and every file of out/ was scanned");
    }
  } else if (!originReachedBuild) {
    log("CONTROL FAILED: the proxy-origin canary is not in the server's routes manifest, so the canary environment did not reach the build");
    status = 1;
  } else {
    log("control: the server-only proxy origin canary reached the server build and no browser file");
  }
  return status;
}

let status = 2;
try {
  status = await main();
} catch (error) {
  log(error instanceof Error ? error.message : String(error));
  status = 2;
} finally {
  restoreBuildFiles();
  if (!KEEP && status !== 2) {
    rmSync(DIST, { recursive: true, force: true });
    if (STATIC) rmSync(OUT, { recursive: true, force: true });
  } else if (!KEEP && !STATIC) rmSync(DIST, { recursive: true, force: true });
}
process.exit(status);
