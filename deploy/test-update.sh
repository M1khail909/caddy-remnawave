#!/usr/bin/env bash
# No network or Docker access. Simulate a single Compose service.
set -euo pipefail
script="$PWD/deploy/update.sh"
tmp=$(mktemp -d)
trap 'rm -f "$tmp"/{.caddy-update.lock,caddy-probes.txt}; rmdir "$tmp"' EXIT
cd "$tmp"
printf 'panel.example.test 302\nsub.example.test 404\n' > caddy-probes.txt
flock() { :; }
sleep() { :; }
curl() {
  [[ $scenario != baseline && ( $scenario != rollback || $running == old ) ]] || return 1
  if [[ ${!#} == https://panel.example.test/ ]]; then echo 302; else echo 404; fi
}
python3() {
  if [[ $1 == */maintenance.py ]]; then ((cleaned+=1)); return 0; fi
  [[ $1 == */authcheck.py && $2 == test-container && $3 == old ]] || return 1
  ((checks+=1))
  [[ $scenario != preauth && ( $scenario != postauth || $running != new ) ]]
}
docker() {
  case "$1 $2" in
    'compose config') echo "${CADDY_CANDIDATE:-caddy-remnawave:active}" ;;
    'compose ps') echo test-container ;;
    'compose run') [[ $scenario != invalid ]] ;;
    'compose up')
      [[ "$*" == 'compose up -d --no-deps --no-build --pull never remnawave-caddy' ]] || return 1
      running=$active_id
      ((starts+=1)) ;;
    'image inspect')
      case "${!#}" in
        *:active) echo "$active_id" ;;
        *:latest) echo "$candidate" ;;
        *:rollback) echo "$saved" ;;
        *:rejected) echo "$bad_id" ;;
        *) return 2 ;;
      esac ;;
    'image rm') [[ $3 == --no-prune && $4 == caddy-remnawave:pending && $held == old ]] || return 1; held=none ;;
    'inspect -f') echo "$running" ;;
    'pull ghcr.io/m1khail909/caddy-remnawave:latest') : ;;
    'tag old'|'tag new')
      case "$3" in
        *:active) active_id=$2 ;;
        *:pending) held=$2 ;;
        *:rollback) saved=$2 ;;
        *:rejected) bad_id=$2 ;;
        *) return 2 ;;
      esac ;;
    *) echo "Unexpected command: $*" >&2; return 2 ;;
  esac
}
for scenario in same success baseline invalid rollback rejected preauth postauth; do
  (
    active_id=old running=old candidate=new starts=0 checks=0 cleaned=0 bad_id=none saved=prior held=none
    expected_status=1 expected_starts=0 expected=old
    case $scenario in
      same) candidate=old; expected_status=0 ;;
      success) expected_status=0; expected_starts=1; expected=new ;;
      rollback|postauth) expected_starts=2 ;;
      rejected) bad_id=new ;;
    esac
    trap 'status=$?; trap - EXIT; set -e
      [[ $status == "$expected_status" && $starts == "$expected_starts" && $running == "$expected" && $active_id == "$expected" ]] || exit 1
      [[ $held == none ]] || exit 1
      if [[ $scenario == success ]]; then [[ $saved == old ]] || exit 1; else [[ $saved == prior ]] || exit 1; fi
      if [[ $expected_status == 0 ]]; then [[ $cleaned == 1 ]] || exit 1; else [[ $cleaned == 0 ]] || exit 1; fi
      case "$scenario" in
        preauth) [[ $checks == 1 ]] || exit 1 ;;
        postauth) [[ $checks == 3 && $bad_id == new ]] || exit 1 ;;
        success) [[ $checks == 2 ]] || exit 1 ;;
        rollback) [[ $bad_id == new ]] || exit 1 ;;
      esac
      echo "PASS: $scenario" >&2; exit 0' EXIT
    source "$script"
  )
done
