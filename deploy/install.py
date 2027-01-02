#!/usr/bin/env python3
"""Migrate a single local remnawave-caddy Compose service. Run as root."""

import fcntl
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import time
from pathlib import Path

import maintenance

HERE = Path(__file__).resolve().parent
STATE = Path("/var/lib/caddy-remnawave")
RECORD = STATE / "installation.json"
NAME = "remnawave-caddy"
ORIGINAL = "remnawave/caddy-with-auth:latest"
ACTIVE = "caddy-remnawave:active"
RELEASE = "ghcr.io/m1khail909/caddy-remnawave@sha256:dbe8b94b33e9e34a2710f3e170255cdbe21f65387157b7cd24eb9789a953c5ce"
CRON = Path("/etc/cron.d/caddy-remnawave")
UNIT = Path("/etc/systemd/system/caddy-remnawave-update.service")
TIMER = UNIT.with_suffix(".timer")


def require(ok, message):
    if not ok:
        raise RuntimeError(message)


def run(*args, env=None, timeout=120):
    # Compose config, inspect and validator diagnostics can contain credentials.
    result = subprocess.run(
        args, capture_output=True, check=False, text=True, timeout=timeout, env=env
    )
    if result.returncode:
        label = " ".join(str(a) for a in args[:3])
        raise RuntimeError(f"Ошибка при выполнении {label} (код {result.returncode})")
    return result.stdout.strip()


