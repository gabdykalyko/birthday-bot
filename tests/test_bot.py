import asyncio
import datetime as dt
import os
import random
import sqlite3
import sys
import tempfile
from types import SimpleNamespace as NS

tmp = tempfile.mkdtemp()
os.environ["DB_PATH"] = os.path.join(tmp, "t.db")
os.environ["REMIND_BEFORE_DAYS"] = "3"
# Most checks below were written for one shared 09:00; the real defaults (00:00 and 10:00) are checked separately.
os.environ["REMIND_AT"] = "09:00"
os.environ["REMIND_BEFORE_AT"] = "09:00"
sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import bot  # noqa: E402

# --- parsing -----------------------------------------------------------------
assert bot.parse_date("14.03") == (14, 3, None)
assert bot.parse_date("29.02") == (29, 2, None)
assert bot.parse_date("01.12.1990") == (1, 12, 1990)
for text in ["14-03", "14/03", "14 03", "14 марта", " 14  Мар ", "14.03"]:
    assert bot.parse_date(text) == (14, 3, None), text
assert bot.parse_date("1 мая 1990") == (1, 5, 1990)
assert bot.parse_date("«5 мая 1960") == (5, 5, 1960) and bot.parse_date("«14.03»!") == (14, 3, None)
assert bot.parse_date("31 декабря") == (31, 12, None)
for bad in ["32.01", "29.02.2023", "1.1.3000", "abc", "14 бобра", "14", "31 февраля", "14.03.90"]:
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
    "день",
    "дня",
    "дней",
    "дней",
    "дней",
    "день",
    "дня",
    "дней",
    "дней",
]
assert bot.in_days(0) == "сегодня" and bot.in_days(1) == "завтра" and bot.in_days(3) == "через 3 дня"
assert bot.human_date(24, 12) == "24 декабря" and bot.human_date(5, 5, 1960) == "5 мая 1960"
assert bot.years(36) == "36 лет" and bot.years(21) == "21 год" and bot.years(42) == "42 года"
assert bot.quiet("@anya") == "anya"
assert bot.mention("<Аня>", None) == "&lt;Аня&gt;"
assert bot.mention("Аня", 42) == '<a href="tg://user?id=42">Аня</a>'
assert bot.mention("Диана", None, "diana_k63") == "Диана (@diana_k63)"
assert bot.mention("Диана", 7, "diana_k63") == '<a href="tg://user?id=7">Диана</a>'  # an account beats a username

# --- dates -------------------------------------------------------------------
assert bot.next_occurrence(14, 3, dt.date(2026, 3, 14)) == dt.date(2026, 3, 14)
assert bot.next_occurrence(14, 3, dt.date(2026, 3, 15)) == dt.date(2027, 3, 14)
assert bot.next_occurrence(29, 2, dt.date(2027, 1, 1)) == dt.date(2027, 2, 28)
assert bot.next_occurrence(29, 2, dt.date(2027, 3, 1)) == dt.date(2028, 2, 29)

conn = bot.connect()
conn.isolation_level = None  # autocommit, so the bot's own connections see test data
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
assert up.startswith("⏰ Через 3 дня, 14 марта, день рождения: borya, Аня (исполнится 36 лет).") and "@" not in up, up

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
assert "Аня" in due[0][2] and "14 марта" in due[0][2]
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
assert (
    bot.settings(conn, 1) == ("09:00", 0)
    and bot.settings(conn, 2) == ("10:30", 7)
    and bot.settings(conn, 99) == ("09:00", 3)
)

# --- lists -------------------------------------------------------------------
text = bot.list_text(conn, 1, dt.date(2026, 3, 15))
assert text.splitlines()[0] == "15 марта · Другой · сегодня", text
assert text.splitlines()[-1].startswith("14 марта · Аня, 37 лет · через"), text
assert len(bot.list_text(conn, 1, dt.date(2026, 3, 15), limit=1).splitlines()) == 2
assert bot.list_text(conn, 99, dt.date(2026, 3, 15)).startswith("Пока пусто")

# --- groups, admins and private-message setup --------------------------------
GROUP, ADMIN_ID, MEMBER_ID = -100, 10, 20


class FakeBot:
    username = "testbot"

    def __init__(self):
        self.admins = {(GROUP, ADMIN_ID)}
        self.sent = []

    async def get_chat_member(self, chat_id, user_id):
        if chat_id == -404:
            raise bot.TelegramError("chat not found")
        return NS(status="administrator" if (chat_id, user_id) in self.admins else "member")

    async def get_chat(self, chat_id):
        return NS(id=chat_id, title="Семья")

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append((chat_id, text))


