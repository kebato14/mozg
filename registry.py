"""
Реестр документов — SQLite
"""

import sqlite3
import os
from datetime import datetime

_data_dir = os.getenv("DATA_DIR", os.path.dirname(__file__))
DB_PATH = os.path.join(_data_dir, "registry.db")


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def init_db():
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS documents (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                doc_number  TEXT UNIQUE NOT NULL,
                filename    TEXT NOT NULL,
                drive_id    TEXT NOT NULL,
                drive_url   TEXT NOT NULL,
                user_id     INTEGER NOT NULL,
                username    TEXT,
                full_name   TEXT,
                category    TEXT,
                uploaded_at TEXT NOT NULL
            )
        """)
        # Миграция: добавляем category в существующую БД
        cols = [r["name"] for r in conn.execute("PRAGMA table_info(documents)").fetchall()]
        if "category" not in cols:
            conn.execute("ALTER TABLE documents ADD COLUMN category TEXT")
        conn.commit()


def next_doc_number() -> str:
    year = datetime.now().year
    with get_conn() as conn:
        row = conn.execute(
            "SELECT COUNT(*) as cnt FROM documents WHERE doc_number LIKE ?",
            (f"УЦЦП-{year}-%",)
        ).fetchone()
        num = (row["cnt"] or 0) + 1
    return f"УЦЦП-{year}-{num:04d}"


def save_document(doc_number, filename, drive_id, drive_url, user_id, username, full_name, category=None) -> int:
    uploaded_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        cur = conn.execute("""
            INSERT INTO documents (doc_number, filename, drive_id, drive_url, user_id, username, full_name, category, uploaded_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
        """, (doc_number, filename, drive_id, drive_url, user_id, username, full_name, category, uploaded_at))
        conn.commit()
        return cur.lastrowid


def search_by_number(query: str) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM documents WHERE doc_number LIKE ? ORDER BY uploaded_at DESC LIMIT 10",
            (f"%{query}%",)
        ).fetchall()
    return [dict(r) for r in rows]


def search_by_date(date_str: str) -> list:
    if "." in date_str:
        parts = date_str.split(".")
        if len(parts) == 3:
            date_str = f"{parts[2]}-{parts[1]}-{parts[0]}"
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM documents WHERE uploaded_at LIKE ? ORDER BY uploaded_at DESC LIMIT 10",
            (f"{date_str}%",)
        ).fetchall()
    return [dict(r) for r in rows]


def search_by_user(query: str) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM documents WHERE username LIKE ? OR full_name LIKE ? ORDER BY uploaded_at DESC LIMIT 10",
            (f"%{query}%", f"%{query}%")
        ).fetchall()
    return [dict(r) for r in rows]


def search_by_category(query: str) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM documents WHERE category LIKE ? ORDER BY uploaded_at DESC LIMIT 10",
            (f"%{query}%",)
        ).fetchall()
    return [dict(r) for r in rows]


def get_all() -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM documents ORDER BY uploaded_at DESC"
        ).fetchall()
    return [dict(r) for r in rows]


def get_recent(limit=10) -> list:
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM documents ORDER BY uploaded_at DESC LIMIT ?",
            (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def get_stats() -> dict:
    with get_conn() as conn:
        total = conn.execute("SELECT COUNT(*) as c FROM documents").fetchone()["c"]
        today = conn.execute(
            "SELECT COUNT(*) as c FROM documents WHERE uploaded_at LIKE ?",
            (f"{datetime.now().strftime('%Y-%m-%d')}%",)
        ).fetchone()["c"]
    return {"total": total, "today": today}


# ─── Сообщения рабочих групп (для анализа переписки) ─────────────────────────

def init_group_db():
    with get_conn() as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS group_messages (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                chat_id     INTEGER NOT NULL,
                chat_title  TEXT,
                msg_id      INTEGER,
                user_id     INTEGER,
                user_name   TEXT,
                text        TEXT,
                created_at  TEXT NOT NULL
            )
        """)
        conn.execute("CREATE INDEX IF NOT EXISTS idx_gm_chat_date ON group_messages(chat_id, created_at)")
        conn.commit()


def log_group_message(chat_id, chat_title, msg_id, user_id, user_name, text):
    created_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    with get_conn() as conn:
        conn.execute("""
            INSERT INTO group_messages (chat_id, chat_title, msg_id, user_id, user_name, text, created_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, (chat_id, chat_title, msg_id, user_id, user_name, text, created_at))
        conn.commit()


def get_group_messages(chat_id, day: str) -> list:
    """Сообщения одной группы за конкретный день (YYYY-MM-DD)."""
    with get_conn() as conn:
        rows = conn.execute(
            "SELECT * FROM group_messages WHERE chat_id = ? AND created_at LIKE ? ORDER BY created_at",
            (chat_id, f"{day}%")
        ).fetchall()
    return [dict(r) for r in rows]


def list_active_groups(day: str) -> list:
    """Группы, где были сообщения за день. Возвращает [{chat_id, chat_title, cnt}]."""
    with get_conn() as conn:
        rows = conn.execute("""
            SELECT chat_id, MAX(chat_title) as chat_title, COUNT(*) as cnt
            FROM group_messages WHERE created_at LIKE ?
            GROUP BY chat_id
        """, (f"{day}%",)).fetchall()
    return [dict(r) for r in rows]


init_db()
init_group_db()
