#!/usr/bin/env bash
# Only run in an ephemeral, GitHub-hosted VM. No production configuration.
set -euo pipefail
[[ $EUID == 0 && $RUNNER_ENVIRONMENT == github-hosted && $GITHUB_ACTIONS == true ]]
[[ ! -e /var/lib/caddy-remnawave ]]
image=${1:?missing image}
project=$(mktemp -d)
layout=${2:-shared}
cp deploy/tests/maintenance.sh "$project/"
cp deploy/tests/external.yml "$project/external.yml"
bash deploy/bundle.sh installer-0.1 "$project"
python3 - "$project/Caddyfile" "$layout" <<'PY'
from pathlib import Path
import sys
s = Path("deploy/tests/edge.caddyfile").read_text()
s = s.replace("    order rate_limit first\n", "").replace("    log default {\n        exclude http.handlers.rate_limit\n    }\n", "")
s = s[:s.index("(panel_backend)")] + "https://{$REMNAWAVE_PANEL_DOMAIN} {\n" + s[s.index("    encode\n    @login_path"):]
s = s.replace('import panel_backend', 'reverse_proxy http://remnawave:3000')
proxy = "    reverse_proxy remnawave-subscription-middleware:80"
if sys.argv[2] == 'external':
    proxy = "\n" + proxy + """ {
        unhealthy_request_count 100

        transport http {
            dial_timeout 3s
            response_header_timeout 10s
        }
    }"""
s = s[:s.index("sub.example.test {")] + "sub.example.test {\n    encode\n" + proxy + "\n}\n" + s[s.index('blog.example.test {'):]
Path(sys.argv[1]).write_text(s.replace('{\n','{\n    local_certs\n    skip_install_trust\n',1))
PY
cp deploy/limits.conf "$project/clean-limits"
if [[ $layout == external ]]; then
  cp "$RUNNER_TEMP/issue-test-key" "$project/"
fi
cd "$project"
if [[ $layout == external ]]; then
  mkdir html
  mv external.yml docker-compose.yml
  sed -i "s/TEMPORARY_CI_VALUE/$(openssl rand -hex 14)/" docker-compose.yml
  docker network create remnawave-network
  docker run -d --name remnawave-subscription-middleware --network remnawave-network "$image" caddy respond --listen :80 subscription
  file=docker-compose.yml
  service=caddy
  other_id() { docker inspect -f '{{.Id}}' remnawave-subscription-middleware; }
else
  file=compose.yaml
  service=edge-proxy
  other_id() { docker compose ps -q remnawave-subscription-middleware; }
printf 'AUTHP_ADMIN_SECRET=%s\nTEST_IMAGE=%s\n' "$(openssl rand -hex 14)" "$image" >.env
cat >compose.yaml <<'EOF'
name: ci-edge
services:
  edge-proxy:
    container_name: remnawave-caddy
    image: remnawave/caddy-with-auth:latest
    environment:
      - AUTHP_ADMIN_USER=operator
      - AUTHP_ADMIN_EMAIL=operator@example.test
      - AUTHP_ADMIN_SECRET
      - AUTH_TOKEN_LIFETIME=3600
      - REMNAWAVE_PANEL_DOMAIN=panel.example.test
      - REMNAWAVE_CUSTOM_LOGIN_ROUTE=entry
    volumes:
      - ./Caddyfile:/etc/caddy/Caddyfile:ro
      - data:/data
    ports:
      - 127.0.0.1:443:443
  remnawave-subscription-middleware:
    image: ${TEST_IMAGE}
    command: ['caddy','respond','--listen',':80','subscription']
volumes:
  data:
EOF
fi
cp "$file" compose.orig
cp Caddyfile Caddyfile.orig
docker pull remnawave/caddy-with-auth:latest
trap 'docker compose down -v' EXIT
docker compose up -d --pull never
docker exec remnawave-caddy caddy version
export CURL_CA_BUNDLE="$PWD/root.crt"
for i in {1..20}; do
  sleep 1
  if docker cp remnawave-caddy:/data/caddy/pki/authorities/local/root.crt ./root.crt 2>/dev/null; then break; fi
