"""
Разметка месячной Google-таблицы отчёта по сменам (ТЗ раздел 5).

Основано на реальном файле точки «Moose Зайнаб Молл» (октябрь 2026):
три листа, 2 строки (смены) на день, заголовки сверху, итог внизу.

ВАЖНО: бот пишет ТОЛЬКО «фактовые» ячейки из iiko (fact_cells). План (D/G/J),
формулы (F/H/I/L/N/P/R) и подписи (B/C) заполняет управляющий / формулы таблицы —
их бот НЕ трогает. Строку находим по дате (столбец B) и смене (столбец C),
а не по жёсткому смещению, чтобы разметка могла меняться.

fact_cells: {буква столбца: имя поля ShiftSales, которое туда писать}.
  revenue        — выручка со скидкой (DishDiscountSumInt)
  guests         — гостепоток (GuestNum)   ← в этой точке столбец «Гостепоток»
  checks         — кол-во чеков (OrdersCount)
  discount       — сумма скидок
  deleted_checks — удалённые/изменённые чеки (кол-во)
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class SheetLayout:
    name: str
    date_col: str = "B"
    shift_col: str = "C"
    first_data_row: int = 4       # первая строка данных (смена 1 первого дня)
    rows_per_day: int = 2         # 2 смены в день
    fact_cells: dict[str, str] = field(default_factory=dict)


# Разметка по реальному файлу «Зайнаб Молл». Фактовые ячейки — только то, что
# на этом этапе достоверно берётся из iiko (деньги, чеки/гости, скидки, удаления).
# Кухня/бар SLA, стоп-лист, скорость, сотрудники, отзывы — ручной ввод/доп.источники
# (открытые вопросы ТЗ №5–10), добавим на этапе 5.

FINANCE = SheetLayout(
    name="Финансовая",
    first_data_row=4,
    fact_cells={
        "E": "revenue",         # Выручка, факт
        "K": "guests",          # Гостепоток, факт (столбец «Гостепоток»)
        "O": "discount",        # Скидки, сумма
        "Q": "deleted_checks",  # Удалённые/изменённые чеки, кол-во
    },
)

OPERATIONS = SheetLayout(
    name="Операционная",
    first_data_row=5,
    fact_cells={
        "D": "guests",          # «Кол чеков / Кол гостей» — здесь гостепоток
    },
)

QUALITY = SheetLayout(
    name="Качественная",
    first_data_row=4,
    fact_cells={},              # отзывы и тексты — ручной ввод (этап 5)
)

SHEETS = [FINANCE, OPERATIONS, QUALITY]


def expected_row(layout: SheetLayout, day_of_month: int, shift: int) -> int:
    """
    Ожидаемый номер строки для дня месяца (1..31) и смены (1/2) —
    используется как подсказка/запасной вариант, если поиск по B/C не нашёл.
    """
    return layout.first_data_row + (day_of_month - 1) * layout.rows_per_day + (shift - 1)
