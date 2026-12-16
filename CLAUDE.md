# birthday-bot

Telegram-бот: помнит дни рождения по чатам, поздравляет и предупреждает заранее. Подробности для пользователей — README.md.

## Стек
Python 3.13, python-telegram-bot[job-queue] 22.x (polling), SQLite (`DB_PATH`, в Docker `/data/birthdays.db`), sentry-sdk (`SENTRY_DSN`, пусто — выключен). Один файл `bot.py`.

## Запуск
```sh
python -m venv .venv && . .venv/bin/activate
pip install -r requirements-dev.txt
TELEGRAM_BOT_TOKEN=... python bot.py
```

## Тесты и линт
```sh
ruff check . && ruff format --check . && pytest
```
`tests/test_bot.py` — скрипт с assert'ами на уровне модуля (поддельный бот, временная БД); pytest импортирует его и считает одним тестом.

## Зависимости
Прямые — в `requirements.in` и `requirements-dev.in`. `requirements.txt` и `requirements-dev.txt` — lock-файлы с хешами, руками их не правим, а пересобираем под Python 3.13: `pip-compile --generate-hashes --strip-extras --allow-unsafe requirements.in` (и так же для `requirements-dev.in`). В CI `pip-audit` проверяет `requirements.txt`.

## Деплой
Образ собирает GitHub Actions (`.github/workflows/image.yml`) после зелёного CI на `main` и кладёт в GHCR: `ghcr.io/gabdykalyko/birthday-bot:<sha>` и `:main`. Потом workflow вызывает деплой Coolify, и Coolify только скачивает `:main` (тип приложения Docker Compose, в `docker-compose.yaml` нет `build:`), на сервере ничего не собирается. Откат: Actions → Image → Run workflow с `sha` прошлого коммита. Volume на `/data` (SQLite и `state.pickle`). Не терять volume. Проверка: `ssh hokage docker ps` (контейнер с `birthday-data`), логи — polling без ошибок.

## Процесс
Только через PR: ветка → CI (ruff, pytest, docker build) зелёный → squash-merge. В `main` напрямую не пушим. Dependabot — раз в неделю, группами.

## Ресурсы
Лимит памяти `mem_limit: 128m` в `docker-compose.yaml`. Volume подключён как external с прежним именем, переименовывать его нельзя.
