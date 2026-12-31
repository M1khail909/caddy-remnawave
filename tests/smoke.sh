#!/usr/bin/env bash
set -euo pipefail
image=${1:?image required}
tmp=$(mktemp -d)
container=
cleanup() {
  if [[ -n $container ]]; then docker rm -fv "$container" >/dev/null; fi
  rm -f "$tmp"/{modules,build,body,headers}
  rmdir "$tmp"
}
trap cleanup EXIT
docker run --rm "$image" caddy build-info > "$tmp/build"
python3 scripts/versions.py "$tmp/build" "${2:?versions file required}"
docker run --rm "$image" caddy list-modules --skip-standard > "$tmp/modules"
for module in dns.providers.cloudflare security http.authentication.providers.authorizer \
              http.handlers.authenticator http.handlers.rate_limit; do
  grep -Fx "$module" "$tmp/modules"
done

export AUTHP_ADMIN_USER=operator AUTHP_ADMIN_EMAIL=operator@example.test
AUTHP_ADMIN_SECRET=$(openssl rand -hex 14)
export AUTHP_ADMIN_SECRET
args=(-v "$PWD/tests/Caddyfile:/etc/caddy/Caddyfile:ro" -e AUTHP_ADMIN_USER -e AUTHP_ADMIN_EMAIL -e AUTHP_ADMIN_SECRET)
docker run --rm "${args[@]}" "$image" caddy validate --config /etc/caddy/Caddyfile
container=$(docker run -d -p 127.0.0.1::8080 "${args[@]}" "$image")
addr=$(docker port "$container" 8080/tcp)
request() {
  curl -sS --max-time 5 -D "$tmp/headers" -o "$tmp/body" -w '%{http_code}' \
    -H "Host: $1.example.test" "http://$addr$2" "${@:3}"
}
for attempt in {1..30}; do
  if code=$(request panel /entry 2>/dev/null); then break; fi
  sleep 1
done
echo "Login portal: $code"
[[ $code =~ ^(200|302|303|307|308)$ ]]
for path in / /api/users; do
  code=$(request panel "$path")
  echo "Anonymous $path: $code"
  [[ $code =~ ^(302|303|307|308|401|403)$ ]]
  ! grep -q 'protected-' "$tmp/body" || exit 1
done
if ! python3 tests/login.py "$addr"; then
  docker logs "$container" 2>&1 | jq -Rr 'fromjson? | select(.logger == "security" or .level == "warn" or .level == "error") | .msg | select(test("^[a-zA-Z ]+$"))' | tail -20
  exit 1
fi
for expected in 200 200 429; do
  code=$(request sub /sample -H "X-Forwarded-For: 192.0.2.$((RANDOM % 254 + 1))")
  echo "Subscription: $code (expected $expected)"
  [[ $code == "$expected" ]]
  if [[ $code == 200 ]]; then grep -qx subscription "$tmp/body"; fi
done
grep -qi '^Retry-After:' "$tmp/headers"
sleep 4
[[ $(request sub /sample) == 200 ]]
echo "Rate limit expired successfully"
