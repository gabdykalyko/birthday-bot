import calendar
import contextlib
import datetime as dt
import html
import logging
import os
import random
import sqlite3
from zoneinfo import ZoneInfo

from telegram import BotCommand, InlineKeyboardButton, InlineKeyboardMarkup, Update
from telegram.constants import ParseMode
from telegram.error import TelegramError
from telegram.ext import Application, CallbackQueryHandler, CommandHandler, ContextTypes, MessageHandler, filters

TZ = ZoneInfo(os.environ.get("BOT_TZ", "Asia/Almaty"))
DEFAULT_REMIND_AT = dt.time.fromisoformat(os.environ.get("REMIND_AT", "09:00")).strftime("%H:%M")
DEFAULT_BEFORE = int(os.environ.get("REMIND_BEFORE_DAYS", "3"))
MAX_BEFORE = 30
MAX_NAME = 64
DB_PATH = os.environ.get("DB_PATH", "birthdays.db")

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(__name__)

HELP = (
    "Я помню дни рождения в этом чате, напоминаю заранее и поздравляю в сам день.\n\n"
    "/add Имя ДД.ММ — добавить (можно с годом: ДД.ММ.ГГГГ)\n"
    "/add @ник ДД.ММ — добавить и тегнуть в поздравлении\n"
    "Ответом на сообщение человека: /add ДД.ММ — тоже тегну, даже без ника\n"
    "/next — ближайшие дни рождения\n"
    "/list — все\n"
    "/remove — удалить\n"
    "/time ЧЧ:ММ — во сколько писать\n"
    "/before N — за сколько дней напоминать (0 — не напоминать)\n\n"
    "Сейчас: пишу в {time} ({tz}), напоминаю {before}."
)

COMMANDS = [
    BotCommand("next", "Ближайшие дни рождения"),
    BotCommand("list", "Все дни рождения"),
    BotCommand("add", "Добавить: /add Имя ДД.ММ"),
    BotCommand("remove", "Удалить"),
    BotCommand("time", "Во сколько поздравлять"),
    BotCommand("before", "За сколько дней напоминать"),
    BotCommand("help", "Что я умею"),
]

GREETINGS = [
    "🎂 {name}, с днём рождения! 🎉",
    "🥳 Сегодня празднует {name}! Поздравляем! 🎉",
    "🎈 Внимание, чат! Сегодня день рождения: {name}. Не забудьте поздравить 🎁",
    "🍰 {name}, с днём рождения! Счастья, здоровья и всего самого лучшего!",
    "🎊 Ура, сегодня праздник: {name} отмечает день рождения!",
    "✨ {name}, с днём рождения! Пусть этот год будет лучше предыдущего 🎂",
]

MENU = InlineKeyboardMarkup(
    [
        [InlineKeyboardButton("📅 Ближайшие", callback_data="next"), InlineKeyboardButton("📋 Все", callback_data="list")],
        [InlineKeyboardButton("🗑 Удалить", callback_data="rm")],
    ]
)


# --- storage -----------------------------------------------------------------

_schema_ready = False


def connect() -> sqlite3.Connection:
    global _schema_ready
    conn = sqlite3.connect(DB_PATH)
    if not _schema_ready:
        conn.execute(
            """CREATE TABLE IF NOT EXISTS birthdays (
                   chat_id INTEGER NOT NULL,
                   name    TEXT NOT NULL,
                   day     INTEGER NOT NULL,
                   month   INTEGER NOT NULL,
                   year    INTEGER,
                   user_id INTEGER,
                   UNIQUE (chat_id, name COLLATE NOCASE)
               )"""
        )
        conn.execute(
            """CREATE TABLE IF NOT EXISTS chats (
                   chat_id     INTEGER PRIMARY KEY,
                   remind_at   TEXT,
                   last_sent   TEXT,
                   before_days INTEGER,
                   last_before TEXT
               )"""
        )
        # Databases created by the first version lack the newer columns.
        for table, column in [("birthdays", "user_id INTEGER"), ("chats", "before_days INTEGER"), ("chats", "last_before TEXT")]:
            existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
            if column.split()[0] not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {column}")
        conn.commit()
        _schema_ready = True
    return conn


@contextlib.contextmanager
def db():
    """A connection that commits on success and is always closed."""
    conn = connect()
    try:
        with conn:
            yield conn
    finally:
        conn.close()


def settings(conn: sqlite3.Connection, chat_id: int) -> tuple[str, int]:
    """(remind_at, before_days) for a chat, falling back to the defaults."""
    row = conn.execute("SELECT remind_at, before_days FROM chats WHERE chat_id = ?", (chat_id,)).fetchone()
    at, before = row or (None, None)
    return at or DEFAULT_REMIND_AT, DEFAULT_BEFORE if before is None else before


