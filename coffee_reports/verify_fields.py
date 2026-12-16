"""
Сверка имён полей iiko OLAP с реальным сервером сети (ТЗ, пометки «проверить»).

Запуск на сервере, где доступен iiko:
    python -m coffee_reports.verify_fields

Печатает: какие из используемых нами полей есть на сервере, а каких нет
(их имена нужно поправить в coffee_reports/config.py или через OLAP_FIELDS_JSON).
"""

from __future__ import annotations

from . import config as cfg
from .iiko_reports import iiko_session


def main():
    f = cfg.olap_fields()
    used = {
        "date": f["date"], "department": f["department"],
        "session_num": f["session_num"], "close_hour": f["close_hour"],
        "revenue": f["revenue"], "checks": f["checks"], "guests": f["guests"],
        "discount": f["discount"], "dish_sum": f["dish_sum"],
        "order_deleted": f["order_deleted"], "storned": f["storned"],
    }
    with iiko_session() as client:
        cols = client.olap_columns("SALES")

    available = set(cols.keys()) if isinstance(cols, dict) else set()
    print(f"Доступно полей в OLAP SALES: {len(available)}\n")
    print("Наши поля -> есть ли на сервере:")
    missing = []
    for role, fid in used.items():
        ok = fid in available
        mark = "OK " if ok else "НЕТ"
        print(f"  [{mark}] {role:14s} = {fid}")
        if not ok:
            missing.append((role, fid))

    if missing:
        print("\nНужно поправить (поле не найдено на сервере):")
        for role, fid in missing:
            # подсказка: поля, похожие по подстроке
            hint = [c for c in available if role.split("_")[0].lower() in c.lower()][:8]
            print(f"  {role}: сейчас '{fid}'. Похожие на сервере: {hint}")
        print("\nИсправьте имена в coffee_reports/config.py (_DEFAULT_OLAP_FIELDS) "
              "или задайте переменную OLAP_FIELDS_JSON.")
    else:
        print("\nВсе используемые поля найдены на сервере.")


if __name__ == "__main__":
    main()
