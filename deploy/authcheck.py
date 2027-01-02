"""Check the real panel routes with throwaway credentials, without using live users."""

import http.client
import io
import json
import os
import re
import secrets
import subprocess
import sys
import time
from contextlib import contextmanager
from http.cookies import SimpleCookie


def check(ok):
    if not ok:
        raise RuntimeError("Probe failed")


def docker(*args, data=None, env=None):
    return subprocess.run(
        ["docker", *args],
        input=data,
        capture_output=True,
        check=True,
        timeout=20,
        env=env,
    ).stdout


def probe_config(container):
    # Reuse the installed policy, login mount, header handling and ACL. Remove
    # public sites, certificates and upstreams. No production volumes are mounted.
    source = docker("exec", container, "cat", "/etc/caddy/Caddyfile").decode()
    security = re.search(r"(?ms)^[ \t]+security \{.*?^[ \t]+\}[ \t]*\n\}", source)
    panel = re.search(r"(?ms)^https://\{\$REMNAWAVE_PANEL_DOMAIN\} \{(.*?^\})", source)
    check(security and panel)
    check("path /data/.local/caddy/users.json" in security[0])
    check(
        "/profile/api-keys" in security[0]
        and "/profile/multi-factor-authenticators" in security[0]
    )
    check(panel[1].count("import panel_backend") == 2)
    return (
        """{
    admin off
    order rate_limit first
    order authenticate before respond
    order authorize before respond
"""
        + security[0]
        + """
(panel_backend) {
    respond /api/* "protected-api"
    respond "protected-ui"
}
http://panel.example.test:8080 {"""
        + panel[1]
        + "\n"
    ).encode()


@contextmanager
def sandbox(image, config, password, database):
    name = "caddy-auth-check-" + secrets.token_hex(10)
    try:
        docker(
            "run",
            "-d",
            "--rm",
            "--name",
            name,
            "--pull",
            "never",
            "--network",
            "none",
            "--log-driver",
            "none",
            "--tmpfs",
            "/data",
            "--tmpfs",
            "/config",
            "--tmpfs",
            "/tmp",
            "--entrypoint",
            "sh",
            image,
            "-c",
            "sleep 180",
        )
        docker("exec", "-i", name, "sh", "-c", "cat >/tmp/Caddyfile", data=config)
        if database:
            docker(
                "exec",
                "-i",
                name,
                "sh",
                "-c",
                "umask 077; mkdir -p /data/.local/caddy && cat >/data/.local/caddy/users.json",
                data=database,
            )
        docker(
            "exec",
            "-d",
            "-e",
            "AUTHP_ADMIN_USER=operator",
            "-e",
            "AUTHP_ADMIN_EMAIL=operator@example.test",
            "-e",
            "AUTHP_ADMIN_SECRET",
            "-e",
            "REMNAWAVE_PANEL_DOMAIN=panel.example.test",
            "-e",
            "REMNAWAVE_CUSTOM_LOGIN_ROUTE=entry",
            "-e",
            "AUTH_TOKEN_LIFETIME=3600",
            name,
            "sh",
            "-c",
            "exec caddy run --config /tmp/Caddyfile 2>/tmp/events",
            env={**os.environ, "AUTHP_ADMIN_SECRET": password},
        )
        try:
            yield name
        except Exception:
            events = docker("exec", name, "cat", "/tmp/events")
            for line in events.splitlines():
                if b'"level":"warn"' in line or b'"level":"error"' in line:
                    details = json.loads(line)
                    for label in (
                        "failed to issue tokens",
                        "context canceled",
                        "failed to sign",
                        "unauthorized",
                        "invalid origin",
                        "access denied",
                        "password",
                        "failed to parse",
                        "invalid session",
                        "invalid user",
                        "context deadline exceeded",
                    ):
                        if label in str(details).lower():
                            print("diagnostic", label, file=sys.stderr)
            raise
    finally:
        docker("rm", "-f", "-v", name)


class ResponseStream:
    def __init__(self, data):
        self.data = data

    def makefile(self, _mode):
        return io.BytesIO(self.data)


def request(container, path, *, payload=None, cookies=None, headers=None):
    fields = {
        "Host": "panel.example.test",
        "Connection": "close",
        "User-Agent": "Caddy-Auth-Check/1.0",
        **(headers or {}),
    }
    body = b""
    if payload is not None:
        body = json.dumps(payload).encode()
        fields.update(
            {
                "Content-Type": "application/json",
                "Accept": "application/json",
                "Origin": "http://panel.example.test",
                "Content-Length": str(len(body)),
            }
        )
    if cookies:
        fields["Cookie"] = "; ".join(c.OutputString(attrs=[]) for c in cookies.values())
    method = "POST" if body else "GET"
    lines = [
        f"{method} {path} HTTP/1.1",
        *(f"{k}: {v}" for k, v in fields.items()),
        "",
        "",
    ]
    # stdin only: no password, key or session value in argv or the Docker logs.
    raw = docker(
        "exec",
        "-i",
        container,
        "sh",
        "-c",
        "(cat; sleep 1) | nc -w 5 127.0.0.1 8080" if body else "nc -w 5 127.0.0.1 8080",
        data="\r\n".join(lines).encode() + body,
    )
    response = http.client.HTTPResponse(ResponseStream(raw))
    response.begin()
    if cookies is not None:
        for value in response.headers.get_all("Set-Cookie", []):
            cookies.load(value)
    print("Probe", path, response.status, file=sys.stderr)
    return response.status, response.read()


