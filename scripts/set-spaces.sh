#!/usr/bin/env bash
#
# Put the four SPACES_* values into an env file, without any of them passing
# through a shell argument, the terminal scrollback, or a chat window.
#
#   scripts/set-spaces.sh <path-to-env-file>
#
# ⚠️ THE SECRET IS READ FROM A PROMPT WITH ECHO OFF, for the reason
# `app/promote.py` already states: a value passed on a command line is in
# ~/.zsh_history and visible in `ps` to every process on the machine for as long
# as the command runs. It is written straight into the file and never printed.
#
# ⚠️ AND A DIGITALOCEAN SPACES SECRET IS SHOWN EXACTLY ONCE, AT KEY CREATION.
# `doctl spaces keys get` returns an empty Secret Key column and there is no way
# to recover it afterwards — so if this is mistyped, the repair is a NEW key,
# not another look at the old one. It is asked for twice.

set -euo pipefail

if [ $# -ne 1 ]; then
    echo "usage: scripts/set-spaces.sh <path-to-env-file>" >&2
    exit 1
fi

TARGET="$1"
[ -f "$TARGET" ] || { echo "refused: $TARGET does not exist" >&2; exit 1; }

read -r -p "Spaces bucket name  : " BUCKET
read -r -p "Region (e.g. blr1)  : " REGION
# ⚠️ LOWERCASED. DigitalOcean's endpoint hostnames are lowercase, and the region
# name is also an input to the SigV4 signature — so "SFO3" produces a signature
# mismatch whose error message says nothing about capitalisation. The console
# displays regions in caps, so typing them that way is the obvious mistake.
REGION="$(printf '%s' "$REGION" | tr '[:upper:]' '[:lower:]')"
read -r -p "Access key ID       : " KEY
printf 'Secret access key   : '
read -rs SECRET; echo
printf 'Confirm secret      : '
read -rs SECRET2; echo
[ "$SECRET" = "$SECRET2" ] || { echo "refused: the two secrets differ" >&2; exit 1; }
[ -n "$BUCKET" ] && [ -n "$REGION" ] && [ -n "$KEY" ] && [ -n "$SECRET" ] || {
    echo "refused: every field is required" >&2; exit 1
}

# ⚠️ REWRITTEN IN PLACE, NOT APPENDED. Appending a second SPACES_KEY line leaves
# two, and which one wins depends on how the file is read — a difference that
# shows up as "the credentials are wrong" with both values looking correct.
umask 077
TMP="$(mktemp)"
grep -vE '^(SPACES_KEY|SPACES_SECRET|SPACES_BUCKET|SPACES_REGION)=' "$TARGET" > "$TMP"
{
    echo "SPACES_KEY=$KEY"
    echo "SPACES_SECRET=$SECRET"
    echo "SPACES_BUCKET=$BUCKET"
    echo "SPACES_REGION=$REGION"
} >> "$TMP"
cat "$TMP" > "$TARGET"
rm -f "$TMP"
chmod 600 "$TARGET"

unset SECRET SECRET2
echo "Wrote SPACES_* into $TARGET (bucket=$BUCKET, region=$REGION). Secret not echoed."
