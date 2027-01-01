#!/usr/bin/env bash
# Run from the repository root.
set -euo pipefail
version=${1:?release tag}
out=${2:?output directory}
[[ $version =~ ^installer-[0-9]+\.[0-9]+$ ]]
mkdir -p "$out"
python3 deploy/package.py "$out/caddy-install.tar.gz"
hash=$(sha256sum "$out/caddy-install.tar.gz" | cut -d' ' -f1)
sed -e "s/@VERSION@/$version/g" -e "s/@SHA256@/$hash/g" deploy/bootstrap.sh >"$out/install.sh"
bash -n "$out/install.sh"
(cd "$out" && sha256sum caddy-install.tar.gz install.sh > SHA256SUMS)
