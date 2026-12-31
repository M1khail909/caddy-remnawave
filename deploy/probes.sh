#!/usr/bin/env bash
# Record or verify the local HTTPS responses used by update.sh.
set -euo pipefail
umask 077
service=${CADDY_SERVICE:-remnawave-caddy}
state=${CADDY_STATE_DIR:-.}
container=$(docker compose ps -q "$service")
[[ -n $container ]] || { echo 'Caddy is not running' >&2; exit 1; }
panel=$(docker exec "$container" printenv REMNAWAVE_PANEL_DOMAIN)
sub=${SUB_DOMAIN:-$(awk '/^[^#[:space:]]+ +\{/ {site=$1} $1=="zone" && $2=="subscription" {print site; exit}' Caddyfile.new)}
[[ $panel != "$sub" ]] || { echo 'Expected two distinct hosts' >&2; exit 1; }

snapshot() {
  local host code
  for host in "$panel" "$sub"; do
    [[ $host =~ ^[a-zA-Z0-9.-]+$ ]] || { echo 'Check panel domain or set SUB_DOMAIN' >&2; return 1; }
    code=$(curl -s --noproxy '*' --max-time 5 --resolve "$host:443:127.0.0.1" \
      -o /dev/null -w '%{http_code}' "https://$host/") || { echo 'Local HTTPS unavailable' >&2; return 1; }
    [[ $code =~ ^[234][0-9][0-9]$ ]] || { echo "Unexpected status $code" >&2; return 1; }
    printf '%s %s\n' "$host" "$code"
  done
}
first=$(snapshot)
second=$(snapshot)
[[ $first == "$second" ]] || { echo 'Unstable HTTP status' >&2; exit 1; }
if [[ -f "$state/caddy-probes.txt" ]]; then
  [[ $first == "$(cat "$state/caddy-probes.txt")" ]] || { echo 'Responses differ from baseline' >&2; exit 1; }
  echo 'Both HTTPS responses match the baseline'
else
  set -C
  printf '%s\n' "$first" > "$state/caddy-probes.txt"
  echo 'Saved caddy-probes.txt'
fi
