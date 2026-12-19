"""
Планировщик автозаполнения отчётов (ТЗ раздел 8, этап 3).

Демон на APScheduler. Расписание — по времени точки (REPORT_TZ). Три вида задач:

  1. Выгрузка после смены — несколько раз в день (REPORT_FILL_TIMES), пишет
     факты за СЕГОДНЯ. Так таблица наполняется «по дням» в течение дня.
  2. Ночная перепроверка (REPORT_NIGHTLY_TIME) — перечитывает последние
     REPORT_NIGHTLY_DAYS_BACK дней (правки задним числом, доедание смен).
  3. Файл нового месяца создаётся автоматически: 1-го числа ночная задача
     тянет и вчера (прошлый месяц), и сегодня (новый месяц) — ensure_month_file
     сам создаёт недостающий месячный файл из шаблона.

Запуск:  python -m coffee_reports.scheduler

Переменные окружения (помимо iiko/Google/REPORTS_ROOT_FOLDER_ID/REPORT_TEMPLATE_ID):
  REPORT_TZ               Asia/Dushanbe
  REPORT_FILL_TIMES       "15:30,23:30"  — время выгрузок за сегодня (HH:MM через запятую)
  REPORT_NIGHTLY_TIME     "03:30"        — время ночной перепроверки
  REPORT_NIGHTLY_DAYS_BACK 1             — сколько дней назад перечитывать ночью
  REPORT_RUN_ON_START     0              — 1: сразу при старте прогнать перепроверку
"""

from __future__ import annotations

import logging
import os

from . import config as cfg
from . import runner

logger = logging.getLogger("coffee_reports.scheduler")


def _parse_times(env: str, default: str) -> list[tuple[int, int]]:
    out: list[tuple[int, int]] = []
    raw = os.environ.get(env, default).strip()
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            hh, mm = part.split(":")
            out.append((int(hh), int(mm)))
        except ValueError:
            logger.warning("Неверное время '%s' в %s — пропускаю", part, env)
    return out


def _run_fill_today():
    logger.info("▶ Выгрузка за сегодня")
    try:
        for r in runner.fill_today():
            logger.info("  итог: %s", r)
    except Exception:
        logger.exception("Выгрузка за сегодня завершилась с ошибкой")


def _run_nightly():
    days_back = int(os.environ.get("REPORT_NIGHTLY_DAYS_BACK", "1"))
    logger.info("▶ Ночная перепроверка за последние %s дн.", days_back)
    try:
        for r in runner.fill_recent(days_back=days_back):
            logger.info("  итог: %s", r)
    except Exception:
        logger.exception("Ночная перепроверка завершилась с ошибкой")


def build_scheduler():
    from apscheduler.schedulers.blocking import BlockingScheduler
    from apscheduler.triggers.cron import CronTrigger

    tz = runner.tzinfo() or cfg.TIMEZONE  # ZoneInfo, иначе строка (APScheduler распознает)
    sched = BlockingScheduler(timezone=tz)

    fill_times = _parse_times("REPORT_FILL_TIMES", "15:30,23:30")
    for hh, mm in fill_times:
        sched.add_job(
            _run_fill_today,
            CronTrigger(hour=hh, minute=mm, timezone=tz),
            id=f"fill_{hh:02d}{mm:02d}",
            name=f"Выгрузка за сегодня {hh:02d}:{mm:02d}",
            misfire_grace_time=3600, coalesce=True, max_instances=1,
        )

    for hh, mm in _parse_times("REPORT_NIGHTLY_TIME", "03:30"):
        sched.add_job(
            _run_nightly,
            CronTrigger(hour=hh, minute=mm, timezone=tz),
            id=f"nightly_{hh:02d}{mm:02d}",
            name=f"Ночная перепроверка {hh:02d}:{mm:02d}",
            misfire_grace_time=3600, coalesce=True, max_instances=1,
        )

    return sched


def main():
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )

    if os.environ.get("REPORT_RUN_ON_START", "0").strip() not in ("0", "", "false", "False"):
        logger.info("REPORT_RUN_ON_START — прогоняю перепроверку при старте")
        _run_nightly()

    sched = build_scheduler()
    jobs = "; ".join(f"{j.name} [{j.id}]" for j in sched.get_jobs())
    logger.info("Планировщик запущен (зона %s). Задачи: %s", cfg.TIMEZONE, jobs or "нет")
    try:
        sched.start()
    except (KeyboardInterrupt, SystemExit):
        logger.info("Остановка планировщика")


if __name__ == "__main__":
    main()
