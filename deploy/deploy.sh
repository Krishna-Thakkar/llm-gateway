#!/usr/bin/env bash
# Updates the server to the latest commit on main. Usage: deploy/deploy.sh ubuntu@<server>
set -euo pipefail
host="${1:?usage: deploy/deploy.sh user@server}"

ssh "$host" bash -s <<'REMOTE'
set -euo pipefail
cd /opt/tomato
git pull --ff-only
compose() { sudo docker compose --env-file .env -f deploy/compose.yml "$@"; }
if ! compose up --build --detach --wait --remove-orphans; then
  echo "A service did not start. The last lines of every log:"
  compose logs --tail 12
  exit 1
fi
# Applies a changed Caddyfile without closing connections. The rest of this script is on stdin.
compose exec -T caddy caddy reload --config /etc/caddy/Caddyfile </dev/null
sudo docker image prune --force >/dev/null
git log -1 --format='Deployed %h: %s'
REMOTE
