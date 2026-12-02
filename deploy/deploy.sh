#!/usr/bin/env bash
# One-command deploy of StmtForge Cloud to a fresh Ubuntu/Debian VPS.
#   curl -fsSL https://raw.githubusercontent.com/madhav921/Card-Statement-Analyser/main/deploy/deploy.sh | sudo bash -s -- stmtforge.example.com you@example.com
# Re-run any time to upgrade (pulls the latest code, rebuilds, zero config loss).
set -euo pipefail
DOMAIN="${1:?usage: deploy.sh DOMAIN ACME_EMAIL}"
EMAIL="${2:?usage: deploy.sh DOMAIN ACME_EMAIL}"
DIR=/opt/stmtforge
REPO=${REPO:-https://github.com/madhav921/Card-Statement-Analyser}
BRANCH=${BRANCH:-main}

if ! command -v docker >/dev/null; then
  curl -fsSL https://get.docker.com | sh
fi
if command -v ufw >/dev/null; then ufw allow 22/tcp; ufw allow 80/tcp; ufw allow 443/tcp; ufw allow 443/udp; ufw --force enable; fi

if [ -d "$DIR/.git" ]; then git -C "$DIR" fetch --depth 1 origin "$BRANCH" && git -C "$DIR" reset --hard "origin/$BRANCH"
else git clone --depth 1 --branch "$BRANCH" "$REPO" "$DIR"; fi
cd "$DIR/deploy"

genkey() { head -c 32 /dev/urandom | base64 | tr '+/' '-_' | tr -d '=\n'; }
if [ ! -f .env ]; then
  cp .env.example .env
  sed -i "s|^DOMAIN=.*|DOMAIN=$DOMAIN|; s|^ACME_EMAIL=.*|ACME_EMAIL=$EMAIL|" .env
  sed -i "s|^STMTFORGE_SECRET_KEY=.*|STMTFORGE_SECRET_KEY=$(genkey)|" .env
  sed -i "s|^STMTFORGE_DATA_KEY=.*|STMTFORGE_DATA_KEY=$(genkey)|" .env
  sed -i "s|^POSTGRES_PASSWORD=.*|POSTGRES_PASSWORD=$(genkey)|" .env
  sed -i "s|^GRAFANA_PASSWORD=.*|GRAFANA_PASSWORD=$(genkey)|" .env
  chmod 600 .env
  echo ">> Created $DIR/deploy/.env with fresh secrets. BACK UP STMTFORGE_DATA_KEY."
fi
mkdir -p backups

docker compose build api
docker compose up -d --remove-orphans
echo ">> Waiting for https://$DOMAIN/health ..."
for i in $(seq 1 60); do
  if curl -fsS "https://$DOMAIN/health" >/dev/null 2>&1; then echo ">> Live: https://$DOMAIN"; break; fi
  sleep 5
done
grep -q '^GOOGLE_CLIENT_ID=.\+' .env || echo ">> Next: set GOOGLE_CLIENT_ID/SECRET in $DIR/deploy/.env, then: docker compose up -d"
echo ">> Claude connector URL: https://$DOMAIN/mcp"
