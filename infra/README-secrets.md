# Production environment and Key Vault

Production uses Azure Key Vault `nokvo-dine-kv-82cdcc` in
`rg-nokvo-dine-test`, `centralindia`. The application runs on the DigitalOcean
droplet and receives its environment from `/opt/nokvo/.env.prod`.

## Adding a variable

Add the variable and its production value to **the droplet's**
`/opt/nokvo/.env.prod`, then deploy `main` as usual. For example:

```dotenv
NEW_PROVIDER_TOKEN='the-production-value'
```

Every deployment discovers all variables in this file, including configuration
such as `SMTP_HOST` and `NEXT_PUBLIC_IMAGE_HOST`. `NEW_PROVIDER_TOKEN` maps to
the Key Vault name `new-provider-token`: lowercase, with underscores replaced
by hyphens. Existing aliases in `infra/secrets.map` are retained, including
`SECRET_KEY` -> `session-secret-key`. No map edit is needed for a new variable.

The deployment:

1. Parses and validates the complete file and checks for name collisions.
2. Reads each corresponding secret from Key Vault.
3. Creates missing secrets using the file's values, then reads them back.
4. Atomically updates `.env.prod` with vault values, with file mode `0600`.
5. Builds the frontend, migrates the database, and starts the containers.

The first deployment with this behavior imports all previously unmanaged
variables. Empty assignments (`OPTIONAL_SETTING=`) are included. Existing
vault values always win, including the value of a newly discovered variable
whose secret already exists. Repeated deployments do not create new versions
of existing secrets. Removing a variable from the file does not delete its
secret from Key Vault; unmapped secrets absent from the file are not loaded.

**Local laptop `.env.prod` files are not uploaded by GitHub Actions.** Env files
remain excluded from Git, rsync, and Docker images. Editing an example file
does not change production values.

## Values and failures

Use uppercase environment variable names. Values are literal: the sync does
not expand `$OTHER_VARIABLE`, `${OTHER_VARIABLE}`, or shell commands. Dotenv
quotes, inline comments, `export`, JSON strings, spaces, empty values, and
quoted multiline values are supported. The generated file escapes values for
Docker Compose. Duplicate keys, malformed assignments, unsupported control
characters, and conflicting secret names fail before any upload.

Missing credentials, denied reads or writes, and network errors fail the
deployment. The sync is mandatory, with no skip when `AZURE_CLIENT_ID` is
unset. A sync failure does not run migrations, restart the running services,
or invoke the workflow's rollback step. The app does not contact Key Vault
at startup or during requests.

All reads are checked before uploading anything. If a later upload fails,
earlier successful uploads remain in the vault, while `.env.prod` remains
unchanged; retrying imports only the remaining missing secrets. A concurrent
edit detected before the local file write aborts the sync instead of replacing
that edit. Logs contain names and counts, never secret values or API bodies.

GitHub production deployments are serialized. Run manual deployments and
first-time imports separately from other secret writers. Key Vault's
[Set Secret API](https://learn.microsoft.com/en-us/rest/api/keyvault/secrets/set-secret/set-secret)
creates a new version when a name exists and has no atomic create-if-absent
option. The sync rechecks each missing name immediately before creating it,
but an independent writer can still race that final check.

## Deployment permissions

The deployment identity needs permission to **read and set** secrets. Its old
`Key Vault Secrets User` role alone cannot upload new variables.

The checked-in custom role grants only `getSecret` and `setSecret`, scoped at
assignment to this vault. It grants no delete, purge, or permission-management
access. Azure's set permission also permits updates; preserving existing
values is enforced by the sync script. See Microsoft's
[Key Vault RBAC documentation](https://learn.microsoft.com/en-us/azure/key-vault/general/rbac-guide).

Run the one-time setup using an Azure CLI account permitted to create custom
roles and role assignments:

```bash
bash infra/configure-secret-sync.sh
```

This creates the role defined in `infra/key-vault-deploy-role.json` in Azure and
assigns it to the existing `nokvo-dine-deploy` service principal. It does not
rotate credentials or alter stored secret values. Allow Azure RBAC changes to
propagate before the first deployment that needs to create secrets.

| GitHub `production` setting | Kind |
| --- | --- |
| `AZURE_TENANT_ID` | Secret |
| `AZURE_CLIENT_ID` | Secret |
| `AZURE_CLIENT_SECRET` | Secret |
| `AZURE_KEY_VAULT=nokvo-dine-kv-82cdcc` | Variable |

These GitHub settings were recorded as configured on 2026-09-05. The deploy
application ID is `d4b62cdb-922d-4943-a9ac-2c6d7d6da589`. The custom read/set
role was created and assigned successfully by `configure-secret-sync.sh` on
2026-09-05. The setup command is retained for recovery or reapplying the
assignment. The new sync workflow still needs to be merged and deployed.

## Manual deployment and dry run

Both GitHub Actions and `scripts/deploy.sh` call `scripts/sync-secrets.sh`.
The wrapper builds a tooling image from the API Dockerfile to reuse its pinned
`python-dotenv` dependency. It does not install packages on the host, launch
the API, or parse the secrets through Compose before validation. Azure
credentials are passed by environment-variable name to the temporary container.

On the droplet, with the four Azure settings exported:

```bash
cd /opt/nokvo/app
bash scripts/sync-secrets.sh --dry-run
```

This reads the vault and reports names that would be created, without writing
the vault or the env file. The tooling image may still be built. A dry run
verifies reads but cannot prove write permission.

For direct use in a Python environment with `backend/requirements.txt` installed:

```bash
python scripts/pull-secrets.py /opt/nokvo/.env.prod --sync-new --dry-run
```

Without `--sync-new`, the Python script retains the mapped-only pull behavior.

## Rotating an existing value

Update the existing secret in Key Vault, then redeploy. Editing its value only
in `.env.prod` does not overwrite the vault's value. A running container gets
the new value when the deployment recreates it, not when the vault is edited.
Changes to `NEXT_PUBLIC_*` values are applied during the frontend rebuild.

## First deployment after the filename change

The GitHub workflow still migrates the old `/opt/nokvo/.env` automatically if
`.env.prod` does not exist. It backs up the old file as `.env.pre-split.<stamp>`,
merges `/opt/nokvo/app/.env` when present, and refuses duplicate keys before
committing the rename. If neither env file exists, provision `.env.prod` from
`.env.prod.example` with real production values first. The sync never creates
an incomplete environment file from the four legacy mappings alone.
