#!/usr/bin/env bash
#
# Pause rg-nokvo-prod — the NOKVO One production stack — to stop it billing.
#
# NOTHING IS DELETED. Every action here is reversible with --restore.
#
#   ./infra/stop-nokvo-prod.sh            # show the plan, change nothing
#   ./infra/stop-nokvo-prod.sh --apply    # stop it
#   ./infra/stop-nokvo-prod.sh --restore  # bring it back
#
# What this CANNOT stop, because Azure offers no stop for them:
#   nokvo-redis-7x5lva   Redis Enterprise Balanced_B0 — delete is the only way
#                        to stop the meter. Likely the biggest line item.
#   nokvoacr7x5lvalgoibuo  ACR Basic, ~$5/mo — delete only.
#   nokvo-cae            Container Apps environment — minimal once apps are at 0.
#   nokvo-portal         Static Web App, Free tier — already $0.
# Those are left alone deliberately. Deleting them is destructive and was not
# what "stop for now" asked for.
#
set -euo pipefail

SUB="fb5a7fe2-3cf7-4305-ab3a-0badf4491c0c"   # niharkumar1407@gmail.com / Hydie
RG="rg-nokvo-prod"
APP="nokvo-api"
PG="nokvo-pg-7x5lva"
ALERTS=(pg-cpu-high pg-memory-high pg-credits-low redis-memory-high app-replicas-near-max)

# Captured from the live app before the first stop (2026-08-17).
ORIG_MIN_REPLICAS=1
ORIG_MAX_REPLICAS=2
ORIG_TARGET_PORT=8000
# `update --min-replicas 0` rolled a new revision, so the one deactivated is
# 0000098, not the 0000097 that was serving traffic beforehand.
STOPPED_REVISION="nokvo-api--0000098"

MODE="plan"
case "${1:-}" in
  --apply)   MODE="apply" ;;
  --restore) MODE="restore" ;;
  "")        MODE="plan" ;;
  *) echo "usage: $0 [--apply|--restore]" >&2; exit 1 ;;
esac

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
info() { printf '  %s\n' "$*"; }
run() {
  if [[ "$MODE" == "plan" ]]; then
    printf '  [plan] %s\n' "$*"
  else
    "$@"
  fi
}

# ---------------------------------------------------------------- guard rails
CUR_SUB="$(az account show --query id -o tsv)"
if [[ "$CUR_SUB" != "$SUB" ]]; then
  say "Switching subscription"
  info "from $CUR_SUB"
  info "to   $SUB"
  az account set --subscription "$SUB"
fi

say "Target"
info "Subscription : $(az account show --query name -o tsv) ($SUB)"
info "Signed in as : $(az account show --query user.name -o tsv)"
info "Resource grp : $RG"
info "Mode         : $MODE"

if [[ "$MODE" == "apply" ]]; then
  cat <<'WARN'

  This takes a LIVE, internet-reachable production service offline.
  nokvo-api currently answers over HTTPS. Stopping it will break anything
  depending on it. Nothing is deleted and --restore undoes all of it.
WARN
  read -r -p $'\n  Type STOP to continue: ' reply
  [[ "$reply" == "STOP" ]] || { echo "  Aborted."; exit 1; }
fi

# --restore has no dry-run mode: it acts the moment it is invoked, and it
# restarts billing. Gate it the same way as --apply so it cannot fire from a
# stray shell-history recall.
if [[ "$MODE" == "restore" ]]; then
  cat <<'WARN'

  This RESTARTS the NOKVO One production stack and resumes billing:
  Postgres starts, the container app serves again, alerts re-arm.
WARN
  read -r -p $'\n  Type RESTORE to continue: ' reply
  [[ "$reply" == "RESTORE" ]] || { echo "  Aborted."; exit 1; }
fi

# ---------------------------------------------------------------- alerts
# Disabled FIRST on the way down: stopping Postgres would otherwise trip
# pg-cpu-high and pg-credits-low, and scaling the app trips app-replicas.
# Re-enabled LAST on the way back up, for the same reason in reverse.
if [[ "$MODE" != "restore" ]]; then
  say "Disabling metric alerts (before stopping, so they don't storm)"
  for a in "${ALERTS[@]}"; do
    run az monitor metrics alert update -g "$RG" -n "$a" --enabled false --output none
    info "$a → disabled"
  done
fi

# ---------------------------------------------------------------- compute
if [[ "$MODE" == "restore" ]]; then
  say "Restoring Postgres"
  run az postgres flexible-server start -g "$RG" -n "$PG" --output none
  info "$PG → starting (takes a few minutes)"

  say "Restoring the container app"
  # The stop deactivated the serving revision, so EVERY revision is inactive.
  # Re-enabling ingress and replicas alone leaves nothing to serve — the
  # revision has to be reactivated explicitly.
  run az containerapp revision activate -g "$RG" -n "$APP" \
    --revision "$STOPPED_REVISION" --output none
  info "$STOPPED_REVISION → activated"
  run az containerapp ingress enable -g "$RG" -n "$APP" \
    --type external --target-port "$ORIG_TARGET_PORT" --transport auto --output none
  run az containerapp update -g "$RG" -n "$APP" \
    --min-replicas "$ORIG_MIN_REPLICAS" --max-replicas "$ORIG_MAX_REPLICAS" --output none
  info "$APP → ingress external:$ORIG_TARGET_PORT, replicas $ORIG_MIN_REPLICAS-$ORIG_MAX_REPLICAS"
  info "NOTE: the FQDN is reassigned on re-enable and may differ from before."
  info "Confirm it came back: az containerapp replica list -g $RG -n $APP"

  say "Re-enabling metric alerts"
  for a in "${ALERTS[@]}"; do
    run az monitor metrics alert update -g "$RG" -n "$a" --enabled true --output none
    info "$a → enabled"
  done
else
  say "Stopping the container app"
  # Ingress off as well as replicas to zero: with ingress up, any HTTP request
  # wakes a scaled-to-zero app and starts billing again.
  run az containerapp ingress disable -g "$RG" -n "$APP" --output none
  run az containerapp update -g "$RG" -n "$APP" --min-replicas 0 --output none
  info "$APP → ingress disabled, min-replicas 0"

  say "Stopping Postgres"
  run az postgres flexible-server stop -g "$RG" -n "$PG" --output none
  info "$PG → stopped"
  info "WARNING: Azure auto-restarts a stopped flexible server after 7 days."
  info "Re-run this script to stop it again, or delete it if the stop is permanent."
fi

# ---------------------------------------------------------------- done
say "Done"
if [[ "$MODE" == "plan" ]]; then
  echo "  Plan only. Re-run with --apply."
else
  cat <<EOF
  Still billing, because Azure has no stop for them:
    nokvo-redis-7x5lva      Redis Enterprise Balanced_B0  — delete only
    nokvoacr7x5lvalgoibuo   ACR Basic ~\$5/mo             — delete only

  Check what it's actually costing:
    az consumption usage list --start-date \$(date -v-30d +%Y-%m-%d) \\
      --end-date \$(date +%Y-%m-%d) --query "[?contains(instanceName,'nokvo')]" -o table

  Switch back to the Dine subscription when you're done:
    az account set --subscription 82cdccc8-4766-4436-8162-d67f956fbb25
EOF
fi