def fake(chat_id, user_id, chat_type="group", args=(), sender_chat=None, text=None, user_data=None):
    replies = []

    async def reply_text(text, **kwargs):
        replies.append(text)

    message = NS(sender_chat=sender_chat, reply_text=reply_text, reply_to_message=None, text=text)
    update = NS(
        effective_chat=NS(id=chat_id, type=chat_type, title="Семья"),
        effective_user=NS(id=user_id, full_name=f"User {user_id}"),
        effective_message=message,
        callback_query=None,
    )
    return update, NS(bot=fake_bot, args=list(args), user_data={} if user_data is None else user_data), replies


fake_bot = FakeBot()
run = asyncio.run

# in the group: everyone reads, only admins change
u, c, r = fake(GROUP, MEMBER_ID)
assert run(bot.resolve(u, c, change=False)) == (GROUP, "")
assert run(bot.resolve(u, c, change=True)) is None and "только админы" in r[0]
u, c, r = fake(GROUP, ADMIN_ID)
assert run(bot.resolve(u, c, change=True)) == (GROUP, "") and r == []
u, c, r = fake(GROUP, 1087968824, sender_chat=NS(id=GROUP))  # anonymous admin
assert run(bot.resolve(u, c, change=True)) == (GROUP, "")
assert bot.group_title(conn, GROUP) == "Семья"  # the group got remembered

# a member can't add from the group
u, c, r = fake(GROUP, MEMBER_ID, args=["Вася", "01.02"])
run(bot.add_cmd(u, c))
assert conn.execute("SELECT count(*) FROM birthdays WHERE chat_id = ?", (GROUP,)).fetchone() == (0,)

# private messages start on the personal list
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private")
assert run(bot.resolve(u, c, change=True)) == (ADMIN_ID, bot.PERSONAL)

# a member can't pick the group, even with a crafted deep link
u, c, r = fake(MEMBER_ID, MEMBER_ID, chat_type="private", args=[f"g{GROUP}"])
run(bot.help_cmd(u, c))
assert (
    "Не вижу вас среди админов «Семья»" in r[0]
    and "анонимност" in r[0]
    and bot.current_chat(conn, MEMBER_ID) == MEMBER_ID
)
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private")
run(bot.choose(u, c, -404))
assert "Не вижу вас среди админов" in r[0] and bot.current_chat(conn, ADMIN_ID) == ADMIN_ID

# the admin picks the group via the deep link and adds a birthday to it from private messages
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", args=[f"g{GROUP}"])
run(bot.help_cmd(u, c))
assert bot.current_chat(conn, ADMIN_ID) == GROUP and "группа «Семья»" in r[0]
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", args=["Вася", "01.02"])
run(bot.add_cmd(u, c))
assert r[0].startswith("📍 Семья\n✅ Записал: Вася, 1 февраля"), r
assert conn.execute("SELECT name FROM birthdays WHERE chat_id = ?", (GROUP,)).fetchall() == [("Вася",)]
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", args=["10:15"])
run(bot.time_cmd(u, c))
assert bot.settings(conn, GROUP)[0] == "10:15"

# /groups lists only groups where the user is admin
u, c, r = fake(MEMBER_ID, MEMBER_ID, chat_type="private")
run(bot.groups_cmd(u, c))
assert r[0].startswith("Пока нет групп")
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private")
run(bot.groups_cmd(u, c))
assert r[0] == "Какой список настраиваем?"


# settings buttons change the group's settings; a member's tap does nothing
def tap(chat_id, user_id, data, chat_type="private", message_text=None):
    edits = []
    u, c, r = fake(chat_id, user_id, chat_type=chat_type)

    async def answer(text=None, **k):
        if text:
            r.append(("alert", text))

    async def edit_message_text(text, **kwargs):
        edits.append(text)

    async def edit_message_reply_markup(markup=None):
        pass

    u.callback_query = NS(
        data=data,
        answer=answer,
        edit_message_text=edit_message_text,
        message=message_text,
        edit_message_reply_markup=edit_message_reply_markup,
    )
    run(bot.button(u, c))
    return edits, r


edits, _ = tap(ADMIN_ID, ADMIN_ID, "t:00:00")
assert bot.settings(conn, GROUP)[0] == "00:00" and "Поздравляю в сам день в 00:00" in edits[0]
edits, _ = tap(ADMIN_ID, ADMIN_ID, "b:7")
assert bot.settings(conn, GROUP)[1] == 7
edits, r = tap(GROUP, MEMBER_ID, "b:0", chat_type="group")
assert bot.settings(conn, GROUP)[1] == 7 and edits == [] and "только админы" in r[0]
tap(ADMIN_ID, ADMIN_ID, "t:10:15")

