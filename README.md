# Birthday bot

Telegram-бот: хранит дни рождения для каждого чата и поздравляет в день рождения (по умолчанию в 9:00 Asia/Almaty).

Команды: `/add Имя ДД.ММ[.ГГГГ]`, `/remove Имя`, `/list`, `/time ЧЧ:ММ`, `/help`.

## Запуск

```sh
docker build -t birthday-bot .
docker run -d --restart=always -e TELEGRAM_BOT_TOKEN=... -v birthday-data:/data birthday-bot
```

Настройки (env): `BOT_TZ` (по умолчанию `Asia/Almaty`), `REMIND_AT` — время по умолчанию для новых чатов (`09:00`), `DB_PATH`.

Тесты: `python tests/test_bot.py` (нужен установленный `python-telegram-bot`).
