#!/usr/bin/env bash
# One-time Azure permission setup, using the operator's Azure CLI login.
set -euo pipefail
cd "$(dirname "$0")/.."

SUBSCRIPTION_ID=82cdccc8-4766-4436-8162-d67f956fbb25
VAULT_SCOPE="/subscriptions/$SUBSCRIPTION_ID/resourceGroups/rg-nokvo-dine-test/providers/Microsoft.KeyVault/vaults/nokvo-dine-kv-82cdcc"
DEPLOY_APP_ID=d4b62cdb-922d-4943-a9ac-2c6d7d6da589
ROLE_NAME="Nokvo Dine Production Secret Sync"

ROLE_ID=$(az role definition list --name "$ROLE_NAME" \
    --subscription "$SUBSCRIPTION_ID" --query '[0].name' -o tsv --only-show-errors)
if [ -z "$ROLE_ID" ]; then
    ROLE_ID=$(az role definition create --role-definition infra/key-vault-deploy-role.json \
        --subscription "$SUBSCRIPTION_ID" --query name -o tsv --only-show-errors)
else
    # Reconcile existing installations too: discovery now needs readMetadata.
    ROLE_DEFINITION=$(python3 -c '
import json, sys
from pathlib import Path
definition = json.loads(Path("infra/key-vault-deploy-role.json").read_text())
definition["id"] = sys.argv[1]
definition["roleName"] = definition.pop("Name")
print(json.dumps(definition))
' "/subscriptions/$SUBSCRIPTION_ID/providers/Microsoft.Authorization/roleDefinitions/$ROLE_ID")
    az role definition update --role-definition "$ROLE_DEFINITION" \
        --subscription "$SUBSCRIPTION_ID" --output none --only-show-errors
fi

DEPLOY_OBJECT_ID=$(az ad sp show --id "$DEPLOY_APP_ID" --query id -o tsv --only-show-errors)
ASSIGNMENT_COUNT=$(az role assignment list --assignee "$DEPLOY_OBJECT_ID" \
    --role "$ROLE_ID" --scope "$VAULT_SCOPE" --subscription "$SUBSCRIPTION_ID" \
    --query 'length(@)' -o tsv --only-show-errors)
if [ "$ASSIGNMENT_COUNT" -eq 0 ]; then
    az role assignment create --assignee-object-id "$DEPLOY_OBJECT_ID" \
        --assignee-principal-type ServicePrincipal --role "$ROLE_ID" \
        --scope "$VAULT_SCOPE" --subscription "$SUBSCRIPTION_ID" \
        --output none --only-show-errors
fi
echo "Production deploy identity can list, read and set secrets in nokvo-dine-kv-82cdcc."