# guided add with the keyboard: name, then a date in words
data = {}
for text in ["➕ Добавить", "Бабушка", "завтра", "5 мая 1950"]:
    u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", text=text, user_data=data)
    run(bot.on_text(u, c))
assert conn.execute(
    "SELECT day, month, year FROM birthdays WHERE chat_id = ? AND name = 'Бабушка'", (GROUP,)
).fetchone() == (5, 5, 1950)
assert "adding" not in data and "last_added" in data
# another button in the middle cancels adding
data = {}
for text in ["➕ Добавить", "📋 Все"]:
    u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", text=text, user_data=data)
    run(bot.on_text(u, c))
assert data == {} and "Вася" in r[0]

# demoted -> falls back to the personal list instead of editing the group
fake_bot.admins.clear()
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", args=["Петя", "02.02"])
run(bot.add_cmd(u, c))
assert "больше не админ" in r[0] and bot.current_chat(conn, ADMIN_ID) == ADMIN_ID
assert conn.execute("SELECT count(*) FROM birthdays WHERE name = 'Петя'").fetchone() == (0,)
fake_bot.admins.add((GROUP, ADMIN_ID))

# custom greetings: ИМЯ is replaced, otherwise the name goes first; HTML in the text is escaped
assert bot.fill("ИМЯ, с днём рождения!", "<b>x</b>") == "<b>x</b>, с днём рождения!"
assert bot.fill("Счастья <3", "Аня") == "🎂 Аня!\n\nСчастья &lt;3"
assert (
    bot.greeting("Аня", 1990, None, dt.date(2026, 3, 14), custom=["Ура, ИМЯ!"])
    == "Ура, Аня!\nСегодня исполняется 36 лет."
)

bot.set_current(conn, ADMIN_ID, GROUP)  # the demotion check above switched them to their own list
edits, r = tap(ADMIN_ID, ADMIN_ID, "g")
assert "стандартные" in edits[0]
data = {}
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", user_data=data)
u.callback_query = NS(data="g+", answer=lambda *a, **k: asyncio.sleep(0), edit_message_text=None)
run(bot.button(u, c))
assert data == {"writing_greeting": {"person": None}} and "ИМЯ" in r[0]
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", text="ИМЯ, ты лучшая! 🎉", user_data=data)
run(bot.on_text(u, c))
assert data == {} and r[1] == "Аня, ты лучшая! 🎉", r
with bot.db() as c2:
    gid, text = bot.custom_greetings(c2, GROUP)[0]
assert text == "ИМЯ, ты лучшая! 🎉"
# the group's midnight greeting now uses it
conn.execute("UPDATE chats SET last_sent = NULL WHERE chat_id = ?", (GROUP,))
conn.execute("INSERT INTO birthdays (chat_id, name, day, month) VALUES (?, 'Катя', 1, 4)", (GROUP,))
due = [t for chat, kind, t in bot.due_messages(conn, at(4, 1, 12, 0)) if chat == GROUP and kind == "today"]
assert due == ["Катя, ты лучшая! 🎉"], due
# a member can't delete it; the admin can
edits, r = tap(GROUP, MEMBER_ID, f"g-:{gid}", chat_type="group")
assert len(bot.custom_greetings(conn, GROUP)) == 1
edits, r = tap(ADMIN_ID, ADMIN_ID, f"g-:{gid}")
assert bot.custom_greetings(conn, GROUP) == [] and "стандартные" in edits[0]
conn.execute("INSERT INTO greetings (chat_id, text) VALUES (?, 'Своё')", (GROUP,))

# a personal greeting beats the chat's texts; only for that person
assert bot.greeting("Аня", None, None, dt.date(2026, 3, 14), custom=["общее"], personal="ИМЯ, личное") == "Аня, личное"
(katya,) = conn.execute("SELECT rowid FROM birthdays WHERE chat_id = ? AND name = 'Катя'", (GROUP,)).fetchone()
edits, r = tap(ADMIN_ID, ADMIN_ID, "pp")
assert "Для кого своё поздравление" in edits[0], edits
data = {}
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", user_data=data)
u.callback_query = NS(data=f"p+:{katya}", answer=lambda *a, **k: asyncio.sleep(0), edit_message_text=None)
run(bot.button(u, c))
assert data == {"writing_greeting": {"person": katya}} and "получит Катя" in r[0]
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", text="Катюша, ты чудо!", user_data=data)
run(bot.on_text(u, c))
assert r[1] == "🎂 Катя!\n\nКатюша, ты чудо!", r
conn.execute("UPDATE chats SET last_sent = NULL WHERE chat_id = ?", (GROUP,))
due = [t for chat, kind, t in bot.due_messages(conn, at(4, 1, 12, 0)) if chat == GROUP and kind == "today"]
assert due == ["🎂 Катя!\n\nКатюша, ты чудо!"], due
edits, r = tap(GROUP, MEMBER_ID, f"p-:{katya}", chat_type="group")
assert conn.execute("SELECT greeting FROM birthdays WHERE rowid = ?", (katya,)).fetchone() == ("Катюша, ты чудо!",)
edits, r = tap(ADMIN_ID, ADMIN_ID, f"p-:{katya}")
assert (
    conn.execute("SELECT greeting FROM birthdays WHERE rowid = ?", (katya,)).fetchone() == (None,)
    and "Особого поздравления нет" in edits[0]
)

