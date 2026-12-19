"""
Оркестратор заполнения отчётов (ТЗ раздел 8, этап 3).

Связывает три готовых слоя в один проход «за период»:
  iiko (shift_sales)  →  месячный файл точки (ensure_month_file)  →  запись
  фактовых ячеек по ключу «дата+смена» (write_shift_facts).

Особенности:
  • одна сессия iiko на весь проход (меньше занимаем лицензию), гарантированный
    logout через iiko_session();
  • данные периода раскладываются по месячным файлам (период может пересекать
    границу месяца — тогда затрагиваются два файла, оба создаются при необходимости);
  • сбой одной точки не роняет остальные (ловим и логируем);
  • идемпотентно: повторный прогон того же дня просто перезапишет те же ячейки.

CLI:
  python -m coffee_reports.runner --today
  python -m coffee_reports.runner --yesterday
  python -m coffee_reports.runner --from 2026-10-01 --to 2026-10-14
  python -m coffee_reports.runner --today --point zainab
"""

from __future__ import annotations

import argparse
import datetime as _dt
import logging
from collections import defaultdict

from . import config as cfg
from . import gsheets
from .iiko_reports import iiko_session, shift_sales

logger = logging.getLogger("coffee_reports.runner")


# ─── Время точки ──────────────────────────────────────────────────────────────

def tzinfo():
    """tzinfo точки (REPORT_TZ). При отсутствии базы зон — UTC-фолбэк."""
    try:
        from zoneinfo import ZoneInfo
        return ZoneInfo(cfg.TIMEZONE)
    except Exception:  # нет tzdata / неизвестная зона
        logger.warning("Не удалось загрузить зону %s, беру локальное время", cfg.TIMEZONE)
        return None


def today() -> _dt.date:
    tz = tzinfo()
    now = _dt.datetime.now(tz) if tz else _dt.datetime.now()
    return now.date()


# ─── Заполнение одной точки ───────────────────────────────────────────────────

def fill_point(client, point: cfg.Point, date_from: str, date_to: str) -> dict:
    """
    Тянет продажи точки за [date_from; date_to], раскладывает по месяцам и пишет
    фактовые ячейки в соответствующие месячные файлы. Возвращает сводку.
    """
    sales = shift_sales(client, point, date_from, date_to)

    by_month: dict[tuple[int, int], list] = defaultdict(list)
    skipped = 0
    for (date, shift), rec in sales.items():
        if shift not in (1, 2):
            skipped += 1  # нераспознанная смена (напр. служебная касса) — не пишем
            continue
        try:
            d = _dt.date.fromisoformat(date)
        except ValueError:
            skipped += 1
            continue
        by_month[(d.year, d.month)].append(rec)

    written = 0
    not_found = 0
    for (year, month), items in sorted(by_month.items()):
        sid = gsheets.ensure_month_file(point, year, month)
        for rec in sorted(items, key=lambda r: (r.date, r.shift)):
            updated = gsheets.write_shift_facts(sid, rec)
            if updated:
                written += 1
            else:
                not_found += 1
            logger.info("[%s] %s смена %s → %s", point.key, rec.date, rec.shift,
                        ", ".join(updated) if updated else "строка не найдена")

    return {
        "point": point.key,
        "shifts": len([k for k in sales if k[1] in (1, 2)]),
        "written": written,
        "not_found": not_found,
        "skipped": skipped,
        "months": [f"{y:04d}-{m:02d}" for (y, m) in sorted(by_month)],
    }


# ─── Заполнение периода по всем точкам ────────────────────────────────────────

def fill_range(date_from: str, date_to: str,
               points: dict[str, cfg.Point] | None = None) -> list[dict]:
    """Одна сессия iiko на весь проход; на каждую точку — свой try/except."""
    points = points or cfg.load_points()
    results: list[dict] = []
    with iiko_session() as client:
        for point in points.values():
            try:
                res = fill_point(client, point, date_from, date_to)
                logger.info("Точка %s: %s", point.key, res)
                results.append(res)
            except Exception:  # noqa: BLE001 — отчёт по точке не должен ронять остальные
                logger.exception("Точка %s: ошибка заполнения", point.key)
                results.append({"point": point.key, "error": True})
    return results


def fill_day(day: _dt.date, points=None) -> list[dict]:
    iso = day.isoformat()
    return fill_range(iso, iso, points)


def fill_today(points=None) -> list[dict]:
    return fill_day(today(), points)


def fill_recent(days_back: int = 1, points=None) -> list[dict]:
    """Перепроверка: с (сегодня − days_back) по сегодня включительно."""
    end = today()
    start = end - _dt.timedelta(days=max(0, days_back))
    return fill_range(start.isoformat(), end.isoformat(), points)


# ─── CLI ──────────────────────────────────────────────────────────────────────

def main(argv=None):
    ap = argparse.ArgumentParser(
        description="Заполнить отчёты Coffee Moose данными iiko за период/день.")
    ap.add_argument("--from", dest="date_from", help="дата начала YYYY-MM-DD")
    ap.add_argument("--to", dest="date_to", help="дата конца YYYY-MM-DD (по умолч. = --from)")
    ap.add_argument("--today", action="store_true", help="за сегодня")
    ap.add_argument("--yesterday", action="store_true", help="за вчера")
    ap.add_argument("--recent", type=int, metavar="N", help="за последние N дней включая сегодня")
    ap.add_argument("--point", help="только одна точка (ключ из конфигурации)")
    ap.add_argument("-q", "--quiet", action="store_true", help="меньше логов")
    args = ap.parse_args(argv)

    logging.basicConfig(
        level=logging.WARNING if args.quiet else logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    points = cfg.load_points()
    if args.point:
        if args.point not in points:
            ap.error(f"точка '{args.point}' не найдена; есть: {', '.join(points)}")
        points = {args.point: points[args.point]}

    if args.today:
        results = fill_today(points)
    elif args.yesterday:
        results = fill_day(today() - _dt.timedelta(days=1), points)
    elif args.recent is not None:
        results = fill_recent(args.recent, points)
    elif args.date_from:
        results = fill_range(args.date_from, args.date_to or args.date_from, points)
    else:
        ap.error("укажите --today / --yesterday / --recent N / --from [--to]")
        return 2

    print("\nИтоги:")
    for r in results:
        print(" ", r)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
