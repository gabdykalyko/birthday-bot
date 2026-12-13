import calendar
import datetime as dt
import logging
import os
import sqlite3
from zoneinfo import ZoneInfo

from telegram import Update
from telegram.error import TelegramError
from telegram.ext import Application, CommandHandler, ContextTypes

TZ = ZoneInfo(os.environ.get("BOT_TZ", "Asia/Almaty"))
DEFAULT_REMIND_AT = dt.time.fromisoformat(os.environ.get("REMIND_AT", "09:00")).strftime("%H:%M")
DB_PATH = os.environ.get("DB_PATH", "birthdays.db")

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
log = logging.getLogger(__name__)

HELP = (
    "Я напоминаю о днях рождения в этом чате.\n\n"
    "/add Имя ДД.ММ или /add Имя ДД.ММ.ГГГГ — добавить\n"
    "/remove Имя — удалить\n"
    "/list — все дни рождения\n"
    "/time ЧЧ:ММ — во сколько поздравлять\n\n"
    "Сейчас поздравляю в день рождения в {time} ({tz})."
)


def db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH)
    conn.execute(
        """CREATE TABLE IF NOT EXISTS birthdays (
               chat_id INTEGER NOT NULL,
               name    TEXT NOT NULL,
               day     INTEGER NOT NULL,
               month   INTEGER NOT NULL,
               year    INTEGER,
               UNIQUE (chat_id, name COLLATE NOCASE)
           )"""
    )
    conn.execute(
        """CREATE TABLE IF NOT EXISTS chats (
               chat_id   INTEGER PRIMARY KEY,
               remind_at TEXT,
               last_sent TEXT
           )"""
    )
    return conn


def parse_time(text: str) -> str:
    hour, minute = text.split(":")
    return dt.time(int(hour), int(minute)).strftime("%H:%M")