def atomic(path, content, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as out:
        temp = Path(out.name)
        try:
            out.write(content)
            out.flush()
            os.fsync(out.fileno())
            if path.exists():
                st = path.stat()
                os.fchown(out.fileno(), st.st_uid, st.st_gid)
                mode = st.st_mode & 0o777
            os.fchmod(out.fileno(), mode)
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


def edit_compose(source):
    # Change just the literal image line. Check the rendered project afterwards.
    pattern = r"""(?m)^([ \t]+)image:[ \t]*(['"]?)remnawave/caddy-with-auth:latest\2[ \t]*(#[^\r\n]*)?$"""

    def replacement(match):
        indent, _, comment = match.groups()
        return (
            indent
            + "image: $"
            + "{CADDY_CANDIDATE:-caddy-remnawave:active}"
            + (" " + comment if comment else "")
            + "\n"
            + indent
            + "pull_policy: never"
        )

    text, count = re.subn(pattern, replacement, source)
    require(
        count == 1, "Нужна ровно одна строка image с remnawave/caddy-with-auth:latest."
    )
    return text


def portal_config(source):
    prefix = "/{$REMNAWAVE_CUSTOM_LOGIN_ROUTE}/"
    for old, new in (
        ("settings/apikeys", "profile/api-keys"),
        ("settings/mfa", "profile/multi-factor-authenticators"),
    ):
        source = source.replace(f'"{prefix}{old}"', f'"{prefix}{new}"')

    # Only the single local realm in this policy can be inferred for older clients.
    policies = re.findall(
        r"(?m)^[ \t]*with api key auth portal [^ \t\n]+ realm ([^ \t\n]+)[ \t]*$",
        source,
    )
    if policies != ["local"] or "@legacy_local_key" in source:
        return source
    route = re.compile(
        r"(?m)^([ \t]+)route /api/\* \{[ \t]*\n"
        r"([ \t]+)(authorize with [\w-]+)[ \t]*\n"
        r"(?=[ \t]+import panel_backend[ \t]*$)"
    )
    if len(list(route.finditer(source))) != 1:
        return source

    def replace(match):
        outer, inner, authorize = match.groups()
        return (
            outer
            + "@legacy_local_key {\n"
            + inner
            + "header X-Api-Key *\n"
            + inner
            + "not header X-Auth-Realm *\n"
            + outer
            + "}\n"
            + outer
            + "route /api/* {\n"
            + inner
            + "request_header @legacy_local_key X-Auth-Realm local\n"
            + inner
            + authorize
            + "\n"
            + inner
            + "request_header -X-Api-Key\n"
            + inner
            + "request_header -X-Auth-Realm\n"
        )

    return route.sub(replace, source)


def edit_caddy(source):
    require(
        not re.search(
            r"(?m)^\s*(rate_limit\b|order rate_limit\b|\(panel_backend\)|log default\b)",
            source,
        ),
        "Найдены собственные правила лимитов или журнала. Caddyfile не изменён.",
    )
    order, panel, sub = (
        (HERE / "limits.conf").read_text(encoding="utf-8").rstrip().split("\n---\n")
    )

    def replace(pattern, value, count=1):
        nonlocal source
        source, found = re.subn(pattern, lambda _: value, source, flags=re.MULTILINE)
        require(
            found == count,
            "Структура Caddyfile отличается от поддерживаемой. Нужна ручная проверка.",
        )

    replace(
        r"^[ \t]*order authenticate before respond[ \t]*\n[ \t]*order authorize before respond[ \t]*$",
        order,
    )
    replace(r"^https://\{\$REMNAWAVE_PANEL_DOMAIN\}[ \t]*\{[ \t]*$", panel + "\n")
    replace(
        r"^[ \t]+reverse_proxy http://remnawave:3000[ \t]*$",
        "        import panel_backend",
        2,
    )
    return edit_subscription(portal_config(source), sub)


def edit_subscription(source, template):
    upstream = "reverse_proxy remnawave-subscription-middleware:80"
    # Match a whole top-level site, never just a prefix ending at a nested brace.
    site = re.compile(
        r"^(?:https://)?(?P<host>[a-zA-Z0-9.-]+)[ \t]*\{[ \t]*(?:#[^\n]*)?\n"
        r"(?P<body>(?:[ \t][^\n]*\n|\n)+)^\}[ \t]*(?:#[^\n]*)?$",
        re.MULTILINE,
    )
    targets = list(
        re.finditer(
            r"^[ \t]*reverse_proxy[ \t]+remnawave-subscription-middleware:80(?=[ \t]|$)",
            source,
            re.MULTILINE,
        )
    )
    require(
        len(targets) == 1,
        f"Ожидался один reverse_proxy к middleware подписок, найдено: {len(targets)}.",
    )
    pos = targets[0].start()
    match = next(
        (m for m in site.finditer(source) if m.start("body") <= pos < m.end("body")),
        None,
    )
    require(
        match,
        "Для middleware нужен отдельный домен подписок с закрывающей скобкой без отступа.",
    )
    body = match["body"]
    lines = [" ".join(line.partition("#")[0].split()) for line in body.splitlines()]
    directives = "\n".join(filter(None, lines))
    if directives != "encode\n" + upstream:
        # Preserve explicitly configured concurrency and timeouts verbatim.
        configured = (
            "encode\n" + re.escape(upstream) + r" \{\n"
            r"unhealthy_request_count [1-9][0-9]*\n"
            r"transport http \{\ndial_timeout [0-9]+(?:ms|s|m)\n"
            r"response_header_timeout [0-9]+(?:ms|s|m)\n\}\n\}"
        )
        require(
            re.fullmatch(configured, directives),
            "Неподдерживаемые директивы в блоке подписок. Caddyfile не изменён.",
        )
        prefix, separator, _ = template.partition("\n        encode\n")
        require(separator, "Не найден encode в шаблоне подписок.")
        template = prefix + "\n" + textwrap.indent(body, "    ") + "    }"
    return source[: match.start("body")] + template + "\n" + source[
        match.end("body") :
    ], match["host"]


LAUNCHER = Path("/usr/local/bin/caddy-menu")
LAUNCH = b"""#!/bin/sh
if [ "$#" -eq 0 ]; then set -- menu; fi
exec /usr/bin/python3 /var/lib/caddy-remnawave/install.py "$@"
"""


def check_launcher():
    require(
        not LAUNCHER.is_symlink()
        and (
            not LAUNCHER.exists()
            or (LAUNCHER.is_file() and LAUNCHER.read_bytes() == LAUNCH)
        ),
        "Путь /usr/local/bin/caddy-menu уже занят другой программой.",
    )


def enable_menu():
    check_launcher()
    LAUNCHER.parent.mkdir(mode=0o755, parents=True, exist_ok=True)
    atomic(LAUNCHER, LAUNCH, mode=0o755)
    LAUNCHER.chmod(0o755)


def scheduled(kind):
    path = CRON if kind == "cron" else UNIT
    return (
        path.is_file()
        and f"/usr/bin/python3 {STATE}/install.py update" in path.read_text()
        and (kind == "cron" or TIMER.is_file())
    )


def set_auto(meta, enable):
    kind = meta["scheduler"]
    if scheduled(kind) != enable:
        if enable:
            kind = scheduler()
        schedule(kind, enable)
        meta["scheduler"] = kind
        save(meta, "installed")
    require(scheduled(kind) == enable, "Не удалось изменить расписание.")
    print(
        "Автообновления включены на 05:17 по времени VPS."
        if enable
        else "Автообновления выключены."
    )


def scheduler():
    require(
        not any(p.exists() or p.is_symlink() for p in (CRON, UNIT, TIMER)),
        "Уже существует задание обновления Caddy.",
    )
    if CRON.parent.is_dir():
        for proc in Path("/proc").glob("[0-9]*/comm"):
            try:
                if proc.read_text().strip() in ("cron", "crond"):
                    return "cron"
            except OSError:
                continue
    require(
        Path("/run/systemd/system").is_dir() and shutil.which("systemctl"),
        "Нужен работающий cron или systemd.",
    )
    return "systemd"


def schedule(kind, enable):
    command = f"/usr/bin/python3 {STATE}/install.py update"
    if kind == "cron":
        if enable:
            atomic(
                CRON,
                (
                    "PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin\n"
                    f"17 5 * * * root {command} >>{STATE}/update.log 2>&1\n"
                ).encode(),
                0o644,
            )
        elif CRON.is_file() and command in CRON.read_text():
            CRON.unlink()
        return
    if enable:
        atomic(UNIT, f"[Service]\nType=oneshot\nExecStart={command}\n".encode(), 0o644)
        atomic(
            TIMER,
            b"[Timer]\nOnCalendar=*-*-* 05:17:00\n[Install]\nWantedBy=timers.target\n",
            0o644,
        )
        run("systemctl", "daemon-reload")
        run("systemctl", "enable", "--now", TIMER.name)
        run("systemctl", "is-active", TIMER.name)
    elif UNIT.is_file() and command in UNIT.read_text():
        if TIMER.exists():
            run("systemctl", "disable", "--now", TIMER.name)
            TIMER.unlink()
        UNIT.unlink()
        run("systemctl", "daemon-reload")


def setup(meta):
    os.chdir(meta["work"])
    os.environ.pop("CADDY_CANDIDATE", None)
    os.environ.update(
        COMPOSE_FILE=meta["compose"],
        COMPOSE_PROJECT_NAME=meta["project"],
        CADDY_SERVICE=meta["service"],
        CADDY_STATE_DIR=meta["backup"],
        SUB_DOMAIN=meta["sub"],
    )


def inspect_service():
    obj = json.loads(run("docker", "inspect", NAME))[0]
    labels = obj["Config"]["Labels"]
    require(
        obj["State"]["Running"] and obj["Config"]["Image"] == ORIGINAL,
        "Нужен работающий контейнер remnawave-caddy с исходным образом.",
    )
    mounts = {v["Destination"]: v for v in obj["Mounts"]}
    data = mounts.get("/data", {})
    require(
        data.get("Type") in ("volume", "bind") and data.get("RW"),
        "Нет постоянного тома /data.",
    )
    mount = mounts.get("/etc/caddy/Caddyfile") or mounts.get("/etc/caddy")
    require(mount and mount["Type"] == "bind", "Не найден bind mount Caddyfile.")
    caddy = Path(mount["Source"])
    if mount["Destination"] == "/etc/caddy":
        caddy /= "Caddyfile"
    label = "com.docker.compose.project"
    compose = Path(labels[label + ".config_files"])
    work = Path(labels[label + ".working_dir"])
    for path in (compose, caddy):
        require(
            path.is_absolute()
            and path.is_file()
            and not path.is_symlink()
            and path.stat().st_nlink == 1,
            "Нужны один обычный файл Compose и один Caddyfile без симлинков.",
        )
    return {
        "compose": str(compose),
        "caddy": str(caddy),
        "work": str(work),
        "old": obj["Image"],
        "project": labels[label],
        "service": labels["com.docker.compose.service"],
        "data": data["Source"],
        "container": obj["Id"],
    }


def rendered(path, candidate=None):
    env = os.environ.copy()
    if candidate:
        env["CADDY_CANDIDATE"] = candidate
    return json.loads(
        run("docker", "compose", "-f", path, "config", "--format", "json", env=env)
    )


def check_project(meta, candidate):
    service = meta["service"]
    require(
        run("docker", "compose", "ps", "-q", service) == meta["container"],
        "Текущий контейнер не совпадает с проектом Compose.",
    )
    before = rendered(meta["compose"])
    target = before["services"][service]
    require(
        target["image"] == ORIGINAL and not target.get("build"),
        "Неожиданный источник образа.",
    )
    volumes = {v["target"]: v for v in target["volumes"]}
    data = volumes["/data"]
    if data["type"] == "volume":
        require(
            before["volumes"][data["source"]]["name"]
            == run(
                "docker",
                "inspect",
                "-f",
                '{{range .Mounts}}{{if eq .Destination "/data"}}{{.Name}}{{end}}{{end}}',
                NAME,
            ),
            "Том /data расходится с работающим контейнером.",
        )
    else:
        require(data["source"] == meta["data"], "Изменился путь /data.")
    bind = volumes.get("/etc/caddy/Caddyfile") or volumes["/etc/caddy"]
    bound = Path(bind["source"])
    if bind["target"] == "/etc/caddy":
        bound /= "Caddyfile"
    require(str(bound) == meta["caddy"], "Изменился путь монтирования Caddyfile.")
    target["pull_policy"] = "never"
    for image in (ACTIVE, RELEASE):
        target["image"] = image
        require(
            rendered(candidate, None if image == ACTIVE else image) == before,
            "Compose меняет дополнительные параметры или не поддерживает выбор образа.",
        )
    return target.get("environment", {})


def check_environment(env):
    # Compare in memory only. Do not log or persist values from docker inspect.
    values = json.loads(run("docker", "inspect", NAME))[0]["Config"]["Env"]
    live = dict(v.split("=", 1) for v in values)
    keys = {
        "AUTH_TOKEN_LIFETIME",
        "REMNAWAVE_PANEL_DOMAIN",
        "REMNAWAVE_CUSTOM_LOGIN_ROUTE",
    }
    require(all(env.get(k) for k in keys), "В Compose не хватает настроек авторизации.")
    keys.update(k for k in set(env) | set(live) if k.startswith("AUTHP_"))
    require(
        all(env.get(k) == live.get(k) for k in keys),
        "Настройки авторизации в Compose и работающем контейнере различаются.",
    )


def verify(meta, image, attempts=1):
    for attempt in range(attempts):
        if attempt:
            time.sleep(2)
        try:
            live = json.loads(run("docker", "inspect", NAME))[0]
            if live["Image"] != image or not live["State"]["Running"]:
                continue
            if not any(
                v["Destination"] == "/data" and v["Source"] == meta["data"]
                for v in live["Mounts"]
            ):
                continue
            run("bash", STATE / "probes.sh", timeout=30)
            return
        except (RuntimeError, subprocess.TimeoutExpired):
            pass
    raise RuntimeError("Не совпали образ, том данных или контрольные ответы HTTPS.")


def activate(meta, image):
    run(
        "docker",
        "compose",
        "up",
        "-d",
        "--no-deps",
        "--no-build",
        "--pull",
        "never",
        "--force-recreate",
        meta["service"],
        timeout=180,
    )
    verify(meta, image, 10)


def save(meta, status):
    meta["status"] = status
    atomic(RECORD, json.dumps(meta).encode())


def rollback(meta):
    base = Path(meta["backup"])
    for name in ("caddy", "compose"):
        current = Path(meta[name]).read_bytes()
        require(
            current
            in [(base / (name + suffix)).read_bytes() for suffix in (".old", ".new")],
            "После установки файлы изменились. Автоматическая перезапись отменена.",
        )
    print("Возврат к исходным файлам и образу...", flush=True)
    require(
        run("docker", "image", "inspect", "-f", "{{.Id}}", meta["saved"])
        == meta["old"],
        "Резервный образ не совпадает с исходным.",
    )
    schedule(meta["scheduler"], False)
    save(meta, "restoring")
    for name in ("compose", "caddy"):
        atomic(Path(meta[name]), (base / (name + ".old")).read_bytes())
    run("docker", "tag", meta["old"], ORIGINAL)
    activate(meta, meta["old"])
    save(meta, "restored")
    print("Исходный Caddy восстановлен. HTTPS проверен.")


def validate_candidate(path, new, env, target):
    keys = set(re.findall(r"\{\$([A-Za-z0-9_]+)", new)) | {
        "AUTHP_ADMIN_USER",
        "AUTHP_ADMIN_EMAIL",
        "AUTHP_ADMIN_SECRET",
    }
    passed = {k: v for k, v in env.items() if k in keys and v is not None}
    args = [v for k in passed for v in ("-e", k)]
    run(
        "docker",
        "run",
        "--rm",
        "--network",
        "none",
        "--tmpfs",
        "/data",
        "--tmpfs",
        "/config",
        "-v",
        str(path) + ":/etc/caddy/Caddyfile:ro",
        *args,
        target,
        "caddy",
        "validate",
        "--config",
        "/etc/caddy/Caddyfile",
        env={**os.environ, **passed},
    )


def repair_portal(meta):
    base = Path(meta["backup"])
    path = Path(meta["caddy"])
    previous = path.read_bytes()
    snapshot = base / "caddy.new"
    require(
        path.is_file()
        and not path.is_symlink()
        and previous == snapshot.read_bytes()
        and Path(meta["compose"]).read_bytes() == (base / "compose.new").read_bytes(),
        "После установки конфигурация изменилась. Автоматическая правка отменена.",
    )
    require(
        run("docker", "exec", NAME, "cat", "/etc/caddy/Caddyfile")
        == previous.decode().strip(),
        "Рабочий Caddyfile отличается от файла на диске.",
    )
    target = run("docker", "image", "inspect", "-f", "{{.Id}}", ACTIVE)
    verify(meta, target)
    fixed = portal_config(previous.decode())
    if fixed.encode() == previous:
        print("Нет подходящих изменений. Caddy не перезапускался.")
        return
    env = rendered(meta["compose"])["services"][meta["service"]].get("environment", {})
    check_environment(env)
    candidate = base / "caddy.portal"
    atomic(candidate, fixed.encode())
    validate_candidate(candidate, fixed, env, target)
    require(path.read_bytes() == previous, "Caddyfile изменён во время проверки.")
    atomic(base / "caddy.before-portal", previous)
    print(
        "Обновление ссылок портала и совместимости API. Перезапускается только Caddy.",
        flush=True,
    )
    try:
        atomic(path, fixed.encode())
        activate(meta, target)
        atomic(snapshot, fixed.encode())
    except (Exception, KeyboardInterrupt):
        atomic(path, previous)
        atomic(snapshot, previous)
        activate(meta, target)
        raise
    print(
        "Конфигурация портала обновлена, HTTPS проверен. Проверьте вход и приложения."
    )


def install():
    check_launcher()
    kind = scheduler()
    meta = inspect_service()
    files = {name: Path(meta[name]) for name in ("caddy", "compose")}
    old = {name: p.read_bytes() for name, p in files.items()}
    original = files["caddy"].read_text(encoding="utf-8")
    require(
        run("docker", "exec", NAME, "cat", "/etc/caddy/Caddyfile") == original.strip(),
        "Смонтированный Caddyfile отличается от файла на диске.",
    )
    new, sub = edit_caddy(original)
    project = edit_compose(files["compose"].read_text(encoding="utf-8"))
    base = Path(
        tempfile.mkdtemp(prefix="backup-" + time.strftime("%Y%m%d-"), dir=STATE)
    )
    meta.update(
        backup=str(base),
        sub=sub,
        scheduler=kind,
        saved="caddy-remnawave:" + base.name.lower(),
    )
    setup(meta)
    print("Резервная копия:", base, flush=True)
    for name, path in files.items():
        (base / (name + ".old")).write_bytes(old[name])
    (base / "compose.new").write_text(project, encoding="utf-8")
    (base / "caddy.new").write_text(new, encoding="utf-8")
    for name in (
        "install.py",
        "probes.sh",
        "update.sh",
        "limits.conf",
        "authcheck.py",
        "maintenance.py",
    ):
        if (HERE / name).resolve() != STATE / name:
            atomic(STATE / name, (HERE / name).read_bytes())
    print("1/4 Проверка Compose и исходных ответов HTTPS...", flush=True)
    with tempfile.NamedTemporaryFile(
        dir=files["compose"].parent, suffix=".yaml"
    ) as candidate:
        candidate.write(project.encode())
        candidate.flush()
        env = check_project(meta, candidate.name)
        check_environment(env)
    verify(meta, meta["old"])
    print(
        "2/4 Скачивание проверенного выпуска 2.11.9-r5.1 и проверка Caddyfile...",
        flush=True,
    )
    run("docker", "pull", RELEASE, timeout=600)
    target = run("docker", "image", "inspect", "-f", "{{.Id}}", RELEASE)
    validate_candidate(base / "caddy.new", new, env, target)
    print("3/4 Сохранение образа и копирование /data...", flush=True)
    run("docker", "tag", meta["old"], meta["saved"])
    run("docker", "cp", NAME + ":/data", base / "data", timeout=600)
    require((base / "data").is_dir(), "Не удалось сохранить /data.")
    require(
        all(p.read_bytes() == old[k] for k, p in files.items())
        and run("docker", "inspect", "-f", "{{.Id}}", NAME) == meta["container"],
        "Во время установки конфигурация или контейнер изменились.",
    )
    run("docker", "tag", target, ACTIVE)
    save(meta, "switching")
    try:
        print("4/4 Переключение Caddy и проверка HTTPS...", flush=True)
        for name, path in files.items():
            atomic(path, (base / (name + ".new")).read_bytes())
        activate(meta, target)
        enable_menu()
        schedule(kind, True)
        save(meta, "installed")
    except (Exception, KeyboardInterrupt):
        rollback(meta)
        raise
    maintenance.cleanup()
    print("Управление — caddy-menu")
    print(
        f"Готово. Caddy 2.11.9, HTTPS проверен. Автообновление через {kind} ежедневно в 05:17 по времени VPS."
    )


def verify_auth(meta, directory):
    active = run("docker", "image", "inspect", "-f", "{{.Id}}", ACTIVE)
    verify(meta, active)
    result = subprocess.run(
        [sys.executable, directory / "authcheck.py", NAME, active, active],
        check=False,
    )
    require(
        result.returncode == 0,
        "Не прошла проверка авторизации. Проверьте конфигурацию портала и совместимость API-ключей.",
    )


def upgrade_checks(meta):
    check_launcher()
    verify_auth(meta, HERE)
    # The existing scheduler calls STATE/install.py. Publish that entry point last.
    for name in ("maintenance.py", "authcheck.py", "update.sh", "install.py"):
        atomic(STATE / name, (HERE / name).read_bytes())
    enable_menu()
    maintenance.cleanup()
    print(
        "Установлены меню и автоочистка. Caddy и расписание не менялись. Запуск — caddy-menu."
    )


def main(mode):
    require(
        len(mode) == 1
        and mode[0]
        in (
            "install",
            "rollback",
            "update",
            "repair-portal",
            "upgrade-checks",
            "auth-check",
            "upgrade",
            "menu",
            "check",
            "auto-on",
            "auto-off",
            "clean",
            "previous",
        ),
        "Неизвестная команда. Для управления запустите caddy-menu.",
    )
    require(
        os.geteuid() == 0 and sys.platform == "linux", "Запустите от root на Linux."
    )
    require(sys.version_info >= (3, 8), "Требуется Python 3.8 или новее.")
    require(os.uname().machine == "x86_64", "Образ рассчитан на Linux x86_64.")
    os.umask(0o077)
    for exe in ("docker", "bash", "curl", "flock"):
        require(shutil.which(exe), f"Не найдена команда {exe}.")
    require(Path("/usr/bin/python3").exists(), "Нужен /usr/bin/python3.")
    STATE.mkdir(mode=0o700, exist_ok=True)
    require(
        not STATE.is_symlink()
        and STATE.stat().st_uid == 0
        and not (STATE.stat().st_mode & 0o077),
        "Каталог состояния должен принадлежать root с правами 700.",
    )
    if mode == ["menu"]:
        maintenance.menu(execute, RECORD, scheduled)
        return
    with (STATE / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        meta = json.loads(RECORD.read_text()) if RECORD.exists() else None
        if not meta or meta["status"] == "restored":
            require(mode == ["install"], "Нет активной установки.")
            install()
            return
        setup(meta)
        if mode == ["rollback"]:
            rollback(meta)
            return
        require(
            meta["status"] == "installed",
            "Незавершённое переключение. Выполните install.py rollback.",
        )
        maintenance.rotate_log(STATE / "update.log")
        if mode in (["auto-on"], ["auto-off"]):
            set_auto(meta, mode == ["auto-on"])
            return
        if mode == ["clean"]:
            maintenance.cleanup(confirm=True)
            return
        if mode == ["check"]:
            maintenance.check_release()
            return
        if mode in (["upgrade-checks"], ["upgrade"]):
            upgrade_checks(meta)
            return
        if mode == ["auth-check"]:
            verify_auth(meta, STATE)
            return
        if mode == ["repair-portal"]:
            repair_portal(meta)
            return
        if mode in (["update"], ["previous"]):
            service = rendered(meta["compose"])["services"][meta["service"]]
            check_environment(service.get("environment", {}))
            print(
                time.strftime("%Y-%m-%d %H:%M:%S"),
                "Проверка обновлений Caddy"
                if mode == ["update"]
                else "Возврат предыдущей сборки",
                flush=True,
            )
            result = subprocess.run(
                ["bash", STATE / "update.sh", mode[0]],
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
                check=False,
            )
            # Avoid recording Docker diagnostics that may contain environment values.
            messages = {
                "Already up to date",
                "Предыдущая сборка недоступна для отката.",
                "Предыдущая сборка восстановлена.",
                "Очистка завершена не полностью.",
                "Portal login and API keys passed",
                "Candidate auth checks failed, keeping current version",
                "Restored image auth checks failed",
                "HTTPS checks passed",
                "Previously rejected image",
                "Baseline HTTPS checks failed, keeping current version",
                "Previous image restored",
                "Rollback needs intervention",
                "Update failed, restoring previous image",
            }
            for line in result.stdout.splitlines():
                if (
                    line in messages
                    or re.fullmatch(r"Удалено старых образов Caddy — [0-9]+", line)
                    or re.fullmatch("Auth check failed: [a-zA-Z ]{1,32}", line)
                    or re.fullmatch(r"Auth check failed at line [0-9]+ [A-Za-z]+", line)
                ):
                    print(line)
            require(
                result.returncode == 0,
                "Не удалось вернуться к предыдущей сборке. Проверьте состояние Caddy."
                if mode == ["previous"]
                else "Ошибка автообновления. Проверьте состояние Caddy.",
            )
            return
        current = run("docker", "image", "inspect", "-f", "{{.Id}}", ACTIVE)
        verify(meta, current)
        print(
            "Уже установлено. Проверка HTTPS пройдена. Резервная копия:", meta["backup"]
        )


def execute(mode):
    try:
        main(mode)
        return 0
    except BlockingIOError:
        print("Уже выполняется другая операция Caddy.", file=sys.stderr)
    except Exception as exc:  # noqa: BLE001 - never emit private config in tracebacks
        reason = str(exc) if isinstance(exc, RuntimeError) else type(exc).__name__
        print("Остановлено.", reason, file=sys.stderr)
    return 1


if __name__ == "__main__":

    def interrupt(*_):
        raise KeyboardInterrupt

    signal.signal(signal.SIGTERM, interrupt)
    signal.signal(signal.SIGHUP, interrupt)
    try:
        sys.exit(execute(sys.argv[1:] or ["install"]))
    except KeyboardInterrupt:
        print("Операция прервана.", file=sys.stderr)
        sys.exit(130)