def exercise(container, password, api_key, enroll):
    for _ in range(25):
        try:
            status, _ = request(container, "/")
            break
        except (subprocess.CalledProcessError, http.client.RemoteDisconnected):
            time.sleep(0.3)
    else:
        raise RuntimeError("Portal unavailable")
    check(status in (302, 303, 401, 403))
    cookies = SimpleCookie()

    def post(path, payload):
        code, result = request(container, path, payload=payload, cookies=cookies)
        if code != 200:
            print("Synthetic POST", path, code, file=sys.stderr)
        check(code == 200)
        return json.loads(result)

    identity = {"username": "operator", "realm": "local"}
    challenge = post("/entry/login", identity)
    check(challenge["next_challenge"] == "password")
    result = post(
        "/entry/login",
        {
            **identity,
            "sandbox_id": challenge["sandbox_id"],
            "sandbox_secret": challenge["sandbox_secret"],
            "challenge_kind": "password",
            "challenge_response": password,
        },
    )
    check(result.get("authenticated") is True)
    cookies[result["access_token_name"]] = result["access_token"]
    check(
        request(container, "/dashboard/home", cookies=cookies) == (200, b"protected-ui")
    )
    check(request(container, "/api/users", cookies=cookies) == (200, b"protected-api"))
    for page in ("api-keys", "multi-factor-authenticators"):
        code, content = request(container, "/entry/profile/" + page, cookies=cookies)
        check(code == 200 and b"/entry/profile/" in content)
    if enroll:
        created = post(
            "/entry/api/profile",
            {
                "kind": "add_user_api_key",
                "title": "MigrationCheck",
                "description": "",
                "content": api_key,
            },
        )
        check(created.get("entry") == "Created")
    # Requests are intentionally made without a session cookie.
    for realm in ("local", None):
        headers = {
            "X-Api-Key": api_key,
            "Authorization": "Bearer " + secrets.token_hex(24),
        }
        if realm:
            headers["X-Auth-Realm"] = realm
        check(
            request(container, "/api/users", headers=headers) == (200, b"protected-api")
        )
    for headers in (
        {},
        {"X-Api-Key": secrets.token_hex(32)},
        {"X-Api-Key": api_key, "X-Auth-Realm": "invalid"},
    ):
        check(
            request(container, "/api/users", headers=headers)[0] in (302, 303, 401, 403)
        )


def live_gate(container):
    # Exercise genuine HTTPS without presenting a credential to the real panel.
    host = (
        docker("exec", container, "printenv", "REMNAWAVE_PANEL_DOMAIN").decode().strip()
    )
    check(re.fullmatch(r"[a-zA-Z0-9.-]+", host))
    response = subprocess.run(
        [
            "curl",
            "--noproxy",
            "*",
            "--max-time",
            "5",
            "-s",
            "-o",
            "/dev/null",
            "-w",
            "%{http_code}",
            "--resolve",
            f"{host}:443:127.0.0.1",
            f"https://{host}/api/users",
        ],
        check=True,
        capture_output=True,
        timeout=10,
    )
    check(response.stdout in (b"302", b"303", b"401", b"403"))


def main(container, current, target):
    live_gate(container)
    config = probe_config(container)
    password, key = secrets.token_hex(16), secrets.token_hex(32)
    with sandbox(current, config, password, None) as old:
        exercise(old, password, key, True)
        database = docker("exec", old, "cat", "/data/.local/caddy/users.json")
        check(database)
    if current != target:
        with sandbox(target, config, password, database) as new:
            exercise(new, password, key, False)


if __name__ == "__main__":
    try:
        main(*sys.argv[1:])
    except Exception as exc:  # noqa: BLE001 - never include private responses in logs
        trace = exc.__traceback__
        while (
            trace.tb_next is not None
            and trace.tb_next.tb_frame.f_code.co_filename == __file__
            and trace.tb_next.tb_frame.f_code.co_name not in ("check", "docker")
        ):
            trace = trace.tb_next
        print(
            "Auth check failed at line",
            trace.tb_lineno,
            type(exc).__name__,
            file=sys.stderr,
        )
        sys.exit(1)
    print("Portal login and API keys passed")
