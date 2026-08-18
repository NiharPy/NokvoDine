#!/usr/bin/env bash
#
# NOKVO Dine — provision the TEST tier: Postgres Flexible Server + Key Vault.
#
# Cheapest sensible SKUs. Not a production topology: no HA, no private
# networking, 7-day backups, firewalled to one IP.
#
# Deliberately NOT created here: Container Registry, Container Apps
# environment, Static Web App. Those come with the deploy phase — see
# README §7 (P2/P4) and §14.
#
# Safe to re-run: every step checks for an existing resource first.
#
#   ./infra/provision-test.sh            # show the plan, change nothing
#   ./infra/provision-test.sh --apply    # actually create
#
set -euo pipefail

RG="${RG:-rg-nokvo-dine-test}"
LOCATION="${LOCATION:-centralindia}"
PG_NAME="${PG_NAME:-nokvo-dine-pg-test}"
PG_ADMIN="${PG_ADMIN:-nokvoadmin}"
PG_DB="${PG_DB:-nokvodine}"
PG_TIER="${PG_TIER:-Burstable}"
PG_SKU="${PG_SKU:-Standard_B1ms}"
PG_STORAGE_GB="${PG_STORAGE_GB:-32}"
PG_VERSION="${PG_VERSION:-16}"
KV_NAME="${KV_NAME:-}"          # must be globally unique; derived below if unset
SA_NAME="${SA_NAME:-}"          # ditto; storage account names are alphanumeric only
BLOB_CONTAINER="${BLOB_CONTAINER:-menu-images}"
TAG_PROJECT="nokvo-dine"
TAG_ENV="test"

APPLY=false
STORAGE=false
for arg in "$@"; do
  case "$arg" in
    --apply)   APPLY=true ;;
    --storage) STORAGE=true ;;
    *) echo "usage: $0 [--apply] [--storage]" >&2; exit 1 ;;
  esac
done

say()  { printf '\n\033[1m%s\033[0m\n' "$*"; }
info() { printf '  %s\n' "$*"; }
run() {
  if $APPLY; then
    "$@"
  else
    # Redact secret values before echoing the plan, or the dry run leaks the
    # generated password into terminal scrollback and CI logs.
    local out=() redact=false a
    for a in "$@"; do
      if $redact; then
        out+=("***REDACTED***")
        redact=false
      else
        out+=("$a")
        case "$a" in
          --admin-password | --value) redact=true ;;
        esac
      fi
    done
    printf '  [dry-run] %s\n' "${out[*]}"
  fi
}
# Only report a creation when one actually happened.
did() { $APPLY && info "$*" || true; }

# Random alphanumeric string of exact length.
#
# Deliberately not `tr -dc … </dev/urandom | head -c N`: head closes the pipe,
# tr dies of SIGPIPE, and under `set -o pipefail` that kills the whole script.
# openssl produces finite output, so nothing gets a broken pipe.
rand_str() {
  local n="$1" out=""
  while [ "${#out}" -lt "$n" ]; do
    out="$out$(openssl rand -base64 48 | LC_ALL=C tr -cd 'A-Za-z0-9')"
  done
  printf '%s' "${out:0:$n}"
}

# ---------------------------------------------------------------- guard rails
SUB_ID="$(az account show --query id -o tsv)"
SUB_NAME="$(az account show --query name -o tsv)"
SUB_USER="$(az account show --query user.name -o tsv)"

say "Target"
info "Subscription : $SUB_NAME ($SUB_ID)"
info "Signed in as : $SUB_USER"
info "Resource grp : $RG   [$LOCATION]"
info "Mode         : $($APPLY && echo 'APPLY — will create resources' || echo 'dry run — nothing will be created')"

# rg-nokvo-prod runs another product. Refuse to target it, ever.
if [[ "$RG" == "rg-nokvo-prod" ]]; then
  echo "REFUSING: rg-nokvo-prod belongs to another product. Pick a different group." >&2
  exit 1
fi

