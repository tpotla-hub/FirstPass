#!/usr/bin/env bash
# Run the firstpass GitHub App locally: Postgres, a config check, smee.io forwarding, the webhook server.
#
#   scripts/run_app.sh            # PORT=8000 by default
#
# Needs in .env: GITHUB_APP_ID, GITHUB_APP_PRIVATE_KEY_PATH, GITHUB_WEBHOOK_SECRET, ALLOWED_REPOS,
# SMEE_URL (the App's webhook URL), optional REPO_MODES / KB_REPO. See README "GitHub App".
set -euo pipefail
cd "$(dirname "$0")/.."

PORT="${PORT:-8000}"
SMEE_URL="${SMEE_URL:-$(grep -E '^SMEE_URL=' .env 2>/dev/null | cut -d= -f2- || true)}"
if [ -z "$SMEE_URL" ]; then
  echo "SMEE_URL is not set. Create a channel at https://smee.io/new and add SMEE_URL=... to .env" >&2
  exit 1
fi

docker compose -f docker/docker-compose.yml up -d
uv run python -c "from firstpass.db import init_db; init_db()"
uv run python -m firstpass.app.check

# smee.io receives GitHub's webhooks and forwards them to this machine (signature header included).
npx --yes smee-client --url "$SMEE_URL" --target "http://127.0.0.1:${PORT}/webhook" &
SMEE_PID=$!
trap 'kill "$SMEE_PID" 2>/dev/null || true' EXIT

uv run uvicorn --factory firstpass.app.server:create_app --host 127.0.0.1 --port "$PORT"
