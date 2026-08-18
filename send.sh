#!/usr/bin/env bash
# NOKVO Dine - send a WhatsApp message via Cloud API.
#
#   ./send.sh template   -> hello_world template (works any time)
#   ./send.sh text "..."  -> plain text (only inside the 24h customer service
#                            window, i.e. after the diner has replied to you)
#
# Config comes from .env — see .env.example.

set -euo pipefail

cd "$(dirname "$0")"
[ -f .env ] && set -a && . ./.env && set +a

: "${WHATSAPP_PHONE_NUMBER_ID:?set WHATSAPP_PHONE_NUMBER_ID in .env}"
: "${WHATSAPP_ACCESS_TOKEN:?set WHATSAPP_ACCESS_TOKEN in .env}"
: "${WHATSAPP_RECIPIENT:?set WHATSAPP_RECIPIENT in .env}"
GRAPH_VERSION="${GRAPH_VERSION:-v23.0}"

MODE="${1:-template}"
URL="https://graph.facebook.com/${GRAPH_VERSION}/${WHATSAPP_PHONE_NUMBER_ID}/messages"

case "$MODE" in
  template)
    BODY=$(cat <<JSON
{
  "messaging_product": "whatsapp",
  "to": "${WHATSAPP_RECIPIENT}",
  "type": "template",
  "template": { "name": "hello_world", "language": { "code": "en_US" } }
}
JSON
)
    ;;
  text)
    TEXT="${2:?usage: ./send.sh text \"your message\"}"
    BODY=$(TEXT="$TEXT" TO="$WHATSAPP_RECIPIENT" python3 -c '
import json, os
print(json.dumps({
    "messaging_product": "whatsapp",
    "to": os.environ["TO"],
    "type": "text",
    "text": {"preview_url": False, "body": os.environ["TEXT"]},
}))')
    ;;
  *)
    echo "usage: $0 [template|text \"message\"]" >&2
    exit 1
    ;;
esac

echo
echo "=============================================================================="
echo "  POST ${URL}"
echo "=============================================================================="
echo "$BODY"
echo

RESPONSE=$(curl -sS -w $'\n%{http_code}' -X POST "$URL" \
  -H "Authorization: Bearer ${WHATSAPP_ACCESS_TOKEN}" \
  -H "Content-Type: application/json" \
  -d "$BODY")

CODE=$(printf '%s' "$RESPONSE" | tail -n1)
PAYLOAD=$(printf '%s' "$RESPONSE" | sed '$d')

echo "------------------------------------------------------------------------------"
echo "  HTTP ${CODE}"
echo "------------------------------------------------------------------------------"
printf '%s' "$PAYLOAD" | python3 -m json.tool 2>/dev/null || printf '%s\n' "$PAYLOAD"
echo

[ "$CODE" = "200" ] || exit 1
