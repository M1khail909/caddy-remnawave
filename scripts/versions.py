"""Resolve stable module releases using the Go module proxy."""
import json
import re
import sys
import time
from urllib.request import urlopen

MODULES = {
    "CADDY": "caddyserver/caddy/v2",
    "SECURITY": "greenpau/caddy-security",
    "CLOUDFLARE": "caddy-dns/cloudflare",
    "RATELIMIT": "mholt/caddy-ratelimit",
}


def stable(value):
    if not re.fullmatch(r"v(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)", value):
        raise ValueError(f"Not a stable release: {value!r}")
    return value


def latest(module):
    for delay in (0, 2, 5):
        time.sleep(delay)
        try:
            with urlopen(f"https://proxy.golang.org/github.com/{module}/@latest", timeout=20) as res:
                return stable(json.load(res)["Version"])
        except OSError:
            if delay == 5:
                raise


def check_build(path, expected):
    with open(path, encoding="utf-8") as file:
        deps = [line.split() for line in file]
    for key, module in MODULES.items():
        version = expected[key]
        if key == "CADDY":
            version = "v" + version
        if not any(row[:3] == ["dep", "github.com/" + module, version] for row in deps):
            raise SystemExit(f"Unexpected build dependency: expected {module} {version}")


if __name__ == "__main__":
    if len(sys.argv) == 1:
        for name, path in MODULES.items():
            value = latest(path)
            print(name + "=" + (value[1:] if name == "CADDY" else value))
    else:
        with open(sys.argv[2], encoding="utf-8") as lock:
            check_build(sys.argv[1], dict(line.strip().split("=") for line in lock))
