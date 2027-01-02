"""Operations for a single Caddy Compose project. No global Docker pruning."""

import json
import re
import subprocess
import sys

REPO = "ghcr.io/m1khail909/caddy-remnawave"
SOURCE = "https://github.com/m1khail909/caddy-remnawave"
ACTIVE = "caddy-remnawave:active"
PREVIOUS = "caddy-remnawave:rollback"
REJECTED = "caddy-remnawave:rejected"
LOG_LIMIT = 1024 * 1024


def docker(*args):
    return subprocess.run(
        ["docker", *args],
        check=True,
        capture_output=True,
        timeout=60,
        text=True,
    ).stdout.strip()


def image(ref):
    return json.loads(docker("image", "inspect", ref))[0]


def optional_id(tag):
    try:
        return image(tag)["Id"]
    except subprocess.CalledProcessError:
        return None


def check_release():
    local = image(ACTIVE)
    remote = json.loads(docker("manifest", "inspect", "--verbose", REPO + ":latest"))
    if isinstance(remote, list):
        remote = next(
            (
                entry
                for entry in remote
                if entry["Descriptor"]["platform"]["os"] == "linux"
                and entry["Descriptor"]["platform"]["architecture"] == "amd64"
            ),
            {},
        )
    desc = remote.get("Descriptor", {})
    manifest = remote.get("SchemaV2Manifest") or remote.get("OCIManifest") or remote
    digest = desc.get("digest")
    config = manifest.get("config", {}).get("digest")
    if not config:
        config = (
            json.loads(docker("manifest", "inspect", REPO + ":latest"))
            .get("config", {})
            .get("digest")
        )
    if not config:
        raise RuntimeError("Не удалось определить версию linux/amd64 в GHCR.")
    if local["Id"] in (config, digest) or f"{REPO}@{digest}" in (
        local.get("RepoDigests") or []
    ):
        print("Установлен последний образ.")
    elif optional_id(REJECTED) in {config, digest or ""}:
        print("Последний образ заблокирован после отката.")
    else:
        print("Доступно обновление. Для установки выберите пункт 2.")


def owned(entry):
    labels = entry["Config"].get("Labels") or {}
    return (
        labels.get("org.opencontainers.image.source", "").lower() == SOURCE
        and bool(labels.get("io.caddy-remnawave.modules"))
        and all(d.startswith(REPO + "@") for d in entry.get("RepoDigests") or [])
    )


def unused(ref, permitted_tags=()):
    info = image(ref)
    if not owned(info) or set(info.get("RepoTags") or []) - set(permitted_tags):
        return False
    return not docker("ps", "-aq", "--filter", "ancestor=" + info["Id"])


def candidates():
    # RepoDigests may survive a tag move. Require a matching source label
    # and no tags, no foreign digest and no container (even stopped).
    ids = docker(
        "image",
        "ls",
        "-aq",
        "--no-trunc",
        "--filter",
        "label=io.caddy-remnawave.modules",
    ).splitlines()
    for ref in sorted(set(ids)):
        if re.fullmatch(r"sha256:[0-9a-f]{64}", ref) and unused(ref):
            yield ref


def cleanup(*, confirm=False, retire_rejected=False):
    try:
        if retire_rejected:
            rejected = optional_id(REJECTED)
            if rejected and unused(rejected, (REJECTED,)):
                docker("image", "rm", "--no-prune", REJECTED)
        plan = list(candidates())
        if confirm:
            if not plan:
                print("Устаревших образов этой сборки нет.")
                return
            print("Неиспользуемые образы Caddy без тегов")
            for ref in plan:
                print("  " + ref[:19])
            if input("Удалить перечисленные образы? [y/N] ").strip().lower() not in (
                "y",
                "д",
                "да",
            ):
                print("Очистка отменена.")
                return
        count = 0
        for ref in plan:
            if unused(ref):
                docker("image", "rm", "--no-prune", ref)
                count += 1
        print(f"Удалено старых образов Caddy — {count}")
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        print("Очистка завершена не полностью.", file=sys.stderr)


def rotate_log(path):
    if not path.is_file() or path.is_symlink() or path.stat().st_size < LOG_LIMIT:
        return
    archive = path.with_suffix(".log.1")
    if archive.is_symlink():
        return
    # Cron has already opened this inode for append. Keep it in place.
    with path.open("r+b") as output:
        output.seek(-LOG_LIMIT, 2)
        archive.write_bytes(output.read(LOG_LIMIT))
        output.truncate(0)


def menu(execute, record, scheduled):
    # Each action acquires its own lock. An idle menu must not block cron.
    while True:
        if not record.is_file():
            raise RuntimeError("Нет активной установки.")
        meta = json.loads(record.read_text())
        if meta["status"] == "restored":
            print("Возвращён исходный образ Remnawave.")
            return
        enabled = scheduled(meta["scheduler"])
        toggle = "Выключить" if enabled else "Включить"
        print("\n  Caddy · Remnawave")
        try:
            version = docker("exec", "remnawave-caddy", "caddy", "version").split()[0]
            print(f"  {version}   ·   Автоочистка включена")
        except subprocess.SubprocessError:
            print("  Caddy недоступен")
        print(
            "  Автообновления",
            f"включены · 05:17 · {meta['scheduler']}" if enabled else "выключены",
        )
        print(f"""
  1  Проверить обновления без установки
  2  Проверить и установить обновление Caddy
  3  {toggle} автообновления
  4  Проверить вход и API-ключи
  5  Показать и удалить устаревшие образы Caddy
  6  Вернуть предыдущую сборку Caddy
  7  Полностью отменить миграцию на нашу сборку
  0  Выход
""")
        try:
            action = input("Выбор › ").strip()
            if action == "0":
                return
            modes = {
                "1": "check",
                "2": "update",
                "3": "auto-off" if enabled else "auto-on",
                "4": "auth-check",
                "5": "clean",
                "6": "previous",
                "7": "rollback",
            }
            if action not in modes:
                print("Введите число от 0 до 7.")
                continue
            if action == "6":
                previous = optional_id(PREVIOUS)
                if not previous or previous in (
                    optional_id(ACTIVE),
                    optional_id(REJECTED),
                ):
                    print(
                        "Нет предыдущей сборки для отката. Она появится после успешного обновления."
                    )
                    continue
            if action in ("2", "6", "7"):
                warning = {
                    "2": "При наличии новой версии перезапустится только Caddy.",
                    "6": "Предыдущая сборка заменит текущую. Текущая версия будет заблокирована для автообновления.",
                    "7": "Вернутся исходный образ, Compose и Caddyfile. Задание автообновления будет отключено. Рабочий /data останется.",
                }
                print(warning[action])
                if input("Введите YES для подтверждения › ").strip() != "YES":
                    print("Отменено.")
                    continue
            # Keep all prompts on the same input stream, including piped answers.
            execute([modes[action]])
        except EOFError:
            return


if __name__ == "__main__":
    cleanup(retire_rejected=sys.argv[1:] == ["updated"])
