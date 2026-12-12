import sqlite3
from contextlib import closing


MAX_TASKS = 99999


def initialize(database):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""
            CREATE TABLE IF NOT EXISTS subjects (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                owner INTEGER NOT NULL,
                name TEXT NOT NULL,
                total INTEGER NOT NULL CHECK (total BETWEEN 0 AND 99999),
                done INTEGER NOT NULL CHECK (done BETWEEN 0 AND total)
            )
        """)
        db.execute("CREATE INDEX IF NOT EXISTS subjects_owner ON subjects (owner, id)")
        db.execute("""
            CREATE TABLE IF NOT EXISTS chat_panels (
                chat_id INTEGER PRIMARY KEY,
                message_id INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('text', 'photo'))
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS chat_menus (
                chat_id INTEGER PRIMARY KEY,
                message_id INTEGER NOT NULL,
                kind TEXT NOT NULL CHECK (kind IN ('text', 'photo'))
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS chat_themes (
                chat_id INTEGER PRIMARY KEY,
                theme TEXT NOT NULL
            )
        """)
        db.execute("""
            CREATE TABLE IF NOT EXISTS reminders (
                chat_id INTEGER PRIMARY KEY,
                hour INTEGER CHECK (hour BETWEEN 0 AND 23),
                last_day TEXT,
                message_id INTEGER
            )
        """)


def reminder_settings(database, chat_id):
    with closing(sqlite3.connect(database)) as db:
        row = db.execute("SELECT hour, message_id FROM reminders WHERE chat_id = ?", (chat_id,)).fetchone()
    return row or (None, None)


def save_reminder_hour(database, chat_id, hour):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""
            INSERT INTO reminders (chat_id, hour) VALUES (?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET hour = excluded.hour
        """, (chat_id, hour))


def due_reminders(database, hour, day):
    with closing(sqlite3.connect(database)) as db:
        return db.execute("""
            SELECT chat_id, message_id FROM reminders
            WHERE hour = ? AND (last_day IS NULL OR last_day < ?)
              AND EXISTS (SELECT 1 FROM subjects WHERE owner = chat_id AND done < total)
        """, (hour, day)).fetchall()


def claim_reminder(database, chat_id, hour, day):
    with closing(sqlite3.connect(database)) as db, db:
        result = db.execute("""
            UPDATE reminders SET last_day = ?
            WHERE chat_id = ? AND hour = ? AND (last_day IS NULL OR last_day < ?)
        """, (day, chat_id, hour, day))
        return bool(result.rowcount)


def save_reminder_message(database, chat_id, message_id):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("UPDATE reminders SET message_id = ? WHERE chat_id = ?", (message_id, chat_id))


def complete_reminded_task(database, chat_id, subject_id, total):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""
            UPDATE subjects SET done = total
            WHERE owner = ? AND id = ? AND total = ? AND done = total - 1
        """, (chat_id, subject_id, total))


def chat_theme(database, chat_id):
    with closing(sqlite3.connect(database)) as db:
        row = db.execute("SELECT theme FROM chat_themes WHERE chat_id = ?", (chat_id,)).fetchone()
    return row[0] if row else None


def save_chat_theme(database, chat_id, theme):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""
            INSERT INTO chat_themes (chat_id, theme) VALUES (?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET theme = excluded.theme
        """, (chat_id, theme))


def chat_menu(database, chat_id):
    with closing(sqlite3.connect(database)) as db:
        return db.execute(
            "SELECT message_id, kind FROM chat_menus WHERE chat_id = ?", (chat_id,),
        ).fetchone()


def save_chat_menu(database, chat_id, message_id, kind):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""
            INSERT INTO chat_menus (chat_id, message_id, kind) VALUES (?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET message_id = excluded.message_id, kind = excluded.kind
        """, (chat_id, message_id, kind))
        db.execute(
            "DELETE FROM chat_panels WHERE chat_id = ? AND message_id = ?", (chat_id, message_id),
        )


def chat_panel(database, chat_id):
    with closing(sqlite3.connect(database)) as db:
        return db.execute(
            "SELECT message_id, kind FROM chat_panels WHERE chat_id = ?", (chat_id,),
        ).fetchone()


def save_chat_panel(database, chat_id, message_id, kind):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("""
            INSERT INTO chat_panels (chat_id, message_id, kind) VALUES (?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET message_id = excluded.message_id, kind = excluded.kind
        """, (chat_id, message_id, kind))


def clear_chat_panel(database, chat_id):
    with closing(sqlite3.connect(database)) as db, db:
        db.execute("DELETE FROM chat_panels WHERE chat_id = ?", (chat_id,))


def subjects(db, owner):
    return [dict(row) for row in db.execute(
        "SELECT id, name, total, done FROM subjects WHERE owner = ? ORDER BY id DESC",
        (owner,),
    )]


def change_subjects(db, owner, data):
    if not isinstance(data, dict):
        raise ValueError("Некорректный запрос.")
    action = data.get("action")
    if action == "add":
        name, total, done = data.get("name"), data.get("total"), data.get("done")
        if not isinstance(name, str) or not 1 <= len(name.strip()) <= 80:
            raise ValueError("Введите название предмета длиной до 80 символов.")
        name = name.strip()
        if type(total) is not int or type(done) is not int or not 0 <= done <= total <= MAX_TASKS:
            raise ValueError("Укажите целые числа от 0 до 99 999. Сделано не может быть больше общего числа.")
        return db.execute(
            "INSERT INTO subjects (owner, name, total, done) VALUES (?, ?, ?, ?)",
            (owner, name, total, done),
        ).lastrowid
    elif action in ("delete", "step"):
        subject_id = data.get("id")
        if type(subject_id) is not int or not 0 < subject_id <= 2 ** 53 - 1:
            raise ValueError("Некорректный предмет.")
        if action == "delete":
            db.execute("DELETE FROM subjects WHERE owner = ? AND id = ?", (owner, subject_id))
            return
        field, amount = data.get("field"), data.get("amount")
        if field not in ("total", "done") or type(amount) is not int or amount not in (-1, 1):
            raise ValueError("Некорректное изменение счётчика.")
        # Both bounds are evaluated against the current row in the same SQL update.
        if field == "total":
            db.execute(
                "UPDATE subjects SET total = max(done, min(?, total + ?)) WHERE owner = ? AND id = ?",
                (MAX_TASKS, amount, owner, subject_id),
            )
        else:
            db.execute(
                "UPDATE subjects SET done = max(0, min(total, done + ?)) WHERE owner = ? AND id = ?",
                (amount, owner, subject_id),
            )
    else:
        raise ValueError("Неизвестное действие.")
