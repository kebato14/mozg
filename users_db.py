"""
Реестр пользователей бота: идентификация, статусы, роли и права доступа.

Принцип: Telegram-пользователь → идентификация → подтверждение админом →
назначение роли → доступ только к разрешённым функциям.
"""

import os
import sqlite3
from datetime import datetime

_DATA_DIR = os.getenv("DATA_DIR", os.path.dirname(__file__))
DB_PATH = os.path.join(_DATA_DIR, "users.db")

# ─── Статусы ─────────────────────────────────────────────────────────────────
ST_PENDING = "pending"      # ожидает подтверждения
ST_APPROVED = "approved"    # подтверждён
ST_BLOCKED = "blocked"      # доступ отключён

STATUS_NAMES = {
    ST_PENDING: "⏳ Ожидает подтверждения",
    ST_APPROVED: "✅ Подтверждён",
    ST_BLOCKED: "⛔ Заблокирован",
}

# ─── Роли ────────────────────────────────────────────────────────────────────
ROLE_ADMIN = "admin"          # полный доступ
ROLE_EMPLOYEE = "employee"    # только заявка на ремонт + задача УЦЦП
ROLE_MANAGER = "manager"      # управляющий точки — своя торговая точка

# Должности исполнителей. Ключ роли СОВПАДАЕТ с ключом направления в
# orders_routing.DIRECTIONS — так заявка сама находит своего исполнителя.
ROLE_PLUMBER = "plumbing"
ROLE_EQUIPMENT = "equipment"
ROLE_ELECTRIC = "electric"
ROLE_IT = "it"
ROLE_COFFEE = "coffee"

EXECUTOR_ROLES = [ROLE_PLUMBER, ROLE_EQUIPMENT, ROLE_ELECTRIC, ROLE_IT, ROLE_COFFEE]

ROLE_NAMES = {
    ROLE_ADMIN: "Администратор (полный доступ)",
    ROLE_EMPLOYEE: "Сотрудник (заявка на ремонт / задача УЦЦП)",
    ROLE_MANAGER: "Управляющий точки",
    ROLE_PLUMBER: "Сантехник",
    ROLE_EQUIPMENT: "Мастер по оборудованию",
    ROLE_ELECTRIC: "Электрик",
    ROLE_IT: "IT-специалист",
    ROLE_COFFEE: "Мастер по кофемашинам",
}
# роли, которые админ может назначить из интерфейса
ASSIGNABLE_ROLES = [ROLE_EMPLOYEE, ROLE_MANAGER] + EXECUTOR_ROLES + [ROLE_ADMIN]

# ─── Функции (права) ─────────────────────────────────────────────────────────
F_REPAIR = "repair_request"   # оставить заявку на ремонт
F_UCCP = "uccp_task"          # поставить задачу для УЦЦП
F_ADMIN = "admin_panel"       # управление пользователями и ролями
F_REPORTS = "reports"         # аналитика, финансы, отчёты
F_DOCS = "documents"          # Google Drive, документы
F_IIKO = "iiko"               # iiko-отчёты и цены
F_MY_ORDERS = "my_orders"     # свои заявки (исполнитель)

# Что разрешено каждой роли
ROLE_FEATURES = {
    ROLE_ADMIN: {F_REPAIR, F_UCCP, F_ADMIN, F_REPORTS, F_DOCS, F_IIKO, F_MY_ORDERS},
    ROLE_EMPLOYEE: {F_REPAIR, F_UCCP},
    ROLE_MANAGER: {F_REPAIR, F_UCCP},
}
# исполнителям — заявки своего направления + обычные функции сотрудника
for _r in EXECUTOR_ROLES:
    ROLE_FEATURES[_r] = {F_REPAIR, F_UCCP, F_MY_ORDERS}

DENIED_MESSAGE = ("⛔ У вас нет доступа к данной функции.\n"
                  "Для изменения уровня доступа обратитесь к администратору.")
PENDING_MESSAGE = ("⏳ Ваша заявка на доступ отправлена администратору.\n"
                   "Дождитесь подтверждения — после этого функции станут доступны.")
BLOCKED_MESSAGE = "⛔ Ваш доступ отключён. Обратитесь к администратору."


