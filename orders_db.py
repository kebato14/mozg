"""
Слой данных системы заявок (SQLite) для @OtabekMOS_bot.
Полный жизненный цикл: Новая → Принята → В процессе → Выполнена →
Подтверждена → Закрыта (+ Отменена/Отклонена/Просрочена), с историей статусов,
фото, стоимостью, ролями и справочниками (заведения, типы проблем, исполнители).

Самодостаточный модуль: не импортирует bot.py, путь к БД берёт из DATA_DIR.
"""

import os
import sqlite3
from datetime import datetime

_DATA_DIR = os.getenv("DATA_DIR", os.path.dirname(__file__))
DB_PATH = os.path.join(_DATA_DIR, "orders.db")

# ─── Роли ────────────────────────────────────────────────────────────────────
ROLE_MANAGER = "manager"        # менеджер заведения — создаёт/контролирует заявки своей точки
ROLE_EXECUTOR = "executor"      # исполнитель — работает по назначенным заявкам
ROLE_OPDIRECTOR = "opdirector"  # операционный директор — закреплённые заведения
ROLE_ADMIN = "admin"            # руководитель/администратор — всё
ROLES = [ROLE_MANAGER, ROLE_EXECUTOR, ROLE_OPDIRECTOR, ROLE_ADMIN]
ROLE_NAMES = {
    ROLE_MANAGER: "Менеджер заведения",
    ROLE_EXECUTOR: "Исполнитель",
    ROLE_OPDIRECTOR: "Операционный директор",
    ROLE_ADMIN: "Руководитель / администратор",
}

# ─── Приоритеты ──────────────────────────────────────────────────────────────
PRIORITIES = ["низкий", "средний", "высокий", "критический"]
PRIORITY_EMOJI = {"низкий": "🟢", "средний": "🟡", "высокий": "🟠", "критический": "🔴"}
# срок реакции (минуты) на принятие заявки исполнителем — для контроля SLA
PRIORITY_SLA_MIN = {"критический": 30, "высокий": 120, "средний": 480, "низкий": 1440}

# ─── Статусы ─────────────────────────────────────────────────────────────────
ST_NEW = "Новая"
ST_ACCEPTED = "Принята"
ST_IN_PROGRESS = "В процессе"
ST_DONE = "Выполнена"
ST_CONFIRMED = "Подтверждена"
ST_CLOSED = "Закрыта"
ST_CANCELLED = "Отменена"
ST_REJECTED = "Отклонена"
ST_OVERDUE = "Просрочена"
ST_REWORK = "Возвращена на доработку"

STATUSES = [ST_NEW, ST_ACCEPTED, ST_IN_PROGRESS, ST_DONE, ST_CONFIRMED,
            ST_CLOSED, ST_CANCELLED, ST_REJECTED, ST_OVERDUE, ST_REWORK]

OPEN_STATUSES = [ST_NEW, ST_ACCEPTED, ST_IN_PROGRESS, ST_DONE, ST_REWORK]

# Допустимые переходы статус-машины
ALLOWED_TRANSITIONS = {
    ST_NEW: {ST_ACCEPTED, ST_REJECTED, ST_CANCELLED},
    ST_ACCEPTED: {ST_IN_PROGRESS, ST_CANCELLED},
    ST_IN_PROGRESS: {ST_DONE, ST_CANCELLED},
    ST_DONE: {ST_CONFIRMED, ST_REWORK},
    ST_REWORK: {ST_IN_PROGRESS, ST_ACCEPTED},
    ST_CONFIRMED: {ST_CLOSED},
    ST_CLOSED: set(),
    ST_CANCELLED: set(),
    ST_REJECTED: set(),
    ST_OVERDUE: {ST_ACCEPTED, ST_IN_PROGRESS, ST_CANCELLED},
}

PHOTO_PROBLEM = "problem"
PHOTO_AFTER = "after"


