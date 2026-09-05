#!/usr/bin/env bash
#
# Create the production droplet, its firewall, and the Spaces bucket.
#
#   ./scripts/provision.sh
#
# ⚠️ IDEMPOTENT. Every step checks before it creates, so a half-finished run is
# resumed rather than duplicated — which matters because these are billable and
# a second droplet is a second invoice nobody notices for a month.
#
# ⚠️ THE FIREWALL IS THE SECURITY CONTROL, NOT CLOUDFLARE. Cloudflare in front
# absorbs floods only if the origin cannot be reached around it, and a droplet's
# IP leaks constantly: certificate transparency logs, old DNS records, any
# outbound request the box makes. Cloudflare without origin lockdown is a front
# door with the back door open. `--cloudflare-only` is what closes it.

set -euo pipefail

NAME=${NAME:-nokvo-dine}
REGION=${REGION:-blr1}
SIZE=${SIZE:-s-2vcpu-4gb}
BUCKET=${BUCKET:-nokvo-dine-media}
# ⚠️ PLAIN 24.04 LTS, NOT THE MARKETPLACE DOCKER IMAGE. That one is Docker on
# Ubuntu 22.04 despite its name, and 24.04 is supported two years longer.
# `deploy/cloud-init.yml` installs Docker, creates the non-root deploy user and
# hardens sshd on first boot.
IMAGE=${IMAGE:-ubuntu-24-04-x64}

need() { command -v "$1" >/dev/null || { echo "missing: $1" >&2; exit 1; }; }
need doctl; need curl

# ---------------------------------------------------------------- ssh key
KEY_ID=$(doctl compute ssh-key list --format ID,Name --no-header \
  | awk -v n="$NAME" '$2 == n {print $1}' | head -1)
if [ -z "$KEY_ID" ]; then
  echo "==> No SSH key named '$NAME' on the account."
  echo "    Add one first:  doctl compute ssh-key import $NAME --public-key-file ~/.ssh/id_ed25519.pub"
  exit 1
fi

# ---------------------------------------------------------------- droplet
IP=$(doctl compute droplet list --format Name,PublicIPv4 --no-header \
  | awk -v n="$NAME" '$1 == n {print $2}' | head -1)
if [ -z "$IP" ]; then
  echo "==> Creating droplet $NAME ($SIZE, $REGION)"
  # The public key is substituted in rather than committed, so the repository
  # never carries a key that authorises anything.
  CLOUD_INIT=$(mktemp)
  trap 'rm -f "$CLOUD_INIT"' EXIT
  sed "s|SSH_PUBLIC_KEY_PLACEHOLDER|$(cat "${PUBKEY:-$HOME/.ssh/nokvo_dine_deploy.pub}")|" \
    deploy/cloud-init.yml > "$CLOUD_INIT"
  doctl compute droplet create "$NAME" \
    --image "$IMAGE" --size "$SIZE" --region "$REGION" \
    --ssh-keys "$KEY_ID" --enable-monitoring --enable-private-networking \
    --user-data-file "$CLOUD_INIT" --wait
  IP=$(doctl compute droplet list --format Name,PublicIPv4 --no-header \
    | awk -v n="$NAME" '$1 == n {print $2}' | head -1)
else
  echo "==> Droplet $NAME already exists at $IP"
fi
echo "    ip: $IP"

# ---------------------------------------------------------------- firewall
FW_ID=$(doctl compute firewall list --format ID,Name --no-header \
  | awk -v n="$NAME-fw" '$2 == n {print $1}' | head -1)