def get_conn():
    conn = sqlite3.connect(DB_PATH)
    conn.row_factory = sqlite3.Row
    return conn


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def init_db(admin_ids=()):
    conn = get_conn()
    conn.executescript("""
        CREATE TABLE IF NOT EXISTS bot_users (
            telegram_id INTEGER PRIMARY KEY,
            full_name   TEXT,
            username    TEXT,
            phone       TEXT,
            status      TEXT NOT NULL,
            role        TEXT,
            created_at  TEXT NOT NULL,
            approved_at TEXT,
            approved_by INTEGER
        );
    """)
    # миграция: привязка управляющего к торговой точке
    cols = [r["name"] for r in conn.execute("PRAGMA table_info(bot_users)").fetchall()]
    if "point" not in cols:
        conn.execute("ALTER TABLE bot_users ADD COLUMN point TEXT")
    conn.commit()
    # главные администраторы заводятся сразу подтверждёнными
    for aid in admin_ids or ():
        conn.execute(
            "INSERT INTO bot_users (telegram_id, full_name, status, role, created_at, approved_at) "
            "VALUES (?, ?, ?, ?, ?, ?) "
            "ON CONFLICT(telegram_id) DO UPDATE SET status=?, role=?",
            (aid, "Главный администратор", ST_APPROVED, ROLE_ADMIN, now(), now(),
             ST_APPROVED, ROLE_ADMIN),
        )
    conn.commit()


def get_user(telegram_id: int):
    r = get_conn().execute("SELECT * FROM bot_users WHERE telegram_id=?", (telegram_id,)).fetchone()
    return dict(r) if r else None


def register_pending(telegram_id: int, full_name: str, username: str = "") -> dict:
    """Регистрирует нового пользователя со статусом «ожидает подтверждения»."""
    conn = get_conn()
    conn.execute(
        "INSERT INTO bot_users (telegram_id, full_name, username, status, created_at) "
        "VALUES (?, ?, ?, ?, ?) "
        "ON CONFLICT(telegram_id) DO UPDATE SET full_name=excluded.full_name, "
        "username=excluded.username",
        (telegram_id, full_name, username, ST_PENDING, now()),
    )
    conn.commit()
    return get_user(telegram_id)


def approve(telegram_id: int, role: str, by: int):
    conn = get_conn()
    conn.execute(
        "UPDATE bot_users SET status=?, role=?, approved_at=?, approved_by=? WHERE telegram_id=?",
        (ST_APPROVED, role, now(), by, telegram_id),
    )
    conn.commit()


def set_role(telegram_id: int, role: str):
    conn = get_conn()
    conn.execute("UPDATE bot_users SET role=? WHERE telegram_id=?", (role, telegram_id))
    conn.commit()


def block(telegram_id: int):
    conn = get_conn()
    conn.execute("UPDATE bot_users SET status=? WHERE telegram_id=?", (ST_BLOCKED, telegram_id))
    conn.commit()


def unblock(telegram_id: int):
    conn = get_conn()
    conn.execute("UPDATE bot_users SET status=? WHERE telegram_id=?", (ST_APPROVED, telegram_id))
    conn.commit()


def list_users(status: str = None) -> list:
    if status:
        rows = get_conn().execute(
            "SELECT * FROM bot_users WHERE status=? ORDER BY created_at", (status,)).fetchall()
    else:
        rows = get_conn().execute("SELECT * FROM bot_users ORDER BY status, created_at").fetchall()
    return [dict(r) for r in rows]


# ─── Проверка прав ───────────────────────────────────────────────────────────

def is_approved(user) -> bool:
    return bool(user) and user.get("status") == ST_APPROVED


def is_admin(user) -> bool:
    return is_approved(user) and user.get("role") == ROLE_ADMIN


def can(user, feature: str) -> bool:
    """Разрешена ли пользователю функция."""
    if not is_approved(user):
        return False
    return feature in ROLE_FEATURES.get(user.get("role") or "", set())


def executors_for_direction(direction: str) -> list:
    """Подтверждённые исполнители, чья должность соответствует направлению."""
    rows = get_conn().execute(
        "SELECT * FROM bot_users WHERE status=? AND role=? ORDER BY full_name",
        (ST_APPROVED, direction),
    ).fetchall()
    return [dict(r) for r in rows]


def is_executor(user) -> bool:
    return is_approved(user) and (user.get("role") in EXECUTOR_ROLES)


def set_point(telegram_id: int, point: str):
    """Привязывает пользователя (управляющего) к торговой точке."""
    conn = get_conn()
    conn.execute("UPDATE bot_users SET point=? WHERE telegram_id=?", (point, telegram_id))
    conn.commit()


def is_manager(user) -> bool:
    return is_approved(user) and user.get("role") == ROLE_MANAGER