# free text: "name date" adds, a bare date right after fixes it, anything else gets a hint
assert bot.split_name_date("Аня 14 марта") == ("Аня", (14, 3, None))
assert bot.split_name_date("Тётя Галя 5 мая 1950") == ("Тётя Галя", (5, 5, 1950))
assert bot.split_name_date("Петя 14.03") == ("Петя", (14, 3, None))
assert bot.split_name_date("14 марта") is None and bot.split_name_date("привет") is None
data = {}
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", text="Тётя Галя 5 мая", user_data=data)
run(bot.on_text(u, c))
assert "Записал: Тётя Галя, 5 мая" in r[0], r
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", text="5 мая 1960", user_data=data)
run(bot.on_text(u, c))
assert "Обновил: Тётя Галя, 5 мая 1960" in r[0], r
assert conn.execute("SELECT year FROM birthdays WHERE chat_id = ? AND name = 'Тётя Галя'", (GROUP,)).fetchone() == (
    1960,
)
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", text="привет", user_data={})
run(bot.on_text(u, c))
assert r[0].startswith("Не понял")
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", text="5 мая", user_data={})
run(bot.on_text(u, c))
assert r[0].startswith("Не понял")  # a bare date with nothing just added

# demo shows the nearest person's heads-up and greeting, no pings
demo = bot.demo_messages(conn, GROUP, dt.date(2026, 5, 1))
assert demo[0] == "👀 Пример: ближайший день рождения 5 мая: Бабушка, Тётя Галя", demo
assert "За 7 дней, в 09:00" in demo[1] and "Бабушка (исполнится 76 лет), Тётя Галя (исполнится 66 лет)" in demo[1], demo
assert (
    len(demo) == 4
    and "🎂 Бабушка!\n\nСвоё\nСегодня исполняется 76 лет." in demo[2]
    and "В сам день, в 10:15" in demo[3]
)
assert all("tg://" not in m for m in demo)
assert "никого нет" in bot.demo_messages(conn, 12345, dt.date(2026, 5, 1))[0]
edits, r = tap(ADMIN_ID, ADMIN_ID, "demo")
assert len(r) >= 3 and r[0].startswith("👀"), r

# group Nearest/All: empty -> popup only; under a list -> edited in place; under the welcome -> one new message
edits, r = tap(-555, MEMBER_ID, "next", chat_type="group")
assert edits == [] and r == [("alert", "Пока пусто. Админы могут добавить дни рождения в личке со мной.")], r
replies = []


async def reply_under(text, **kwargs):
    replies.append(text)


edits, r = tap(
    GROUP,
    MEMBER_ID,
    "list",
    chat_type="group",
    message_text=NS(text="01.02 · Вася · через 50 дней", reply_text=reply_under),
)
assert len(edits) == 1 and "Вася" in edits[0] and replies == [], (edits, replies)
edits, r = tap(
    GROUP,
    MEMBER_ID,
    "next",
    chat_type="group",
    message_text=NS(text="👋 Привет! Я напоминаю о днях рождения в этой группе.", reply_text=reply_under),
)
assert edits == [] and len(replies) == 1 and "Вася" in replies[0]

# members add themselves: from the profile birthday or by typing; not members can't; no duplicates
STRANGER = 30


async def get_chat_member(chat_id, user_id):
    if chat_id == -404:
        raise bot.TelegramError("chat not found")
    if user_id == STRANGER:
        return NS(status="left")
    return NS(status="administrator" if (chat_id, user_id) in fake_bot.admins else "member")


async def get_chat(chat_id):
    if chat_id == MEMBER_ID:
        return NS(id=chat_id, title=None, birthdate=NS(day=30, month=12, year=None))
    return NS(id=chat_id, title="Семья", birthdate=None)


fake_bot.get_chat_member, fake_bot.get_chat = get_chat_member, get_chat