if [ -z "$FW_ID" ]; then
  echo "==> Creating firewall"
  # Cloudflare publishes its egress ranges; only they may reach 443.
  # ⚠️ EACH RANGE NEEDS ITS OWN `address:` KEY. doctl takes
  # `address:A,address:B`, not a bare comma-separated list — a plain join is
  # rejected with "must be a key:value pair", which reads like a quoting
  # problem rather than a schema one.
  CF_V4=$(curl -fsS https://www.cloudflare.com/ips-v4 | sed 's/^/address:/' | paste -sd, -)
  CF_V6=$(curl -fsS https://www.cloudflare.com/ips-v6 | sed 's/^/address:/' | paste -sd, -)
  MY_IP=$(curl -fsS -4 https://ifconfig.me)

  # ⚠️ PORT 80 IS OPEN TO CLOUDFLARE TOO, and it is not redundant: Caddy needs
  # it to answer the ACME HTTP-01 challenge when it first issues a certificate.
  # Closing it makes TLS provisioning fail in a way that looks like a DNS
  # problem.
  doctl compute firewall create \
    --name "$NAME-fw" \
    --inbound-rules "protocol:tcp,ports:22,address:${MY_IP}/32 protocol:tcp,ports:443,${CF_V4},${CF_V6} protocol:tcp,ports:80,${CF_V4},${CF_V6}" \
    --outbound-rules "protocol:tcp,ports:all,address:0.0.0.0/0,address:::/0 protocol:udp,ports:all,address:0.0.0.0/0,address:::/0 protocol:icmp,address:0.0.0.0/0,address:::/0" \
    --droplet-ids "$(doctl compute droplet list --format Name,ID --no-header | awk -v n="$NAME" '$1 == n {print $2}')"
else
  echo "==> Firewall $NAME-fw already exists"
fi

# ---------------------------------------------------------------- database
CLUSTER=$(doctl databases list --format ID,Name --no-header \
  | awk '$2 == "nokvo-pg" {print $1}' | head -1)
if [ -n "$CLUSTER" ]; then
  echo "==> Allowing the droplet to reach Postgres"
  # ⚠️ BY DROPLET ID, NOT BY IP. DO resolves it to the private address and keeps
  # it correct if the droplet is rebuilt; an IP rule silently stops matching.
  DID=$(doctl compute droplet list --format Name,ID --no-header | awk -v n="$NAME" '$1 == n {print $2}')
  doctl databases firewalls append "$CLUSTER" --rule "droplet:$DID" 2>/dev/null \
    || echo "    (already trusted)"
fi

# ---------------------------------------------------------------- spaces
#
# ⚠️ THE KEY CAN BE CREATED HERE; THE BUCKET CANNOT. `doctl spaces` manages keys
# only, and a scoped Spaces key — even with `permission=fullaccess` — is refused
# `CreateBucket` with AccessDenied, because creating one is a control-plane
# action rather than an S3 one. Verified, not assumed. The bucket is two clicks
# in the console and the key below works against it the moment it exists.
if doctl spaces keys list --format Name --no-header 2>/dev/null | grep -qx "$BUCKET"; then
  echo "==> Spaces key $BUCKET already exists"
else
  echo "==> Creating Spaces key $BUCKET"
  doctl spaces keys create "$BUCKET" --grants 'bucket=;permission=fullaccess' \
    --output json > /dev/null 2>&1 \
    && echo "    created — read the secret from the console, it is shown once" \
    || echo "    (already exists)"
fi

cat <<DONE

==> Provisioned.

    droplet   $NAME  $IP
    firewall  22 from $(curl -fsS -4 https://ifconfig.me), 80/443 from Cloudflare only
    bucket    $BUCKET ($REGION)

    Next, and none of it is automatable from here:
      1. Point dine.nokvo.org at $IP in Cloudflare, PROXIED (orange cloud).
      2. Cloudflare SSL/TLS mode: Full (strict). Not Flexible — see README §70.
      3. CREATE THE BUCKET in the console (doctl cannot — see the script).
         Spaces -> Create -> $BUCKET, region $REGION, restrict file listing ON.
      4. Enable its CDN and note the endpoint.
      5. Put /opt/nokvo/.env.prod on the droplet, chmod 600, ENVIRONMENT=production.
DONE
