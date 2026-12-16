"""
Расчёт строки отчёта по смене (ТЗ раздел 5).

Собирает показатели iiko (ShiftSales) + план + ручной ввод в одну строку смены.
Проценты и производные считаются здесь так же, как должны считаться в таблице,
с учётом исправлений формул из ТЗ:
  • средний чек факт = выручка / чеки (а не битая ссылка);
  • удалённые % = удалённые чеки / факт чеков (всегда от факта);
  • деление на ноль -> None (в таблице обернётся в IFERROR → пусто).

Ручной ввод и операционные метрики (кухня/бар SLA, стоп-лист, скорость, отзывы)
на этапе 1 не из iiko — поля остаются None, пока не подключён бот/источники.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

from . import config as cfg
from .iiko_reports import ShiftSales


def _pct(n: Optional[float], d: Optional[float]) -> Optional[float]:
    if not d:
        return None
    return n / d


@dataclass
class ManualInput:
    """Ответы управляющего (этап 5). На этапе 1 обычно пусто."""
    speed_over_sla: Optional[int] = None      # случаев скорости сверх нормы
    staff: Optional[int] = None               # сотрудников на смене
    reviews_total: Optional[int] = None
    reviews_positive: Optional[int] = None
    service_drop_reason: Optional[str] = None
    fix_tomorrow: Optional[str] = None
    # Операционные, только если нет данных iiko:
    kitchen_over_sla: Optional[int] = None
    bar_over_sla: Optional[int] = None
    stop_positions: Optional[int] = None
    stop_hours: Optional[float] = None


@dataclass
class ShiftReport:
    """Готовая строка отчёта по смене (значения для записи в таблицу)."""
    point: str
    date: str
    shift: int

    # Финансовая
    revenue_plan: float = 0.0
    revenue_fact: float = 0.0
    avg_check_plan: float = 0.0
    avg_check_fact: Optional[float] = None
    checks_plan: int = 0
    checks_fact: int = 0
    discount_sum: float = 0.0
    deleted_checks: int = 0
    deleted_sum: float = 0.0

    # Операционная
    guests: int = 0
    kitchen_over_sla: Optional[int] = None
    bar_over_sla: Optional[int] = None
    stop_positions: Optional[int] = None
    stop_hours: Optional[float] = None
    speed_over_sla: Optional[int] = None
    staff: Optional[int] = None

    # Качественная
    reviews_total: Optional[int] = None
    reviews_positive: Optional[int] = None
    service_drop_reason: Optional[str] = None
    fix_tomorrow: Optional[str] = None

    no_sales: bool = False  # смена без продаж (точка закрыта) — ТЗ 7

    # ── проценты (расчётные) ──
    @property
    def revenue_pct(self):      return _pct(self.revenue_fact, self.revenue_plan)
    @property
    def avg_check_pct(self):    return _pct(self.avg_check_fact, self.avg_check_plan)
    @property
    def checks_pct(self):       return _pct(self.checks_fact, self.checks_plan)
    @property
    def discount_pct(self):
        # доля от выручки до скидки = скидки / (выручка + скидки)
        base = self.revenue_fact + self.discount_sum
        return _pct(self.discount_sum, base)
    @property
    def deleted_pct(self):      return _pct(self.deleted_checks, self.checks_fact)
    @property
    def reviews_pct(self):      return _pct(self.reviews_positive, self.reviews_total)


def build_shift_report(point: cfg.Point, sales: Optional[ShiftSales],
                       shift: int, date: str,
                       manual: Optional[ManualInput] = None) -> ShiftReport:
    """Собрать строку отчёта из продаж iiko + план + (опц.) ручного ввода."""
    plan = point.plan
    manual = manual or ManualInput()
    r = ShiftReport(point=point.title, date=date, shift=shift)

    # План
    r.revenue_plan = plan.revenue
    r.avg_check_plan = plan.avg_check
    r.checks_plan = plan.checks

    if sales is None or (sales.revenue == 0 and sales.checks == 0):
        r.no_sales = True
    else:
        r.revenue_fact = round(sales.revenue, 2)
        r.checks_fact = sales.checks
        r.guests = sales.guests
        r.discount_sum = round(sales.discount, 2)
        r.deleted_checks = sales.deleted_checks
        r.deleted_sum = round(sales.deleted_sum, 2)
        r.avg_check_fact = round(sales.revenue / sales.checks, 2) if sales.checks else None

    # Ручной ввод / операционные
    r.staff = manual.staff
    r.speed_over_sla = manual.speed_over_sla
    r.kitchen_over_sla = manual.kitchen_over_sla
    r.bar_over_sla = manual.bar_over_sla
    r.stop_positions = manual.stop_positions
    r.stop_hours = manual.stop_hours
    r.reviews_total = manual.reviews_total
    r.reviews_positive = manual.reviews_positive
    r.service_drop_reason = manual.service_drop_reason
    r.fix_tomorrow = manual.fix_tomorrow
    return r