u, c, r = fake(STRANGER, STRANGER, chat_type="private", args=[f"me{GROUP}"])
run(bot.help_cmd(u, c))
assert r[0] == bot.NOT_MEMBER and "Семья" not in r[0], r  # an outsider doesn't learn the group's name
edits, r = tap(STRANGER, STRANGER, f"me?:{GROUP}")
assert r == [bot.NOT_MEMBER], r
u, c, r = fake(STRANGER, STRANGER, chat_type="private", args=[f"g{GROUP}"])
run(bot.help_cmd(u, c))
assert "среди админов этой группы" in r[0] and "Семья" not in r[0], r

data = {}
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", args=[f"me{GROUP}"], user_data=data)
u.effective_user.full_name = "Олег РМ"
run(bot.help_cmd(u, c))
assert data == {"self_reg": GROUP} and "Когда ваш день рождения" in r[0], (data, r)
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", text="30 декабря 1995", user_data=data)
u.effective_user.full_name = "Олег РМ"
run(bot.on_text(u, c))
assert "Записал вас в «Семья»: 30 декабря 1995" in r[0] and "self_reg" not in data, r
assert conn.execute(
    "SELECT name, day, month, year FROM birthdays WHERE chat_id = ? AND user_id = ?", (GROUP, ADMIN_ID)
).fetchall() == [("Олег РМ", 30, 12, 1995)]
# again with another date -> the same row is updated, even if they changed their Telegram name
data = {"self_reg": GROUP}
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", text="31.12", user_data=data)
u.effective_user.full_name = "Олег"
run(bot.on_text(u, c))
assert conn.execute(
    "SELECT name, day, month, year FROM birthdays WHERE chat_id = ? AND user_id = ?", (GROUP, ADMIN_ID)
).fetchall() == [("Олег РМ", 31, 12, 1995)]  # a date without a year keeps the known year

# a profile birthday is offered with a one-tap confirmation
u, c, r = fake(MEMBER_ID, MEMBER_ID, chat_type="private", args=[f"me{GROUP}"])
run(bot.help_cmd(u, c))
assert "указано: 30 декабря" in r[0], r
edits, r = tap(MEMBER_ID, MEMBER_ID, f"me+:{GROUP}:30:12:0")
assert conn.execute(
    "SELECT day, month, year FROM birthdays WHERE chat_id = ? AND user_id = ?", (GROUP, MEMBER_ID)
).fetchone() == (30, 12, None)
# a forged button with an impossible date is refused and changes nothing
for forged in [f"me+:{GROUP}:31:2:0", f"me+:{GROUP}:1:13:0", f"me+:{GROUP}:1:1:3000"]:
    edits, r = tap(MEMBER_ID, MEMBER_ID, forged)
    assert r[-1].startswith("Не понял дату"), (forged, r)
assert conn.execute(
    "SELECT day, month, year FROM birthdays WHERE chat_id = ? AND user_id = ?", (GROUP, MEMBER_ID)
).fetchall() == [(30, 12, None)]
bot.list_text(conn, GROUP, dt.date(2026, 5, 1))  # the list still works
conn.execute("DELETE FROM birthdays WHERE user_id IN (?, ?)", (ADMIN_ID, MEMBER_ID))

# a typed entry "Олег" 30.12 gets the tag when Oleg adds himself with the same date, no duplicate
conn.execute("INSERT INTO birthdays (chat_id, name, day, month) VALUES (?, 'Олег', 30, 12)", (GROUP,))
data = {"self_reg": GROUP}
u, c, r = fake(ADMIN_ID, ADMIN_ID, chat_type="private", text="30.12.1995", user_data=data)
u.effective_user.full_name = "Олег РМ"
run(bot.on_text(u, c))
assert conn.execute(
    "SELECT name, year, user_id FROM birthdays WHERE chat_id = ? AND month = 12 AND day = 30", (GROUP,)
).fetchall() == [("Олег", 1995, ADMIN_ID)]
assert bot.manual_entry(conn, GROUP, "Олег РМ", 30, 12) is None  # already tagged
conn.execute("INSERT INTO birthdays (chat_id, name, day, month) VALUES (?, 'Настя', 6, 6)", (GROUP,))
assert bot.manual_entry(conn, GROUP, "Анастасия", 6, 6) is not None  # the only untagged one that day
conn.execute("INSERT INTO birthdays (chat_id, name, day, month) VALUES (?, 'Олежка', 1, 1)", (GROUP,))
conn.execute("INSERT INTO birthdays (chat_id, name, day, month) VALUES (?, 'Петя', 1, 1)", (GROUP,))
assert bot.manual_entry(conn, GROUP, "Олег РМ", 1, 1) is None  # two candidates, no name match: don't guess
conn.execute("DELETE FROM birthdays WHERE chat_id = ? AND name IN ('Настя', 'Петя')", (GROUP,))
conn.execute("DELETE FROM birthdays WHERE chat_id = ? AND name IN ('Олег', 'Олежка')", (GROUP,))