def remind_at(conn: sqlite3.Connection, chat_id: int) -> str:
    row = conn.execute("SELECT remind_at FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
    return (row and row[0]) or DEFAULT_REMIND_AT


def due_chats(conn: sqlite3.Connection, now: dt.datetime) -> dict[int, list[tuple[str, int | None]]]:
    """Chats whose reminder time has come today and that haven't been congratulated yet, with their birthday people."""
    today = now.date().isoformat()
    due: dict[int, list[tuple[str, int | None]]] = {}
    for chat_id, name, year in birthdays_on(conn, now.date()):
        row = conn.execute("SELECT remind_at, last_sent FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
        at, last_sent = row or (None, None)
        if last_sent != today and now.strftime("%H:%M") >= (at or DEFAULT_REMIND_AT):
            due.setdefault(chat_id, []).append((name, year))
    return due


def mark_sent(conn: sqlite3.Connection, chat_id: int, date: dt.date) -> None:
    conn.execute(
        "INSERT INTO chats (chat_id, last_sent) VALUES (?, ?) ON CONFLICT (chat_id) DO UPDATE SET last_sent = excluded.last_sent",
        (chat_id, date.isoformat()),
    )


def parse_date(text: str) -> tuple[int, int, int | None]:
    parts = text.split(".")
    if len(parts) not in (2, 3):
        raise ValueError
    day, month = int(parts[0]), int(parts[1])
    year = int(parts[2]) if len(parts) == 3 else None
    # 2000 is a leap year, so 29.02 without a year is accepted.
    dt.date(year or 2000, month, day)
    if year is not None and not 1900 <= year <= dt.date.today().year:
        raise ValueError
    return day, month, year


def birthdays_on(conn: sqlite3.Connection, date: dt.date) -> list[tuple[int, str, int | None]]:
    """(chat_id, name, year) of everyone celebrating on `date`; 29.02 people celebrate on 28.02 in non-leap years."""
    days = [date.day]
    if date.month == 2 and date.day == 28 and not calendar.isleap(date.year):
        days.append(29)
    marks = ",".join("?" * len(days))
    return conn.execute(
        f"SELECT chat_id, name, year FROM birthdays WHERE month = ? AND day IN ({marks}) ORDER BY chat_id, name",
        [date.month, *days],
    ).fetchall()


def greeting(name: str, year: int | None, today: dt.date) -> str:
    if year:
        return f"🎂 Сегодня день рождения у {name} — исполняется {today.year - year}! Поздравляем! 🎉"
    return f"🎂 Сегодня день рождения у {name}! Поздравляем! 🎉"


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with db() as conn:
        at = remind_at(conn, update.effective_chat.id)
    await update.effective_message.reply_text(HELP.format(time=at, tz=TZ.key))


async def time_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    if not context.args:
        with db() as conn:
            at = remind_at(conn, chat_id)
        await update.effective_message.reply_text(f"Поздравляю в {at} ({TZ.key}). Изменить: /time ЧЧ:ММ")
        return
    try:
        at = parse_time(context.args[0])
    except ValueError:
        await update.effective_message.reply_text("Формат: /time ЧЧ:ММ, например /time 10:30")
        return
    with db() as conn:
        conn.execute(
            "INSERT INTO chats (chat_id, remind_at) VALUES (?, ?) ON CONFLICT (chat_id) DO UPDATE SET remind_at = excluded.remind_at",
            (chat_id, at),
        )
    await update.effective_message.reply_text(f"Готово, буду поздравлять в {at} ({TZ.key})")


async def add_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    args = context.args
    try:
        if len(args) < 2:
            raise ValueError
        day, month, year = parse_date(args[-1])
    except ValueError:
        await update.effective_message.reply_text("Формат: /add Имя ДД.ММ или /add Имя ДД.ММ.ГГГГ")
        return
    name = " ".join(args[:-1])
    with db() as conn:
        conn.execute(
            """INSERT INTO birthdays (chat_id, name, day, month, year) VALUES (?, ?, ?, ?, ?)
               ON CONFLICT (chat_id, name COLLATE NOCASE)
               DO UPDATE SET day = excluded.day, month = excluded.month, year = excluded.year""",
            (update.effective_chat.id, name, day, month, year),
        )
    await update.effective_message.reply_text(f"Записал: {name} — {day:02d}.{month:02d}")


async def remove_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    name = " ".join(context.args)
    if not name:
        await update.effective_message.reply_text("Формат: /remove Имя")
        return
    with db() as conn:
        deleted = conn.execute(
            "DELETE FROM birthdays WHERE chat_id = ? AND name = ? COLLATE NOCASE",
            (update.effective_chat.id, name),
        ).rowcount
    await update.effective_message.reply_text(f"Удалил {name}" if deleted else f"{name} не найден, см. /list")


async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with db() as conn:
        rows = conn.execute(
            "SELECT name, day, month, year FROM birthdays WHERE chat_id = ? ORDER BY month, day, name",
            (update.effective_chat.id,),
        ).fetchall()
    if not rows:
        await update.effective_message.reply_text("Пока пусто. Добавь: /add Имя ДД.ММ")
        return
    lines = [f"{d:02d}.{m:02d}{'.' + str(y) if y else ''} — {n}" for n, d, m, y in rows]
    await update.effective_message.reply_text("\n".join(lines))


async def send_due_reminders(context: ContextTypes.DEFAULT_TYPE) -> None:
    now = dt.datetime.now(TZ)
    with db() as conn:
        due = due_chats(conn, now)
    for chat_id, people in due.items():
        for name, year in people:
            try:
                await context.bot.send_message(chat_id, greeting(name, year, now.date()))
            except TelegramError as e:
                log.warning("could not send to chat %s: %s", chat_id, e)
        # Marked even on failure, so a chat that kicked the bot isn't retried every minute all day.
        with db() as conn:
            mark_sent(conn, chat_id, now.date())


def main() -> None:
    db().close()
    app = Application.builder().token(os.environ["TELEGRAM_BOT_TOKEN"]).build()
    app.add_handler(CommandHandler(["start", "help"], help_cmd))
    app.add_handler(CommandHandler("add", add_cmd))
    app.add_handler(CommandHandler("remove", remove_cmd))
    app.add_handler(CommandHandler("list", list_cmd))
    app.add_handler(CommandHandler("time", time_cmd))
    app.job_queue.run_repeating(send_due_reminders, interval=60, first=1)
    app.run_polling()


if __name__ == "__main__":
    main()
