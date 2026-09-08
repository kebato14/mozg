"""
Заявки на ремонт: хранение, жизненный цикл и сроки.

Хранит Telegram ID автора и исполнителя напрямую — чтобы бот мог писать им
в личные сообщения и возвращать результат в рабочую группу.
"""

import os
import re
import sqlite3
from datetime import datetime, timedelta

_DATA_DIR = os.getenv("DATA_DIR", os.path.dirname(__file__))
DB_PATH = os.path.join(_DATA_DIR, "work_orders.db")

# ─── Статусы ─────────────────────────────────────────────────────────────────
ST_NEW = "Новая"
ST_ACCEPTED = "Принята"
ST_IN_PROGRESS = "В процессе"
ST_DONE = "Выполнена"
ST_OVERDUE = "Просрочена"
ST_REJECTED = "Отклонена"

OPEN_STATUSES = (ST_NEW, ST_ACCEPTED, ST_IN_PROGRESS, ST_OVERDUE)

STATUS_EMOJI = {
    ST_NEW: "🆕", ST_ACCEPTED: "🤝", ST_IN_PROGRESS: "🔧",
    ST_DONE: "✅", ST_OVERDUE: "⏰", ST_REJECTED: "🚫",
}


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_db():
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS orders (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            number        TEXT UNIQUE NOT NULL,
            direction     TEXT,
            point         TEXT,
            problem       TEXT,
            priority      TEXT,
            deadline_text TEXT,
            deadline_ts   TEXT,          -- ISO, для контроля сроков
            status        TEXT NOT NULL,
            group_chat_id INTEGER,
            group_msg_id  INTEGER,
            author_tg     INTEGER,
            author_name   TEXT,
            executor_tg   INTEGER,
            executor_name TEXT,
            cost          REAL,
            comment       TEXT,
            proposed_deadline TEXT,
            created_at    TEXT NOT NULL,
            accepted_at   TEXT,
            done_at       TEXT,
            reminded_at   TEXT,
            overdue_notified INTEGER NOT NULL DEFAULT 0
        );
        CREATE INDEX IF NOT EXISTS idx_ord_exec ON orders(executor_tg, status);

        CREATE TABLE IF NOT EXISTS history (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id   INTEGER NOT NULL,
            from_status TEXT,
            to_status  TEXT NOT NULL,
            actor_tg   INTEGER,
            actor_name TEXT,
            note       TEXT,
            created_at TEXT NOT NULL
        );
    """)
    conn.commit()


# ─── Разбор срока ────────────────────────────────────────────────────────────

_MONTHS = {"январ":1,"феврал":2,"март":3,"апрел":4,"мая":5,"май":5,"июн":6,
           "июл":7,"август":8,"сентябр":9,"октябр":10,"ноябр":11,"декабр":12}


def parse_deadline(text: str):
    """«09.09.2026 до 15:00» → ISO-строка. Возвращает None, если не разобрать."""
    if not text:
        return None
    t = text.strip().lower()
    hh, mm = 23, 59
    # время — только с двоеточием, иначе «09.09» принимается за время
    m = re.search(r"\b(\d{1,2}):(\d{2})\b", t)
    if m:
        h_, m_ = int(m.group(1)), int(m.group(2))
        if h_ <= 23 and m_ <= 59:
            hh, mm = h_, m_
    # ISO (2026-09-11) проверяем ПЕРВЫМ, иначе его съест шаблон дд.мм.гггг
    d2 = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", t)
    d = None if d2 else re.search(r"\b(\d{1,2})[.\-/](\d{1,2})[.\-/](\d{2,4})\b", t)
    if d2:
        year, mon, day = int(d2.group(1)), int(d2.group(2)), int(d2.group(3))
    elif d:
        day, mon, year = int(d.group(1)), int(d.group(2)), int(d.group(3))
        if year < 100:
            year += 2000
    else:
        if True:
            d3 = re.search(r"(\d{1,2})\s+([а-яё]+)", t)
            if d3:
                day = int(d3.group(1))
                mon = next((v for k, v in _MONTHS.items() if d3.group(2).startswith(k)), None)
                year = datetime.now().year
                if not mon:
                    return None
            elif "завтра" in t:
                dt = datetime.now() + timedelta(days=1)
                return dt.replace(hour=hh, minute=mm, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
            elif "сегодня" in t:
                dt = datetime.now()
                return dt.replace(hour=hh, minute=mm, second=0, microsecond=0).strftime("%Y-%m-%d %H:%M:%S")
            else:
                return None
    try:
        return datetime(year, mon, day, hh, mm).strftime("%Y-%m-%d %H:%M:%S")
    except ValueError:
        return None


# ─── CRUD ────────────────────────────────────────────────────────────────────

def _next_number() -> str:
    r = get_conn().execute("SELECT COUNT(*) c FROM orders").fetchone()
    return str(100 + (r["c"] or 0) + 1)


def create(direction, point, problem, priority, deadline_text,
           group_chat_id, group_msg_id, author_tg, author_name,
           executor_tg=None, executor_name=None) -> dict:
    conn = get_conn()
    num = _next_number()
    ts = now()
    cur = conn.execute(
        "INSERT INTO orders (number, direction, point, problem, priority, deadline_text, "
        "deadline_ts, status, group_chat_id, group_msg_id, author_tg, author_name, "
        "executor_tg, executor_name, created_at) "
        "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
        (num, direction, point, problem, priority, deadline_text,
         parse_deadline(deadline_text), ST_NEW, group_chat_id, group_msg_id,
         author_tg, author_name, executor_tg, executor_name, ts))
    oid = cur.lastrowid
    conn.execute("INSERT INTO history (order_id, to_status, actor_tg, actor_name, created_at) "
                 "VALUES (?,?,?,?,?)", (oid, ST_NEW, author_tg, author_name, ts))
    conn.commit()
    return get(oid)


def get(oid: int):
    r = get_conn().execute("SELECT * FROM orders WHERE id=?", (oid,)).fetchone()
    return dict(r) if r else None


def set_status(oid: int, status: str, actor_tg=None, actor_name=None, note=None):
    o = get(oid)
    if not o:
        return None
    conn = get_conn()
    ts = now()
    col = {ST_ACCEPTED: "accepted_at", ST_DONE: "done_at"}.get(status)
    if col:
        conn.execute(f"UPDATE orders SET status=?, {col}=? WHERE id=?", (status, ts, oid))
    else:
        conn.execute("UPDATE orders SET status=? WHERE id=?", (status, oid))
    conn.execute("INSERT INTO history (order_id, from_status, to_status, actor_tg, actor_name, note, created_at) "
                 "VALUES (?,?,?,?,?,?,?)", (oid, o["status"], status, actor_tg, actor_name, note, ts))
    conn.commit()
    return get(oid)


def update(oid: int, **fields):
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    conn = get_conn()
    conn.execute(f"UPDATE orders SET {cols} WHERE id=?", (*fields.values(), oid))
    conn.commit()


def list_for_executor(executor_tg: int, only_open=True) -> list:
    q = "SELECT * FROM orders WHERE executor_tg=?"
    args = [executor_tg]
    if only_open:
        q += f" AND status IN ({','.join('?'*len(OPEN_STATUSES))})"
        args += list(OPEN_STATUSES)
    q += " ORDER BY id DESC"
    return [dict(r) for r in get_conn().execute(q, args).fetchall()]


def get_history(oid: int) -> list:
    return [dict(r) for r in get_conn().execute(
        "SELECT * FROM history WHERE order_id=? ORDER BY id", (oid,)).fetchall()]


def due_for_reminder(within_hours=3) -> list:
    """Открытые заявки, до срока которых осталось меньше N часов (и ещё не напоминали)."""
    limit = (datetime.now() + timedelta(hours=within_hours)).strftime("%Y-%m-%d %H:%M:%S")
    rows = get_conn().execute(
        f"SELECT * FROM orders WHERE status IN ({','.join('?'*len(OPEN_STATUSES))}) "
        "AND deadline_ts IS NOT NULL AND deadline_ts <= ? AND deadline_ts > ? "
        "AND reminded_at IS NULL AND executor_tg IS NOT NULL",
        (*OPEN_STATUSES, limit, now())).fetchall()
    return [dict(r) for r in rows]


def newly_overdue() -> list:
    """Открытые заявки, срок которых уже прошёл и о просрочке ещё не сообщали."""
    rows = get_conn().execute(
        f"SELECT * FROM orders WHERE status IN ({','.join('?'*len(OPEN_STATUSES))}) "
        "AND deadline_ts IS NOT NULL AND deadline_ts < ? AND overdue_notified=0",
        (*OPEN_STATUSES, now())).fetchall()
    return [dict(r) for r in rows]
