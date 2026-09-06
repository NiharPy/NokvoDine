#!/usr/bin/env bash
# Run the deploy sync with the API image's existing python-dotenv dependency.
set -euo pipefail

cd "$(dirname "$0")/.."
ENV_PROD=/opt/nokvo/.env.prod

for name in AZURE_TENANT_ID AZURE_CLIENT_ID AZURE_CLIENT_SECRET AZURE_KEY_VAULT; do
    if [ -z "${!name:-}" ]; then
        echo "refused: $name is required for production secret sync" >&2
        exit 1
    fi
done
if [ ! -f "$ENV_PROD" ]; then
    echo "refused: $ENV_PROD does not exist on this host" >&2
    exit 1
fi

# Avoid loading .env.prod through Compose before our validator: Compose syntax
# errors can echo the offending line, which may contain a secret.
docker build -f backend/Dockerfile -t nokvo-secrets-sync .
docker run --rm --user "$(id -u):$(id -g)" \
    --env AZURE_TENANT_ID --env AZURE_CLIENT_ID \
    --env AZURE_CLIENT_SECRET --env AZURE_KEY_VAULT \
    --volume /opt/nokvo:/opt/nokvo \
    --workdir /opt/nokvo/app --entrypoint python \
    nokvo-secrets-sync scripts/pull-secrets.py "$ENV_PROD" --sync-new --discover-vault \
    --database-policy infra/production-database.json "$@"
