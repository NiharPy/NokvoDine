#!/usr/bin/env bash
#
# Deploy NOKVO Dine to the droplet. Run from /opt/nokvo.
#
#   ./scripts/deploy.sh
#
# ⚠️ MIGRATIONS RUN ONCE, BEFORE ANYTHING STARTS, AND NEVER FROM THE APP
# CONTAINERS. `docker compose up` with two API workers would otherwise have both
# of them racing `alembic upgrade head` against one database — which is how a
# half-applied schema happens, and a half-applied schema on a system holding tax
# invoices is not something to discover at request time.
#
# ⚠️ AND NEVER `alembic downgrade`. Every migration here has one, and they are
# for a developer's local database. Reversing a migration in production against
# live rows drops columns with data in them.

set -euo pipefail

cd "$(dirname "$0")/.."

# ⚠️ ONE FILE, AND COMPOSE MUST BE TOLD ABOUT IT EXPLICITLY. Compose only
# auto-loads a file literally named `.env` from the project directory, so
# renaming it to `.env.prod` means every `docker compose` call below needs
# `--env-file` or `${DOMAIN}` silently interpolates to the empty string and
# Caddy comes up serving nothing. That is what $COMPOSE is for — never call
# `docker compose` here without it.
ENV_PROD=/opt/nokvo/.env.prod

if [ ! -f "$ENV_PROD" ]; then
  echo "No $ENV_PROD — copy .env.prod.example and fill it in." >&2
  if [ -f /opt/nokvo/.env ]; then
    echo "Found the old /opt/nokvo/.env. This deploy renamed it:" >&2
    echo "    mv /opt/nokvo/.env $ENV_PROD" >&2
    echo "  Merge /opt/nokvo/app/.env into it first if that file exists." >&2
  fi
  exit 1
fi

COMPOSE="docker compose --env-file $ENV_PROD -f docker-compose.prod.yml"

echo "==> Pulling"
git pull --ff-only

echo "==> Syncing production variables with Key Vault"
bash scripts/sync-secrets.sh

echo "==> Building"
$COMPOSE build

echo "==> Migrating"
# A one-shot container on the API image: same dependencies, same code, no
# server. `--rm` so a failed migration leaves nothing behind to confuse the
# next run.
$COMPOSE run --rm --no-deps --entrypoint alembic api upgrade head

echo "==> Starting"
$COMPOSE up -d --remove-orphans

echo "==> Waiting for readiness"
# ⚠️ `/ready`, NOT `/health`. `/health` answers 200 the instant uvicorn binds,
# which would declare a deploy successful while the database is unreachable and
# every loop is dead. This is the check that can actually say no.
for attempt in $(seq 1 30); do
  if $COMPOSE exec -T api python -c \
      "import urllib.request; urllib.request.urlopen('http://localhost:8000/ready', timeout=5)" \
      >/dev/null 2>&1; then
    echo "==> Ready after ${attempt}0s"
    exit 0
  fi
  sleep 10
done

echo "!! Not ready after 5 minutes. Last answer:" >&2
$COMPOSE exec -T api python -c \
    "import urllib.request; print(urllib.request.urlopen('http://localhost:8000/ready', timeout=5).read().decode())" >&2 || true
echo >&2
echo "!! Logs: docker compose --env-file $ENV_PROD -f docker-compose.prod.yml logs --tail=100 api" >&2
exit 1
