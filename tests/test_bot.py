import datetime as dt
import os
import random
import sqlite3
import sys
import tempfile

tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = os.path.join(tmp, "t.db")
os.environ["REMIND_BEFORE_DAYS"] = "3"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import bot  # noqa: E402

# --- parsing -----------------------------------------------------------------
assert bot.parse_date("14.03") == (14, 3, None)
assert bot.parse_date("29.02") == (29, 2, None)
assert bot.parse_date("01.12.1990") == (1, 12, 1990)
for bad in ["32.01", "14-03", "29.02.2023", "1.1.3000", "abc"]:
    try:
        bot.parse_date(bad)
        raise AssertionError(bad)
    except ValueError:
        pass

assert bot.parse_time("9:05") == "09:05"
for bad in ["25:00", "10", "10:60", "aa:bb"]:
    try:
        bot.parse_time(bad)
        raise AssertionError(bad)
    except ValueError:
        pass

# --- words -------------------------------------------------------------------
assert [bot.plural(n, "день", "дня", "дней") for n in (1, 2, 5, 11, 12, 21, 22, 25, 111)] == [
    "день", "дня", "дней", "дней", "дней", "день", "дня", "дней", "дней"
]
assert bot.in_days(0) == "сегодня" and bot.in_days(1) == "завтра" and bot.in_days(3) == "через 3 дня"
assert bot.years(36) == "36 лет" and bot.years(21) == "21 год" and bot.years(42) == "42 года"
assert bot.quiet("@anya") == "anya"
assert bot.mention("<Аня>", None) == "&lt;Аня&gt;"
assert bot.mention("Аня", 42) == '<a href="tg://user?id=42">Аня</a>'

# --- dates -------------------------------------------------------------------
assert bot.next_occurrence(14, 3, dt.date(2026, 3, 14)) == dt.date(2026, 3, 14)
assert bot.next_occurrence(14, 3, dt.date(2026, 3, 15)) == dt.date(2027, 3, 14)
assert bot.next_occurrence(29, 2, dt.date(2027, 1, 1)) == dt.date(2027, 2, 28)
assert bot.next_occurrence(29, 2, dt.date(2027, 3, 1)) == dt.date(2028, 2, 29)

conn = bot.connect()
conn.executemany(
    "INSERT INTO birthdays (chat_id, name, day, month, year, user_id) VALUES (?, ?, ?, ?, ?, ?)",
    [
        (1, "Аня", 14, 3, 1990, None),
        (2, "@borya", 14, 3, None, None),
        (1, "Високос", 29, 2, None, None),
        (1, "Другой", 15, 3, None, 777),
    ],
)
assert bot.birthdays_on(conn, dt.date(2026, 3, 14)) == [(1, "Аня", 1990, None), (2, "@borya", None, None)]
assert bot.birthdays_on(conn, dt.date(2027, 2, 28)) == [(1, "Високос", None, None)]
assert bot.birthdays_on(conn, dt.date(2028, 2, 28)) == []
assert bot.birthdays_on(conn, dt.date(2028, 2, 29)) == [(1, "Високос", None, None)]

# --- greetings ---------------------------------------------------------------
for seed in range(20):
    text = bot.greeting("Аня", 1990, None, dt.date(2026, 3, 14), rng=random.Random(seed))
    assert "Аня" in text and "исполняется 36 лет" in text, text
assert '<a href="tg://user?id=777">Другой</a>' in bot.greeting("Другой", None, 777, dt.date(2026, 3, 15))
assert "исполняется" not in bot.greeting("Другой", None, None, dt.date(2026, 3, 15))
up = bot.heads_up(3, dt.date(2026, 3, 14), [("@borya", None), ("Аня", 1990)])
assert up.startswith("⏰ Через 3 дня, 14.03, день рождения: borya, Аня (исполнится 36 лет).") and "@" not in up, up