def set_setting(conn: sqlite3.Connection, chat_id: int, column: str, value) -> None:
    assert column in {"remind_at", "before_days", "last_sent", "last_before"}
    conn.execute(
        f"INSERT INTO chats (chat_id, {column}) VALUES (?, ?) ON CONFLICT (chat_id) DO UPDATE SET {column} = excluded.{column}",
        (chat_id, value),
    )


# --- dates and words ---------------------------------------------------------


def parse_time(text: str) -> str:
    hour, minute = text.split(":")
    return dt.time(int(hour), int(minute)).strftime("%H:%M")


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


def occurrence(day: int, month: int, year: int) -> dt.date:
    """The date a birthday is celebrated in `year`: 29.02 people celebrate on 28.02 in non-leap years."""
    if (day, month) == (29, 2) and not calendar.isleap(year):
        return dt.date(year, 2, 28)
    return dt.date(year, month, day)


def next_occurrence(day: int, month: int, today: dt.date) -> dt.date:
    date = occurrence(day, month, today.year)
    return date if date >= today else occurrence(day, month, today.year + 1)


def plural(n: int, one: str, few: str, many: str) -> str:
    n = abs(n) % 100
    if 11 <= n <= 14:
        return many
    if n % 10 == 1:
        return one
    if 2 <= n % 10 <= 4:
        return few
    return many


def in_days(n: int) -> str:
    if n == 0:
        return "сегодня"
    if n == 1:
        return "завтра"
    return f"через {n} {plural(n, 'день', 'дня', 'дней')}"


def years(n: int) -> str:
    return f"{n} {plural(n, 'год', 'года', 'лет')}"


def before_text(before: int) -> str:
    return f"за {before} {plural(before, 'день', 'дня', 'дней')}" if before else "только в сам день"


def quiet(name: str) -> str:
    """A name that won't ping anyone: `@user` would notify the person, which spoils a surprise."""
    return name.lstrip("@")


def mention(name: str, user_id: int | None) -> str:
    """HTML for a name that pings the person: a link by id, or a plain @username Telegram links by itself."""
    if user_id:
        return f'<a href="tg://user?id={user_id}">{html.escape(name)}</a>'
    return html.escape(name)


# --- what to say -------------------------------------------------------------


def birthdays_on(conn: sqlite3.Connection, date: dt.date) -> list[tuple[int, str, int | None, int | None]]:
    """(chat_id, name, year, user_id) of everyone celebrating on `date`."""
    days = [date.day]
    if date.month == 2 and date.day == 28 and not calendar.isleap(date.year):
        days.append(29)
    marks = ",".join("?" * len(days))
    return conn.execute(
        f"SELECT chat_id, name, year, user_id FROM birthdays WHERE month = ? AND day IN ({marks}) ORDER BY chat_id, name",
        [date.month, *days],
    ).fetchall()


def greeting(name: str, year: int | None, user_id: int | None, today: dt.date, rng=random) -> str:
    text = rng.choice(GREETINGS).format(name=mention(name, user_id))
    if year:
        text += f"\nСегодня исполняется {years(today.year - year)}."
    return text


def heads_up(days_ahead: int, date: dt.date, people: list[tuple[str, int | None]]) -> str:
    who = []
    for name, year in people:
        age = f" (исполнится {years(date.year - year)})" if year else ""
        who.append(f"{html.escape(quiet(name))}{age}")
    return (
        f"⏰ {in_days(days_ahead).capitalize()}, {date:%d.%m}, день рождения: {', '.join(who)}.\n"
        "Самое время подумать о подарке 🎁"
    )


def due_messages(conn: sqlite3.Connection, now: dt.datetime) -> list[tuple[int, str, str]]:
    """(chat_id, kind, text) for every reminder whose time has come today and that wasn't sent yet.

    kind is "today" for the greeting itself and "before" for the heads-up some days earlier.
    """
    today = now.date()
    hhmm = now.strftime("%H:%M")
    state = {
        chat_id: (at or DEFAULT_REMIND_AT, DEFAULT_BEFORE if before is None else before, last_sent, last_before)
        for chat_id, at, before, last_sent, last_before in conn.execute(
            "SELECT chat_id, remind_at, before_days, last_sent, last_before FROM chats"
        )
    }
    defaults = (DEFAULT_REMIND_AT, DEFAULT_BEFORE, None, None)
    out: list[tuple[int, str, str]] = []

    todays: dict[int, list[str]] = {}
    for chat_id, name, year, user_id in birthdays_on(conn, today):
        at, _, last_sent, _ = state.get(chat_id, defaults)
        if last_sent != today.isoformat() and hhmm >= at:
            todays.setdefault(chat_id, []).append(greeting(name, year, user_id, today))
    for chat_id, texts in todays.items():
        out.extend((chat_id, "today", text) for text in texts)

    ahead: dict[int, tuple[int, dt.date, list]] = {}
    for n in range(1, MAX_BEFORE + 1):
        date = today + dt.timedelta(days=n)
        for chat_id, name, year, _ in birthdays_on(conn, date):
            at, before, _, last_before = state.get(chat_id, defaults)
            if before == n and last_before != today.isoformat() and hhmm >= at:
                ahead.setdefault(chat_id, (n, date, []))[2].append((name, year))
    for chat_id, (n, date, people) in ahead.items():
        out.append((chat_id, "before", heads_up(n, date, people)))
    return out


