#!/usr/bin/env bash
# Build command of the single Render web service (render.yaml); also runs locally on a
# clean checkout. From the repository root:
#
#   1. npm ci from package-lock.json, then the customer app as a static export in out/
#      (live mode: every request goes to the same origin's /api);
#   2. uv (pinned) and the backend's environment from backend/uv.lock, without dev tools,
#      on the Python the platform provides (PYTHON_VERSION; uv downloads none);
#   3. bytecode for every module, so a cold start on 0.1 CPU does not compile it first
#      (about 6.5 CPU seconds instead of 3 to import the app, measured locally);
#   4. a check that the backend imports and the export holds its pages.
#
# Reads no .env file and needs no secret. Start command: see render.yaml.
set -euo pipefail

UV_VERSION="0.13.14"
cd "$(dirname "$0")/.."

echo "[render-build] node $(node --version), npm $(npm --version)"
npm ci --no-audit --no-fund
NEXT_TELEMETRY_DISABLED=1 NEXT_PUBLIC_BARATIE_MODE=live npm run build:static
for page in index.html menu.html assistant.html experience.html credits.html 404.html; do
  test -f "out/${page}" || { echo "[render-build] out/${page} is missing" >&2; exit 1; }
done

if ! command -v uv >/dev/null 2>&1 || [ "$(uv --version | cut -d' ' -f2)" != "${UV_VERSION}" ]; then
  python3 -m pip install --disable-pip-version-check --quiet "uv==${UV_VERSION}"
fi
echo "[render-build] $(uv --version), $(python3 --version)"
UV_PYTHON_DOWNLOADS=never uv sync --project backend --locked --no-dev --compile-bytecode \
  --python "$(command -v python3)"
(cd backend && .venv/bin/python -m compileall -q app && .venv/bin/python -c "import app.main, app.frontend")
echo "[render-build] done: out/ and backend/.venv"