if $APPLY; then
  read -r -p $'\nCreate these resources in the subscription above? [y/N] ' reply
  [[ "$reply" == "y" || "$reply" == "Y" ]] || { echo "Aborted."; exit 1; }
fi

# Key Vault names are globally unique across all of Azure, so derive a suffix
# from the subscription id rather than hoping a friendly name is free.
SUB_SUFFIX="$(echo "$SUB_ID" | tr -d '-' | cut -c1-6)"
if [[ -z "$KV_NAME" ]]; then
  KV_NAME="nokvo-dine-kv-$SUB_SUFFIX"
fi
# Storage account names allow lowercase alphanumerics only — no hyphens.
if [[ -z "$SA_NAME" ]]; then
  SA_NAME="nokvodine$SUB_SUFFIX"
fi

# ---------------------------------------------------------------- resource grp
say "Resource group"
if az group show -n "$RG" >/dev/null 2>&1; then
  info "$RG already exists — reusing"
else
  run az group create \
    --name "$RG" \
    --location "$LOCATION" \
    --tags project="$TAG_PROJECT" env="$TAG_ENV" \
    --output none
  did "created $RG"
fi

# ---------------------------------------------------------------- postgres
say "Postgres flexible server — $PG_SKU / $PG_TIER / ${PG_STORAGE_GB}GB / v$PG_VERSION"

PG_EXISTS=false
az postgres flexible-server show -g "$RG" -n "$PG_NAME" >/dev/null 2>&1 && PG_EXISTS=true

if $PG_EXISTS; then
  info "$PG_NAME already exists — leaving it alone"
else
  # Generated here and written straight to Key Vault — never printed, never
  # written to disk, never entered by hand. It is still passed as an argv to
  # `az`, so it is briefly visible to `ps` on this machine; that is an Azure
  # CLI limitation and is acceptable for a test-tier database reachable only
  # from one IP. Rotate it before anything real depends on it.
  # Leading "Nk7" guarantees Azure's complexity rule (upper + lower + digit)
  # no matter what the random tail looks like.
  PG_PASSWORD="Nk7$(rand_str 29)"

  MY_IP="$(curl -fsS --max-time 10 https://api.ipify.org || echo '')"
  if [[ -z "$MY_IP" ]]; then
    echo "Could not determine your public IP — refusing to open the firewall blindly." >&2
    exit 1
  fi
  info "firewall will allow only $MY_IP"

  run az postgres flexible-server create \
    --resource-group "$RG" \
    --name "$PG_NAME" \
    --location "$LOCATION" \
    --tier "$PG_TIER" \
    --sku-name "$PG_SKU" \
    --storage-size "$PG_STORAGE_GB" \
    --version "$PG_VERSION" \
    --admin-user "$PG_ADMIN" \
    --admin-password "$PG_PASSWORD" \
    --database-name "$PG_DB" \
    --public-access "$MY_IP" \
    --backup-retention 7 \
    --high-availability Disabled \
    --tags project="$TAG_PROJECT" env="$TAG_ENV" \
    --yes \
    --output none
  did "created $PG_NAME"
fi

# ---------------------------------------------------------------- key vault
say "Key Vault — $KV_NAME"

if az keyvault show -n "$KV_NAME" >/dev/null 2>&1; then
  info "$KV_NAME already exists — reusing"
else
  run az keyvault create \
    --name "$KV_NAME" \
    --resource-group "$RG" \
    --location "$LOCATION" \
    --enable-rbac-authorization true \
    --retention-days 7 \
    --tags project="$TAG_PROJECT" env="$TAG_ENV" \
    --output none
  did "created $KV_NAME"
fi

# RBAC vaults need an explicit role even for the subscription owner.
say "Granting yourself Key Vault Secrets Officer"
USER_OID="$(az ad signed-in-user show --query id -o tsv 2>/dev/null || echo '')"
if [[ -z "$USER_OID" ]]; then
  info "could not resolve your object id — grant the role in the portal, then re-run"
