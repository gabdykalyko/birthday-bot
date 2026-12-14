import asyncio
import calendar
import contextlib
import datetime as dt
import html
import logging
import os
import random
import re
import sqlite3
from zoneinfo import ZoneInfo

import sentry_sdk
from telegram import (
    BotCommand,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    ReplyKeyboardMarkup,
    Update,
)
from telegram.constants import ChatMemberStatus, ChatType, ParseMode
from telegram.error import TelegramError
from telegram.ext import (
    Application,
    CallbackQueryHandler,
    ChatMemberHandler,
    CommandHandler,
    ContextTypes,
    MessageHandler,
    PersistenceInput,
    PicklePersistence,
    filters,
)

TZ = ZoneInfo(os.environ.get("BOT_TZ", "Asia/Almaty"))
DEFAULT_REMIND_AT = dt.time.fromisoformat(os.environ.get("REMIND_AT", "00:00")).strftime("%H:%M")
# Heads-up "in 3 days" goes out in the daytime, not at midnight with the greeting.
BEFORE_AT = dt.time.fromisoformat(os.environ.get("REMIND_BEFORE_AT", "10:00")).strftime("%H:%M")
DEFAULT_BEFORE = int(os.environ.get("REMIND_BEFORE_DAYS", "3"))
MAX_BEFORE = 30
MAX_NAME = 64
MAX_GREETINGS = 20
MAX_GREETING_LEN = 1000
NAME_MARK = "ИМЯ"
DB_PATH = os.environ.get("DB_PATH", "birthdays.db")
# Conversation state (half-finished "add", "who was added last") survives restarts and deploys.
STATE_PATH = os.environ.get("STATE_PATH", os.path.join(os.path.dirname(DB_PATH) or ".", "state.pickle"))

logging.basicConfig(format="%(asctime)s %(levelname)s %(message)s", level=logging.INFO)
logging.getLogger("httpx").setLevel(logging.WARNING)
log = logging.getLogger(__name__)

PRIVATE_HELP = (
    "🎂 Я помню дни рождения и поздравляю с ними.\n\n"
    "Сейчас настраиваем: {where}.\n"
    "Переключиться между группами и личным списком: 🔀 Сменить список\n"
    "{schedule}\n\n"
    "Пользуйтесь кнопками внизу 👇\n\n"
    "Чтобы я поздравлял в группе: добавьте меня в группу (кнопка «🔀 Сменить список»), "
    "нажмите там «Настроить» и возвращайтесь сюда."
)

GROUP_HELP = (
    "Я напоминаю о днях рождения в этой группе. {schedule}\n\n"
    "Кто когда празднует, смотрите кнопками ниже.\n"
    "Каждый может добавить себя: кнопка «🎂 Добавить мой день рождения», в поздравлении я вас отмечу.\n"
    "Добавлять дни рождения и настраивать меня могут админы группы, в личке со мной, "
    "чтобы не засорять чат: кнопка «Настроить»."
)

PRIVATE_COMMANDS = [
    BotCommand("next", "Ближайшие дни рождения"),
    BotCommand("list", "Все дни рождения"),
    BotCommand("add", "Добавить: /add Имя ДД.ММ"),
    BotCommand("remove", "Удалить"),
    BotCommand("groups", "Сменить список: группа или личный"),
    BotCommand("settings", "Настройки"),
    BotCommand("time", "Во сколько писать"),
    BotCommand("before", "За сколько дней напоминать"),
    BotCommand("help", "Что я умею"),
]

