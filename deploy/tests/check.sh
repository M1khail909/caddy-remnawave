#!/usr/bin/env bash
set -euo pipefail
image=${1:?image required}
tmp=$(mktemp -d)
container=
cleanup() {
  if [[ -n $container ]]; then docker rm -fv "$container" >/dev/null; fi
  rm -f "$tmp/Caddyfile"
  rmdir "$tmp"
}
trap cleanup EXIT
export AUTHP_ADMIN_USER=operator AUTHP_ADMIN_EMAIL=operator@example.test
AUTHP_ADMIN_SECRET=$(openssl rand -hex 14)
export AUTHP_ADMIN_SECRET
args=(-v "$tmp/Caddyfile:/etc/caddy/Caddyfile:ro" -e AUTHP_ADMIN_USER -e AUTHP_ADMIN_EMAIL -e AUTHP_ADMIN_SECRET
      -e REMNAWAVE_PANEL_DOMAIN=panel.example.test -e AUTH_TOKEN_LIFETIME=3600 -e REMNAWAVE_CUSTOM_LOGIN_ROUTE=entry)
PYTHONDONTWRITEBYTECODE=1 python3 - "$tmp/Caddyfile" <<'PY'
from pathlib import Path
import sys
sys.path.insert(0, "deploy")
from install import portal_config
Path(sys.argv[1]).write_text(portal_config(Path("deploy/tests/edge.caddyfile").read_text()))
PY
docker run --rm --network none "${args[@]}" "$image" caddy validate --config /etc/caddy/Caddyfile

# Exercise the same handlers on loopback with isolated dummy backends and no ACME.
sed -i -e 's|^https://.* {|http://panel.example.test:8080 {|' \
  -e 's/^sub.example.test {/http:\/\/sub.example.test:8080 {/' \
  -e '/^blog.example.test {/,$d' -e 's|http://panel:3000|127.0.0.1:8081|' \
  -e 's/subscriptions:80/127.0.0.1:8082/' "$tmp/Caddyfile"
cat >> "$tmp/Caddyfile" <<'EOF'
:8081 {
    bind 127.0.0.1
    respond /api/* "protected-api"
    respond "protected-ui"
}
:8082 {
    bind 127.0.0.1
    respond "subscription"
}
EOF
sed -i '/^http:.*:8080 {/a\    bind 127.0.0.1' "$tmp/Caddyfile"
container=$(docker run -d --network host "${args[@]}" "$image")
addr=127.0.0.1:8080
for attempt in {1..20}; do
  if curl -sf --max-time 2 -o /dev/null "http://$addr/"; then break; fi
  sleep 1
done
python3 - "$addr" <<'PY'
import runpy
session = runpy.run_path("tests/login.py")
for path in ("/entry/profile/api-keys", "/entry/profile/multi-factor-authenticators"):
    if b'/entry/profile/' not in session["request"](path):
        raise SystemExit("Profile page did not preserve the portal mount")
print("Portal API keys and MFA pages passed")
PY
docker restart "$container" >/dev/null
addr=127.0.0.1:8080
for attempt in {1..20}; do
  if curl -sf --max-time 2 -o /dev/null "http://$addr/"; then break; fi
  sleep 1
done
python3 deploy/tests/limits.py "$addr"
python3 deploy/tests/shared.py
