# Caddy для Remnawave

Отдельный образ для Linux amd64 с модулями [caddy-security](https://github.com/greenpau/caddy-security), [Cloudflare DNS](https://github.com/caddy-dns/cloudflare) и [caddy-ratelimit](https://github.com/mholt/caddy-ratelimit). Рабочий Caddyfile, домены, пароли и данные пользователей остаются на сервере.

## Установка одной командой

На VPS с исходным `remnawave/caddy-with-auth:latest` выполните от root после проверки [условий миграции и отката](deploy/INSTALL.md).

```bash
(set -e; f=$(mktemp); trap 'rm -f -- "$f"' EXIT; curl -fsSL https://github.com/M1khail909/caddy-remnawave/releases/latest/download/install.sh -o "$f"; bash "$f")
```

[Последний выпуск](https://github.com/M1khail909/caddy-remnawave/releases/latest) содержит загрузчик, архив и SHA256SUMS. Загрузчик скачивает архив конкретного выпуска и сверяет встроенную SHA-256 перед распаковкой. При переходе ненадолго прерывается HTTPS. Установщик рассчитан на описанную в инструкции структуру Caddyfile и останавливается при несовпадении.

## Меню и автоочистка

После установки выполните `caddy-menu` от root. В меню доступны проверка и применение обновления, переключение расписания, тест авторизации, очистка и два варианта отката. На уже настроенном сервере [обновите скрипты без перезапуска Caddy](deploy/INSTALL.md#управление-уже-установленным-caddy).

## Выпуск

[GitHub Actions](https://github.com/M1khail909/caddy-remnawave/actions/workflows/image.yml) проверяет стабильные версии Caddy и трёх модулей через Go proxy по вторникам в 03:23 UTC. Если версии совпадают с опубликованными, плановая сборка пропускается. Для обновления базового Alpine при прежних версиях запустите **Run workflow** на main. Изменения Dockerfile, тестов или CI в main тоже запускают сборку. Для pull request публикация отключена.

CI передаёт конкретные версии в xcaddy и сравнивает результат с `caddy build-info`. В отдельном контейнере он проверяет тестовый Caddyfile, загрузку модулей, доступ к порталу входа, запрет анонимного доступа, вход с одноразовым паролем, доступ с тестовой сессией к панели и API, проксирование подписки, ответ 429 с Retry-After и снятие лимита. Тест использует изолированные данные и не обращается к настоящей панели, DNS API или базе пользователей.

После проверок один и тот же образ получает два тега в GHCR. Тег вида `2.11.9-r12.1` включает версию Caddy, номер запуска и номер попытки. `latest` указывает на последний опубликованный образ. Точные версии доступны в отчёте запуска. Если зависимость несовместима или базовый образ ещё не вышел, сборка завершится ошибкой до публикации. После исправления запустите workflow ещё раз.

## Подключение на VPS

1. Убедитесь, что `uname -m` показывает `x86_64`. Сохраните вне Git резервные копии Compose, Caddyfile и хранилища /data с сертификатами и локальной базой пользователей. Проверьте, что известны предыдущий образ и способ входа на сервер в обход прокси.
2. Скачайте [публичный образ GHCR](https://github.com/users/M1khail909/packages/container/package/caddy-remnawave) командой `docker pull ghcr.io/m1khail909/caddy-remnawave:2.11.9-r5.1`. Для установки и обновлений на VPS не нужны учётная запись GitHub или персональный токен.
3. Для ручного управления версиями в сервисе Caddy задайте `image: ghcr.io/m1khail909/caddy-remnawave:2.11.9-r5.1`. Сохраните прежние правила авторизации и все подключения томов. Если используете архив перехода с автообновлением, следуйте его инструкции с локальным тегом `caddy-remnawave:active` и `pull_policy: never`. Команды ниже предназначены для ручной установки.
4. Команды ниже предполагают, что ключ сервиса тоже называется remnawave-caddy. Проверьте его по `docker compose config --services`.

```sh
cd /opt/remnawave/caddy
docker compose pull remnawave-caddy &&
docker compose run --rm --no-deps remnawave-caddy caddy adapt --config /etc/caddy/Caddyfile >/dev/null &&
docker compose up -d --no-deps --no-build remnawave-caddy
docker compose ps remnawave-caddy
docker compose exec -T remnawave-caddy caddy list-modules --skip-standard
```

Команда adapt проверяет разбор конфигурации. Полную проверку через `caddy validate` проводите с тестовой копией данных, так как модули могут открывать хранилище. После замены контейнера проверьте HTTPS, вход, API и обновление тестовой подписки. При проблеме верните предыдущий тег и совместимый Caddyfile, повторите запуск только этого сервиса. Старый образ Remnawave не понимает rate_limit.

## Изменение лимитов

Модуль сам по себе не включает ограничения. В блоке домена подписки можно обернуть encode и reverse_proxy в route и добавить перед ними следующее правило.

```caddyfile
rate_limit {
    zone subscription {
        key {client_ip}
        events 60
        window 10s
    }
}
```

Это пример для начала измерений. Лимит общий для запросов с одного IP, включая ресурсы страницы и пользователей за NAT. За внешним прокси проверьте trusted_proxies и реальный адрес клиента. Правила API и входа настраивайте отдельно.

После изменения только Caddyfile проверьте, что контейнер видит новую версию файла, и примените её через `docker compose exec -T remnawave-caddy caddy reload --config /etc/caddy/Caddyfile`. Замена самого бинарника требует пересоздания Caddy. Публикация в GHCR не перезапускает сервисы на VPS.

Для дальнейших выпусков доступно [автообновление с проверками HTTPS и откатом](deploy/README.md). Основной установщик включает его автоматически.
