# Abris Reporting

Приложение отчётности Abris: события, регистрации, email-аналитика и роли пользователей. Python 3.12, WSGI/Gunicorn, SQLite; сборка через Dockerfile.

Код восстановлен из работающего контейнера Railway 08.12.2026, deployment `aa725d45-ca9a-4684-92ee-c9e826cf49be`. Этот репозиторий содержит приложение. Контакты, рабочая статистика, закрытые настройки и пароли хранятся в отдельной резервной копии владельца. JSON-файлы первоначальных данных здесь пустые; без восстановления базы открывается новый экземпляр.

## Локальный запуск

```sh
python3.12 -m venv .venv
. .venv/bin/activate
pip install -r requirements.txt
export NO_AUTOSYNC=1
export REPORT_OWNER_ONLY=1
export ALLOW_HTTP_LOCAL=1
export DATA_DIR="$PWD/data"
export REPORT_PASSWORD_HASH="$(python -c 'from getpass import getpass; from password_auth import password_hash; print(password_hash(getpass("Пароль владельца: ")))')"
python app.py
```

Открыть http://127.0.0.1:8765. `.env.example` описывает основные настройки; приложение само `.env` не загружает. Не публикуйте `.env`, базу или резервные копии.

## Развёртывание в другом Railway-аккаунте

1. Сделайте fork репозитория в нужный GitHub-аккаунт либо используйте GitHub → Settings → General → Transfer ownership для передачи репозитория.
2. В новом Railway-аккаунте создайте проект из этого GitHub-репозитория. Выберите Dockerfile; корневая папка — `/`.
3. Подключите постоянный Volume в `/data`. Для переноса текущего экземпляра установите `DATA_DIR=/data/abris-restore`.
4. Задайте `REPORT_OWNER_ONLY=1`, новый `REPORT_PASSWORD_HASH`, `NO_AUTOSYNC=1`, `SYNC_INTERVAL_SECONDS=900`. Хеш можно получить командой из локального запуска. В production не включайте `ALLOW_HTTP_LOCAL`.
5. При необходимости добавьте `SELZY_API_KEY` через Variables. Сначала сохраните `NO_AUTOSYNC=1`, чтобы проверить восстановление до обращения к Selzy. Автосбор включается только явным `NO_AUTOSYNC=0`.
6. Пока приложение остановлено, восстановите `reporting.sqlite3` из личной резервной копии в каталог `DATA_DIR`. Сначала проверьте `PRAGMA integrity_check`. Не копируйте живой SQLite отдельно от WAL: используйте согласованный backup.
7. Для точного сохранения привязок замените пустые JSON-конфиги из репозитория их личными копиями: `event_mappings.json`, `audience_mappings.json`, `landing_catalog.json`, `event_schedule_owner.json`, `mail_campaign_groups.json`, `mail_event_dates.json`. Не коммитьте закрытые значения в публичный fork. Исходные значения находятся в личном архиве `recovered/`; для приватного восстановления можно собирать из этой папки.
8. Запустите приложение, создайте HTTPS-домен, проверьте `/health`, вход владельца, события, регистрации и фильтры. В настройках Railway укажите healthcheck `/health` и один экземпляр сервиса для SQLite.
9. Сверьте результаты с прежним экземпляром до смены ссылок и отключения старого сервиса. Код в GitHub сам по себе не переносит Volume, Variables, домен или историю Railway.

Dockerfile является основным способом сборки. `railway.json` сохранён из контейнера как исходная конфигурация; если новая версия Railway не применяет его, задайте healthcheck, restart policy и число экземпляров через интерфейс Railway.

## Проверки

```sh
python -m unittest discover -v
```

Тесты используют временную базу и синтетические контакты. Для проверки без внешних запросов используйте `NO_AUTOSYNC=1` и не задавайте ключ Selzy.

## Перенос на другую платформу

Нужны Docker, постоянный каталог `DATA_DIR`, переменные окружения и HTTPS. Контейнер слушает `PORT` (по умолчанию 8080). Секреты передавайте через настройки хостинга; данные и закрытые конфиги — через личную резервную копию.


## Email Dashboard · TEST classification (2026-12-08)

The overview defaults to real sends. Three filters let reviewers inspect real, test, or all sends. Main KPIs and charts exclude TEST in every mode; test rows are retained for inspection/export. Owners can change the test status in expanded campaign details. Overrides live in SQLite `mail_classifications`, survive synchronization, and take precedence over automatic evidence.

Automatic rules use explicit test names, confirmed test-only lists, and complete recipient reports matched against privately reviewed test audiences. Mixed lists and small sends are not automatically tests. Private `test_audiences.json` and `test_recipient_evidence.json` contain deployment-specific evidence; public files are sanitized placeholders. Keep their populated copies with the private migration backup.

DR = delivered/sent; OR = read_unique/delivered; CTR = clicked_unique/delivered; unsubscribe/spam rates = respective count/delivered. Bounce Rate uses confirmed hard and soft delivery failures from complete terminal delivery reports; internal errors, skips, pending and unknown statuses are not silently treated as bounces. Missing values and partial coverage remain visible. Percentages aggregate paired counters, never average individual rates. Source: [Selzy API statistics](https://selzy.com/en/support/api/statistics/get-campaign-common-stats/) and [delivery statuses](https://selzy.com/en/support/reports/delivery-report/).

Report assembly caches invalidate on SQLite/WAL/evidence changes. Large JSON responses use gzip; stale searches are cancelled; result rows are shown in batches of 50 while exports retain the complete filtered set.

Validation: `python3 -m unittest -q test_marketing_qa test_people test_dashboard_tests test_http_qa` and `node --check static/overview.js`.
