#!/usr/bin/env bash
#
# Turn on alert delivery, by putting the four values Alertmanager needs into
# Key Vault. README §161 and §162.
#
#   scripts/set-alerts.sh
#
# ⚠️ WHY THIS EXISTS. On 2026-09-24 a background loop was dead for ten and a
# half hours. The `LoopStalled` rule fired correctly for every one of them and
# reached nobody, because `ALERT_EMAIL_TO` was unset and
# `render-alertmanager.py` writes a blackhole receiver when it is. Detection was
# never the missing piece; delivery was.
#
# ⚠️ KEY VAULT, NOT `/opt/nokvo/.env.prod`. `scripts/set-smtp.sh` edits the env
# file directly, which needs a shell on the droplet — and port 22 admits one
# address that is usually not the operator's. Vault secrets tagged
# `nokvo-environment=production` are discovered by `pull-secrets.py
# --discover-vault` and written into that file by the next deploy, which is the
# route `GOOGLE_MAPS_BROWSER_KEY` already takes.
#
# ⚠️ THE PASSWORD NEVER BECOMES AN ARGUMENT. `app/promote.py` and
# `scripts/set-spaces.sh` both state the rule: a value on a command line is in
# the shell history and visible in `ps` to every process on the machine for as
# long as the command runs. It is read with echo off and handed to `az` through
# a file that is created with `umask 077` and removed on exit.

set -euo pipefail

VAULT="${NOKVO_KEY_VAULT:-nokvo-dine-kv-82cdcc}"

command -v az >/dev/null || { echo "refused: the Azure CLI is not installed" >&2; exit 1; }
az account show >/dev/null 2>&1 || {
    echo "refused: not signed in to Azure. Run: az login" >&2
    exit 1
}
az keyvault secret list --vault-name "$VAULT" --maxresults 1 >/dev/null 2>&1 || {
    echo "refused: cannot read vault '$VAULT'" >&2
    exit 1
}

# ⚠️ AND A NON-INTERACTIVE PATH, BECAUSE SOME SHELLS HAVE NO TERMINAL AT ALL.
# An agent session, a CI step, an editor's task runner: `/dev/tty` cannot be
# opened in any of them, so prompting is not merely awkward, it is impossible.
# `--from-env <file>` reads the six values from an env file instead — the same
# file local development already keeps them in, and one that .gitignore has
# always covered.
if [ "${1:-}" = "--from-env" ]; then
    FROM_ENV="${2:-}"
    [ -n "$FROM_ENV" ] || { echo "usage: $0 --from-env <env-file>" >&2; exit 1; }
    [ -f "$FROM_ENV" ] || { echo "refused: $FROM_ENV does not exist" >&2; exit 1; }

    # ⚠️ GREPPED, NOT SOURCED. Sourcing an env file executes whatever is in it,
    # and this one holds a password somebody pasted from a browser.
    read_env() {
        local line
        line="$(grep -m1 -E "^[[:space:]]*$1=" "$2" 2>/dev/null || true)"
        line="${line#*=}"
        line="${line%\"}"; line="${line#\"}"
        line="${line%\'}"; line="${line#\'}"
        printf '%s' "$line"
    }

    HOST="$(read_env SMTP_HOST "$FROM_ENV")";           HOST="${HOST:-smtp.gmail.com}"
    PORT="$(read_env SMTP_PORT "$FROM_ENV")";           PORT="${PORT:-587}"
    USERNAME="$(read_env SMTP_USERNAME "$FROM_ENV")"
    FROM_EMAIL="$(read_env SMTP_FROM_EMAIL "$FROM_ENV")"; FROM_EMAIL="${FROM_EMAIL:-$USERNAME}"
    ALERT_TO="$(read_env ALERT_EMAIL_TO "$FROM_ENV")";  ALERT_TO="${ALERT_TO:-$USERNAME}"
    PASSWORD="$(read_env SMTP_PASSWORD "$FROM_ENV")"
    PASSWORD="$(printf '%s' "$PASSWORD" | tr -d '[:space:]')"

    missing=""
    [ -n "$USERNAME" ] || missing="$missing SMTP_USERNAME"
    [ -n "$PASSWORD" ] || missing="$missing SMTP_PASSWORD"
    [ -n "$ALERT_TO" ] || missing="$missing ALERT_EMAIL_TO"
    if [ -n "$missing" ]; then
        echo "refused: $FROM_ENV is missing:$missing" >&2
        echo "         Add them as KEY=value lines, then run this again." >&2
        exit 1
    fi
    echo "Reading from $FROM_ENV (values not printed)"
    store_them
    exit 0
