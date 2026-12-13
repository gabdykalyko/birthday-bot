import datetime as dt
import os
import sys
import tempfile

os.environ["DB_PATH"] = os.path.join(tempfile.mkdtemp(), "t.db")
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import bot  # noqa: E402

assert bot.parse_date("14.03") == (14, 3, None)
assert bot.parse_date("29.02") == (29, 2, None)
assert bot.parse_date("01.12.1990") == (1, 12, 1990)
for bad in ["32.01", "14-03", "29.02.2023", "1.1.3000", "abc"]:
    try:
        bot.parse_date(bad)
        raise AssertionError(bad)
    except ValueError:
        pass

conn = bot.db()
conn.executemany(
    "INSERT INTO birthdays VALUES (?, ?, ?, ?, ?)",
    [(1, "Аня", 14, 3, 1990), (2, "Боря", 14, 3, None), (1, "Високос", 29, 2, None), (1, "Другой", 15, 3, None)],
)
assert bot.birthdays_on(conn, dt.date(2026, 3, 14)) == [(1, "Аня", 1990), (2, "Боря", None)]
assert bot.birthdays_on(conn, dt.date(2027, 2, 28)) == [(1, "Високос", None)]
assert bot.birthdays_on(conn, dt.date(2028, 2, 28)) == []
assert bot.birthdays_on(conn, dt.date(2028, 2, 29)) == [(1, "Високос", None)]
assert "исполняется 36" in bot.greeting("Аня", 1990, dt.date(2026, 3, 14))
print("ok")

assert bot.parse_time("9:05") == "09:05"
for bad in ["25:00", "10", "10:60", "aa:bb"]:
    try:
        bot.parse_time(bad)
        raise AssertionError(bad)
    except ValueError:
        pass

# chat 1 at default 09:00, chat 2 at 10:30
conn.execute("INSERT INTO chats (chat_id, remind_at) VALUES (2, '10:30')")
at = lambda h, m: dt.datetime(2026, 3, 14, h, m, tzinfo=bot.TZ)
assert bot.due_chats(conn, at(8, 59)) == {}
assert bot.due_chats(conn, at(9, 0)) == {1: [("Аня", 1990)]}
bot.mark_sent(conn, 1, at(9, 0).date())
assert bot.due_chats(conn, at(9, 1)) == {}
assert bot.due_chats(conn, at(10, 30)) == {2: [("Боря", None)]}
bot.mark_sent(conn, 2, at(10, 30).date())
assert bot.mark_sent(conn, 2, at(10, 30).date()) is None
assert conn.execute("SELECT remind_at FROM chats WHERE chat_id = 2").fetchone() == ("10:30",)
# bot was down at reminder time -> catches up later the same day
assert bot.due_chats(conn, dt.datetime(2027, 3, 14, 15, 0, tzinfo=bot.TZ)) == {1: [("Аня", 1990)], 2: [("Боря", None)]}
assert bot.remind_at(conn, 1) == "09:00" and bot.remind_at(conn, 2) == "10:30"
print("ok time")
