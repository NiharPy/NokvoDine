#!/usr/bin/env bash
# Start the NOKVO Dine agent. Loads .env, then runs the webhook server.
#
#   ./start.sh

cd "$(dirname "$0")"

if [ ! -f .env ]; then
  echo "No .env found. Copy .env.example to .env and fill it in." >&2
  exit 1
fi

set -a
. ./.env
set +a

exec python3 webhook.py
