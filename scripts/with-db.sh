#!/usr/bin/env bash
#
# Run a command against one of the Managed Postgres databases.
#
#   scripts/with-db.sh nokvo_dev  .venv/bin/python -m app.mfa status
#   scripts/with-db.sh nokvo_prod .venv/bin/alembic upgrade head
#
# ⚠️ THE PASSWORD NEVER BECOMES AN ARGUMENT. `app/promote.py` states the rule
# this exists to keep: a secret passed on a command line lands in ~/.zsh_history
# and is visible in `ps` to every process on the machine for as long as the
# command runs. So the URI is fetched from doctl inside this script, put in the
# environment, and never echoed — not into a shell, not into a log, not into a
# transcript.
#
# ⚠️ AND IT IS FETCHED, NOT STORED. There is no file on this laptop holding a
# production database password, which is the point: `.env.bak` carrying a live
# WhatsApp token was committed once already, and .gitignore's own comment
# records it.
#
# Requires: doctl, authenticated, and this machine's IP in the database's
# trusted sources (`doctl databases firewalls list <cluster>`).

set -euo pipefail

CLUSTER=6def78a6-dc9c-4d17-ade5-17328616079e   # nokvo-pg

if [ $# -lt 2 ]; then
    sed -n '2,20p' "$0" | sed 's/^# \{0,1\}//'
    exit 1
fi

DB="$1"; shift
case "$DB" in
    nokvo_dev|nokvo_prod) ;;
    *) echo "refused: unknown database '$DB' (nokvo_dev | nokvo_prod)" >&2; exit 1 ;;
esac

# ⚠️ A PROMPT BEFORE PRODUCTION, EVERY TIME. The two names differ by four
# characters and the commands run against them are identical, which is exactly
# the shape of mistake that only announces itself afterwards.
if [ "$DB" = "nokvo_prod" ] && [ -z "${WITH_DB_CONFIRMED:-}" ]; then
    # ⚠️ READ FROM THE TERMINAL, NOT FROM stdin. The command being wrapped may
    # need stdin itself — `app.promote --create` reads the password from it
    # precisely so it never becomes an argument — and a prompt that consumed
    # that line would eat the password and then refuse to run. Verified: it did.
    # ⚠️ OPENABLE, NOT MERELY PRESENT. `[ ! -e /dev/tty ]` was the test here and
    # it asks the wrong question: the device node exists inside a process that
    # has no controlling terminal — Claude Code's `!` prefix, a CI step, a
    # launchd job — so this guard passed and the `printf` below then died with
    # "Device not configured", *after* the caller had announced what it was
    # about to do and before it could ask anything. Verified: that is exactly
    # how it failed. Attempting the open answers the question the prompt
    # actually depends on, and the refusal below is then the thing you read.
    if ! { : <>/dev/tty; } 2>/dev/null; then
        echo "refused: production needs a confirmation and there is no terminal." >&2
        echo "         Run it from a terminal, or set WITH_DB_CONFIRMED=1 to say" >&2
        echo "         so deliberately." >&2
        exit 1
    fi
    printf 'About to run against PRODUCTION (%s):\n  %s\ntype "prod" to continue: ' "$DB" "$*" > /dev/tty
    read -r confirm < /dev/tty
    [ "$confirm" = "prod" ] || { echo "aborted"; exit 1; }
fi

URI="$(doctl databases connection "$CLUSTER" --format URI --no-header)"
# asyncpg speaks `ssl=require`; libpq's `sslmode=require` is silently ignored,
# and the connection then fails on a server that demands TLS.
URI="${URI/#postgresql:\/\//postgresql+asyncpg://}"
URI="${URI%%\?*}"
URI="${URI%/*}/${DB}?ssl=require"

DATABASE_URL="$URI" exec "$@"
