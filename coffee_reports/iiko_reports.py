"""
Чтение данных iiko по сменам (только чтение), ТЗ раздел 5.

Используем существующий IikoClient (resto/api). Токен занимает лицензию —
поэтому работаем через контекст iiko_session(), который гарантированно делает
logout даже при ошибке.

Основной источник — OLAP SALES с фильтром по точке (Department) и дате
(OpenDate.Typed), группировкой по смене (номер кассовой смены или час закрытия).
"""

from __future__ import annotations

import logging
import os
from contextlib import contextmanager
from dataclasses import dataclass, field

from iiko_client import IikoClient

from . import config as cfg

logger = logging.getLogger("coffee_reports.iiko")


@contextmanager
def iiko_session():
    """Авторизация в iiko c гарантированным logout (освобождение лицензии)."""
    creds = cfg.iiko_credentials()
    client = IikoClient(creds.server_url, creds.login, creds.password)
    client.authenticate()
    try:
        yield client
    finally:
        client.logout()


@dataclass
class ShiftSales:
    """Сырые показатели продаж за одну смену (из iiko)."""
    date: str                 # "YYYY-MM-DD"
    shift: int                # 1 или 2 (0 = не распознано / прочее)
    revenue: float = 0.0      # выручка со скидкой, без удалённых
    checks: int = 0           # кол-во чеков
    guests: int = 0           # гости
    discount: float = 0.0     # сумма скидок
    dish_sum: float = 0.0     # выручка до скидки
    deleted_checks: int = 0   # удалённые/сторнированные чеки
    deleted_sum: float = 0.0  # сумма удалённых/сторно

    @property
    def key(self) -> tuple[str, int]:
        return (self.date, self.shift)


def _num(row: dict, fid: str) -> float:
    try:
        return float(row.get(fid) or 0)
    except (TypeError, ValueError):
        return 0.0


def _shift_from_session(session_num, point: cfg.Point) -> int:
    try:
        n = int(float(session_num))
    except (TypeError, ValueError):
        return 0
    sh = point.shift
    if n == sh.cash_shift1_num:
        return 1
    if n == sh.cash_shift2_num:
        return 2
    # Любая касс.смена > 1 считается сменой 2 (бывает несколько касс в точке)
    return 2 if n > sh.cash_shift1_num else 0


def _shift_from_hour(hour, point: cfg.Point) -> int:
    try:
        h = int(float(hour))
    except (TypeError, ValueError):
        return 0
    sh = point.shift
    if sh.shift1_start_hour <= h < sh.shift2_start_hour:
        return 1
    # Со второй границы и до конца дня, плюс «хвост» после полуночи (< shift1_start)
    if h >= sh.shift2_start_hour or h < sh.shift1_start_hour:
        return 2
    return 0


def shift_sales(client: IikoClient, point: cfg.Point,
                date_from: str, date_to: str) -> dict[tuple[str, int], ShiftSales]:
    """
    Продажи по сменам за период [date_from; date_to] (включительно) для точки.
    Возвращает {(date, shift): ShiftSales}.
    """
    f = cfg.olap_fields()
    dept_filter = {f["department"]: {"filterType": "IncludeValues", "values": [point.iiko_department]}}

    # Исключать удалённые из основной выручки (по умолчанию да). Если после сверки
    # окажется, что поле/значение не то и суммы обнуляются — выключите OLAP_EXCLUDE_DELETED=0.
    exclude_deleted = os.environ.get("OLAP_EXCLUDE_DELETED", "1").strip() not in ("0", "false", "False", "")
    main_filters = dict(dept_filter)
    if exclude_deleted:
        main_filters[f["order_deleted"]] = {"filterType": "IncludeValues", "values": [f["not_deleted_value"]]}

    if point.shift.mode == cfg.SHIFT_BY_CASH_SESSION:
        shift_field = f["session_num"]
        resolve = lambda row: _shift_from_session(row.get(shift_field), point)
    else:
        shift_field = f["close_hour"]
        resolve = lambda row: _shift_from_hour(row.get(shift_field), point)

    measures = [f["revenue"], f["checks"], f["guests"], f["discount"], f["dish_sum"]]

    rows = client.run_olap(
        report_type="SALES",
        group_by_row_fields=[f["date"], shift_field],
        aggregate_fields=measures,
        date_from=date_from,
        date_to=date_to,
        extra_filters=main_filters,
    )

    out: dict[tuple[str, int], ShiftSales] = {}
    for row in rows:
        date = (str(row.get(f["date"]) or ""))[:10]
        if not date:
            continue
        shift = resolve(row) or 0
        rec = out.get((date, shift))
        if rec is None:
            rec = ShiftSales(date=date, shift=shift)
            out[(date, shift)] = rec
        rec.revenue += _num(row, f["revenue"])
        rec.checks += int(_num(row, f["checks"]))
        rec.guests += int(_num(row, f["guests"]))
        rec.discount += _num(row, f["discount"])
        rec.dish_sum += _num(row, f["dish_sum"])

    _add_deleted(client, point, date_from, date_to, out, f, shift_field, resolve, dept_filter)
    return out


def _add_deleted(client, point, date_from, date_to, out, f, shift_field, resolve, dept_filter):
    """Отдельный запрос по удалённым/сторнированным чекам (ТЗ: кол-во и сумма)."""
    del_filters = dict(dept_filter)
    del_filters[f["order_deleted"]] = {
        "filterType": "IncludeValues",
        "values": [f["deleted_value"], "DELETED_WITHOUT_WRITEOFF"],
    }
    try:
        rows = client.run_olap(
            report_type="SALES",
            group_by_row_fields=[f["date"], shift_field],
            aggregate_fields=[f["checks"], f["dish_sum"]],
            date_from=date_from,
            date_to=date_to,
            extra_filters=del_filters,
        )
    except Exception as e:  # поле может отличаться на сервере — не валим основной отчёт
        logger.warning("Не удалось получить удалённые чеки (сверьте поле OrderDeleted): %s", e)
        return
    for row in rows:
        date = (str(row.get(f["date"]) or ""))[:10]
        if not date:
            continue
        shift = resolve(row) or 0
        rec = out.get((date, shift))
        if rec is None:
            rec = ShiftSales(date=date, shift=shift)
            out[(date, shift)] = rec
        rec.deleted_checks += int(_num(row, f["checks"]))
        rec.deleted_sum += _num(row, f["dish_sum"])
