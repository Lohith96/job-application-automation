#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

pick_python() {
  local candidate
  for candidate in python3.13 python3.12 python3.11 python3; do
    if command -v "$candidate" >/dev/null 2>&1; then
      if "$candidate" -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
        echo "$candidate"
        return 0
      fi
    fi
  done
  return 1
}

PYTHON="$(pick_python)" || {
  echo "Python 3.11 or newer is required. Install Python 3.12 or 3.13, then rerun ./start.sh" >&2
  exit 1
}

echo "Using $($PYTHON -c 'import sys; print(sys.executable + " (" + sys.version.split()[0] + ")")')"

if ! command -v npm >/dev/null 2>&1; then
  echo "Node.js 18 or newer is required. Install it from https://nodejs.org, then rerun ./start.sh" >&2
  exit 1
fi

if [[ -d .venv ]]; then
  if [[ ! -x .venv/bin/python ]] || ! .venv/bin/python -c 'import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)'; then
    echo "Recreating the virtualenv because the existing one is unusable."
    rm -rf .venv
  fi
fi

if [[ ! -d .venv ]]; then
  "$PYTHON" -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt
python -m playwright install chromium

if [[ ! -f profile.json ]]; then
  python - <<'PY'
from backend.settings_store import load_profile
load_profile()
PY
fi
if [[ ! -f config.json ]]; then
  cp config.example.json config.json
fi
if [[ ! -f .env && -f .env.example ]]; then
  cp .env.example .env
fi

if [[ ! -d frontend/node_modules ]]; then
  (cd frontend && npm install)
fi
(cd frontend && npm run build)

if ! python -c 'from backend.pdf_pages import renderer_name; raise SystemExit(0 if renderer_name() else 1)'; then
  echo "Warning: Microsoft Word or LibreOffice is needed to tailor a resume and keep it to one page." >&2
fi

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8787}"
echo "Job Search Studio running at http://${HOST}:${PORT}"
exec python -m backend
