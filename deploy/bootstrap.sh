#!/usr/bin/env bash
# Release-specific download and checksum. Run the complete script as root.
set -euo pipefail
umask 077
if [[ $# != 0 && ( $# != 1 || $1 != repair-portal && $1 != upgrade-checks && $1 != upgrade ) ]]; then
  echo 'Допустимы upgrade, repair-portal и upgrade-checks.' >&2
  exit 1
fi
if [[ $EUID -ne 0 || $(uname -s) != Linux || $(uname -m) != x86_64 ]]; then
  echo 'Запустите от root на Linux x86_64.' >&2
  exit 1
fi
for tool in curl sha256sum tar mktemp /usr/bin/python3; do
  command -v "$tool" >/dev/null || { echo "Не найдена команда $tool" >&2; exit 1; }
done
work=$(mktemp -d /tmp/caddy-installer.XXXXXXXXXX)
trap 'rm -rf -- "$work"' EXIT
cd "$work"
archive=caddy-install.tar.gz
url='https://github.com/M1khail909/caddy-remnawave/releases/download/@VERSION@/caddy-install.tar.gz'
curl --proto '=https' --proto-redir '=https' -fsSL --retry 3 --connect-timeout 15 --max-time 120 -o "$archive" "$url"
printf '%s  %s\n' '@SHA256@' "$archive" | sha256sum --check -
tar -xzf "$archive"
/usr/bin/python3 caddy-install/install.py "$@"
