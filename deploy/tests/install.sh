#!/usr/bin/env bash
# Only run in an ephemeral, GitHub-hosted VM. No production configuration.
set -euo pipefail
[[ $EUID == 0 && $RUNNER_ENVIRONMENT == github-hosted && $GITHUB_ACTIONS == true ]]
[[ ! -e /var/lib/caddy-remnawave ]]
image=${1:?missing image}
project=$(mktemp -d)
python3 deploy/package.py "$project/caddy-install.tar.gz"
python3 - "$project/Caddyfile" <<'PY'
from pathlib import Path
import sys
s = Path("deploy/tests/edge.caddyfile").read_text()
s = s.replace("    order rate_limit first\n", "").replace("    log default {\n        exclude http.handlers.rate_limit\n    }\n", "")
s = s[:s.index("(panel_backend)")] + "https://{$REMNAWAVE_PANEL_DOMAIN} {\n" + s[s.index("    encode\n    @login_path"):]
s = s.replace('import panel_backend', 'reverse_proxy http://remnawave:3000')
s = s[:s.index("sub.example.test {")] + "sub.example.test {\n    encode\n    reverse_proxy remnawave-subscription-middleware:80\n}\n" + s[s.index('blog.example.test {'):]
Path(sys.argv[1]).write_text(s.replace('{\n','{\n    local_certs\n    skip_install_trust\n',1))
PY
cd "$project"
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
cp compose.yaml compose.orig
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
other=$(docker compose ps -q remnawave-subscription-middleware)
original=$(docker inspect -f '{{.Image}}' remnawave-caddy)
state=/var/lib/caddy-remnawave
check_original() {
  cmp compose.yaml compose.orig
  cmp Caddyfile Caddyfile.orig
  [[ $(docker inspect -f '{{.Image}}' remnawave-caddy) == "$original" ]]
  [[ $(docker compose ps -q remnawave-subscription-middleware) == "$other" && -n $other ]]
  [[ ! -e /etc/cron.d/caddy-remnawave && ! -e /etc/systemd/system/caddy-remnawave-update.timer ]]
  grep -q '"restored"' "$state/installation.json"
}
dir=$(mktemp -d)
tar -xzf caddy-install.tar.gz -C "$dir"
id=$(docker compose ps -q edge-proxy)
if AUTHP_ADMIN_SECRET=$(openssl rand -hex 14) python3 "$dir/caddy-install/install.py"; then exit 1; fi
[[ $(docker compose ps -q edge-proxy) == "$id" && ! -e "$state/installation.json" ]]
cmp compose.yaml compose.orig
cmp Caddyfile Caddyfile.orig
sed -i 's/remnawave-subscription-middleware:80/127.0.0.1:65530/' "$dir/caddy-install/limits.conf"
if python3 "$dir/caddy-install/install.py"; then exit 1; fi
check_original
dir=$(mktemp -d) && tar -xzf caddy-install.tar.gz -C "$dir" && /usr/bin/python3 "$dir/caddy-install/install.py"
[[ -s /etc/cron.d/caddy-remnawave || -s /etc/systemd/system/caddy-remnawave-update.timer ]]
[[ $(docker inspect -f '{{.Image}}' remnawave-caddy) == "$(docker image inspect -f '{{.Id}}' "$image")" ]]
[[ $(docker compose ps -q remnawave-subscription-middleware) == "$other" ]]
id=$(docker compose ps -q edge-proxy)
python3 "$dir/caddy-install/install.py"
[[ $(docker compose ps -q edge-proxy) == "$id" ]]
(cd / && python3 "$state/install.py" update)
[[ $(docker compose ps -q remnawave-subscription-middleware) == "$other" ]]
(cd / && python3 "$state/install.py" rollback)
check_original
