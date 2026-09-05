# Secrets, from Key Vault

Production secrets live in **Azure Key Vault `nokvo-dine-kv-82cdcc`**
(`rg-nokvo-dine-test`, `centralindia`) and are written into `/opt/nokvo/.env.prod` by
the deploy. Nothing is edited on the droplet by hand any more.

Read README §90 for why it is deploy-time rather than boot-time. In short: the
app runs on a DigitalOcean droplet and the vault is on Azure, so fetching at
container start would mean a cross-cloud network problem stops the product
taking orders. A fetch failure here fails the *deploy* instead, with a person
watching, and the running containers keep serving.

---

## The one-time move: `/opt/nokvo/.env` → `/opt/nokvo/.env.prod`

Dev and prod were split by filename: a developer's machine reads `.env.dev`,
the droplet reads `.env.prod`, and neither is called `.env` any more.

**There is nothing to do. The deploy performs this move itself**, in the "Move
the environment file into place, once" step of `.github/workflows/deploy.yml`.
Deploy `main` as usual and read on only if it fails.

⚠️ **It is deliberately not a manual step, and the first draft of this document
got that wrong.** It said to SSH in and run four commands — and the first person
to try ran them on a laptop, where `cd /opt/nokvo` failed, the rest of the
sequence carried on in the checkout, and `mv .env .env.prod` hit a local file
holding a live WhatsApp token. Nothing was lost, but nothing about that was
lucky by design. The self-hosted runner **is** the droplet: it is already root
there, already authorised to restart the product, and cannot be in the wrong
directory. Handing a human a `cd` into a path that exists on exactly one machine
is how you get that machine confused with another one. This is the same
argument `scripts/pull-secrets.py` makes about the vault — see README §90.

What the step does, in order:

1. **Nothing, if `/opt/nokvo/.env.prod` already exists.** Idempotent, so it
   stays in the workflow rather than being a one-shot somebody must delete.
2. Copies the original to `/opt/nokvo/.env.pre-split.<timestamp>`, mode 600.
   This file was never in git; a backup is the only way back.
3. Builds the merged result in `.env.prod.new`, folding in `/opt/nokvo/app/.env`
   if it is still there — inserting a newline first if the original lacks a
   trailing one, or the last variable of one file and the first of the other
   would land on a single line.
4. **Refuses if any variable would be defined twice**, naming the keys, having
   changed nothing. Last-wins is deterministic but it is not obviously *right*,
   and choosing for you is how a certificate ends up on the wrong `DOMAIN`.
5. Commits with one `mv`, then removes `/opt/nokvo/.env` and
   `/opt/nokvo/app/.env`.

⚠️ **Step 3 builds a temporary rather than appending in place, and that is not
fastidiousness.** The version that appended straight onto `.env` and *then*
checked left the file half-merged on failure — so the next deploy appended
`app/.env` a second time and failed identically. Not a failed migration: one
that could never succeed, getting worse on every attempt.

⚠️ **The two droplet env files become one.** `/opt/nokvo/app/.env` held the
compose interpolation values (`DOMAIN`, `NEXT_PUBLIC_IMAGE_HOST`,
`GRAFANA_ADMIN_PASSWORD`) because Compose auto-loads a file called exactly
`.env` from the project directory. Once the secrets file is no longer called
`.env`, every `docker compose` call has to pass `--env-file` anyway — so it
passes the one file, and the second stops existing.

If step 4 stops the deploy, the fix is on the droplet and the deploy is safe to
re-run afterwards:

```bash
ssh root@<droplet>
cd /opt/nokvo || exit 1          # `|| exit 1`: this path is droplet-only
grep -n '^DOMAIN=' .env app/.env  # or whichever key it named
```

Remove the wrong line from whichever file has it, then re-run the deploy.


## Status — done on 2026-09-05

| | |
|---|---|
| Service principal | `nokvo-dine-deploy`, appId `d4b62cdb-922d-4943-a9ac-2c6d7d6da589` |
| Role | `Key Vault Secrets User` on `nokvo-dine-kv-82cdcc` |
| GitHub `production` secrets | `AZURE_TENANT_ID`, `AZURE_CLIENT_ID`, `AZURE_CLIENT_SECRET` |
| GitHub `production` variable | `AZURE_KEY_VAULT=nokvo-dine-kv-82cdcc` |
| Verified | read 4 secrets from the live vault with `--dry-run` |

The client secret exists only in GitHub's production environment. It cannot be
read back from there, and no copy was kept — losing it means
`az ad app credential reset --id d4b62cdb-922d-4943-a9ac-2c6d7d6da589`, not
another look.

⚠️ **Read-only, verified from the role definition rather than assumed:**

```
Key Vault Secrets User      secrets/getSecret, secrets/readMetadata
Key Vault Secrets Officer   secrets/*                 ← what was NOT granted
```

The deploy step is no longer skipped: `secrets.AZURE_CLIENT_ID` is set, so the
next deploy to `main` will fetch and write `/opt/nokvo/.env.prod`.

---

## The setup, for reference or a second environment

### 1. A machine identity