def upcoming(conn: sqlite3.Connection, chat_id: int, today: dt.date) -> list[tuple[int, dt.date, str, int | None]]:
    """(rowid, next date, name, year) for everyone in the chat, nearest first."""
    rows = conn.execute("SELECT rowid, name, day, month, year FROM birthdays WHERE chat_id = ?", (chat_id,)).fetchall()
    items = [(rowid, next_occurrence(d, m, today), name, year) for rowid, name, d, m, year in rows]
    return sorted(items, key=lambda item: (item[1], item[2].lower()))


def list_text(conn: sqlite3.Connection, chat_id: int, today: dt.date, limit: int | None = None) -> str:
    items = upcoming(conn, chat_id, today)
    if not items:
        return "Пока пусто. Добавь: /add Имя ДД.ММ"
    lines = []
    for _, date, name, year in items[:limit]:
        age = f", {years(date.year - year)}" if year else ""
        lines.append(f"{date:%d.%m} · {quiet(name)}{age} · {in_days((date - today).days)}")
    if limit and len(items) > limit:
        lines.append(f"…и ещё {len(items) - limit}, все: /list")
    return "\n".join(lines)


# --- handlers ----------------------------------------------------------------


def today() -> dt.date:
    return dt.datetime.now(TZ).date()


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with db() as conn:
        at, before = settings(conn, update.effective_chat.id)
    text = HELP.format(time=at, tz=TZ.key, before=before_text(before))
    await update.effective_message.reply_text(text, reply_markup=MENU)


async def time_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    if not context.args:
        with db() as conn:
            at, _ = settings(conn, chat_id)
        await update.effective_message.reply_text(f"Пишу в {at} ({TZ.key}). Изменить: /time ЧЧ:ММ")
        return
    try:
        at = parse_time(context.args[0])
    except ValueError:
        await update.effective_message.reply_text("Формат: /time ЧЧ:ММ, например /time 10:30")
        return
    with db() as conn:
        set_setting(conn, chat_id, "remind_at", at)
    await update.effective_message.reply_text(f"Готово, буду писать в {at} ({TZ.key})")


async def before_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    chat_id = update.effective_chat.id
    if not context.args:
        with db() as conn:
            _, before = settings(conn, chat_id)
        await update.effective_message.reply_text(
            f"Напоминаю {before_text(before)}. Изменить: /before N (от 0 до {MAX_BEFORE})"
        )
        return
    try:
        before = int(context.args[0])
        if not 0 <= before <= MAX_BEFORE:
            raise ValueError
    except ValueError:
        await update.effective_message.reply_text(f"Формат: /before N, где N от 0 до {MAX_BEFORE}. Например /before 7")
        return
    with db() as conn:
        set_setting(conn, chat_id, "before_days", before)
    await update.effective_message.reply_text(
        f"Готово, буду напоминать {before_text(before)}" if before else "Готово, заранее не напоминаю, только поздравляю в сам день"
    )


async def add_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    message = update.effective_message
    args = context.args
    replied = message.reply_to_message.from_user if message.reply_to_message else None
    if replied and replied.is_bot:
        replied = None
    try:
        if not args:
            raise ValueError
        day, month, year = parse_date(args[-1])
        if len(args) >= 2:
            name, user_id = " ".join(args[:-1]), None
        elif replied:
            name, user_id = replied.full_name, replied.id
        else:
            raise ValueError
    except ValueError:
        await message.reply_text(
            "Формат: /add Имя ДД.ММ или /add Имя ДД.ММ.ГГГГ\n"
            "Чтобы тегнуть человека: /add @ник ДД.ММ или ответь на его сообщение: /add ДД.ММ"
        )
        return
    name = name[:MAX_NAME]
    with db() as conn:
        conn.execute(
            """INSERT INTO birthdays (chat_id, name, day, month, year, user_id) VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (chat_id, name COLLATE NOCASE)
               DO UPDATE SET day = excluded.day, month = excluded.month, year = excluded.year, user_id = excluded.user_id""",
            (update.effective_chat.id, name, day, month, year, user_id),
        )
    days = (next_occurrence(day, month, today()) - today()).days
    await message.reply_text(f"Записал: {quiet(name)}, {day:02d}.{month:02d} ({in_days(days)})")


