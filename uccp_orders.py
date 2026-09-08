"""Хранилище заявок для УЦЦП — отдельно от заявок на ремонт."""

import os
import sqlite3
from datetime import datetime

import work_orders  # переиспользуем разбор срока

_DATA_DIR = os.getenv("DATA_DIR", os.path.dirname(__file__))
DB_PATH = os.path.join(_DATA_DIR, "uccp.db")

ST_NEW = "Новая"
ST_IN_PROGRESS = "В работе"
ST_DONE = "Выполнена"
ST_OVERDUE = "Просрочена"


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_db():
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS uccp_orders (
            id            INTEGER PRIMARY KEY AUTOINCREMENT,
            number        TEXT UNIQUE NOT NULL,
            task          TEXT NOT NULL,
            point         TEXT NOT NULL,
            deadline_text TEXT NOT NULL,
            deadline_ts   TEXT,
            status        TEXT NOT NULL,
            author_tg     INTEGER,
            author_name   TEXT,
            created_at    TEXT NOT NULL,
            done_at       TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_uccp_author ON uccp_orders(author_tg);
        CREATE INDEX IF NOT EXISTS idx_uccp_point ON uccp_orders(point);
    """)
    conn.commit()


def _next_number() -> str:
    r = get_conn().execute("SELECT COUNT(*) c FROM uccp_orders").fetchone()
    return f"U{(r['c'] or 0) + 1:04d}"


def create(task, point, deadline_text, author_tg, author_name) -> dict:
    conn = get_conn()
    num = _next_number()
    cur = conn.execute(
        "INSERT INTO uccp_orders (number, task, point, deadline_text, deadline_ts, status, "
        "author_tg, author_name, created_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (num, task, point, deadline_text, work_orders.parse_deadline(deadline_text),
         ST_NEW, author_tg, author_name, now()))
    conn.commit()
    return get(cur.lastrowid)


def get(oid: int):
    r = get_conn().execute("SELECT * FROM uccp_orders WHERE id=?", (oid,)).fetchone()
    return dict(r) if r else None


def list_orders(author_tg=None, point=None, status=None, limit=None) -> list:
    q, args = "SELECT * FROM uccp_orders WHERE 1=1", []
    if author_tg is not None:
        q += " AND author_tg=?"; args.append(author_tg)
    if point:
        q += " AND point LIKE ?"; args.append(f"%{point}%")
    if status:
        q += " AND status=?"; args.append(status)
    q += " ORDER BY id DESC"
    if limit:
        q += f" LIMIT {int(limit)}"
    return [dict(r) for r in get_conn().execute(q, args).fetchall()]


def set_status(oid: int, status: str):
    conn = get_conn()
    if status == ST_DONE:
        conn.execute("UPDATE uccp_orders SET status=?, done_at=? WHERE id=?", (status, now(), oid))
    else:
        conn.execute("UPDATE uccp_orders SET status=? WHERE id=?", (status, oid))
    conn.commit()
