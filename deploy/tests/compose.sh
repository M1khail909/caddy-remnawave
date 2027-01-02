#!/usr/bin/env bash
# Isolated GitHub runner. Serve synthetic sites locally with a short-lived internal CA.
set -euo pipefail
export TEST_IMAGE=${1:?image required}
export AUTHP_ADMIN_USER=operator AUTHP_ADMIN_EMAIL=operator@example.test
AUTHP_ADMIN_SECRET=$(openssl rand -hex 14)
export AUTHP_ADMIN_SECRET
project=$(mktemp -d)
cp deploy/{probes,update}.sh deploy/authcheck.py deploy/maintenance.py "$project/"
PYTHONDONTWRITEBYTECODE=1 python3 - "$project/fixture" <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, "deploy")
from install import portal_config
Path(sys.argv[1]).write_text(portal_config(Path("deploy/tests/edge.caddyfile").read_text()))
PY
sed -e '1a\    local_certs\n    skip_install_trust' \
    -e 's/subscriptions:80/127.0.0.1:8082/' "$project/fixture" > "$project/Caddyfile.new"
cd "$project"
cat >> Caddyfile.new <<'EOF'
:8082 {
    bind 127.0.0.1
    respond "subscription"
}
EOF
cat >compose.yaml <<'EOF'
services:
  remnawave-caddy:
    image: ${CADDY_CANDIDATE:-caddy-remnawave:active}
    pull_policy: never
    environment:
      - AUTHP_ADMIN_USER
      - AUTHP_ADMIN_EMAIL
      - AUTHP_ADMIN_SECRET
      - AUTH_TOKEN_LIFETIME=3600
      - REMNAWAVE_PANEL_DOMAIN=panel.example.test
      - REMNAWAVE_CUSTOM_LOGIN_ROUTE=entry
    ports:
      - 127.0.0.1:443:443
    volumes:
      - ./Caddyfile.new:/etc/caddy/Caddyfile:ro
      - data:/data
volumes:
  data:
EOF
export COMPOSE_PROJECT_NAME="ci-proxy-$GITHUB_RUN_ID"
trap 'docker compose down -v' EXIT
printf 'FROM %s\nLABEL ci.previous=true\n' "$TEST_IMAGE" | docker build --provenance=false -t caddy-remnawave:active -
docker compose up -d
export CURL_CA_BUNDLE="$PWD/root.crt"
for attempt in {1..15}; do
  sleep 1
  if docker compose cp remnawave-caddy:/data/caddy/pki/authorities/local/root.crt ./root.crt && bash probes.sh; then break; fi
done
[[ -s caddy-probes.txt ]]
# Break only the live candidate's realm assignment. HTTPS / must stay identical.
cp Caddyfile.new working.conf
original=$(docker inspect -f '{{.Image}}' "$(docker compose ps -q remnawave-caddy)")
export original
docker() {
  if [[ $1 == pull ]]; then
    command docker tag "$TEST_IMAGE" "$2"
  elif [[ $1 == compose && $2 == up && -n ${BREAK_AUTH:-} ]]; then
    if [[ $(command docker image inspect -f '{{.Id}}' caddy-remnawave:active) != "$original" ]]; then
      sed '/request_header @legacy_local_key/d' working.conf > Caddyfile.new
    else
      cp working.conf Caddyfile.new
    fi
    command docker "$@"
  else
    command docker "$@"
  fi
}
export -f docker
if BREAK_AUTH=yes bash update.sh; then exit 1; fi
[[ $(docker inspect -f '{{.Image}}' "$(docker compose ps -q remnawave-caddy)") == "$original" ]]
[[ $(docker image inspect -f '{{.Id}}' caddy-remnawave:rejected) == "$(docker image inspect -f '{{.Id}}' "$TEST_IMAGE")" ]]
docker image rm caddy-remnawave:rejected
bash update.sh
bash probes.sh
[[ $(docker image inspect -f '{{.Id}}' "$TEST_IMAGE") == "$(docker inspect -f '{{.Image}}' "$(docker compose ps -q remnawave-caddy)")" ]]
# Image-only rollback must restore the previous image and block automatic reinstallation.
bash update.sh previous
[[ $(docker inspect -f '{{.Image}}' "$(docker compose ps -q remnawave-caddy)") == "$original" ]]
[[ $(docker image inspect -f '{{.Id}}' caddy-remnawave:rejected) == "$(docker image inspect -f '{{.Id}}' "$TEST_IMAGE")" ]]
if bash update.sh; then exit 1; fi
bash probes.sh
