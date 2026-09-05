#!/usr/bin/env bash
#
# Put the SMTP_* values into an env file, without the password passing through
# a shell argument, the terminal scrollback, or a chat window.
#
#   scripts/set-smtp.sh <path-to-env-file>
#
# On the production droplet that is:
#
#   scripts/set-smtp.sh /opt/nokvo/.env.prod
#
# ⚠️ THE PASSWORD IS READ FROM A PROMPT WITH ECHO OFF, the rule
# `scripts/set-spaces.sh` and `app/promote.py` already state: a value passed on
# a command line is in ~/.zsh_history and visible in `ps` to every process on
# the machine for as long as the command runs.
#
# ⚠️ GOOGLE DISPLAYS AN APP PASSWORD AS FOUR GROUPS OF FOUR and the credential
# is the sixteen characters. The spaces are stripped here as well as in
# `app/messaging/mailer.py`, because a 535 from a password pasted as displayed
# reads exactly like a wrong password (README §89).
#
# ⚠️ WRITING THE FILE IS NOT ENOUGH ON THE DROPLET. `docker-compose.prod.yml`
# reads `/opt/nokvo/.env.prod` through `env_file`, which is applied when a container
# is CREATED — an existing container keeps the environment it started with. The
# reminder at the end says how to pick it up.

set -euo pipefail

if [ $# -ne 1 ]; then
    echo "usage: scripts/set-smtp.sh <path-to-env-file>" >&2
    exit 1
fi

TARGET="$1"
# ⚠️ THE MISTAKE THIS CATCHES IS RUNNING IT ON A LAPTOP. `/opt/nokvo/.env.prod` only
# exists on the droplet: `.github/workflows/deploy.yml` excludes `.env` from the
# rsync in both directions on purpose, so production secrets live there and are
# edited there. "does not exist" alone sends somebody looking for a broken
# script rather than a missing `ssh`.
if [ ! -f "$TARGET" ]; then
    echo "refused: $TARGET does not exist" >&2
    case "$TARGET" in
        /opt/nokvo/*)
            echo >&2
            echo "  That path is on the production droplet, not this machine." >&2
            echo "  Connect first, then run this there:" >&2
            echo >&2
            echo "      scp scripts/set-smtp.sh root@206.189.133.47:/tmp/" >&2
            echo "      ssh root@206.189.133.47" >&2
            echo "      chmod +x /tmp/set-smtp.sh && /tmp/set-smtp.sh $TARGET" >&2
            ;;
    esac
    exit 1
fi

read -r -p "SMTP host      [smtp.gmail.com] : " HOST
HOST="${HOST:-smtp.gmail.com}"
read -r -p "SMTP port      [587]            : " PORT
PORT="${PORT:-587}"
read -r -p "Username (full email address)   : " USERNAME
read -r -p "From address   [$USERNAME]      : " FROM_EMAIL
FROM_EMAIL="${FROM_EMAIL:-$USERNAME}"
read -r -p "From name      [NOKVO Dine]     : " FROM_NAME
FROM_NAME="${FROM_NAME:-NOKVO Dine}"

printf 'App password (not echoed)       : '
read -rs PASSWORD; echo
printf 'Confirm password                : '
read -rs PASSWORD2; echo
[ "$PASSWORD" = "$PASSWORD2" ] || { echo "refused: the two passwords differ" >&2; exit 1; }

# The credential is the characters, not the grouping Google prints.
PASSWORD="$(printf '%s' "$PASSWORD" | tr -d '[:space:]')"

[ -n "$HOST" ] && [ -n "$USERNAME" ] && [ -n "$PASSWORD" ] || {
    echo "refused: host, username and password are all required" >&2; exit 1
}

# ⚠️ A FROM ADDRESS THAT IS NOT THE AUTHENTICATED MAILBOX IS REWRITTEN BY GMAIL,
# silently — the message arrives from the wrong sender and nothing local says so.
if [ "$FROM_EMAIL" != "$USERNAME" ]; then
    echo "note: from-address differs from the login; it must be a verified alias" >&2
fi

# ⚠️ 465 IS IMPLICIT TLS, EVERYTHING ELSE IS STARTTLS. Choosing wrong does not
# fail cleanly — it hangs until the timeout, each side waiting for the other.
if [ "$PORT" = "465" ]; then USE_TLS=false; else USE_TLS=true; fi

# ⚠️ REWRITTEN IN PLACE, NOT APPENDED, for the reason `set-spaces.sh` gives:
# two SMTP_PASSWORD lines leave which one wins depending on how the file is
# read — a difference that shows up as "the credentials are wrong" with both
# values looking correct.
umask 077
TMP="$(mktemp)"
grep -vE '^(SMTP_HOST|SMTP_PORT|SMTP_USE_TLS|SMTP_USERNAME|SMTP_PASSWORD|SMTP_FROM_EMAIL|SMTP_FROM_NAME)=' "$TARGET" > "$TMP"
{
    echo "SMTP_HOST=$HOST"
    echo "SMTP_PORT=$PORT"
    echo "SMTP_USE_TLS=$USE_TLS"
    echo "SMTP_USERNAME=$USERNAME"
    echo "SMTP_PASSWORD=$PASSWORD"
    echo "SMTP_FROM_EMAIL=$FROM_EMAIL"
    echo "SMTP_FROM_NAME=$FROM_NAME"
} >> "$TMP"
cat "$TMP" > "$TARGET"
rm -f "$TMP"
chmod 600 "$TARGET"

unset PASSWORD PASSWORD2

echo "Wrote SMTP_* into $TARGET (host=$HOST:$PORT, login=$USERNAME). Password not echoed."
echo
echo "The running container still has its old environment. To pick this up:"
echo "    cd /opt/nokvo/app && docker compose -f docker-compose.prod.yml up -d --no-deps api"
echo
echo "Then prove it, from the host that will actually be sending:"
echo "    docker compose -f docker-compose.prod.yml exec api python -m app.mailcheck you@nokvo.org"