async def remove_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    name = " ".join(context.args)
    if not name:
        await remove_picker(update)
        return
    with db() as conn:
        deleted = conn.execute(
            "DELETE FROM birthdays WHERE chat_id = ? AND name = ? COLLATE NOCASE",
            (update.effective_chat.id, name),
        ).rowcount
    await update.effective_message.reply_text(f"Удалил: {quiet(name)}" if deleted else f"{quiet(name)} не найден, см. /list")


async def remove_picker(update: Update) -> None:
    with db() as conn:
        items = upcoming(conn, update.effective_chat.id, today())
    if not items:
        await update.effective_message.reply_text("Пока пусто, удалять нечего.")
        return
    buttons = [[InlineKeyboardButton(f"🗑 {quiet(name)} · {date:%d.%m}", callback_data=f"rm:{rowid}")] for rowid, date, name, _ in items[:90]]
    buttons.append([InlineKeyboardButton("Отмена", callback_data="cancel")])
    await update.effective_message.reply_text("Кого удалить?", reply_markup=InlineKeyboardMarkup(buttons))


async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with db() as conn:
        text = list_text(conn, update.effective_chat.id, today())
    await update.effective_message.reply_text(text)


async def next_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    with db() as conn:
        text = list_text(conn, update.effective_chat.id, today(), limit=5)
    await update.effective_message.reply_text(text)


async def button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data or ""
    if data == "next":
        await query.answer()
        await next_cmd(update, context)
    elif data == "list":
        await query.answer()
        await list_cmd(update, context)
    elif data == "rm":
        await query.answer()
        await remove_picker(update)
    elif data == "cancel":
        await query.answer()
        await query.edit_message_text("Ок, ничего не удаляю.")
    elif data.startswith("rm:"):
        with db() as conn:
            row = conn.execute(
                "SELECT name FROM birthdays WHERE rowid = ? AND chat_id = ?", (int(data[3:]), update.effective_chat.id)
            ).fetchone()
            if row:
                conn.execute("DELETE FROM birthdays WHERE rowid = ?", (int(data[3:]),))
        await query.answer()
        await query.edit_message_text(f"Удалил: {quiet(row[0])}" if row else "Уже удалено.")
    else:
        await query.answer()


async def migrate_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A group that becomes a supergroup gets a new chat id; carry its birthdays and settings over."""
    message = update.effective_message
    if message.migrate_to_chat_id:
        old, new = message.chat_id, message.migrate_to_chat_id
    else:
        old, new = message.migrate_from_chat_id, message.chat_id
    with db() as conn:
        conn.execute("UPDATE OR IGNORE birthdays SET chat_id = ? WHERE chat_id = ?", (new, old))
        conn.execute("UPDATE OR IGNORE chats SET chat_id = ? WHERE chat_id = ?", (new, old))
    log.info("migrated chat %s -> %s", old, new)


async def send_due(context: ContextTypes.DEFAULT_TYPE) -> None:
    now = dt.datetime.now(TZ)
    with db() as conn:
        due = due_messages(conn, now)
    sent: set[tuple[int, str]] = set()
    for chat_id, kind, text in due:
        try:
            await context.bot.send_message(chat_id, text, parse_mode=ParseMode.HTML)
        except TelegramError as e:
            log.warning("could not send to chat %s: %s", chat_id, e)
        sent.add((chat_id, kind))
    # Marked even on failure, so a chat that kicked the bot isn't retried every minute all day.
    with db() as conn:
        for chat_id, kind in sent:
            set_setting(conn, chat_id, "last_sent" if kind == "today" else "last_before", now.date().isoformat())


async def post_init(app: Application) -> None:
    await app.bot.set_my_commands(COMMANDS)


def main() -> None:
    connect().close()
    app = Application.builder().token(os.environ["TELEGRAM_BOT_TOKEN"]).post_init(post_init).build()
    app.add_handler(CommandHandler(["start", "help"], help_cmd))
    app.add_handler(CommandHandler("add", add_cmd))
    app.add_handler(CommandHandler("remove", remove_cmd))
    app.add_handler(CommandHandler("list", list_cmd))
    app.add_handler(CommandHandler("next", next_cmd))
    app.add_handler(CommandHandler("time", time_cmd))
    app.add_handler(CommandHandler("before", before_cmd))
    app.add_handler(CallbackQueryHandler(button))
    app.add_handler(MessageHandler(filters.StatusUpdate.MIGRATE, migrate_chat))
    app.job_queue.run_repeating(send_due, interval=60, first=1)
    app.run_polling()


if __name__ == "__main__":
    main()