fi

# ⚠️ READ FROM THE TERMINAL, NOT FROM stdin — the rule `scripts/with-db.sh`
# already states and this script was written without. Run through a wrapper
# that does not attach a TTY, every `read` returns EOF instantly, every value
# is empty, and the script exits on the "all required" check below having
# prompted for nothing and written nothing. That looks from the outside exactly
# like a script that ran and did its job, which is the worst possible failure
# for a tool whose whole purpose is proving a silent channel works.
# ⚠️ OPENABILITY, NOT EXISTENCE. `[ -e /dev/tty ]` passes even where the device
# cannot be opened — it is a node on the filesystem either way — so the first
# version of this guard let the script straight through to fail on the prompts.
# Writing to it is the only test that answers the question being asked.
if ! : > /dev/tty 2>/dev/null; then
    echo "refused: this needs a terminal to prompt on, and there is none here." >&2
    echo >&2
    echo "  Run it directly in your own shell:" >&2
    echo >&2
    echo "      cd $(pwd)" >&2
    echo "      ./scripts/set-alerts.sh" >&2
    echo >&2
    echo "  (It refuses rather than continuing because every prompt would read" >&2
    echo "   EOF, every value would be empty, and it would look like it ran.)" >&2
    exit 1
fi

ask() {
    # $1 prompt, $2 default (optional). Answer on stdout.
    local reply
    printf '%s' "$1" > /dev/tty
    read -r reply < /dev/tty
    printf '%s' "${reply:-${2:-}}"
}

echo "Alert delivery -> Key Vault $VAULT"
echo

HOST="$(ask "SMTP host       [smtp.gmail.com] : " "smtp.gmail.com")"
PORT="$(ask "SMTP port       [587]            : " "587")"
USERNAME="$(ask "Username (full email address)    : ")"
FROM_EMAIL="$(ask "From address    [$USERNAME]      : " "$USERNAME")"
ALERT_TO="$(ask "Send alerts to  [$USERNAME]      : " "$USERNAME")"

printf 'App password (not echoed)        : ' > /dev/tty
read -rs PASSWORD < /dev/tty; echo > /dev/tty
printf 'Confirm password                 : ' > /dev/tty
read -rs PASSWORD2 < /dev/tty; echo > /dev/tty
[ "$PASSWORD" = "$PASSWORD2" ] || { echo "refused: the two passwords differ" >&2; exit 1; }

# ⚠️ GOOGLE DISPLAYS AN APP PASSWORD AS FOUR GROUPS OF FOUR and the credential
# is the sixteen characters. A 535 from a password pasted as displayed reads
# exactly like a wrong password — README §89. Stripped here, as
# `set-smtp.sh` and `app/messaging/mailer.py` both do.
PASSWORD="$(printf '%s' "$PASSWORD" | tr -d '[:space:]')"

[ -n "$HOST" ] && [ -n "$USERNAME" ] && [ -n "$PASSWORD" ] && [ -n "$ALERT_TO" ] || {
    echo "refused: host, username, password and destination are all required" >&2
    exit 1
}

store_them() {

umask 077
SECRET_FILE="$(mktemp)"
trap 'rm -f "$SECRET_FILE"' EXIT

put() {
    # $1 vault secret name, $2 value
    printf '%s' "$2" > "$SECRET_FILE"
    az keyvault secret set \
        --vault-name "$VAULT" --name "$1" --file "$SECRET_FILE" \
        --tags nokvo-environment=production \
        --output none
    echo "  set $1"
}

# The names are the environment variable lowercased with '-' for '_', which is
# what `pull-secrets.py:vault_mapping` converts back on the way out.
put smtp-host       "$HOST"
put smtp-port       "$PORT"
put smtp-username   "$USERNAME"
put smtp-from-email "$FROM_EMAIL"
put smtp-password   "$PASSWORD"
put alert-email-to  "$ALERT_TO"

}

# The interactive path falls through to here.
store_them

echo
echo "Stored. They reach the droplet on the NEXT DEPLOY — the vault is read by"
echo "scripts/sync-secrets.sh during it, and Alertmanager is rendered after."
echo
echo "    gh workflow run CI    # or push anything to main"
echo
echo "Then confirm the render step no longer says 'blackhole', and watch for the"
echo "first mail. Until one actually arrives the chain is unproven — RUNBOOK §0."