# a member can't take over an entry an admin typed and move it, or change its year
conn.execute("INSERT INTO birthdays (chat_id, name, day, month, year) VALUES (?, 'Аня', 7, 7, 1990)", (GROUP,))
data = {"self_reg": GROUP}
u, c, r = fake(MEMBER_ID, MEMBER_ID, chat_type="private", text="7.07.2000", user_data=data)
u.effective_user.full_name = "Злой"
run(bot.on_text(u, c))  # the only untagged entry that day gets tagged, as designed, but keeps its year
assert conn.execute(
    "SELECT day, month, year, user_id FROM birthdays WHERE chat_id = -100 AND name = 'Аня'"
).fetchone() == (
    7,
    7,
    1990,
    MEMBER_ID,
)
data = {"self_reg": GROUP}
u, c, r = fake(MEMBER_ID, MEMBER_ID, chat_type="private", text="1 января", user_data=data)
run(bot.on_text(u, c))
assert "поменять в ней дату может только админ" in r[0], r
assert conn.execute("SELECT day, month FROM birthdays WHERE chat_id = -100 AND name = 'Аня'").fetchone() == (7, 7)
conn.execute("DELETE FROM birthdays WHERE chat_id = -100 AND name = 'Аня'")
# nor overwrite an entry by taking the same name: they get their own entry next to it
data = {"self_reg": GROUP}
u, c, r = fake(21, 21, chat_type="private", text="3.03", user_data=data)
u.effective_user.full_name = "Вася"
run(bot.on_text(u, c))
assert conn.execute(
    "SELECT name, day, month, user_id, self_added FROM birthdays WHERE chat_id = ? AND name LIKE 'Вася%' ORDER BY name",
    (GROUP,),
).fetchall() == [("Вася", 1, 2, None, 0), ("Вася (2)", 3, 3, 21, 1)]
# their own entry they may move; once an admin re-adds it under the same name, it's the admin's
data = {"self_reg": GROUP}
u, c, r = fake(21, 21, chat_type="private", text="4.04", user_data=data)
run(bot.on_text(u, c))
assert conn.execute("SELECT day, month FROM birthdays WHERE user_id = 21").fetchone() == (4, 4)
bot.save_birthday(GROUP, "Вася (2)", 5, 5, None, 21)
data = {"self_reg": GROUP}
u, c, r = fake(21, 21, chat_type="private", text="6.06", user_data=data)
run(bot.on_text(u, c))
assert conn.execute("SELECT day, month, self_added FROM birthdays WHERE user_id = 21").fetchone() == (5, 5, 0)
conn.execute("DELETE FROM birthdays WHERE user_id = 21")

# in a group only admins see personal greetings and the demo: they're meant as a surprise
for data_ in ["pp", f"p:{katya}", "g", "demo"]:
    edits, r = tap(GROUP, MEMBER_ID, data_, chat_type="group")
    assert edits == [] and len(r) == 1 and "только админы" in r[0], (data_, edits, r)
edits, r = tap(GROUP, ADMIN_ID, "pp", chat_type="group")
assert "Для кого своё поздравление" in edits[0], edits

# in the group an admin replies to someone's message with /add Name date -> tagged
u, c, r = fake(GROUP, ADMIN_ID, args=["Дима", "28.12"])
u.effective_message.reply_to_message = NS(from_user=NS(id=555, is_bot=False, full_name="Дима РМ"), sender_chat=None)
run(bot.add_cmd(u, c))
assert conn.execute("SELECT user_id FROM birthdays WHERE chat_id = ? AND name = 'Дима'", (GROUP,)).fetchone() == (555,)
conn.execute("DELETE FROM birthdays WHERE chat_id = ? AND name = 'Дима'", (GROUP,))
# replying to a message posted as a channel can't tag anyone, and says so
u, c, r = fake(GROUP, ADMIN_ID, args=["Настя", "6.06"])
u.effective_message.reply_to_message = NS(
    from_user=NS(id=136817688, is_bot=True, full_name="Channel"), sender_chat=NS(id=-1009)
)
run(bot.add_cmd(u, c))
assert "от имени канала" in r[0] and conn.execute(
    "SELECT user_id FROM birthdays WHERE chat_id = ? AND name = 'Настя'", (GROUP,)
).fetchone() == (None,)
conn.execute("DELETE FROM birthdays WHERE chat_id = ? AND name = 'Настя'", (GROUP,))

# bot added -> welcome with a setup link; removed -> forgotten; group -> supergroup keeps everything
NEW = -1009


