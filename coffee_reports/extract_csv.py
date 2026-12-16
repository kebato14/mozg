"""
Выгрузка показателей iiko по сменам в CSV — для сверки с iikoOffice
(ТЗ этап 1, критерий приёмки №1: выручка/чеки/скидки/удалённые за 1–14.10.2026
должны совпасть с отчётами iiko до единицы и до чека).

Запуск на сервере с доступом к iiko:
    python -m coffee_reports.extract_csv --point 92mkr --from 2026-10-01 --to 2026-10-14
    python -m coffee_reports.extract_csv --point 92mkr --from 01.10.2026 --to 14.10.2026 --out /tmp/oct.csv

Без --out печатает в stdout.
"""

from __future__ import annotations

import argparse
import csv
import sys
from datetime import date, timedelta

from . import config as cfg
from .iiko_reports import iiko_session, shift_sales
from .report import build_shift_report


def _parse_date(s: str) -> str:
    s = s.strip()
    for fmt in ("%Y-%m-%d", "%d.%m.%Y", "%d.%m"):
        try:
            from datetime import datetime
            d = datetime.strptime(s, fmt)
            if fmt == "%d.%m":
                d = d.replace(year=date.today().year)
            return d.strftime("%Y-%m-%d")
        except ValueError:
            continue
    raise SystemExit(f"Не разобрал дату: {s!r} (используйте ГГГГ-ММ-ДД или ДД.ММ.ГГГГ)")


def _daterange(d_from: str, d_to: str):
    a = date.fromisoformat(d_from)
    b = date.fromisoformat(d_to)
    while a <= b:
        yield a.isoformat()
        a += timedelta(days=1)


HEADER = [
    "point", "date", "shift", "no_sales",
    "revenue_fact", "revenue_plan", "revenue_pct",
    "checks_fact", "checks_plan", "checks_pct",
    "avg_check_fact", "avg_check_plan", "avg_check_pct",
    "discount_sum", "discount_pct",
    "deleted_checks", "deleted_sum", "deleted_pct",
    "guests",
]


def _fmt(v):
    if v is None:
        return ""
    if isinstance(v, float):
        return f"{v:.4f}".rstrip("0").rstrip(".")
    return str(v)


def main(argv=None):
    ap = argparse.ArgumentParser(description="Выгрузка iiko по сменам в CSV")
    ap.add_argument("--point", required=True, help="ключ точки (см. config.POINTS)")
    ap.add_argument("--from", dest="d_from", required=True)
    ap.add_argument("--to", dest="d_to", required=True)
    ap.add_argument("--out", default="", help="файл CSV (по умолчанию stdout)")
    args = ap.parse_args(argv)

    points = cfg.load_points()
    if args.point not in points:
        raise SystemExit(f"Точка {args.point!r} не найдена. Доступные: {', '.join(points)}")
    point = points[args.point]

    d_from = _parse_date(args.d_from)
    d_to = _parse_date(args.d_to)

    with iiko_session() as client:
        sales = shift_sales(client, point, d_from, d_to)

    # соберём строки по всем дням × смены 1,2 (+ «прочее»=0, если встретилось)
    shifts_seen = sorted({sh for (_, sh) in sales} | {1, 2})
    rows = []
    for day in _daterange(d_from, d_to):
        for sh in shifts_seen:
            s = sales.get((day, sh))
            if sh == 0 and s is None:
                continue  # «прочее» показываем только если есть данные
            rep = build_shift_report(point, s, sh, day)
            rows.append([
                rep.point, rep.date, rep.shift, int(rep.no_sales),
                _fmt(rep.revenue_fact), _fmt(rep.revenue_plan), _fmt(rep.revenue_pct),
                _fmt(rep.checks_fact), _fmt(rep.checks_plan), _fmt(rep.checks_pct),
                _fmt(rep.avg_check_fact), _fmt(rep.avg_check_plan), _fmt(rep.avg_check_pct),
                _fmt(rep.discount_sum), _fmt(rep.discount_pct),
                _fmt(rep.deleted_checks), _fmt(rep.deleted_sum), _fmt(rep.deleted_pct),
                _fmt(rep.guests),
            ])

    if args.out:
        with open(args.out, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            w.writerow(HEADER)
            w.writerows(rows)
        print(f"Готово: {len(rows)} строк → {args.out}", file=sys.stderr)
    else:
        w = csv.writer(sys.stdout)
        w.writerow(HEADER)
        w.writerows(rows)


if __name__ == "__main__":
    main()
