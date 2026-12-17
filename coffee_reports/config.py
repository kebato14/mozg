"""
Конфигурация отчётов по сменам Coffee Moose.

Главное здесь — две вещи, которые в ТЗ помечены «проверить» или «открытый вопрос»:
  1) OLAP_FIELDS — точные имена полей iiko OLAP. Значения ниже взяты из ТЗ;
     сверьте их на сервере сети через `python -m coffee_reports.verify_fields`
     и при расхождении поправьте ЗДЕСЬ (или через переменную окружения, см. ниже).
  2) POINTS — настройки точек: как точка называется в iiko (фильтр Department),
     режим определения смены и часы смен, план.

Всё, что секретно (URL/логин/пароль iiko, токен бота, ключ Google), берётся из
окружения (.env на сервере) и здесь НЕ хранится.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field


# ─── Имена полей iiko OLAP (reportType=SALES), ТЗ раздел 5 ────────────────────
# Переопределяются переменной окружения OLAP_FIELDS_JSON (JSON-объект),
# чтобы поправить поля без правки кода после сверки на сервере.

_DEFAULT_OLAP_FIELDS = {
    # группировки
    "date":        "OpenDate.Typed",          # учётный день (дата открытия заказа)
    "department":  "Department",              # точка (фильтр)
    "session_num": "SessionNum",              # номер кассовой смены (режим cash_shift) — проверить
    "close_hour":  "CloseTime.Hours",         # час закрытия чека (режим hours) — проверить
    # меры (aggregateFields)
    "revenue":     "DishDiscountSumInt",      # выручка со скидкой
    "checks":      "UniqOrderId.OrdersCount", # кол-во чеков (уникальные заказы)
    "guests":      "GuestNum",                # гости
    "discount":    "DiscountSum",             # сумма скидок — проверить
    "dish_sum":    "DishSumInt",              # выручка до скидки (для % скидок)
    # фильтры удалённых/сторно
    "order_deleted":   "OrderDeleted",        # фильтр: DELETED_WITH_WRITEOFF / ...
    "deleted_value":   "DELETED_WITH_WRITEOFF",
    "not_deleted_value": "NOT_DELETED",
    "storned":         "Storned",             # булев флаг сторно — проверить
}


def olap_fields() -> dict:
    fields = dict(_DEFAULT_OLAP_FIELDS)
    raw = os.environ.get("OLAP_FIELDS_JSON", "").strip()
    if raw:
        try:
            fields.update(json.loads(raw))
        except json.JSONDecodeError:
            pass
    return fields


# ─── План по умолчанию (ТЗ: лист «План») ─────────────────────────────────────

@dataclass
class Plan:
    revenue: float = 16099.0        # выручка на смену
    avg_check: float = 84.0         # средний чек
    checks: int = 192               # чеки (ROUND(revenue/avg_check))
    var_expenses_pct: float = 0.3566  # переменные расходы, доля выручки
    reviews_pct: float = 0.95       # положительные отзывы
    sla_pct: float = 0.10           # порог SLA (кухня/бар/скорость)
    staff: int = 11                 # сотрудников на смену


# ─── Режим смен ──────────────────────────────────────────────────────────────

SHIFT_BY_HOURS = "hours"          # смена определяется по времени закрытия чека
SHIFT_BY_CASH_SESSION = "cash"    # смена = номер кассовой смены учётного дня


@dataclass
class ShiftConfig:
    mode: str = SHIFT_BY_CASH_SESSION   # решение: считаем по кассовым сменам iiko
    # Для режима hours: границы (час начала смены). Смена 1: [s1_start, s2_start),
    # смена 2: [s2_start, day_end). Часы по локальному времени точки.
    shift1_start_hour: int = 8
    shift2_start_hour: int = 15
    day_end_hour: int = 23
    # Для режима cash: какие номера кассовых смен считать 1-й и 2-й.
    cash_shift1_num: int = 1
    cash_shift2_num: int = 2


# ─── Точка ───────────────────────────────────────────────────────────────────

@dataclass
class Point:
    key: str                         # внутренний ключ (для настроек/команд)
    title: str                       # как показываем людям, напр. "Moose 92 mkr"
    iiko_department: str             # точное имя точки в iiko (фильтр Department)
    drive_folder_name: str = ""      # имя папки точки на Диске (ТЗ, открытый вопрос №1)
    shift: ShiftConfig = field(default_factory=ShiftConfig)
    plan: Plan = field(default_factory=Plan)


# ─── Реестр точек ─────────────────────────────────────────────────────────────
# На старте — одна точка (ТЗ, открытый вопрос №2). Значения-умолчания взяты из ТЗ:
# суточная выручка 1–4.10 совпала с точкой «Moose 92 mkr». iiko_department ТРЕБУЕТ
# сверки на сервере — задайте точное имя здесь или через POINTS_JSON.

def _default_points() -> dict[str, Point]:
    return {
        "zainab": Point(
            key="zainab",
            title="Moose Зайнаб Молл",
            iiko_department="Moose Зайнаб Молл",   # ← сверить точное имя в iiko
            drive_folder_name="Moose Зайнаб Молл",
            # ВНИМАНИЕ: план (выручка/ср.чек/гостепоток) в этой точке ведётся
            # помесячно и по сменам ПРЯМО В ТАБЛИЦЕ (столбцы D/G/J), а не здесь.
            # Значения ниже используются только автономным extract_csv.
            plan=Plan(revenue=14575.0, avg_check=76.0, checks=192,
                      var_expenses_pct=0.3683, reviews_pct=0.95, sla_pct=0.10, staff=15),
        ),
    }


def load_points() -> dict[str, Point]:
    """
    Точки из POINTS_JSON (если задан) либо из умолчаний.
    POINTS_JSON — массив объектов {key,title,iiko_department,drive_folder_name,
    shift:{mode,shift1_start_hour,...}, plan:{revenue,...}}.
    """
    raw = os.environ.get("POINTS_JSON", "").strip()
    if not raw:
        return _default_points()
    out: dict[str, Point] = {}
    for item in json.loads(raw):
        sh = item.get("shift") or {}
        pl = item.get("plan") or {}
        out[item["key"]] = Point(
            key=item["key"],
            title=item.get("title", item["key"]),
            iiko_department=item["iiko_department"],
            drive_folder_name=item.get("drive_folder_name", item.get("title", item["key"])),
            shift=ShiftConfig(**sh) if sh else ShiftConfig(),
            plan=Plan(**pl) if pl else Plan(),
        )
    return out


# ─── Доступ к iiko (из окружения) ─────────────────────────────────────────────

@dataclass
class IikoCredentials:
    server_url: str
    login: str
    password: str


def iiko_credentials() -> IikoCredentials:
    url = os.environ.get("IIKO_SERVER_URL", "").strip()
    login = os.environ.get("IIKO_LOGIN", "").strip()
    password = os.environ.get("IIKO_PASSWORD", "").strip()
    if not (url and login and password):
        raise RuntimeError("Не заданы IIKO_SERVER_URL / IIKO_LOGIN / IIKO_PASSWORD")
    return IikoCredentials(url, login, password)


# Часовой пояс точки (ТЗ: Asia/Dushanbe, UTC+5 — проверить)
TIMEZONE = os.environ.get("REPORT_TZ", "Asia/Dushanbe")
