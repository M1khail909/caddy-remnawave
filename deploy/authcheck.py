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
from urllib.parse import urlencode, urljoin, urlsplit


class ProbeFailure(RuntimeError):
    """Only fixed stage names may be reported."""


def check(ok, stage="configuration"):
    if not ok:
        raise ProbeFailure(stage)


def docker(*args, data=None, env=None):
    return subprocess.run(
        ["docker", *args],
        input=data,
        capture_output=True,
        check=True,
        timeout=20,
        env=env,
    ).stdout


def probe_config(source):
    # Reuse the installed policy, login mount, header handling and ACL. Remove
    # public sites, certificates and upstreams. No production volumes are mounted.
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
        docker(
            "exec",
            "-i",
            name,
            "sh",
            "-c",
            "cat >/tmp/Caddyfile",
            data=config,
        )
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
            "caddy",
            "run",
            "--config",
            "/tmp/Caddyfile",
            env={**os.environ, "AUTHP_ADMIN_SECRET": password},
        )
        yield name
    finally:
        docker("rm", "-f", "-v", name)


class ResponseStream:
    def __init__(self, data):
        self.data = data

    def makefile(self, _mode):
        return io.BytesIO(self.data)


def request(
    container,
    path,
    *,
    payload=None,
    cookies=None,
    headers=None,
    form=False,
    redirects=None,
):
    fields = {
        "Host": "panel.example.test",
        "Connection": "close",
        "User-Agent": "Caddy-Auth-Check/1.0",
        **(headers or {}),
    }
    body = b""
    if payload is not None:
        body = urlencode(payload).encode() if form else json.dumps(payload).encode()
        fields.update(
            {
                "Content-Type": "application/x-www-form-urlencoded"
                if form
                else "application/json",
                "Accept": "text/html" if form else "application/json",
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
        # BusyBox nc half-closes TCP as soon as stdin ends. Give the local
        # handler time to finish checking credentials before closing input.
        "(cat; sleep 1) | nc -w 5 127.0.0.1 8080"
        if body or "/sandbox" in path or headers
        else "nc -w 5 127.0.0.1 8080",
        data="\r\n".join(lines).encode() + body,
    )
    response = http.client.HTTPResponse(ResponseStream(raw))
    response.begin()
    if cookies is not None:
        for value in response.headers.get_all("Set-Cookie", []):
            cookies.load(value)
    if redirects is not None:
        redirects.append(response.getheader("Location", ""))
    return response.status, response.read()


def exercise(container, password, api_key, enroll):
    for _ in range(25):
        try:
            status, _ = request(container, "/")
            break
        except (subprocess.CalledProcessError, http.client.RemoteDisconnected):
            time.sleep(0.3)
    else:
        raise ProbeFailure("startup")
    check(status in (302, 303, 401, 403), "anonymous UI")
    cookies = SimpleCookie()

    def post(path, payload):
        code, result = request(container, path, payload=payload, cookies=cookies)
        check(code == 200, "key enrollment")
        return json.loads(result)

    locations = []
    code, _ = request(
        container,
        "/entry/login",
        payload={"username": "operator", "realm": "local"},
        cookies=cookies,
        form=True,
        redirects=locations,
    )
    check(code == 303, "login")
    challenge = urlsplit(
        urljoin("http://panel.example.test/entry/login", locations[0])
    ).path
    check(
        challenge.startswith("/entry/sandbox")
        and not any(ch.isspace() for ch in challenge)
    )
    code, _ = request(
        container, challenge, payload={"secret": password}, cookies=cookies, form=True
    )
    check(code == 303, "login")
    check(request(container, challenge, cookies=cookies)[0] == 303, "session")
    check(
        request(container, "/dashboard/home", cookies=cookies)
        == (200, b"protected-ui"),
        "dashboard",
    )
    check(
        request(container, "/api/users", cookies=cookies) == (200, b"protected-api"),
        "session API",
    )
    for page in ("api-keys", "multi-factor-authenticators"):
        code, content = request(container, "/entry/profile/" + page, cookies=cookies)
        check(code == 200 and b"/entry/profile/" in content, "profile")
    new_key = api_key if enroll else secrets.token_hex(32)
    created = post(
        "/entry/api/profile",
        {
            "kind": "add_user_api_key",
            "title": "MigrationCheck" if enroll else "UpgradeCheck",
            "description": "",
            "content": new_key,
        },
    )
    check(created.get("entry") == "Created", "key enrollment")
    # Requests are intentionally made without a session cookie.
    cases = [(api_key, "local"), (api_key, None)]
    if not enroll:
        cases.append((new_key, "local"))
    for credential, realm in cases:
        headers = {
            "X-Api-Key": credential,
            "Authorization": "Bearer " + secrets.token_hex(24),
        }
        if realm:
            headers["X-Auth-Realm"] = realm
        check(
            request(container, "/api/users", headers=headers)
            == (200, b"protected-api"),
            "key with realm" if realm else "legacy key",
        )
    for headers in (
        {},
        {"X-Api-Key": secrets.token_hex(32)},
        {"X-Api-Key": api_key, "X-Auth-Realm": "invalid"},
    ):
        check(
            request(container, "/api/users", headers=headers)[0]
            in (302, 303, 401, 403),
            "access denial",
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
    check(response.stdout in (b"302", b"303", b"401", b"403"), "live API")


def main(container, current, target):
    live_gate(container)
    config = probe_config(
        docker("exec", container, "cat", "/etc/caddy/Caddyfile").decode()
    )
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
    except ProbeFailure as exc:
        print("Auth check failed:", exc, file=sys.stderr)
        sys.exit(1)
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