else
  run az role assignment create \
    --assignee-object-id "$USER_OID" \
    --assignee-principal-type User \
    --role "Key Vault Secrets Officer" \
    --scope "/subscriptions/$SUB_ID/resourceGroups/$RG/providers/Microsoft.KeyVault/vaults/$KV_NAME" \
    --output none 2>/dev/null || info "role already assigned"
fi

# ---------------------------------------------------------------- storage
if $STORAGE; then
  say "Storage account — $SA_NAME (container: $BLOB_CONTAINER)"

  if az storage account show -g "$RG" -n "$SA_NAME" >/dev/null 2>&1; then
    info "$SA_NAME already exists — reusing"
  else
    # --allow-blob-public-access defaults to FALSE on new accounts. Menu photos
    # must be fetchable by URL without a signature: WhatsApp's Cloud API pulls
    # media by URL, and a SAS link would expire and silently break images in
    # diner conversations later.
    run az storage account create \
      --name "$SA_NAME" \
      --resource-group "$RG" \
      --location "$LOCATION" \
      --sku Standard_LRS \
      --kind StorageV2 \
      --access-tier Hot \
      --allow-blob-public-access true \
      --min-tls-version TLS1_2 \
      --tags project="$TAG_PROJECT" env="$TAG_ENV" \
      --output none
    did "created $SA_NAME"
  fi

  if $APPLY; then
    SA_KEY="$(az storage account keys list -g "$RG" -n "$SA_NAME" \
      --query "[0].value" -o tsv)"

    az storage container create \
      --name "$BLOB_CONTAINER" \
      --account-name "$SA_NAME" \
      --account-key "$SA_KEY" \
      --public-access blob \
      --output none
    info "container $BLOB_CONTAINER ready (public blob read)"

    SA_CONN="$(az storage account show-connection-string -g "$RG" -n "$SA_NAME" \
      --query connectionString -o tsv)"
    az keyvault secret set --vault-name "$KV_NAME" --name storage-connection-string \
      --value "$SA_CONN" --output none && info "stored storage-connection-string"

    info "blob host: ${SA_NAME}.blob.core.windows.net"
  else
    info "[dry-run] would create container $BLOB_CONTAINER with public blob read"
    info "[dry-run] would store storage-connection-string in $KV_NAME"
  fi
fi

# ---------------------------------------------------------------- secrets
say "Secrets"

if $APPLY && ! $PG_EXISTS; then
  PG_HOST="$(az postgres flexible-server show -g "$RG" -n "$PG_NAME" --query fullyQualifiedDomainName -o tsv)"
  DATABASE_URL="postgresql+asyncpg://${PG_ADMIN}:${PG_PASSWORD}@${PG_HOST}:5432/${PG_DB}?ssl=require"

  # RBAC assignments take a moment to propagate.
  for attempt in 1 2 3 4 5 6; do
    if az keyvault secret set --vault-name "$KV_NAME" --name database-url \
         --value "$DATABASE_URL" --output none 2>/dev/null; then
      info "stored database-url"
      break
    fi
    info "waiting for the role assignment to propagate ($attempt/6)…"
    sleep 10
  done

  az keyvault secret set --vault-name "$KV_NAME" --name session-secret-key \
    --value "$(rand_str 64)" \
    --output none && info "stored session-secret-key"
else
  info "[dry-run] would store database-url and session-secret-key"
fi

# ---------------------------------------------------------------- done
say "Done"
if $APPLY; then
  cat <<EOF
  Resource group : $RG
  Postgres       : $PG_NAME
  Key Vault      : $KV_NAME

  Pull the connection string when you need it:
    az keyvault secret show --vault-name $KV_NAME --name database-url --query value -o tsv

  Point the backend at it:
    cd backend && pip install asyncpg
    export DATABASE_URL="\$(az keyvault secret show --vault-name $KV_NAME --name database-url --query value -o tsv)"
    export SECRET_KEY="\$(az keyvault secret show --vault-name $KV_NAME --name session-secret-key --query value -o tsv)"
    .venv/bin/uvicorn app.main:app --port 8000

  Tear it all down:
    az group delete --name $RG --yes --no-wait
EOF
else
  echo "  Dry run only. Re-run with --apply to create."
fi
