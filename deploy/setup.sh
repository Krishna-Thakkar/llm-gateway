#!/usr/bin/env bash
# Prepares a new Ubuntu server. The user must be root or have sudo.
# Usage: deploy/setup.sh ubuntu@<server>
set -euo pipefail
host="${1:?usage: deploy/setup.sh user@server}"
# Without the user name that some people have in their remote URL.
repo="$(git remote get-url origin | sed 's#//[^/]*@#//#')"

ssh "$host" bash -s -- "$repo" <<'REMOTE'
set -euo pipefail
command -v docker >/dev/null || curl -fsSL https://get.docker.com | sudo sh
sudo ufw allow OpenSSH
sudo ufw allow 80
sudo ufw allow 443
sudo ufw --force enable
sudo mkdir -p /opt/tomato
sudo chown "$(id -un)" /opt/tomato
[ -d /opt/tomato/.git ] || git clone "$1" /opt/tomato
REMOTE

echo "Ready. Now copy your settings: scp .env $host:/opt/tomato/.env"
