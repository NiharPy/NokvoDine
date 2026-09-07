# Production environment and Key Vault

Production uses Azure Key Vault `nokvo-dine-kv-82cdcc` in
`rg-nokvo-dine-test`, `centralindia`. The application runs on the DigitalOcean
droplet and receives its environment from `/opt/nokvo/.env.prod`. Its database
is **DigitalOcean Managed PostgreSQL `nokvo-pg`, database `nokvo_prod`**, accessed
through the cluster's private hostname on port `25060` with `ssl=require`.

The vault's `database-url` secret must hold this production connection. The
Azure `nokvo-dine-pg-test` server is a separate test database. Production sync
checks the resolved connection against `infra/production-database.json` before
uploading variables or replacing the env file, so a wrong host, database,
environment or TLS setting stops the deployment. Only connection credentials
belong in Key Vault; the checked-in policy contains no credentials.

## Adding a variable

Add the secret in Azure Key Vault, give it the tag
**`nokvo-environment=production`**, then deploy `main` as usual. No edit on the
droplet or to `infra/secrets.map` is needed. For example, in Azure Portal:

| Secret field | Value |
| --- | --- |
| Name | `new-provider-token` |
| Value | Your production token |
| Tag name | `nokvo-environment` |
| Tag value | `production` |

This becomes `NEW_PROVIDER_TOKEN` in `/opt/nokvo/.env.prod` and the API's
environment on the next successful deployment. Secret names become uppercase
with hyphens replaced by underscores. Use names that produce a valid uppercase
environment variable; names starting with a digit are refused.

For edits, create a new version of the **same secret** with the new value.
The next deployment fetches that value and recreates affected containers.
Already managed variables do not need a tag to keep receiving updates.
Keep the production tag on new versions so discovery also works if the name
is absent from the server's file.

Every deployment discovers all production-tagged secrets across all vault
pages, plus every variable already in the server's file. Configuration such as
`SMTP_HOST` and `NEXT_PUBLIC_IMAGE_HOST` follows the same rules as credentials.
Existing aliases in `infra/secrets.map` are retained, including
`session-secret-key` -> `SECRET_KEY`. DigitalOcean Spaces is explicitly mapped
there as `spaces-key`, `spaces-secret`, `spaces-bucket` and `spaces-region`, so
KYC storage cannot be silently omitted from a fresh production env file. Untagged
secrets that are neither mapped nor present in the server's file are left alone;
this avoids importing unrelated credentials such as the Event Hubs listen policy.

The deployment:

1. Parses the server's file, lists production-tagged secrets, and checks for
   name collisions before any write.
2. Reads each corresponding secret from Key Vault, including newly discovered
   names that do not yet exist on the server.
3. For existing host variables only, creates missing secrets using the file's
   values, then reads them back.
4. Atomically updates `.env.prod` with vault values, with file mode `0600`.
5. Builds the frontend, migrates the database, and starts the containers.

The earlier host-file import remains supported: a new variable added directly
to `/opt/nokvo/.env.prod` is uploaded if its vault secret does not exist. Empty
assignments (`OPTIONAL_SETTING=`) are included. Vault values always win, so
editing an existing value only in the server's file does not rotate it.
Repeated deployments do not create new versions of existing secrets.

Sync adds and updates; it does not delete variables or vault secrets. Removing
a tag alone does not remove an already imported variable, because it is now
known from the host file. To retire a variable, remove it from the host file,
remove its production tag, and remove any explicit map entry. Deleting a vault
secret alone is not a removal mechanism: the legacy host import may attempt to
recreate it. A tagged secret deleted during discovery causes that sync to fail.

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

Missing credentials, denied lists, reads or writes, and network errors fail the
deployment. The sync is mandatory, with no skip when `AZURE_CLIENT_ID` is
unset. A sync failure does not run migrations, restart the running services,
or invoke the workflow's rollback step. The app does not contact Key Vault
at startup or during requests.
Build and migration failures also leave running containers alone; recovery
only runs after the restart/readiness phase has started.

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

The deployment identity needs permission to **list, read and set** secrets.
The `Key Vault Secrets User` role covers discovery and reads but cannot upload
new host variables.

The checked-in custom role grants `readMetadata`, `getSecret` and `setSecret`,
scoped at assignment to this vault. It grants no delete, purge, or
permission-management access. Azure's set permission also permits updates;
preserving existing values is enforced by the sync script. See Microsoft's
[Key Vault RBAC documentation](https://learn.microsoft.com/en-us/azure/key-vault/general/rbac-guide).
Discovery uses the paginated
[Get Secrets API](https://learn.microsoft.com/en-us/rest/api/keyvault/secrets/get-secrets/get-secrets),
which returns secret metadata and tags; values are fetched separately.

Run the one-time setup using an Azure CLI account permitted to create custom
roles and role assignments:

```bash
bash infra/configure-secret-sync.sh
```

This creates **or updates** the role defined in
`infra/key-vault-deploy-role.json` in Azure and assigns it to the existing
`nokvo-dine-deploy` service principal when necessary. Rerun it once for an
installation using the older custom read/set role so discovery has
`readMetadata` permission. It does not rotate credentials or alter stored
secret values. Allow Azure RBAC changes to propagate before deploying.

| GitHub `production` setting | Kind |
| --- | --- |
| `AZURE_TENANT_ID` | Secret |
| `AZURE_CLIENT_ID` | Secret |
| `AZURE_CLIENT_SECRET` | Secret |
| `AZURE_KEY_VAULT=nokvo-dine-kv-82cdcc` | Variable |

These GitHub settings were recorded as configured on 2026-09-05. The deploy
application ID is `d4b62cdb-922d-4943-a9ac-2c6d7d6da589`. The custom read/set
role was created and assigned successfully by `configure-secret-sync.sh` on
2026-09-05. That historical setup predates the `readMetadata` addition; the
updated role definition must be applied for deployments relying on this custom
role alone. The discovery changes still need to be merged and deployed.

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

This discovers production secrets and reads the vault, reporting names that
would be created without writing the vault or the env file. The tooling image
may still be built. A dry run verifies listing and reads but cannot prove write
permission.

For direct use in a Python environment with `backend/requirements.txt` installed:

```bash
python scripts/pull-secrets.py /opt/nokvo/.env.prod --sync-new --discover-vault \
  --database-policy infra/production-database.json --dry-run
```

`--sync-new` discovers and imports host variables. `--discover-vault` also
discovers tagged production secrets. Without either flag, the Python script
retains the mapped-only pull behavior. Both deployment entry points enable
both flags automatically.
They also pass the production database policy automatically.

## Rotating an existing value

Update the existing secret in Key Vault, then redeploy. Editing its value only
in `.env.prod` does not overwrite the vault's value. A running container gets
the new value when the deployment recreates it, not when the vault is edited.
Changes to `NEXT_PUBLIC_*` values are applied during the frontend rebuild.
New frontend build variables still need to be wired into the Dockerfile and
Compose build arguments; environment sync alone cannot teach the application
to consume a new setting. The existing `NEXT_PUBLIC_IMAGE_HOST` is wired in.

## First deployment after the filename change

The GitHub workflow still migrates the old `/opt/nokvo/.env` automatically if
`.env.prod` does not exist. It backs up the old file as `.env.pre-split.<stamp>`,
merges `/opt/nokvo/app/.env` when present, and refuses duplicate keys before
committing the rename. If neither env file exists, provision `.env.prod` from
`.env.prod.example` with real production values first. The sync never creates
an incomplete environment file from the four legacy mappings alone.
