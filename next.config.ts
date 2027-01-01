import type { NextConfig } from "next";

/**
 * Optional local proxy to the FastAPI backend. With BARATIE_API_ORIGIN set
 * (for example http://127.0.0.1:8000), `next dev` and `next start` forward
 * /api/* there, so the browser stays same-origin and the HttpOnly session
 * cookie (Path=/api) works without CORS. Unset, nothing is proxied and the
 * build needs no backend. It is read on the server only (never NEXT_PUBLIC_).
 *
 * A static export (`output: "export"`) cannot rewrite; there the host serves
 * /api/* from the backend on the same origin instead.
 */
function apiProxyOrigin(): string | null {
  const raw = process.env.BARATIE_API_ORIGIN?.trim();
  if (!raw) return null;
  let url: URL | null = null;
  try {
    url = new URL(raw);
  } catch {
    url = null;
  }
  if (
    url === null ||
    (url.protocol !== "http:" && url.protocol !== "https:") ||
    url.pathname !== "/" ||
    url.search ||
    url.hash ||
    url.username ||
    url.password
  ) {
    throw new Error("BARATIE_API_ORIGIN must be an http(s) origin without a path, such as http://127.0.0.1:8000.");
  }
  return url.origin;
}

const apiOrigin = apiProxyOrigin();

// The live browser journeys (scripts/e2e-live.mjs) build into their own directory, so
// they never replace the developer's .next build. Only .next or .next-<name> is allowed.
const distDir = process.env.BARATIE_DIST_DIR?.trim() || undefined;
if (distDir !== undefined && !/^\.next(-[a-z0-9]+)*$/.test(distDir)) {
  throw new Error('BARATIE_DIST_DIR must be ".next" or ".next-<name>", such as ".next-e2e-live".');
}

// Opt-in static export (BARATIE_STATIC_EXPORT=1, `npm run build:static`): plain HTML, JS
// and assets in out/, which the FastAPI backend serves on the same origin as /api (the
// single Render web service). Next's docs list Cache Components, Partial Prefetching,
// rewrites and the default image optimizer as unsupported with `output: "export"`, so
// this build turns them off: routes unmount on navigation instead of staying hidden in
// <Activity> (the dining store, which keeps the visit, is in sessionStorage either way),
// and food photos are served as they are. Without the flag nothing changes.
const staticExport = process.env.BARATIE_STATIC_EXPORT?.trim() === "1";
if (staticExport && apiOrigin) {
  throw new Error("BARATIE_STATIC_EXPORT cannot use BARATIE_API_ORIGIN: an export has no /api proxy; serve it from the backend.");
}
if (staticExport && distDir !== undefined) {
  throw new Error("BARATIE_STATIC_EXPORT writes out/ and builds in .next; leave BARATIE_DIST_DIR unset.");
}

// src/config/appMode.ts reads this in the browser bundle; refuse typos here.
const mode = process.env.NEXT_PUBLIC_BARATIE_MODE;
if (mode !== undefined && mode !== "" && mode !== "live" && mode !== "mock") {
  throw new Error('NEXT_PUBLIC_BARATIE_MODE must be "live" (the default) or "mock".');
}

const nextConfig: NextConfig = {
  /* config options here */
  ...(distDir ? { distDir } : {}),
  cacheComponents: !staticExport,
  partialPrefetching: !staticExport,
  ...(staticExport ? { output: "export" as const, images: { unoptimized: true } } : {}),
  turbopack: {
    rules: {
      "*.css": {
        loaders: ["@tailwindcss/turbopack"],
        as: "*.css",
      },
    },
  },
  ...(apiOrigin
    ? {
        // `next start` gzips every response it serves, proxied ones included, and gzip
        // holds back a Server-Sent Events stream that never ends (the live workflow
        // feed, /api/workflow/events) until enough bytes collect: its events would not
        // arrive live. With the local /api proxy on, Next does not compress; a host in
        // front of a deployed app compresses (and must not buffer event streams).
        compress: false,
        async rewrites() {
          return [{ source: "/api/:path*", destination: `${apiOrigin}/api/:path*` }];
        },
        // Idle limit per proxied request. The default 30 s would cut off a backend
        // cold start, which the browser waits up to 90 s for (DEFAULT_TIMEOUTS).
        experimental: { proxyTimeout: 100_000 },
      }
    : {}),
};

export default nextConfig;