def joined(old, new):
    return NS(
        my_chat_member=NS(
            chat=NS(id=GROUP, type="group", title="Семья"),
            from_user=NS(id=ADMIN_ID),
            old_chat_member=NS(status=old),
            new_chat_member=NS(status=new),
        )
    )


run(bot.membership(joined("left", "member"), NS(bot=fake_bot)))
assert fake_bot.sent[-1][0] == GROUP and fake_bot.sent[-1][1].startswith("👋 Привет!")
run(bot.membership(joined("member", "kicked"), NS(bot=fake_bot)))
assert conn.execute("SELECT count(*) FROM groups WHERE chat_id = ?", (GROUP,)).fetchone() == (0,)
bot.remember_group(conn, GROUP, "Семья")
bot.set_current(conn, ADMIN_ID, GROUP)
bot.migrate(conn, GROUP, NEW)
assert conn.execute("SELECT name FROM birthdays WHERE chat_id = ? ORDER BY name", (NEW,)).fetchall() == [
    ("Бабушка",),
    ("Вася",),
    ("Катя",),
    ("Тётя Галя",),
]
assert bot.settings(conn, NEW)[0] == "10:15" and bot.group_title(conn, NEW) == "Семья"
assert bot.current_chat(conn, ADMIN_ID) == NEW
assert [t for _, t in bot.custom_greetings(conn, NEW)] == ["Своё"]

# a stored username pings in the greeting, but not in the heads-up or lists
conn.execute("INSERT INTO birthdays (chat_id, name, day, month, username) VALUES (77, 'Диана', 24, 12, 'diana_k63')")
due = bot.due_messages(conn, dt.datetime(2026, 12, 24, 9, 0, tzinfo=bot.TZ))
assert any(c == 77 and k == "today" and "Диана (@diana_k63)" in t for c, k, t in due), due
due = bot.due_messages(conn, dt.datetime(2026, 12, 21, 9, 0, tzinfo=bot.TZ))
assert any(c == 77 and k == "before" and "@" not in t for c, k, t in due), due
assert "@" not in bot.list_text(conn, 77, dt.date(2026, 12, 13))

# --- long lists and the size limit -------------------------------------------
conn.executemany(
    "INSERT INTO birthdays (chat_id, name, day, month) VALUES (88, ?, ?, ?)",
    [(f"Человек с длинным именем {i}", i % 28 + 1, i % 12 + 1) for i in range(200)],
)
short = bot.list_text(conn, 88, dt.date(2026, 1, 1))
assert len(short) <= bot.MAX_TEXT and short.endswith("не помещаются в одно сообщение"), short[-80:]
assert bot.list_text(conn, 88, dt.date(2026, 1, 1), limit=5).endswith("…и ещё 195, нажмите 📋 Все")
full = bot.list_text(conn, 88, dt.date(2026, 1, 1), max_len=None)
pages = bot.chunks(full)
assert len(pages) > 1 and all(len(p) <= bot.MAX_TEXT for p in pages) and "\n".join(pages) == full
bot.MAX_BIRTHDAYS = 200
assert bot.save_birthday(88, "Ещё один", 1, 1, None, None) == (bot.LIST_FULL, None)
assert bot.save_birthday(88, "Человек с длинным именем 0", 2, 2, None, None)[1] is not None  # updating is fine
bot.MAX_BIRTHDAYS = 500

# --- reminders retry after flood control, not after being kicked ---------------
conn.execute("INSERT INTO birthdays (chat_id, name, day, month) VALUES (61, 'Флуд', 9, 9)")
conn.execute("INSERT INTO birthdays (chat_id, name, day, month) VALUES (62, 'Кик', 9, 9)")


class FailingBot:
    async def send_message(self, chat_id, text, **kwargs):
        if chat_id == 61:
            raise bot.TelegramError("Flood control exceeded")
        if chat_id == 62:
            raise bot.Forbidden("bot was kicked")


real_now = bot.dt.datetime
bot.dt.datetime = type(
    "Now", (real_now,), {"now": classmethod(lambda cls, tz=None: real_now(2026, 9, 9, 12, 0, tzinfo=tz))}
)
try:
    run(bot.send_due(NS(bot=FailingBot())))
finally:
    bot.dt.datetime = real_now
assert conn.execute("SELECT last_sent FROM chats WHERE chat_id = 61").fetchone() is None
assert conn.execute("SELECT last_sent FROM chats WHERE chat_id = 62").fetchone() == ("2026-09-09",)

# --- flood control, errors, settings columns -----------------------------------
assert not any(bot.flooding(999, 0.0) for _ in range(bot.FLOOD_LIMIT))
assert bot.flooding(999, 1.0) and not bot.flooding(999, bot.FLOOD_WINDOW + 1)


