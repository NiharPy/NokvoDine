#!/usr/bin/env bash
# Render /opt/nokvo/alertmanager.yml from /opt/nokvo/.env.prod.
#
# ⚠️ IN THE API IMAGE, FOR THE SAME REASON `scripts/sync-secrets.sh` IS: the
# droplet has no virtualenv and the renderer needs python-dotenv, which that
# image already carries. Copying the idiom rather than inventing a second one.
#
# ⚠️ AS ROOT, UNLIKE `sync-secrets.sh`, AND DELIBERATELY. That script passes
# `--user $(id -u)` because it only has to write a file the deploy user owns.
# This one has to hand the result to uid 65534 — the user `prom/alertmanager`
# runs as — so that a 0600 file holding the SMTP password is still readable by
# the one process that needs it. A non-root container cannot chown, and the
# renderer would fall back to 0644.
set -euo pipefail

cd "$(dirname "$0")/.."
ENV_PROD=/opt/nokvo/.env.prod

if [ ! -f "$ENV_PROD" ]; then
    echo "refused: $ENV_PROD does not exist on this host" >&2
    exit 1
fi

docker build -f backend/Dockerfile -t nokvo-secrets-sync .
docker run --rm \
    --user 0:0 \
    --volume /opt/nokvo:/opt/nokvo \
    --workdir /opt/nokvo/app --entrypoint python \
    nokvo-secrets-sync scripts/render-alertmanager.py \
    --env-file "$ENV_PROD" \
    --template /opt/nokvo/app/deploy/alertmanager/alertmanager.yml.template \
    --out /opt/nokvo/alertmanager.yml "$@"
