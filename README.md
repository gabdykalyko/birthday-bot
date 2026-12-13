# Birthday bot

Telegram-бот: хранит дни рождения для каждого чата, напоминает заранее и поздравляет в сам день (по умолчанию в 9:00 Asia/Almaty).

## Команды

| Команда | Что делает |
|---|---|
| `/add Имя ДД.ММ[.ГГГГ]` | добавить; с годом бот считает возраст |
| `/add @ник ДД.ММ` | добавить и тегнуть в поздравлении |
| ответом на сообщение: `/add ДД.ММ` | добавить автора сообщения и тегнуть, даже без ника |
| `/next` | 5 ближайших |
| `/list` | все, от ближайшего |
| `/remove [Имя]` | удалить; без имени покажет кнопки |
| `/time ЧЧ:ММ` | во сколько писать |
| `/before N` | за сколько дней напоминать (0 — не напоминать, до 30) |
| `/help`, `/start` | справка и кнопки |

В напоминании заранее имя пишется без `@`, чтобы не тегнуть именинника и не испортить сюрприз.

## Запуск

Деплоится через Coolify на hokage.dev (Dockerfile, volume на `/data`).

```sh
docker build -t birthday-bot .
docker run -d --restart=always -e TELEGRAM_BOT_TOKEN=... -v birthday-data:/data birthday-bot
```

Настройки (env): `TELEGRAM_BOT_TOKEN` (обязательно), `BOT_TZ` (`Asia/Almaty`), `REMIND_AT` (`09:00`), `REMIND_BEFORE_DAYS` (`3`), `DB_PATH` (`/data/birthdays.db` в Docker).

Старая база (первая версия) подхватывается сама: недостающие колонки добавляются при старте.

## Тесты

```sh
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt
.venv/bin/python tests/test_bot.py
```
