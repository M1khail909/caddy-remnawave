#!/usr/bin/env bash
# Run only in the disposable installer test VM with synthetic data.
set -euo pipefail
[[ $EUID == 0 && $RUNNER_ENVIRONMENT == github-hosted && $GITHUB_ACTIONS == true ]]
trap 'echo "Maintenance test failed at line $LINENO" >&2' ERR
state=/var/lib/caddy-remnawave
[[ -x /usr/local/bin/caddy-menu ]]
original=$(docker inspect -f '{{.Id}}' remnawave-caddy)
old=$(python3 -c 'import json;print(json.load(open("/var/lib/caddy-remnawave/installation.json"))["saved"])')
docker image inspect "$old" >/dev/null
# Build disposable images, then displace test tags without removing the images.
sample() {
  local name=$1 source=$2
  printf 'FROM scratch\nLABEL org.opencontainers.image.source="%s" io.caddy-remnawave.modules="test" ci.fixture="%s"\nCMD ["/unneeded"]\n' "$source" "$name" |
    docker build --provenance=false -t "ci-$name" - >/dev/null
  docker image inspect -f '{{.Id}}' "ci-$name"
}
src=https://github.com/M1khail909/caddy-remnawave
unused=$(sample stale "$src")
foreign=$(sample foreign https://example.test/other)
busy=$(sample busy "$src")
saved=$(sample preserve "$src")
docker tag "$saved" caddy-remnawave:rollback
docker create --name ci-hold ci-busy >/dev/null
for name in stale foreign busy; do docker tag caddy-remnawave:active "ci-$name"; done
docker image inspect "$unused" "$busy" "$foreign" >/dev/null
# Refuse both rollbacks and cleanup. The scheduler is disabled and re-enabled.
printf '3\n5\nn\n6\nn\n7\nn\n0\n' | caddy-menu >menu.txt
grep -q 'Автообновления выключены' menu.txt
grep -q 'Очистка отменена' menu.txt
[[ $(grep -c 'Отменено' menu.txt) == 2 ]]
[[ ! -e /etc/cron.d/caddy-remnawave && ! -e /etc/systemd/system/caddy-remnawave-update.timer ]]
docker image inspect "$unused" >/dev/null
printf '3\n1\n0\n' | caddy-menu >menu.txt
grep -q 'Автообновления включены' menu.txt
grep -Eq 'Установлен последний образ|Доступно обновление' menu.txt
[[ $(docker inspect -f '{{.Id}}' remnawave-caddy) == "$original" ]]
truncate -s 2097152 "$state/update.log"
# Upgrade on an installed host with an oversized cron log. No service recreation.
bash install.sh upgrade
[[ $(stat -c %s "$state/update.log.1") == 1048576 ]]
[[ $(stat -c %s "$state/update.log") == 0 ]]
if docker image inspect "$unused" >/dev/null 2>&1; then exit 1; fi
docker image inspect "$busy" "$foreign" "$saved" "$old" caddy-remnawave:active >/dev/null
[[ $(docker inspect -f '{{.Id}}' remnawave-caddy) == "$original" ]]
echo "Cleanup preserved foreign, referenced and rollback images; menu and log rotation passed."