class ErrUpdate(bot.Update):
    def __init__(self, chat_type, replies):
        super().__init__(update_id=1)
        with self._unfrozen():
            self.fake = (chat_type, replies)

    @property
    def effective_chat(self):
        return NS(type=self.fake[0])

    @property
    def effective_message(self):
        async def reply_text(text, **kwargs):
            self.fake[1].append(text)

        return NS(reply_text=reply_text)


run(bot.on_error(bot.Update(1), NS(error=None)))  # no message: nothing to answer, nothing breaks
replies = []
run(bot.on_error(ErrUpdate("private", replies), NS(error=None)))
assert replies == ["Что-то пошло не так 🙈 Попробуйте ещё раз."], replies
replies = []
run(bot.on_error(ErrUpdate("group", replies), NS(error=None)))
assert replies == []  # groups stay quiet
try:
    bot.set_setting(conn, 1, "chat_id = 0; --", 1)
    raise AssertionError("set_setting took a foreign column")
except ValueError:
    pass

# --- sentry never sees the bot token -----------------------------------------
TOKEN = "123456789:AAH" + "x" * 32
os.environ["TELEGRAM_BOT_TOKEN"] = TOKEN
crumb = {"data": {"url": f"https://api.telegram.org/bot{TOKEN}/getUpdates"}, "message": f"failed {TOKEN}"}
assert TOKEN not in repr(bot.scrub_breadcrumb(crumb, {}))
event = {"exception": {"values": [{"value": f"bot{TOKEN[:-1]}y"}]}, "breadcrumbs": {"values": [crumb]}}
assert "AAH" not in repr(bot.scrub_event(event, {}))
os.environ.pop("TELEGRAM_BOT_TOKEN")

# --- real defaults: greeting at midnight, heads-up in the daytime -------------
bot.BEFORE_AT = "10:00"
conn.execute("INSERT INTO birthdays (chat_id, name, day, month, year) VALUES (3, 'Полночь', 20, 3, NULL)")
conn.execute("INSERT INTO chats (chat_id, remind_at) VALUES (3, '00:00')")
assert [k for c, k, _ in bot.due_messages(conn, at(3, 20, 0, 0)) if c == 3] == ["today"]
assert [k for c, k, _ in bot.due_messages(conn, at(3, 17, 0, 0)) if c == 3] == []
assert [k for c, k, _ in bot.due_messages(conn, at(3, 17, 10, 0)) if c == 3] == ["before"]
assert bot.schedule_text("00:00", 3) == "Поздравляю в сам день в 00:00, а за 3 дня предупреждаю в 10:00 (Asia/Almaty)."

# --- a database from the first version gets the new columns ------------------
old_path = os.path.join(tmp, "old.db")
old = sqlite3.connect(old_path)
old.execute(
    "CREATE TABLE birthdays (chat_id INTEGER NOT NULL, name TEXT NOT NULL, day INTEGER NOT NULL, month INTEGER NOT NULL, year INTEGER, UNIQUE (chat_id, name COLLATE NOCASE))"
)
old.execute("CREATE TABLE chats (chat_id INTEGER PRIMARY KEY, remind_at TEXT, last_sent TEXT)")
old.execute("INSERT INTO birthdays VALUES (5, 'Старый', 1, 1, NULL)")
old.commit()
old.close()
bot.DB_PATH, bot._schema_ready = old_path, False
with bot.db() as migrated:
    assert migrated.execute("SELECT name, user_id FROM birthdays").fetchall() == [("Старый", None)]
    # the self_added column is added to a live database with 0 (an admin's entry) for every existing row
    assert migrated.execute("SELECT self_added FROM birthdays").fetchall() == [(0,)]
    assert bot.settings(migrated, 5) == ("09:00", 3)

# --- sentry is off unless SENTRY_DSN is set -----------------------------------
os.environ.pop("SENTRY_DSN", None)
assert bot.init_sentry() is False
os.environ["SENTRY_DSN"] = "https://key@o0.ingest.sentry.io/1"
assert bot.init_sentry() is True
client = bot.sentry_sdk.get_client()
assert "httpx" not in client.integrations  # no HTTP breadcrumbs with the token in the URL
assert client.options["before_send"] is bot.scrub_event and client.options["before_breadcrumb"] is bot.scrub_breadcrumb
assert client.options["data_collection"]["stack_frame_variables"] is False
assert client.options["data_collection"]["user_info"] is False
os.environ.pop("SENTRY_DSN")

print("ok")


def test_all_checks_ran():
    # The checks above run at import time (a failed assert is a collection error); pytest needs one test to report.
    assert True
