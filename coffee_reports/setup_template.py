"""
Однократная подготовка мастер-шаблона месячного отчёта (ТЗ раздел 3).

Загружает локальный .xlsx в папку «Аналитика/_Шаблон» на Google Диске
с конвертацией в нативную Google-таблицу (чтобы формулы считались вживую),
и печатает её ID — его нужно прописать в REPORT_TEMPLATE_ID.

Запуск (где есть token.json и доступ к Диску):
    python -m coffee_reports.setup_template --xlsx "/путь/Зайнаб_Молл.xlsx"
    python -m coffee_reports.setup_template --xlsx report.xlsx --name "Шаблон отчёта по сменам"
"""

from __future__ import annotations

import argparse
import os

from googleapiclient.http import MediaFileUpload

import gdrive
from . import gsheets


def main(argv=None):
    ap = argparse.ArgumentParser(description="Загрузить xlsx как мастер-шаблон Google-таблицы")
    ap.add_argument("--xlsx", required=True, help="путь к .xlsx шаблону")
    ap.add_argument("--name", default="Шаблон отчёта по сменам", help="имя шаблона на Диске")
    args = ap.parse_args(argv)

    root = os.environ.get("REPORTS_ROOT_FOLDER_ID", "").strip()
    if not root:
        raise SystemExit("Не задан REPORTS_ROOT_FOLDER_ID (ID корневой папки «Аналитика»)")
    if not os.path.exists(args.xlsx):
        raise SystemExit(f"Файл не найден: {args.xlsx}")

    drive = gdrive.get_drive_service()
    tpl_folder = gdrive.get_or_create_folder("_Шаблон", root)

    media = MediaFileUpload(
        args.xlsx,
        mimetype="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        resumable=True,
    )
    created = drive.files().create(
        body={
            "name": args.name,
            "parents": [tpl_folder],
            # конвертация загруженного xlsx в нативную Google-таблицу
            "mimeType": "application/vnd.google-apps.spreadsheet",
        },
        media_body=media,
        fields="id",
    ).execute()
    sid = created["id"]
    print("Шаблон создан.")
    print("REPORT_TEMPLATE_ID =", sid)
    print("URL:", gsheets.spreadsheet_url(sid))


if __name__ == "__main__":
    main()
