#!/usr/bin/env bash
set -euo pipefail
ROOT="$(cd "$(dirname "$0")" && pwd)"
cd "$ROOT"

if [[ ! -d .venv ]]; then
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate
python -m pip install -q --upgrade pip
python -m pip install -q -r requirements.txt
python -m playwright install chromium

if [[ ! -f profile.json ]]; then
  cp profile.example.json profile.json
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

HOST="${HOST:-127.0.0.1}"
PORT="${PORT:-8787}"
echo "Job Search Studio running at http://${HOST}:${PORT}"
exec python -m backend