GROUP_COMMANDS = [
    BotCommand("next", "Ближайшие дни рождения"),
    BotCommand("list", "Все дни рождения"),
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

ADMIN = {ChatMemberStatus.ADMINISTRATOR, ChatMemberStatus.OWNER}
GONE = {ChatMemberStatus.LEFT, ChatMemberStatus.BANNED}
ANONYMOUS_ADMIN = 1087968824
PERSONAL = "🙋 Личный список\n"  # the user Telegram shows for anonymous group admins

# Quotes and punctuation people paste around dates and names, e.g. copying «5 мая» from a hint.
STRAY = " \t\n«»\"'“”„‘’`.,!?;:()"

MONTHS = ["янв", "фев", "мар", "апр", "ма", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"]

BTN_NEXT, BTN_LIST, BTN_ADD, BTN_REMOVE, BTN_SETTINGS, BTN_GROUPS = (
    "📅 Ближайшие",
    "📋 Все",
    "➕ Добавить",
    "🗑 Удалить",
    "⚙️ Настройки",
    "🔀 Сменить список",
)
MAIN_KEYBOARD = ReplyKeyboardMarkup(
    [[BTN_NEXT, BTN_LIST], [BTN_ADD, BTN_REMOVE], [BTN_SETTINGS, BTN_GROUPS]],
    resize_keyboard=True,
    is_persistent=True,
)
GROUP_BUTTONS = InlineKeyboardMarkup(
    [[InlineKeyboardButton("📅 Ближайшие", callback_data="next"), InlineKeyboardButton("📋 Все", callback_data="list")]]
)
TIME_CHOICES = ["00:00", "08:00", "09:00", "10:00", "12:00", "18:00"]
BEFORE_CHOICES = [(0, "Не предупреждать"), (1, "За 1 день"), (3, "За 3 дня"), (7, "За неделю")]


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
                   greeting TEXT,
                   username TEXT,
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
        # Groups the bot is in, to offer them in /groups.
        conn.execute("CREATE TABLE IF NOT EXISTS groups (chat_id INTEGER PRIMARY KEY, title TEXT)")
        # Which list a user is editing in private messages: their own chat id or a group's.
        conn.execute("CREATE TABLE IF NOT EXISTS users (user_id INTEGER PRIMARY KEY, current_chat INTEGER)")
        # A chat's own greeting texts; when there are any they replace the built-in ones.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS greetings (id INTEGER PRIMARY KEY, chat_id INTEGER NOT NULL, text TEXT NOT NULL)"
        )
        # Who set up which group, so /groups doesn't have to ask Telegram about every group the bot is in.
        conn.execute(
            "CREATE TABLE IF NOT EXISTS admins (chat_id INTEGER NOT NULL, user_id INTEGER NOT NULL, PRIMARY KEY (chat_id, user_id))"
        )
        # Databases created by the first version lack the newer columns.
        for table, column in [
            ("birthdays", "user_id INTEGER"),
            ("chats", "before_days INTEGER"),
            ("chats", "last_before TEXT"),
            ("birthdays", "greeting TEXT"),
            ("birthdays", "username TEXT"),
        ]:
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


def remember_group(conn: sqlite3.Connection, chat_id: int, title: str | None) -> None:
    conn.execute(
        "INSERT INTO groups (chat_id, title) VALUES (?, ?) ON CONFLICT (chat_id) DO UPDATE SET title = excluded.title",
        (chat_id, title),
    )


def forget_group(conn: sqlite3.Connection, chat_id: int) -> None:
    """The bot left the group. Its birthdays stay, so adding the bot back restores them."""
    conn.execute("DELETE FROM groups WHERE chat_id = ?", (chat_id,))
    conn.execute("DELETE FROM admins WHERE chat_id = ?", (chat_id,))


def note_admin(conn: sqlite3.Connection, chat_id: int, user_id: int) -> None:
    if user_id != ANONYMOUS_ADMIN:
        conn.execute("INSERT OR IGNORE INTO admins (chat_id, user_id) VALUES (?, ?)", (chat_id, user_id))


def group_title(conn: sqlite3.Connection, chat_id: int) -> str:
    row = conn.execute("SELECT title FROM groups WHERE chat_id = ?", (chat_id,)).fetchone()
    return (row and row[0]) or "группа"


def current_chat(conn: sqlite3.Connection, user_id: int) -> int:
    row = conn.execute("SELECT current_chat FROM users WHERE user_id = ?", (user_id,)).fetchone()
    return (row and row[0]) or user_id


def set_current(conn: sqlite3.Connection, user_id: int, chat_id: int) -> None:
    conn.execute(
        "INSERT INTO users (user_id, current_chat) VALUES (?, ?) ON CONFLICT (user_id) DO UPDATE SET current_chat = excluded.current_chat",
        (user_id, chat_id),
    )


# --- dates and words ---------------------------------------------------------


def parse_time(text: str) -> str:
    hour, minute = text.split(":")
    return dt.time(int(hour), int(minute)).strftime("%H:%M")


def parse_date(text: str) -> tuple[int, int, int | None]:
    """14.03, 14/03, 14-03, 14 03, 14 марта, with an optional year: 14.03.1990, 14 марта 1990."""
    parts = [p for p in re.split(r"[.\-/\s]+", text.strip(STRAY).lower()) if p]
    if len(parts) not in (2, 3):
        raise ValueError
    day = int(parts[0])
    if parts[1].isdigit():
        month = int(parts[1])
    else:
        month = next((i + 1 for i, prefix in enumerate(MONTHS) if parts[1].startswith(prefix)), 0)
    year = int(parts[2]) if len(parts) == 3 else None
    # 2000 is a leap year, so 29.02 without a year is accepted.
    dt.date(year or 2000, month, day)
    if year is not None and not 1900 <= year <= dt.date.today().year:
        raise ValueError
    return day, month, year


def split_name_date(text: str) -> tuple[str, tuple[int, int, int | None]] | None:
    """'Аня 14 марта', 'Бабушка 5.05.1950' -> (name, date); None if the text doesn't end with a date."""
    words = text.split()
    for n in (3, 2, 1):
        if len(words) > n:
            try:
                return " ".join(words[:-n]), parse_date(" ".join(words[-n:]))
            except ValueError:
                continue
    return None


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


MONTHS_GENITIVE = [
    "января",
    "февраля",
    "марта",
    "апреля",
    "мая",
    "июня",
    "июля",
    "августа",
    "сентября",
    "октября",
    "ноября",
    "декабря",
]


def human_date(day: int, month: int, year: int | None = None) -> str:
    """24 декабря, 5 мая 1960."""
    return f"{day} {MONTHS_GENITIVE[month - 1]}" + (f" {year}" if year else "")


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


def mention(name: str, user_id: int | None, username: str | None = None) -> str:
    """HTML for a name that pings the person.

    A known account becomes a link on the name. A username can only ping when it's in the text, so it goes in
    brackets after the name. A name typed as @username is left as is: Telegram links it by itself.
    """
    if user_id:
        return f'<a href="tg://user?id={user_id}">{html.escape(name)}</a>'
    if username:
        return f"{html.escape(name)} (@{html.escape(username)})"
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


def custom_greetings(conn: sqlite3.Connection, chat_id: int) -> list[tuple[int, str]]:
    return conn.execute("SELECT id, text FROM greetings WHERE chat_id = ? ORDER BY id", (chat_id,)).fetchall()


def fill(template: str, name_html: str) -> str:
    """A user-written greeting as HTML: ИМЯ becomes the name, or the name goes first if ИМЯ is missing."""
    text = html.escape(template)
    if NAME_MARK in text:
        return text.replace(NAME_MARK, name_html)
    return f"🎂 {name_html}!\n\n{text}"


def greeting(
    name: str,
    year: int | None,
    user_id: int | None,
    today: dt.date,
    rng=random,
    custom: list[str] | None = None,
    personal: str | None = None,
    username: str | None = None,
) -> str:
    """The person's own text if they have one, else a random one of the chat's texts, else a built-in one."""
    name_html = mention(name, user_id, username)
    if personal:
        text = fill(personal, name_html)
    elif custom:
        text = fill(rng.choice(custom), name_html)
    else:
        text = rng.choice(GREETINGS).format(name=name_html)
    if year:
        text += f"\nСегодня исполняется {years(today.year - year)}."
    return text


def heads_up(days_ahead: int, date: dt.date, people: list[tuple[str, int | None]]) -> str:
    who = []
    for name, year in people:
        age = f" (исполнится {years(date.year - year)})" if year else ""
        who.append(f"{html.escape(quiet(name))}{age}")
    return (
        f"⏰ {in_days(days_ahead).capitalize()}, {human_date(date.day, date.month)}, день рождения: {', '.join(who)}.\n"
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
            custom = [text for _, text in custom_greetings(conn, chat_id)]
            personal, username = conn.execute(
                "SELECT greeting, username FROM birthdays WHERE chat_id = ? AND name = ?", (chat_id, name)
            ).fetchone()
            text = greeting(name, year, user_id, today, custom=custom, personal=personal, username=username)
            todays.setdefault(chat_id, []).append(text)
    for chat_id, texts in todays.items():
        out.extend((chat_id, "today", text) for text in texts)

    ahead: dict[int, tuple[int, dt.date, list]] = {}
    for n in range(1, MAX_BEFORE + 1):
        date = today + dt.timedelta(days=n)
        for chat_id, name, year, _ in birthdays_on(conn, date):
            _, before, _, last_before = state.get(chat_id, defaults)
            if before == n and last_before != today.isoformat() and hhmm >= BEFORE_AT:
                ahead.setdefault(chat_id, (n, date, []))[2].append((name, year))
    for chat_id, (n, date, people) in ahead.items():
        out.append((chat_id, "before", heads_up(n, date, people)))
    return out


def upcoming(conn: sqlite3.Connection, chat_id: int, today: dt.date) -> list[tuple[int, dt.date, str, int | None]]:
    """(rowid, next date, name, year) for everyone in the chat, nearest first."""
    rows = conn.execute("SELECT rowid, name, day, month, year FROM birthdays WHERE chat_id = ?", (chat_id,)).fetchall()
    items = [(rowid, next_occurrence(d, m, today), name, year) for rowid, name, d, m, year in rows]
    return sorted(items, key=lambda item: (item[1], item[2].lower()))


def schedule_text(at: str, before: int) -> str:
    text = f"Поздравляю в сам день в {at}"
    if before:
        text += f", а за {before} {plural(before, 'день', 'дня', 'дней')} предупреждаю в {BEFORE_AT}"
    return f"{text} ({TZ.key})."


def settings_view(at: str, before: int) -> tuple[str, InlineKeyboardMarkup]:
    text = (
        "⚙️ Настройки\n\n"
        f"🎂 Поздравляю в сам день в {at}\n"
        f"⏰ Заранее: {before_text(before)}{f', в {BEFORE_AT}' if before else ''}\n\n"
        "Сверху время поздравления, снизу за сколько предупреждать.\n"
        "Другое время: напишите /time 07:30"
    )

    def mark(selected: bool, label: str) -> str:
        return f"✅ {label}" if selected else label

    times = [InlineKeyboardButton(mark(t == at, t), callback_data=f"t:{t}") for t in TIME_CHOICES]
    befores = [InlineKeyboardButton(mark(n == before, label), callback_data=f"b:{n}") for n, label in BEFORE_CHOICES]
    own = [InlineKeyboardButton("✍️ Свои поздравления", callback_data="g")]
    demo = [InlineKeyboardButton("🔔 Показать пример", callback_data="demo")]
    return text, InlineKeyboardMarkup([times[:3], times[3:], befores[:2], befores[2:], own, demo])


def demo_messages(conn: sqlite3.Connection, chat_id: int, today: dt.date, rng=random) -> list[str]:
    """What the nearest birthday will look like: the heads-up and the greetings, without pinging anyone."""
    items = upcoming(conn, chat_id, today)
    if items:
        date = items[0][1]
        people = []
        for rowid, d, name, year in items:
            if d != date:
                break
            (personal,) = conn.execute("SELECT greeting FROM birthdays WHERE rowid = ?", (rowid,)).fetchone()
            people.append((name, year, personal))
        names = ", ".join(html.escape(quiet(name)) for name, _, _ in people)
        title = f"👀 Пример: ближайший день рождения {human_date(date.day, date.month)}: {names}"
    else:
        date, people = today, [("Аня", None, None)]
        title = "👀 Пример: в этом списке пока никого нет, показываю на Ане"
    at, before = settings(conn, chat_id)
    custom = [text for _, text in custom_greetings(conn, chat_id)]
    out = [title]
    if before:
        out.append(
            f"<i>За {before} {plural(before, 'день', 'дня', 'дней')}, в {BEFORE_AT}:</i>\n\n"
            + heads_up(before, date, [(name, year) for name, year, _ in people])
        )
    else:
        out.append("<i>Заранее не предупреждаю (выключено в настройках).</i>")
    for name, year, personal in people[:3]:
        text = greeting(quiet(name), year, None, date, rng=rng, custom=custom, personal=personal)
        out.append(f"<i>В сам день, в {at}:</i>\n\n{text}")
    return out


def greetings_view(custom: list[tuple[int, str]]) -> tuple[str, InlineKeyboardMarkup]:
    def short(text: str) -> str:
        line = " ".join(text.split())
        return line if len(line) <= 60 else line[:59] + "…"

    if custom:
        lines = [f"{i}. {short(text)}" for i, (_, text) in enumerate(custom, 1)]
        text = (
            "✍️ Ваши поздравления. Каждый раз беру случайное из них:\n\n"
            + "\n".join(lines)
            + "\n\nУдалите все, и вернутся стандартные."
        )
    else:
        examples = "\n".join(f"• {g.format(name='Аня')}" for g in GREETINGS)
        text = f"✍️ Сейчас стандартные поздравления, беру случайное:\n\n{examples}\n\nДобавьте своё, и я буду поздравлять вашими текстами."
    buttons = [
        [InlineKeyboardButton("➕ Добавить своё", callback_data="g+")],
        [InlineKeyboardButton("👤 Для конкретного человека", callback_data="pp")],
    ]
    if custom:
        trash = [InlineKeyboardButton(f"🗑 {i}", callback_data=f"g-:{gid}") for i, (gid, _) in enumerate(custom, 1)]
        buttons += [trash[i : i + 7] for i in range(0, len(trash), 7)]
        buttons.append([InlineKeyboardButton("👀 Пример", callback_data="g?")])
    buttons.append([InlineKeyboardButton("⬅️ Настройки", callback_data="settings")])
    return text, InlineKeyboardMarkup(buttons)


def person_view(rowid: int, name: str, text: str | None) -> tuple[str, InlineKeyboardMarkup]:
    back = InlineKeyboardButton("⬅️ Назад", callback_data="pp")
    if text:
        view = f"👤 {quiet(name)}\n\nЛичное поздравление:\n\n{text}"
        buttons = [
            [
                InlineKeyboardButton("✏️ Изменить", callback_data=f"p+:{rowid}"),
                InlineKeyboardButton("🗑 Убрать", callback_data=f"p-:{rowid}"),
            ],
            [back],
        ]
    else:
        view = f"👤 {quiet(name)}\n\nОсобого поздравления нет, беру общее. Напишите своё, и в день рождения будет именно оно."
        buttons = [[InlineKeyboardButton("✏️ Написать", callback_data=f"p+:{rowid}")], [back]]
    return view, InlineKeyboardMarkup(buttons)


def personal_button(rowid: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup([[InlineKeyboardButton("✍️ Своё поздравление", callback_data=f"p+:{rowid}")]])


GREETING_PROMPT = (
    "Напишите поздравление одним сообщением.\n\n"
    f"Вместо имени напишите {NAME_MARK}, я подставлю нужное имя. Например:\n"
    f"«{NAME_MARK}, с днём рождения! 🎉 Оставайся такой же классной!»\n\n"
    f"Если не напишете {NAME_MARK}, я поставлю имя в начало."
)


def list_text(
    conn: sqlite3.Connection,
    chat_id: int,
    today: dt.date,
    limit: int | None = None,
    empty: str = "Пока пусто. Добавьте: /add Имя ДД.ММ",
) -> str:
    items = upcoming(conn, chat_id, today)
    if not items:
        return empty
    lines = []
    for _, date, name, year in items[:limit]:
        age = f", {years(date.year - year)}" if year else ""
        lines.append(f"{human_date(date.day, date.month)} · {quiet(name)}{age} · {in_days((date - today).days)}")
    if limit and len(items) > limit:
        lines.append(f"…и ещё {len(items) - limit}, нажмите 📋 Все")
    return "\n".join(lines)


# --- who may do what ---------------------------------------------------------


def today() -> dt.date:
    return dt.datetime.now(TZ).date()


def is_private(update: Update) -> bool:
    return update.effective_chat.type == ChatType.PRIVATE


async def is_admin(bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
    except TelegramError:
        # Not in the chat any more, or the bot was removed from it.
        return False
    return member.status in ADMIN


async def sender_is_admin(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    message = update.effective_message
    chat = update.effective_chat
    if update.callback_query is None and message.sender_chat and message.sender_chat.id == chat.id:
        return True  # an anonymous admin posts as the group itself
    return await is_admin(context.bot, chat.id, update.effective_user.id)


async def say(update: Update, text: str, markup: InlineKeyboardMarkup | None = None, header: str = "") -> None:
    await update.effective_message.reply_text(header + text, reply_markup=markup)


async def resolve(update: Update, context: ContextTypes.DEFAULT_TYPE, change: bool) -> tuple[int, str] | None:
    """The chat a command acts on, and a header for replies naming it.

    In a group that is the group itself; changes need an admin. In private messages it is the list the user
    picked in /groups, which must still be a group they administer. None, after telling the user why, if not allowed.
    """
    chat, user = update.effective_chat, update.effective_user
    if not is_private(update):
        with db() as conn:
            remember_group(conn, chat.id, chat.title)
        if change:
            if not await sender_is_admin(update, context):
                await say(update, "Это могут только админы группы, в личке со мной.", setup_markup(context, chat.id))
                return None
            with db() as conn:
                note_admin(conn, chat.id, user.id)
        return chat.id, ""
    with db() as conn:
        target = current_chat(conn, user.id)
        title = group_title(conn, target)
    if target == user.id:
        return target, PERSONAL
    if await is_admin(context.bot, target, user.id):
        return target, f"📍 {title}\n"
    with db() as conn:
        set_current(conn, user.id, user.id)
    await say(
        update,
        f"Вы больше не админ в «{title}» или меня оттуда убрали. Переключил на ваш личный список. Выбрать группу: /groups",
    )
    return None


# --- keyboards ---------------------------------------------------------------


def setup_markup(context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        [
            [
                InlineKeyboardButton(
                    "🎂 Добавить мой день рождения", url=f"https://t.me/{context.bot.username}?start=me{chat_id}"
                )
            ],
            [
                InlineKeyboardButton("📅 Ближайшие", callback_data="next"),
                InlineKeyboardButton("📋 Все", callback_data="list"),
            ],
            [
                InlineKeyboardButton(
                    "⚙️ Настроить (для админов)", url=f"https://t.me/{context.bot.username}?start=g{chat_id}"
                )
            ],
        ]
    )


# --- handlers ----------------------------------------------------------------


async def send_group_help(
    context: ContextTypes.DEFAULT_TYPE, chat_id: int, title: str | None, hello: bool = False
) -> None:
    with db() as conn:
        remember_group(conn, chat_id, title)
        at, before = settings(conn, chat_id)
    text = ("👋 Привет! " if hello else "") + GROUP_HELP.format(schedule=schedule_text(at, before))
    await context.bot.send_message(chat_id, text, reply_markup=setup_markup(context, chat_id))


async def private_help(update: Update, context: ContextTypes.DEFAULT_TYPE, target: int) -> None:
    with db() as conn:
        at, before = settings(conn, target)
        title = group_title(conn, target)
    where = "ваш личный список, пишу сюда" if target == update.effective_user.id else f"группа «{title}»"
    text = PRIVATE_HELP.format(where=where, schedule=schedule_text(at, before))
    await say(update, text, MAIN_KEYBOARD)


async def help_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_private(update):
        if context.args:
            return  # "/start add" from the add-to-group link; the welcome is sent on joining
        chat = update.effective_chat
        await send_group_help(context, chat.id, chat.title)
        return
    if context.args and context.args[0].startswith("me"):
        try:
            await self_register(update, context, int(context.args[0][2:]))
            return
        except ValueError:
            pass
    if context.args and context.args[0].startswith("g"):
        try:
            await choose(update, context, int(context.args[0][1:]))
            return
        except ValueError:
            pass
    target = await resolve(update, context, change=False)
    if target:
        await private_help(update, context, target[0])


def not_admin_text(title: str) -> str:
    return (
        f"Не вижу вас среди админов «{title}», а настраивать группу могут только админы.\n\n"
        "Если вы админ с анонимностью (в группе у вас написано «Send anonymously» / «Отправить анонимно»), "
        "Telegram прячет вас от меня. Можно:\n"
        "• выключить вам анонимность в правах админа,\n"
        "• или сделать меня админом группы, можно без единого права.\n\n"
        "Пока что всё, что вы добавляете здесь, идёт в ваш личный список."
    )


async def is_member(bot, chat_id: int, user_id: int) -> bool:
    try:
        member = await bot.get_chat_member(chat_id, user_id)
    except TelegramError:
        return False
    return member.status not in GONE


async def self_register(update: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    """Someone pressed "add my birthday" in a group: offer the date from their profile, or ask for it."""
    user = update.effective_user
    with db() as conn:
        title = group_title(conn, chat_id)
    if not await is_member(context.bot, chat_id, user.id):
        await say(update, f"Не вижу вас в группе «{title}». Добавить себя могут только её участники.", MAIN_KEYBOARD)
        return
    context.user_data.pop("adding", None)
    context.user_data.pop("writing_greeting", None)
    birthdate = None
    with contextlib.suppress(TelegramError):
        birthdate = (await context.bot.get_chat(user.id)).birthdate
    if birthdate:
        found = human_date(birthdate.day, birthdate.month, birthdate.year)
        y = birthdate.year or 0
        markup = InlineKeyboardMarkup(
            [
                [
                    InlineKeyboardButton(
                        "✅ Да, записать", callback_data=f"me+:{chat_id}:{birthdate.day}:{birthdate.month}:{y}"
                    )
                ],
                [InlineKeyboardButton("✏️ Другая дата", callback_data=f"me?:{chat_id}")],
            ]
        )
        await say(update, f"🎂 Записать вас в «{title}»?\n\nВ профиле Telegram у вас указано: {found}.", markup)
        return
    await ask_own_date(update, context, chat_id, title)


async def ask_own_date(update: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: int, title: str) -> None:
    context.user_data["self_reg"] = chat_id
    await say(
        update,
        f"🎂 Когда ваш день рождения? Запишу вас в «{title}».\n\n"
        "Например: 30 декабря или 30.12.1995 (с годом посчитаю возраст).",
    )


def manual_entry(conn: sqlite3.Connection, chat_id: int, full_name: str, day: int, month: int) -> tuple[int] | None:
    """An untagged entry someone typed for this person on the same date.

    The name matches their first name, or it's the only untagged entry on that date
    ("Настя" for "Анастасия"). Two untagged people on the same date and no name match: don't guess.
    """
    first = (full_name.split() or [""])[0].lower()
    rows = conn.execute(
        "SELECT rowid, name FROM birthdays WHERE chat_id = ? AND day = ? AND month = ? AND user_id IS NULL",
        (chat_id, day, month),
    ).fetchall()
    for rowid, name in rows:
        words = quiet(name).lower().split()
        if first and words and (words[0] == first or quiet(name).lower() == full_name.lower()):
            return (rowid,)
    if len(rows) == 1:
        return (rows[0][0],)
    return None


async def save_self(
    update: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: int, day: int, month: int, year: int | None
) -> None:
    user = update.effective_user
    with db() as conn:
        title = group_title(conn, chat_id)
    if not await is_member(context.bot, chat_id, user.id):
        await say(update, f"Не вижу вас в группе «{title}». Добавить себя могут только её участники.")
        return
    with db() as conn:
        # Someone may have added this person already under another name: update that entry instead of a duplicate.
        row = conn.execute(
            "SELECT rowid FROM birthdays WHERE chat_id = ? AND user_id = ?", (chat_id, user.id)
        ).fetchone()
        if not row:
            row = manual_entry(conn, chat_id, user.full_name, day, month)
        if row:
            conn.execute(
                "UPDATE birthdays SET day = ?, month = ?, year = COALESCE(?, year), user_id = ? WHERE rowid = ?",
                (day, month, year, user.id, row[0]),
            )
    if not row:
        save_birthday(chat_id, user.full_name, day, month, year, user.id)
    await say(
        update,
        f"✅ Готово! Записал вас в «{title}»: {human_date(day, month, year)}.\n"
        "В день рождения я поздравлю вас в группе и отмечу 🎉",
        MAIN_KEYBOARD,
    )


async def choose(update: Update, context: ContextTypes.DEFAULT_TYPE, chat_id: int) -> None:
    """Make `chat_id` the list this user edits in private messages."""
    user = update.effective_user
    if chat_id != user.id:
        if not await is_admin(context.bot, chat_id, user.id):
            with db() as conn:
                title = group_title(conn, chat_id)
            await say(update, not_admin_text(title))
            return
        with contextlib.suppress(TelegramError):
            chat = await context.bot.get_chat(chat_id)
            with db() as conn:
                remember_group(conn, chat_id, chat.title)
    with db() as conn:
        set_current(conn, user.id, chat_id)
        if chat_id != user.id:
            note_admin(conn, chat_id, user.id)
    await private_help(update, context, chat_id)


async def groups_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    if not is_private(update):
        await say(update, "Группы настраиваются в личке со мной.", setup_markup(context, update.effective_chat.id))
        return
    user = update.effective_user
    with db() as conn:
        groups = conn.execute(
            "SELECT g.chat_id, g.title FROM groups g JOIN admins a ON a.chat_id = g.chat_id WHERE a.user_id = ? ORDER BY g.title",
            (user.id,),
        ).fetchall()
        current = current_chat(conn, user.id)
    checks = await asyncio.gather(*(is_admin(context.bot, chat_id, user.id) for chat_id, _ in groups))
    mine = [(chat_id, title) for (chat_id, title), ok in zip(groups, checks, strict=True) if ok]

    def mark(chat_id: int) -> str:
        return "✅ " if chat_id == current else ""

    buttons = [
        [InlineKeyboardButton(f"{mark(chat_id)}👥 {title or 'Группа'}", callback_data=f"use:{chat_id}")]
        for chat_id, title in mine
    ]
    buttons.append([InlineKeyboardButton(f"{mark(user.id)}🙋 Мой личный список", callback_data=f"use:{user.id}")])
    buttons.append(
        [InlineKeyboardButton("➕ Добавить меня в группу", url=f"https://t.me/{context.bot.username}?startgroup=add")]
    )
    text = (
        "Какой список настраиваем?"
        if mine
        else "Пока нет групп. Добавьте меня в группу кнопкой ниже, потом нажмите в группе «Настроить»."
    )
    await say(update, text, InlineKeyboardMarkup(buttons))


async def time_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = await resolve(update, context, change=bool(context.args))
    if not target:
        return
    chat_id, header = target
    if not context.args:
        with db() as conn:
            at, _ = settings(conn, chat_id)
        await say(update, f"Пишу в {at} ({TZ.key}). Изменить: /time ЧЧ:ММ", header=header)
        return
    try:
        at = parse_time(context.args[0])
    except ValueError:
        await say(update, "Формат: /time ЧЧ:ММ, например /time 10:30", header=header)
        return
    with db() as conn:
        set_setting(conn, chat_id, "remind_at", at)
    await say(update, f"Готово, буду писать в {at} ({TZ.key})", header=header)


async def before_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = await resolve(update, context, change=bool(context.args))
    if not target:
        return
    chat_id, header = target
    if not context.args:
        with db() as conn:
            _, before = settings(conn, chat_id)
        await say(update, f"Напоминаю {before_text(before)}. Изменить: /before N (от 0 до {MAX_BEFORE})", header=header)
        return
    try:
        before = int(context.args[0])
        if not 0 <= before <= MAX_BEFORE:
            raise ValueError
    except ValueError:
        await say(update, f"Формат: /before N, где N от 0 до {MAX_BEFORE}. Например /before 7", header=header)
        return
    with db() as conn:
        set_setting(conn, chat_id, "before_days", before)
    text = (
        f"Готово, буду напоминать {before_text(before)}"
        if before
        else "Готово, заранее не напоминаю, только поздравляю в сам день"
    )
    await say(update, text, header=header)


async def add_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = await resolve(update, context, change=True)
    if not target:
        return
    chat_id, header = target
    message = update.effective_message
    args = context.args
    original = message.reply_to_message
    replied = original.from_user if original else None
    as_channel = bool(original and original.sender_chat)  # posted as a channel: no person to tag
    external = getattr(message, "external_reply", None)
    if not original and external is not None:
        # Some clients send a reply as an "external reply" with only the original's origin.
        origin = external.origin
        replied = getattr(origin, "sender_user", None)
        as_channel = getattr(origin, "type", "") in ("chat", "channel")
    log.debug(
        "add: reply=%s external=%s origin=%s author_is_bot=%s as_channel=%s",
        original is not None,
        external is not None,
        getattr(getattr(external, "origin", None), "type", None),
        replied.is_bot if replied else None,
        as_channel,
    )
    if replied and (replied.is_bot or as_channel):
        replied = None
    try:
        if not args:
            raise ValueError
        day, month, year = parse_date(args[-1])
        if len(args) >= 2:
            # Replying to someone's message tags them even when the name is typed: /add Олег 30.12
            name, user_id = " ".join(args[:-1]), replied.id if replied else None
        elif replied:
            name, user_id = replied.full_name, replied.id
        else:
            raise ValueError
    except ValueError:
        await say(
            update,
            "Формат: /add Имя ДД.ММ или /add Имя ДД.ММ.ГГГГ\nЧтобы тегнуть человека в поздравлении: /add @ник ДД.ММ",
            header=header,
        )
        return
    text, rowid = save_birthday(chat_id, name, day, month, year, user_id)
    context.user_data["last_added"] = rowid
    if as_channel:
        text += "\nОтметить в поздравлении не получится: это сообщение отправлено от имени канала, а не человека."
    await say(update, text, personal_button(rowid) if is_private(update) else None, header=header)


def save_birthday(
    chat_id: int, name: str, day: int, month: int, year: int | None, user_id: int | None
) -> tuple[str, int]:
    name = name[:MAX_NAME]
    with db() as conn:
        conn.execute(
            """INSERT INTO birthdays (chat_id, name, day, month, year, user_id) VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT (chat_id, name COLLATE NOCASE)
               DO UPDATE SET day = excluded.day, month = excluded.month, year = excluded.year, user_id = excluded.user_id""",
            (chat_id, name, day, month, year, user_id),
        )
        (rowid,) = conn.execute(
            "SELECT rowid FROM birthdays WHERE chat_id = ? AND name = ? COLLATE NOCASE", (chat_id, name)
        ).fetchone()
    days = (next_occurrence(day, month, today()) - today()).days
    return f"✅ Записал: {quiet(name)}, {human_date(day, month, year)} ({in_days(days)})", rowid


async def remove_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = await resolve(update, context, change=True)
    if not target:
        return
    chat_id, header = target
    name = " ".join(context.args or [])
    if not name:
        await remove_picker(update, chat_id, header)
        return
    with db() as conn:
        deleted = conn.execute(
            "DELETE FROM birthdays WHERE chat_id = ? AND name = ? COLLATE NOCASE", (chat_id, name)
        ).rowcount
    await say(update, f"Удалил: {quiet(name)}" if deleted else f"{quiet(name)} не найден, см. /list", header=header)


async def remove_picker(update: Update, chat_id: int, header: str) -> None:
    with db() as conn:
        items = upcoming(conn, chat_id, today())
    if not items:
        await say(update, "Пока пусто, удалять нечего.", header=header)
        return
    buttons = [
        [InlineKeyboardButton(f"🗑 {quiet(name)} · {human_date(date.day, date.month)}", callback_data=f"rm:{rowid}")]
        for rowid, date, name, _ in items[:90]
    ]
    buttons.append([InlineKeyboardButton("Отмена", callback_data="cancel")])
    await say(update, "Кого удалить?", InlineKeyboardMarkup(buttons), header=header)


async def show_list(update: Update, context: ContextTypes.DEFAULT_TYPE, limit: int | None = None) -> None:
    target = await resolve(update, context, change=False)
    if not target:
        return
    chat_id, header = target
    empty = (
        "Пока пусто. Добавьте: /add Имя ДД.ММ"
        if is_private(update)
        else "Пока пусто. Админы могут добавить дни рождения в личке со мной."
    )
    with db() as conn:
        text = list_text(conn, chat_id, today(), limit=limit, empty=empty)
    await say(update, text, None if is_private(update) else GROUP_BUTTONS, header=header)


async def list_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await show_list(update, context)


async def next_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    await show_list(update, context, limit=5)


async def settings_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = await resolve(update, context, change=False)
    if not target:
        return
    chat_id, header = target
    with db() as conn:
        text, markup = settings_view(*settings(conn, chat_id))
    await say(update, text, markup, header=header)


async def start_add(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    target = await resolve(update, context, change=True)
    if not target:
        return
    context.user_data["adding"] = {"step": "name"}
    await say(
        update,
        "Как зовут именинника?\nМожно написать @ник, тогда я отмечу человека в поздравлении.",
        header=target[1],
    )


async def save_greeting(
    update: Update, context: ContextTypes.DEFAULT_TYPE, text: str, person: int | None = None
) -> None:
    target = await resolve(update, context, change=True)
    if not target:
        return
    chat_id, header = target
    text = text.strip()
    if not text:
        await say(update, "Пустое поздравление не добавляю.", header=header)
        return
    if len(text) > MAX_GREETING_LEN:
        await say(update, f"Слишком длинно, сократите до {MAX_GREETING_LEN} символов.", header=header)
        context.user_data["writing_greeting"] = {"person": person}
        return
    if person is not None:
        with db() as conn:
            row = conn.execute(
                "SELECT name FROM birthdays WHERE rowid = ? AND chat_id = ?", (person, chat_id)
            ).fetchone()
            if row:
                conn.execute("UPDATE birthdays SET greeting = ? WHERE rowid = ?", (text, person))
        if not row:
            await say(update, "Не нашёл этого человека: уже удалён или выбран другой список.", header=header)
            return
        await say(update, f"✅ Готово. В день рождения {quiet(row[0])} получит вот это:", header=header)
        await update.effective_message.reply_text(fill(text, html.escape(quiet(row[0]))), parse_mode=ParseMode.HTML)
        view, markup = person_view(person, row[0], text)
        await say(update, view, markup)
        return
    with db() as conn:
        if len(custom_greetings(conn, chat_id)) >= MAX_GREETINGS:
            await say(
                update,
                f"Уже {MAX_GREETINGS} поздравлений, это максимум. Удалите какое-нибудь в ⚙️ Настройках.",
                header=header,
            )
            return
        conn.execute("INSERT INTO greetings (chat_id, text) VALUES (?, ?)", (chat_id, text))
        custom = custom_greetings(conn, chat_id)
    await say(update, "✅ Добавил. Вот как это будет выглядеть:", header=header)
    await update.effective_message.reply_text(fill(text, "Аня"), parse_mode=ParseMode.HTML)
    view, markup = greetings_view(custom)
    await say(update, view, markup)


HINT = (
    "Не понял 🙈\n\n"
    "Чтобы добавить день рождения, напишите имя и дату одним сообщением, например: Аня 14 марта\n"
    "Или нажмите ➕ Добавить. Кнопки открываются значком справа от поля ввода."
)


async def free_text(update: Update, context: ContextTypes.DEFAULT_TYPE, text: str) -> None:
    """Text that isn't a button: 'Аня 14 марта' adds a birthday; a bare date fixes the one just added."""
    quick = split_name_date(text)
    try:
        bare = parse_date(text)
    except ValueError:
        bare = None
    last = context.user_data.get("last_added")
    if not quick and not (bare and last):
        await say(update, HINT, MAIN_KEYBOARD)
        return
    target = await resolve(update, context, change=True)
    if not target:
        return
    chat_id, header = target
    if quick:
        name, (day, month, year) = quick
        reply, rowid = save_birthday(chat_id, name, day, month, year, None)
        context.user_data["last_added"] = rowid
        await say(update, reply, personal_button(rowid), header=header)
        return
    day, month, year = bare
    with db() as conn:
        row = conn.execute("SELECT name FROM birthdays WHERE rowid = ? AND chat_id = ?", (last, chat_id)).fetchone()
        if row:
            conn.execute("UPDATE birthdays SET day = ?, month = ?, year = ? WHERE rowid = ?", (day, month, year, last))
    if not row:
        context.user_data.pop("last_added", None)
        await say(update, HINT, MAIN_KEYBOARD)
        return
    full = human_date(day, month, year)
    await say(update, f"✏️ Обновил: {quiet(row[0])}, {full}", header=header)


BUTTONS = {
    BTN_NEXT: next_cmd,
    BTN_LIST: list_cmd,
    BTN_ADD: start_add,
    BTN_REMOVE: remove_cmd,
    BTN_SETTINGS: settings_cmd,
    BTN_GROUPS: groups_cmd,
    "👥 Группы": groups_cmd,  # older keyboards still on people's phones
}


async def on_text(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """Plain text in private messages: a keyboard button, or the next answer while adding a birthday."""
    text = (update.effective_message.text or "").strip()
    action = BUTTONS.get(text)
    text = text.strip(STRAY)
    if action:
        context.user_data.pop("adding", None)
        context.user_data.pop("writing_greeting", None)
        context.user_data.pop("self_reg", None)
        await action(update, context)
        return
    if "self_reg" in context.user_data:
        try:
            day, month, year = parse_date(text)
        except ValueError:
            await say(update, "Не понял дату 🙈 Напишите так: 30 декабря или 30.12.1995")
            return
        await save_self(update, context, context.user_data.pop("self_reg"), day, month, year)
        return
    writing = context.user_data.pop("writing_greeting", None)
    if writing is not None:
        await save_greeting(update, context, update.effective_message.text or "", writing.get("person"))
        return
    adding = context.user_data.get("adding")
    if not adding:
        await free_text(update, context, text)
        return
    if adding["step"] == "name":
        adding.update(step="date", name=text)
        await say(
            update, "Когда день рождения? Например: 14.03 или 14 марта.\nС годом (14.03.1990) я посчитаю возраст."
        )
        return
    try:
        day, month, year = parse_date(text)
    except ValueError:
        await say(update, "Не понял дату 🙈 Напишите так: 14.03, 14 марта или 14.03.1990")
        return
    context.user_data.pop("adding", None)
    target = await resolve(update, context, change=True)
    if target:
        chat_id, header = target
        text, rowid = save_birthday(chat_id, adding["name"], day, month, year, None)
        context.user_data["last_added"] = rowid
        await say(update, text, personal_button(rowid), header=header)


async def button(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    query = update.callback_query
    data = query.data or ""
    if data in ("next", "list") and not is_private(update):
        await group_list_button(update, limit=5 if data == "next" else None)
        return
    await query.answer()
    if data == "next":
        await show_list(update, context, limit=5)
    elif data == "list":
        await show_list(update, context)
    elif data == "groups":
        await groups_cmd(update, context)
    elif data.startswith("me+:"):
        _, chat_id, day, month, year = data.split(":")
        await query.edit_message_reply_markup(None)
        await save_self(update, context, int(chat_id), int(day), int(month), int(year) or None)
    elif data.startswith("me?:"):
        chat_id = int(data[4:])
        with db() as conn:
            title = group_title(conn, chat_id)
        await query.edit_message_reply_markup(None)
        await ask_own_date(update, context, chat_id, title)
    elif data == "demo":
        target = await resolve(update, context, change=False)
        if target:
            with db() as conn:
                messages = demo_messages(conn, target[0], today())
            for text in messages:
                await update.effective_message.reply_text(text, parse_mode=ParseMode.HTML)
    elif data == "pp" or data.startswith(("p:", "p+:", "p-:")):
        await person_button(update, context, data)
    elif data in ("settings", "g", "g?", "g+") or data.startswith("g-:"):
        await greetings_button(update, context, data)
    elif data == "cancel":
        await query.edit_message_text("Ок, ничего не удаляю.")
    elif data.startswith(("t:", "b:")):
        target = await resolve(update, context, change=True)
        if not target:
            return
        chat_id, header = target
        with db() as conn:
            if data.startswith("t:"):
                set_setting(conn, chat_id, "remind_at", parse_time(data[2:]))
            else:
                set_setting(conn, chat_id, "before_days", min(max(int(data[2:]), 0), MAX_BEFORE))
            text, markup = settings_view(*settings(conn, chat_id))
        with contextlib.suppress(TelegramError):  # "message is not modified" when tapping the current choice
            await query.edit_message_text(header + text, reply_markup=markup)
    elif data.startswith("use:") and is_private(update):
        await choose(update, context, int(data[4:]))
    elif data == "rm" or data.startswith("rm:"):
        target = await resolve(update, context, change=True)
        if not target:
            return
        chat_id, header = target
        if data == "rm":
            await remove_picker(update, chat_id, header)
            return
        rowid = int(data[3:])
        with db() as conn:
            row = conn.execute(
                "SELECT name FROM birthdays WHERE rowid = ? AND chat_id = ?", (rowid, chat_id)
            ).fetchone()
            if row:
                conn.execute("DELETE FROM birthdays WHERE rowid = ?", (rowid,))
        await query.edit_message_text(
            header + (f"Удалил: {quiet(row[0])}" if row else "Не нашёл: уже удалено или сейчас выбран другой список.")
        )


async def greetings_button(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    query = update.callback_query
    target = await resolve(update, context, change=data in ("g+",) or data.startswith("g-:"))
    if not target:
        return
    chat_id, header = target
    if data == "g+":
        if not is_private(update):
            await say(update, "Свои поздравления добавляются в личке со мной.", setup_markup(context, chat_id))
            return
        context.user_data.pop("adding", None)
        context.user_data["writing_greeting"] = {"person": None}
        await say(update, GREETING_PROMPT, header=header)
        return
    with db() as conn:
        if data.startswith("g-:"):
            conn.execute("DELETE FROM greetings WHERE id = ? AND chat_id = ?", (int(data[3:]), chat_id))
        custom = custom_greetings(conn, chat_id)
        if data == "settings":
            text, markup = settings_view(*settings(conn, chat_id))
        else:
            text, markup = greetings_view(custom)
    if data == "g?":
        sample = greeting("Аня", None, None, today(), custom=[t for _, t in custom])
        await update.effective_message.reply_text(sample, parse_mode=ParseMode.HTML)
        return
    with contextlib.suppress(TelegramError):
        await query.edit_message_text(header + text, reply_markup=markup)


async def person_button(update: Update, context: ContextTypes.DEFAULT_TYPE, data: str) -> None:
    query = update.callback_query
    target = await resolve(update, context, change=data.startswith(("p+:", "p-:")))
    if not target:
        return
    chat_id, header = target
    if data == "pp":
        with db() as conn:
            items = upcoming(conn, chat_id, today())
            marked = {
                r
                for (r,) in conn.execute(
                    "SELECT rowid FROM birthdays WHERE chat_id = ? AND greeting IS NOT NULL", (chat_id,)
                )
            }
        buttons = [
            [
                InlineKeyboardButton(
                    f"{'✍️ ' if rowid in marked else ''}{quiet(name)} · {human_date(date.day, date.month)}",
                    callback_data=f"p:{rowid}",
                )
            ]
            for rowid, date, name, _ in items[:90]
        ]
        buttons.append([InlineKeyboardButton("⬅️ Назад", callback_data="g")])
        text = "Для кого своё поздравление? ✍️ — уже есть." if items else "Пока нет ни одного дня рождения."
        with contextlib.suppress(TelegramError):
            await query.edit_message_text(header + text, reply_markup=InlineKeyboardMarkup(buttons))
        return
    rowid = int(data.split(":")[1])
    with db() as conn:
        row = conn.execute(
            "SELECT name, greeting FROM birthdays WHERE rowid = ? AND chat_id = ?", (rowid, chat_id)
        ).fetchone()
        if row and data.startswith("p-:"):
            conn.execute("UPDATE birthdays SET greeting = NULL WHERE rowid = ?", (rowid,))
            row = (row[0], None)
    if not row:
        await say(update, "Не нашёл: уже удалено или выбран другой список.", header=header)
        return
    if data.startswith("p+:"):
        if not is_private(update):
            await say(update, "Поздравления пишутся в личке со мной.", setup_markup(context, chat_id))
            return
        context.user_data.pop("adding", None)
        context.user_data["writing_greeting"] = {"person": rowid}
        await say(
            update,
            f"Напишите поздравление, которое получит {quiet(row[0])}, одним сообщением.\n\n"
            f"Можно написать {NAME_MARK}, и я подставлю имя (с тегом, если он есть). Без {NAME_MARK} поставлю имя в начало.",
            header=header,
        )
        return
    text, markup = person_view(rowid, *row)
    with contextlib.suppress(TelegramError):
        await query.edit_message_text(header + text, reply_markup=markup)


async def group_list_button(update: Update, limit: int | None) -> None:
    """Nearest/All under a message in a group: a popup if empty, otherwise update the list in place."""
    query = update.callback_query
    chat = update.effective_chat
    with db() as conn:
        remember_group(conn, chat.id, chat.title)
        text = list_text(conn, chat.id, today(), limit=limit, empty="")
    if not text:
        await query.answer("Пока пусто. Админы могут добавить дни рождения в личке со мной.", show_alert=True)
        return
    await query.answer()
    message = query.message
    if message and message.text and "Я напоминаю о днях рождения" in message.text:
        # Pressed under the welcome: keep the welcome, post the list once.
        await message.reply_text(text, reply_markup=GROUP_BUTTONS)
        return
    with contextlib.suppress(TelegramError):  # "message is not modified" when nothing changed
        await query.edit_message_text(text, reply_markup=GROUP_BUTTONS)


async def membership(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """The bot was added to or removed from a group."""
    change = update.my_chat_member
    chat = change.chat
    if chat.type == ChatType.PRIVATE:
        return
    if change.new_chat_member.status in GONE:
        with db() as conn:
            forget_group(conn, chat.id)
        log.info("left chat %s", chat.id)
    elif change.old_chat_member.status in GONE:
        log.info("joined chat %s", chat.id)
        await send_group_help(context, chat.id, chat.title, hello=True)
        if change.from_user:
            with db() as conn:
                note_admin(conn, chat.id, change.from_user.id)
    else:
        with db() as conn:
            remember_group(conn, chat.id, chat.title)


async def migrate_chat(update: Update, context: ContextTypes.DEFAULT_TYPE) -> None:
    """A group that becomes a supergroup gets a new chat id; carry its birthdays and settings over."""
    message = update.effective_message
    if message.migrate_to_chat_id:
        old, new = message.chat_id, message.migrate_to_chat_id
    else:
        old, new = message.migrate_from_chat_id, message.chat_id
    with db() as conn:
        migrate(conn, old, new)
    log.info("migrated chat %s -> %s", old, new)


def migrate(conn: sqlite3.Connection, old: int, new: int) -> None:
    conn.execute("UPDATE OR IGNORE birthdays SET chat_id = ? WHERE chat_id = ?", (new, old))
    conn.execute("UPDATE OR IGNORE chats SET chat_id = ? WHERE chat_id = ?", (new, old))
    conn.execute("UPDATE OR IGNORE groups SET chat_id = ? WHERE chat_id = ?", (new, old))
    conn.execute("UPDATE users SET current_chat = ? WHERE current_chat = ?", (new, old))
    conn.execute("UPDATE OR IGNORE admins SET chat_id = ? WHERE chat_id = ?", (new, old))
    conn.execute("UPDATE greetings SET chat_id = ? WHERE chat_id = ?", (new, old))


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
    await app.bot.set_my_commands(PRIVATE_COMMANDS, scope=BotCommandScopeAllPrivateChats())
    await app.bot.set_my_commands(GROUP_COMMANDS, scope=BotCommandScopeAllGroupChats())


def init_sentry() -> bool:
    """Error reporting is on only when SENTRY_DSN is set; log errors reach Sentry through its logging integration."""
    dsn = os.environ.get("SENTRY_DSN", "").strip()
    if not dsn:
        return False
    sentry_sdk.init(dsn=dsn)
    return True


def main() -> None:
    init_sentry()
    connect().close()
    persistence = PicklePersistence(
        STATE_PATH,
        store_data=PersistenceInput(bot_data=False, chat_data=False, user_data=True, callback_data=False),
        update_interval=10,
    )
    app = (
        Application.builder()
        .token(os.environ["TELEGRAM_BOT_TOKEN"])
        .persistence(persistence)
        .post_init(post_init)
        .build()
    )
    app.add_handler(CommandHandler(["start", "help"], help_cmd))
    app.add_handler(CommandHandler("add", add_cmd))
    app.add_handler(CommandHandler("remove", remove_cmd))
    app.add_handler(CommandHandler("list", list_cmd))
    app.add_handler(CommandHandler("next", next_cmd))
    app.add_handler(CommandHandler("groups", groups_cmd))
    app.add_handler(CommandHandler("time", time_cmd))
    app.add_handler(CommandHandler("before", before_cmd))
    app.add_handler(CommandHandler("settings", settings_cmd))
    app.add_handler(CallbackQueryHandler(button))
    app.add_handler(ChatMemberHandler(membership, ChatMemberHandler.MY_CHAT_MEMBER))
    app.add_handler(MessageHandler(filters.StatusUpdate.MIGRATE, migrate_chat))
    app.add_handler(MessageHandler(filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND, on_text))
    app.job_queue.run_repeating(send_due, interval=60, first=1)
    app.run_polling(allowed_updates=["message", "callback_query", "my_chat_member"])


if __name__ == "__main__":
    main()