def is_transition_allowed(from_status: str, to_status: str) -> bool:
    return to_status in ALLOWED_TRANSITIONS.get(from_status, set())


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_db():
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS ord_users (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            telegram_id INTEGER UNIQUE NOT NULL,
            full_name   TEXT,
            phone       TEXT,
            role        TEXT NOT NULL,
            active      INTEGER NOT NULL DEFAULT 1,
            created_at  TEXT NOT NULL
        );

        CREATE TABLE IF NOT EXISTS ord_venues (
            id     INTEGER PRIMARY KEY AUTOINCREMENT,
            name   TEXT NOT NULL,
            active INTEGER NOT NULL DEFAULT 1
        );

        -- привязка пользователей к заведениям (менеджер/опердиректор → его точки)
        CREATE TABLE IF NOT EXISTS ord_user_venues (
            user_id  INTEGER NOT NULL REFERENCES ord_users(id),
            venue_id INTEGER NOT NULL REFERENCES ord_venues(id),
            PRIMARY KEY (user_id, venue_id)
        );

        CREATE TABLE IF NOT EXISTS ord_problem_types (
            id     INTEGER PRIMARY KEY AUTOINCREMENT,
            name   TEXT UNIQUE NOT NULL,
            active INTEGER NOT NULL DEFAULT 1
        );

        CREATE TABLE IF NOT EXISTS ord_orders (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            number        TEXT UNIQUE NOT NULL,
            venue_id      INTEGER NOT NULL REFERENCES ord_venues(id),
            problem_type  TEXT,                 -- из справочника или произвольно
            description   TEXT NOT NULL,
            priority      TEXT NOT NULL,
            desired_at    TEXT,                 -- желаемые дата/время выполнения
            proposed_at   TEXT,                 -- предложенное исполнителем время
            status        TEXT NOT NULL,
            cost          REAL,                 -- фактическая стоимость (TJS)
            created_by    INTEGER NOT NULL REFERENCES ord_users(id),
            assignee_id   INTEGER REFERENCES ord_users(id),
            decline_reason TEXT,
            return_reason  TEXT,
            created_at    TEXT NOT NULL,
            accepted_at   TEXT,
            started_at    TEXT,
            done_at       TEXT,
            confirmed_at  TEXT,
            closed_at     TEXT,
            synced_at     TEXT                  -- отметка синхронизации с Google Sheets
        );
        CREATE INDEX IF NOT EXISTS idx_ord_venue ON ord_orders(venue_id);
        CREATE INDEX IF NOT EXISTS idx_ord_status ON ord_orders(status);
        CREATE INDEX IF NOT EXISTS idx_ord_assignee ON ord_orders(assignee_id);

        CREATE TABLE IF NOT EXISTS ord_status_history (
            id         INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id   INTEGER NOT NULL REFERENCES ord_orders(id),
            from_status TEXT,
            to_status  TEXT NOT NULL,
            actor_id   INTEGER REFERENCES ord_users(id),
            comment    TEXT,
            created_at TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ord_hist ON ord_status_history(order_id);

        CREATE TABLE IF NOT EXISTS ord_photos (
            id              INTEGER PRIMARY KEY AUTOINCREMENT,
            order_id        INTEGER NOT NULL REFERENCES ord_orders(id),
            telegram_file_id TEXT NOT NULL,
            kind            TEXT NOT NULL,       -- problem | after
            uploaded_by     INTEGER REFERENCES ord_users(id),
            uploaded_at     TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_ord_photo ON ord_photos(order_id);
    """)
    conn.commit()


# ─── Пользователи и роли ─────────────────────────────────────────────────────

def get_user(telegram_id: int):
    r = get_conn().execute("SELECT * FROM ord_users WHERE telegram_id = ?", (telegram_id,)).fetchone()
    return dict(r) if r else None


def get_user_by_id(uid: int):
    r = get_conn().execute("SELECT * FROM ord_users WHERE id = ?", (uid,)).fetchone()
    return dict(r) if r else None


def upsert_user(telegram_id: int, full_name: str, role: str, phone: str = "") -> dict:
    conn = get_conn()
    conn.execute(
        "INSERT INTO ord_users (telegram_id, full_name, phone, role, created_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(telegram_id) DO UPDATE SET full_name=excluded.full_name, "
        "role=excluded.role, phone=excluded.phone, active=1",
        (telegram_id, full_name, phone, role, now()),
    )
    conn.commit()
    return get_user(telegram_id)


def list_users(role: str = None) -> list:
    if role:
        rows = get_conn().execute(
            "SELECT * FROM ord_users WHERE role=? AND active=1 ORDER BY full_name", (role,)
        ).fetchall()
    else:
        rows = get_conn().execute(
            "SELECT * FROM ord_users WHERE active=1 ORDER BY role, full_name"
        ).fetchall()
    return [dict(r) for r in rows]


def set_user_venues(user_id: int, venue_ids: list):
    conn = get_conn()
    conn.execute("DELETE FROM ord_user_venues WHERE user_id=?", (user_id,))
    for vid in venue_ids:
        conn.execute("INSERT OR IGNORE INTO ord_user_venues (user_id, venue_id) VALUES (?, ?)",
                     (user_id, vid))
    conn.commit()


def get_user_venue_ids(user_id: int) -> list:
    rows = get_conn().execute(
        "SELECT venue_id FROM ord_user_venues WHERE user_id=?", (user_id,)
    ).fetchall()
    return [r["venue_id"] for r in rows]


# ─── Справочники ─────────────────────────────────────────────────────────────

def add_venue(name: str) -> int:
    conn = get_conn()
    cur = conn.execute("INSERT INTO ord_venues (name) VALUES (?)", (name,))
    conn.commit()
    return cur.lastrowid


def list_venues(active_only=True) -> list:
    q = "SELECT * FROM ord_venues" + (" WHERE active=1" if active_only else "") + " ORDER BY name"
    return [dict(r) for r in get_conn().execute(q).fetchall()]


def get_venue(vid: int):
    r = get_conn().execute("SELECT * FROM ord_venues WHERE id=?", (vid,)).fetchone()
    return dict(r) if r else None


def add_problem_type(name: str):
    conn = get_conn()
    conn.execute("INSERT OR IGNORE INTO ord_problem_types (name) VALUES (?)", (name,))
    conn.commit()


def list_problem_types() -> list:
    return [dict(r) for r in get_conn().execute(
        "SELECT * FROM ord_problem_types WHERE active=1 ORDER BY name").fetchall()]


# ─── Заявки ──────────────────────────────────────────────────────────────────

def _next_number() -> str:
    r = get_conn().execute("SELECT COUNT(*) AS c FROM ord_orders").fetchone()
    return f"{(r['c'] or 0) + 1:04d}"


def create_order(venue_id, problem_type, description, priority, desired_at,
                 created_by, assignee_id=None) -> dict:
    conn = get_conn()
    number = _next_number()
    ts = now()
    cur = conn.execute(
        "INSERT INTO ord_orders (number, venue_id, problem_type, description, priority, "
        "desired_at, status, created_by, assignee_id, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (number, venue_id, problem_type, description, priority, desired_at,
         ST_NEW, created_by, assignee_id, ts),
    )
    oid = cur.lastrowid
    conn.execute(
        "INSERT INTO ord_status_history (order_id, from_status, to_status, actor_id, created_at) "
        "VALUES (?, ?, ?, ?, ?)", (oid, None, ST_NEW, created_by, ts),
    )
    conn.commit()
    return get_order(oid)


def get_order(oid: int):
    r = get_conn().execute("SELECT * FROM ord_orders WHERE id=?", (oid,)).fetchone()
    return dict(r) if r else None


def get_order_by_number(number: str):
    r = get_conn().execute("SELECT * FROM ord_orders WHERE number=?", (number,)).fetchone()
    return dict(r) if r else None


def set_status(oid: int, to_status: str, actor_id: int, comment: str = None) -> bool:
    order = get_order(oid)
    if not order:
        return False
    conn = get_conn()
    ts = now()
    # временные метки по ключевым статусам
    stamp = {ST_ACCEPTED: "accepted_at", ST_IN_PROGRESS: "started_at", ST_DONE: "done_at",
             ST_CONFIRMED: "confirmed_at", ST_CLOSED: "closed_at"}.get(to_status)
    if stamp:
        conn.execute(f"UPDATE ord_orders SET status=?, {stamp}=? WHERE id=?", (to_status, ts, oid))
    else:
        conn.execute("UPDATE ord_orders SET status=? WHERE id=?", (to_status, oid))
    conn.execute(
        "INSERT INTO ord_status_history (order_id, from_status, to_status, actor_id, comment, created_at) "
        "VALUES (?, ?, ?, ?, ?, ?)", (oid, order["status"], to_status, actor_id, comment, ts),
    )
    conn.commit()
    return True


def update_fields(oid: int, **fields):
    if not fields:
        return
    cols = ", ".join(f"{k}=?" for k in fields)
    conn = get_conn()
    conn.execute(f"UPDATE ord_orders SET {cols} WHERE id=?", (*fields.values(), oid))
    conn.commit()


def add_photo(oid, file_id, kind, uploaded_by):
    conn = get_conn()
    conn.execute(
        "INSERT INTO ord_photos (order_id, telegram_file_id, kind, uploaded_by, uploaded_at) "
        "VALUES (?, ?, ?, ?, ?)", (oid, file_id, kind, uploaded_by, now()),
    )
    conn.commit()


def get_photos(oid: int, kind: str = None) -> list:
    if kind:
        rows = get_conn().execute(
            "SELECT * FROM ord_photos WHERE order_id=? AND kind=? ORDER BY id", (oid, kind)).fetchall()
    else:
        rows = get_conn().execute(
            "SELECT * FROM ord_photos WHERE order_id=? ORDER BY id", (oid,)).fetchall()
    return [dict(r) for r in rows]


def get_history(oid: int) -> list:
    rows = get_conn().execute(
        "SELECT * FROM ord_status_history WHERE order_id=? ORDER BY id", (oid,)).fetchall()
    return [dict(r) for r in rows]


# ─── Выборки для списков/отчётов ─────────────────────────────────────────────

def list_orders(venue_id=None, assignee_id=None, status=None, statuses=None,
                created_from=None, created_to=None, limit=None) -> list:
    q = "SELECT * FROM ord_orders WHERE 1=1"
    args = []
    if venue_id is not None:
        q += " AND venue_id=?"; args.append(venue_id)
    if assignee_id is not None:
        q += " AND assignee_id=?"; args.append(assignee_id)
    if status is not None:
        q += " AND status=?"; args.append(status)
    if statuses:
        q += f" AND status IN ({','.join('?' * len(statuses))})"; args += list(statuses)
    if created_from:
        q += " AND created_at >= ?"; args.append(created_from)
    if created_to:
        q += " AND created_at <= ?"; args.append(created_to)
    q += " ORDER BY id DESC"
    if limit:
        q += f" LIMIT {int(limit)}"
    return [dict(r) for r in get_conn().execute(q, args).fetchall()]


def unsynced_orders() -> list:
    """Заявки, изменённые после последней синхронизации (для Google Sheets, без дублей)."""
    rows = get_conn().execute(
        "SELECT * FROM ord_orders WHERE synced_at IS NULL "
        "OR synced_at < created_at ORDER BY id"
    ).fetchall()
    return [dict(r) for r in rows]


def mark_synced(oid: int):
    get_conn().execute("UPDATE ord_orders SET synced_at=? WHERE id=?", (now(), oid))
    get_conn().commit()
