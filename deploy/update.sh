#!/usr/bin/env bash
# Run from the Caddy Compose project. Opt in by using the local :active tag.
set -euo pipefail
service=${CADDY_SERVICE:-remnawave-caddy}
state=${CADDY_STATE_DIR:-.}
tools=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
repo=ghcr.io/m1khail909/caddy-remnawave
active=caddy-remnawave:active
backup=caddy-remnawave:rollback
rejected=caddy-remnawave:rejected
exec 9>"$state/.caddy-update.lock"
flock -n 9 || exit 0

image_id() { docker image inspect --format '{{.Id}}' "$1"; }
probe() {
  local host expected code count=0
  while read -r host expected || [[ -n $host ]]; do
    [[ -z $host || $host == \#* ]] && continue
    [[ $host =~ ^[a-zA-Z0-9.-]+$ && $expected =~ ^[234][0-9][0-9]$ ]] || return 1
    code=$(curl -s --noproxy '*' --max-time 4 --resolve "$host:443:127.0.0.1" \
      -o /dev/null -w '%{http_code}' "https://$host/") || return 1
    [[ $code == "$expected" ]] || return 1
    ((count+=1))
  done < "$state/caddy-probes.txt"
  ((count >= 2))
}
auth_check() {
  local container
  container=$(docker compose ps -q "$service") || return 1
  [[ -n $container && $(docker inspect -f '{{.Image}}' "$container") == "$1" ]] || return 1
  python3 "$tools/authcheck.py" "$container" "$old" "$2" || return 1
}
activate() {
  local target=$1 container
  docker tag "$target" "$active" || return 1
  docker compose up -d --no-deps --no-build --pull never "$service" || return 1
  for attempt in {1..10}; do
    sleep 2
    container=$(docker compose ps -q "$service") || continue
    if [[ -n $container && $(docker inspect -f '{{.Image}}' "$container") == "$target" ]] && probe; then
      return 0
    fi
  done
  return 1
}

[[ $(docker compose config --images "$service") == "$active" ]] || { echo 'Expected local :active image'; exit 1; }
container=$(docker compose ps -q "$service")
old=$(image_id "$active")
[[ -n $old && $(docker inspect -f '{{.Image}}' "$container") == "$old" ]] || exit 1
probe || { echo 'Baseline HTTPS checks failed, keeping current version'; exit 1; }
docker pull "$repo:latest"
new=$(image_id "$repo:latest")
[[ -n $new ]] || exit 1
if [[ $new == "$old" ]]; then echo 'Already up to date'; exit 0; fi
if [[ $new == "$(image_id "$rejected" 2>/dev/null || true)" ]]; then echo 'Previously rejected image'; exit 1; fi

export CADDY_CANDIDATE="$repo:latest"
[[ $(docker compose config --images "$service") == "$CADDY_CANDIDATE" ]] || { echo 'Missing candidate substitution'; exit 1; }
docker compose run --rm --no-deps --pull never "$service" caddy adapt --config /etc/caddy/Caddyfile >/dev/null
unset CADDY_CANDIDATE
if ! auth_check "$old" "$new"; then
  echo 'Candidate auth checks failed, keeping current version' >&2
  exit 1
fi
docker tag "$old" "$backup"
if activate "$new" && auth_check "$new" "$new"; then echo 'HTTPS checks passed'; exit 0; fi
echo 'Update failed, restoring previous image' >&2
if activate "$old"; then
  docker tag "$new" "$rejected"
  echo 'Previous image restored' >&2
  auth_check "$old" "$old" || echo 'Restored image auth checks failed' >&2
else
  echo 'Rollback needs intervention' >&2
fi
exit 1