# --- reminders ---------------------------------------------------------------
# chat 1 at default 09:00 / 3 days ahead, chat 2 at 10:30 / 7 days ahead (so no heads-up for 14.03 on 11.03)
conn.execute("INSERT INTO chats (chat_id, remind_at, before_days) VALUES (2, '10:30', 7)")
def at(m, d, h, mi):
    return dt.datetime(2026, m, d, h, mi, tzinfo=bot.TZ)


def kinds(due):
    return sorted((chat_id, kind) for chat_id, kind, _ in due)


def mark(due, when):
    for chat_id, kind in {(c, k) for c, k, _ in due}:
        bot.set_setting(conn, chat_id, "last_sent" if kind == "today" else "last_before", when.date().isoformat())


assert bot.due_messages(conn, at(3, 11, 8, 59)) == []
due = bot.due_messages(conn, at(3, 11, 9, 0))
assert kinds(due) == [(1, "before")], due
assert "Аня" in due[0][2] and "14.03" in due[0][2]
mark(due, at(3, 11, 9, 0))
assert bot.due_messages(conn, at(3, 11, 9, 1)) == []

# chat 2 heads-up 7 days ahead of 14.03 is on 07.03
assert kinds(bot.due_messages(conn, at(3, 7, 10, 30))) == [(2, "before")]

due = bot.due_messages(conn, at(3, 14, 9, 0))
assert kinds(due) == [(1, "today")], due
mark(due, at(3, 14, 9, 0))
assert bot.due_messages(conn, at(3, 14, 9, 1)) == []
due = bot.due_messages(conn, at(3, 14, 10, 30))
assert kinds(due) == [(2, "today")] and "@borya" in due[0][2], due
mark(due, at(3, 14, 10, 30))
assert conn.execute("SELECT remind_at FROM chats WHERE chat_id = 2").fetchone() == ("10:30",)

# bot was down at reminder time -> catches up later the same day
assert kinds(bot.due_messages(conn, dt.datetime(2027, 3, 14, 15, 0, tzinfo=bot.TZ))) == [(1, "today"), (2, "today")]

# before 0 turns heads-ups off
bot.set_setting(conn, 1, "before_days", 0)
bot.set_setting(conn, 1, "last_before", None)
assert bot.due_messages(conn, at(3, 11, 9, 0)) == []
assert bot.settings(conn, 1) == ("09:00", 0) and bot.settings(conn, 2) == ("10:30", 7) and bot.settings(conn, 99) == ("09:00", 3)

# --- lists -------------------------------------------------------------------
text = bot.list_text(conn, 1, dt.date(2026, 3, 15))
assert text.splitlines()[0] == "15.03 · Другой · сегодня", text
assert text.splitlines()[-1].startswith("14.03 · Аня, 37 лет · через"), text
assert len(bot.list_text(conn, 1, dt.date(2026, 3, 15), limit=1).splitlines()) == 2
assert bot.list_text(conn, 99, dt.date(2026, 3, 15)).startswith("Пока пусто")

# --- a database from the first version gets the new columns ------------------
old_path = os.path.join(tmp, "old.db")
old = sqlite3.connect(old_path)
old.execute("CREATE TABLE birthdays (chat_id INTEGER NOT NULL, name TEXT NOT NULL, day INTEGER NOT NULL, month INTEGER NOT NULL, year INTEGER, UNIQUE (chat_id, name COLLATE NOCASE))")
old.execute("CREATE TABLE chats (chat_id INTEGER PRIMARY KEY, remind_at TEXT, last_sent TEXT)")
old.execute("INSERT INTO birthdays VALUES (5, 'Старый', 1, 1, NULL)")
old.commit()
old.close()
bot.DB_PATH, bot._schema_ready = old_path, False
with bot.db() as migrated:
    assert migrated.execute("SELECT name, user_id FROM birthdays").fetchall() == [("Старый", None)]
    assert bot.settings(migrated, 5) == ("09:00", 3)

print("ok")