The vault's only role assignment today is to a **human** — `provision-test.sh`
grants `Key Vault Secrets Officer` to `az ad signed-in-user`. A deploy cannot
use that.

```bash
SUB=82cdccc8-4766-4436-8162-d67f956fbb25
VAULT=nokvo-dine-kv-82cdcc
RG=rg-nokvo-dine-test

az ad sp create-for-rbac \
  --name nokvo-dine-deploy \
  --role "Key Vault Secrets User" \
  --scopes "/subscriptions/$SUB/resourceGroups/$RG/providers/Microsoft.KeyVault/vaults/$VAULT"
```

⚠️ **`Secrets User`, not `Secrets Officer`.** The deploy only ever reads. An
Officer can also write and delete, and a credential that sits on a build runner
should not be able to empty the vault.

⚠️ **The `password` it prints is shown once.** There is no way to read it back;
losing it means `az ad app credential reset`, not another look.

### 2. Give them to GitHub

Repository → Settings → Environments → **production**:

| kind | name | value |
|---|---|---|
| secret | `AZURE_TENANT_ID` | the `tenant` from the output above |
| secret | `AZURE_CLIENT_ID` | the `appId` |
| secret | `AZURE_CLIENT_SECRET` | the `password` |
| variable | `AZURE_KEY_VAULT` | `nokvo-dine-kv-82cdcc` |

⚠️ **The deploy step is skipped while `AZURE_CLIENT_ID` is empty.** That guard
is deliberate: without it, merging the step would break every deploy from that
moment until somebody finished a task in the Azure portal.

---

## Moving a secret into the vault

One line at a time. Anything not in `infra/secrets.map` keeps whatever
`/opt/nokvo/.env.prod` already holds, so this is never a big-bang cutover.

```bash
az keyvault secret set --vault-name nokvo-dine-kv-82cdcc \
    --name smtp-password --value 'the-value'
```

Then add the mapping and deploy:

```
smtp-password    SMTP_PASSWORD
```

⚠️ **A name in the map must exist in the vault.** `pull-secrets.py` refuses the
whole deploy rather than skipping a missing one — a silently skipped secret is
how a container boots with a stale value that nothing reports.

## Rotating one

```bash
az keyvault secret set --vault-name nokvo-dine-kv-82cdcc \
    --name session-secret-key --value 'the-new-value'
```

…then redeploy. ⚠️ **The vault is the source of truth, but a running container
is not re-read.** `env_file` is applied when a container is CREATED, so a
rotation reaches production on the next deploy and not before. That is the
trade this model makes on purpose; see README §90.

## Checking without changing anything

On the droplet, or anywhere with the four variables exported:

```bash
python3 scripts/pull-secrets.py /opt/nokvo/.env.prod --dry-run
```

It reports which secrets it could read and writes nothing. It never prints a
value — not on success, not in an error, not in a dry run.

---

## Next: SMTP, so nobody has to SSH into the droplet

This is the change that motivated the whole model. The mail credentials are
still only in `backend/.env.dev` on a laptop, so production sends nothing.

⚠️ **Put the values in the vault FIRST, then add the map lines.**
`pull-secrets.py` refuses the whole deploy if a mapped name is missing, so the
order matters — map lines before vault entries would break the next deploy.

```bash
V=nokvo-dine-kv-82cdcc
az keyvault secret set --vault-name $V --name smtp-host       --value 'smtp.gmail.com'
az keyvault secret set --vault-name $V --name smtp-port       --value '587'
az keyvault secret set --vault-name $V --name smtp-use-tls    --value 'true'
az keyvault secret set --vault-name $V --name smtp-username   --value 'officialnokvo@nokvo.org'
az keyvault secret set --vault-name $V --name smtp-password   --value '<the app password, no spaces>'
az keyvault secret set --vault-name $V --name smtp-from-email --value 'officialnokvo@nokvo.org'
az keyvault secret set --vault-name $V --name smtp-from-name  --value 'NOKVO Dine'
```

Then append to `infra/secrets.map`:

```
smtp-host          SMTP_HOST
smtp-port          SMTP_PORT
smtp-use-tls       SMTP_USE_TLS
smtp-username      SMTP_USERNAME
smtp-password      SMTP_PASSWORD
smtp-from-email    SMTP_FROM_EMAIL
smtp-from-name     SMTP_FROM_NAME
```

…and deploy. The rebuild recreates the api container, which is what makes
`env_file` take effect. Then, on the droplet:

```bash
docker compose -f docker-compose.prod.yml exec api \
    python -m app.mailcheck officialnokvo@nokvo.org
```

⚠️ **Only `smtp-password` is a secret; the other six are configuration.** They go
in the vault anyway because the vault is now the DELIVERY mechanism, not just
the safe — it is what gets a value onto the droplet without anyone opening an
SSH session. That is the point of the model, and splitting these across two
places would put half the mail config back where it was.

⚠️ **`smtp-from-name` is `Nokvo One` in `backend/.env.dev`** — the other product's
name, on NOKVO Dine's mail. The command above sets `NOKVO Dine`; use whichever
is intended, but decide it here rather than inheriting it.
