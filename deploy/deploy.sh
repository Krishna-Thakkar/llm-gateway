#!/usr/bin/env bash
# Updates the server to the latest commit on main. Usage: deploy/deploy.sh ubuntu@<server>
set -euo pipefail
host="${1:?usage: deploy/deploy.sh user@server}"

ssh "$host" bash -s <<'REMOTE'
set -euo pipefail
cd /opt/tomato
git pull --ff-only
sudo docker compose --env-file .env -f deploy/compose.yml up --build --detach --wait --remove-orphans
sudo docker image prune --force >/dev/null
git log -1 --format='Deployed %h: %s'
REMOTE
