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

if [ ! -f /opt/nokvo/.env ]; then
  echo "No /opt/nokvo/.env — copy .env.production.example and fill it in." >&2
  exit 1
fi

set -a
. /opt/nokvo/.env
set +a

: "${DOMAIN:?DOMAIN must be set}"
: "${DATABASE_URL:?DATABASE_URL must be set}"
: "${SECRET_KEY:?SECRET_KEY must be set}"

echo "==> Pulling"
git pull --ff-only

echo "==> Building"
docker compose -f docker-compose.prod.yml build

echo "==> Migrating"
# A one-shot container on the API image: same dependencies, same code, no
# server. `--rm` so a failed migration leaves nothing behind to confuse the
# next run.
docker compose -f docker-compose.prod.yml run --rm --no-deps \
  --entrypoint alembic api upgrade head

echo "==> Starting"
docker compose -f docker-compose.prod.yml up -d --remove-orphans

echo "==> Waiting for readiness"
# ⚠️ `/ready`, NOT `/health`. `/health` answers 200 the instant uvicorn binds,
# which would declare a deploy successful while the database is unreachable and
# every loop is dead. This is the check that can actually say no.
for attempt in $(seq 1 30); do
  if curl -fsS "https://${DOMAIN}/ready" >/dev/null 2>&1; then
    echo "==> Ready after ${attempt}0s"
    curl -fsS "https://${DOMAIN}/ready"
    echo
    exit 0
  fi
  sleep 10
done

echo "!! Not ready after 5 minutes. Last answer:" >&2
curl -sS "https://${DOMAIN}/ready" >&2 || true
echo >&2
echo "!! Logs: docker compose -f docker-compose.prod.yml logs --tail=100 api" >&2
exit 1
