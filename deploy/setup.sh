#!/usr/bin/env bash
# Prepares a new Ubuntu server. Usage: deploy/setup.sh root@<server>
set -euo pipefail
host="${1:?usage: deploy/setup.sh user@server}"
repo="$(git remote get-url origin)"

ssh "$host" bash -s -- "$repo" <<'REMOTE'
set -euo pipefail
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sh
ufw allow OpenSSH
ufw allow 80
ufw allow 443
ufw --force enable
[ -d /opt/tomato ] || git clone "$1" /opt/tomato
REMOTE

echo "Ready. Now copy your settings: scp .env $host:/opt/tomato/.env"