done
[[ -s root.crt ]]
if [[ $layout == external ]]; then
  db='remnawave-caddy:/data/.local/caddy/users.json'
  docker cp "$db" users.json
  ./issue-test-key
  docker cp users.json "$db"
  docker restart remnawave-caddy >/dev/null
  docker run -d --name remnawave --network remnawave-network "$image" caddy respond --listen :3000 protected
  sleep 2
  check_key() {
    local expected=$1 realm=$2 code
    code=$(printf 'X-Api-Key: %s\nAuthorization: Bearer %s\n%s\n' "$(cat test.key)" "$(openssl rand -hex 24)" "$realm" |
      curl -sS --max-time 5 --resolve panel.example.test:443:127.0.0.1 \
      -H @- \
      -o /dev/null -w '%{http_code}' https://panel.example.test/api/ping)
    echo "Synthetic API check: $code (expected $expected)"
    [[ $code == "$expected" ]]
  }
  check_key 200 ''
fi
other=$(other_id)
original=$(docker inspect -f '{{.Image}}' remnawave-caddy)
state=/var/lib/caddy-remnawave
check_original() {
  cmp "$file" compose.orig
  cmp Caddyfile Caddyfile.orig
  [[ $(docker inspect -f '{{.Image}}' remnawave-caddy) == "$original" ]]
  [[ $(other_id) == "$other" && -n $other ]]
  [[ ! -e /etc/cron.d/caddy-remnawave && ! -e /etc/systemd/system/caddy-remnawave-update.timer ]]
  grep -q '"restored"' "$state/installation.json"
}
dir=$(mktemp -d)
tar -xzf caddy-install.tar.gz -C "$dir"
id=$(docker compose ps -q "$service")
if [[ $layout == external ]]; then
  sed -i "s/AUTHP_ADMIN_SECRET=.*/AUTHP_ADMIN_SECRET=$(openssl rand -hex 14)/" "$file"
fi
if AUTHP_ADMIN_SECRET=$(openssl rand -hex 14) python3 "$dir/caddy-install/install.py"; then exit 1; fi
[[ $(docker compose ps -q "$service") == "$id" && ! -e "$state/installation.json" ]]
if [[ $layout == external ]]; then cp compose.orig "$file"; fi
cmp "$file" compose.orig
cmp Caddyfile Caddyfile.orig
sed -i '/^    route {$/a\        respond 503' "$dir/caddy-install/limits.conf"
if python3 "$dir/caddy-install/install.py"; then exit 1; fi
check_original
# Mock only the bootstrap download. Reject a corrupt bundle before execution.
export BUNDLE="$project/caddy-install.tar.gz"
curl() {
  if [[ ${!#} == https://github.com/M1khail909/caddy-remnawave/releases/download/installer-0.1/caddy-install.tar.gz ]]; then
    cp "$BUNDLE" caddy-install.tar.gz
    if [[ -n ${CORRUPT:-} ]]; then echo bad >> caddy-install.tar.gz; fi
  else
    command curl "$@"
  fi
}
export -f curl
id=$(docker compose ps -q "$service")
if CORRUPT=1 bash install.sh; then exit 1; fi
[[ $(docker compose ps -q "$service") == "$id" ]]
check_original
if [[ $layout == external ]]; then
  # Emulate the preceding installer on the configured proxy layout.
  sed -i 's/edit_subscription(portal_config(source), sub)/edit_subscription(source, sub)/' "$dir/caddy-install/install.py"
  cp "$project/clean-limits" "$dir/caddy-install/limits.conf"
  python3 "$dir/caddy-install/install.py"
  grep -q 'settings/apikeys' Caddyfile
  check_key 302 ''
  check_key 200 'X-Auth-Realm: local'
  bash install.sh repair-portal
  check_key 200 ''
  check_key 200 'X-Auth-Realm: local'
  check_key 302 'X-Auth-Realm: unknown'
  [[ $(printf 'X-Api-Key: %s\n' "$(openssl rand -hex 32)" | curl -sS --resolve panel.example.test:443:127.0.0.1 -H @- -o /dev/null -w '%{http_code}' https://panel.example.test/api/ping) != 200 ]]
else
  bash install.sh
fi
grep -q '/profile/api-keys' Caddyfile
grep -q '/profile/multi-factor-authenticators' Caddyfile
grep -q 'request_header @legacy_local_key X-Auth-Realm local' Caddyfile
id=$(docker compose ps -q "$service")
bash install.sh repair-portal
[[ $(docker compose ps -q "$service") == "$id" ]]
# Exercise upgrading a running installation without restarting its proxy.
bash install.sh upgrade-checks
[[ $(docker compose ps -q "$service") == "$id" ]]
cmp "$project/clean-limits" "$state/limits.conf"
(cd / && python3 "$state/install.py" auth-check)
bash maintenance.sh
unset -f curl
[[ $(grep -c 'zone subscription {' Caddyfile) == 1 ]]
[[ $(grep -c 'zone subscription_total {' Caddyfile) == 1 ]]
[[ $(grep -c 'reverse_proxy remnawave-subscription-middleware:80' Caddyfile) == 1 ]]
if [[ $layout == external ]]; then
  grep -q 'unhealthy_request_count 100$' Caddyfile
  grep -q 'dial_timeout 3s$' Caddyfile
  grep -q 'response_header_timeout 10s$' Caddyfile
fi
[[ -s /etc/cron.d/caddy-remnawave || -s /etc/systemd/system/caddy-remnawave-update.timer ]]
[[ $(docker inspect -f '{{.Image}}' remnawave-caddy) == "$(docker image inspect -f '{{.Id}}' "$image")" ]]
[[ $(other_id) == "$other" ]]
id=$(docker compose ps -q "$service")
python3 "$dir/caddy-install/install.py"
[[ $(docker compose ps -q "$service") == "$id" ]]
(cd / && python3 "$state/install.py" update)
[[ $(other_id) == "$other" ]]
printf '7\nYES\n' | caddy-menu
check_original
