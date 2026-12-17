"""
Запись отчёта по сменам в Google-таблицу (ТЗ разделы 2–3).

Модель (как в ТЗ):
  • одна Google-таблица на точку на месяц, копия мастер-шаблона;
  • бот пишет ТОЛЬКО фактовые ячейки из iiko (sheet_template.fact_cells),
    по ключу «дата + смена» — идемпотентно, без дублей;
  • план и формулы в таблице бот не трогает.

Авторизация — OAuth аккаунта сети (переиспользуем gdrive.get_drive_service:
token.json с refresh-токеном). Нужен scope .../auth/drive (его достаточно и для
Sheets API через files, и мы используем Sheets API с теми же creds).

Переменные окружения:
  REPORTS_ROOT_FOLDER_ID   — ID корневой папки «Аналитика» на Диске (обязательно)
  REPORT_TEMPLATE_ID       — ID мастер-шаблона (Google-таблица) в «Аналитика/_Шаблон»
                             (создаётся один раз, см. setup_template.py)
"""

from __future__ import annotations

import datetime as _dt
import logging
import os

from google.oauth2.credentials import Credentials
from google.auth.transport.requests import Request
from googleapiclient.discovery import build

import gdrive  # переиспользуем OAuth и get_or_create_folder
from . import config as cfg
from . import sheet_template as tmpl
from .iiko_reports import ShiftSales

logger = logging.getLogger("coffee_reports.gsheets")

SCOPES = ["https://www.googleapis.com/auth/drive"]
_EPOCH = _dt.date(1899, 12, 30)  # нулевая дата сериалов Google Sheets

_sheets_cache = None


def _drive():
    return gdrive.get_drive_service()


def _sheets():
    global _sheets_cache
    token_file = gdrive.TOKEN_FILE
    creds = Credentials.from_authorized_user_file(token_file, SCOPES)
    if creds.expired and creds.refresh_token:
        creds.refresh(Request())
        with open(token_file, "w") as fh:
            fh.write(creds.to_json())
        _sheets_cache = None
    if _sheets_cache is None:
        _sheets_cache = build("sheets", "v4", credentials=creds, cache_discovery=False)
    return _sheets_cache


# ─── Дата ↔ сериал ────────────────────────────────────────────────────────────

def _to_serial(d: _dt.date) -> int:
    return (d - _EPOCH).days


def _from_serial(n) -> _dt.date | None:
    try:
        return _EPOCH + _dt.timedelta(days=int(n))
    except (TypeError, ValueError):
        return None


# ─── Поиск строки по дате+смене ───────────────────────────────────────────────

def _locate_rows(spreadsheet_id: str, layout: tmpl.SheetLayout,
                 max_rows: int = 80) -> dict[tuple[str, int], int]:
    """
    Возвращает {(date_iso, shift): row_number} для листа.
    Дата в столбце B объединена на 2 строки (значение только в строке смены 1),
    поэтому «протягиваем» текущую дату вниз.
    """
    rng = f"{layout.name}!{layout.date_col}{layout.first_data_row}:{layout.shift_col}{layout.first_data_row + max_rows}"
    resp = _sheets().spreadsheets().values().get(
        spreadsheetId=spreadsheet_id, range=rng,
        valueRenderOption="UNFORMATTED_VALUE", dateTimeRenderOption="SERIAL_NUMBER",
    ).execute()
    values = resp.get("values", [])
    out: dict[tuple[str, int], int] = {}
    cur_date = None
    for i, row in enumerate(values):
        r = layout.first_data_row + i
        bval = row[0] if len(row) >= 1 else None
        cval = row[1] if len(row) >= 2 else None
        d = _from_serial(bval) if bval not in (None, "") else None
        if d:
            cur_date = d.isoformat()
        try:
            shift = int(float(cval))
        except (TypeError, ValueError):
            continue  # «Итого:» и пустые
        if cur_date and shift in (1, 2):
            out[(cur_date, shift)] = r
    return out


# ─── Запись фактов за смену ───────────────────────────────────────────────────

def write_shift_facts(spreadsheet_id: str, sales: ShiftSales) -> list[str]:
    """
    Пишет фактовые ячейки iiko за одну смену во все листы (идемпотентно).
    Возвращает список обновлённых диапазонов (для журнала). Если строка смены
    не найдена на листе — пропускает его с предупреждением.
    """
    data = []
    updated = []
    for layout in tmpl.SHEETS:
        if not layout.fact_cells:
            continue
        rows = _locate_rows(spreadsheet_id, layout)
        row = rows.get((sales.date, sales.shift))
        if not row:
            logger.warning("Лист %s: не найдена строка для %s смена %s",
                           layout.name, sales.date, sales.shift)
            continue
        for col, attr in layout.fact_cells.items():
            val = getattr(sales, attr, None)
            if val is None:
                continue
            rng = f"{layout.name}!{col}{row}"
            data.append({"range": rng, "values": [[val]]})
            updated.append(rng)
    if data:
        _sheets().spreadsheets().values().batchUpdate(
            spreadsheetId=spreadsheet_id,
            body={"valueInputOption": "USER_ENTERED", "data": data},
        ).execute()
    return updated


# ─── Папки и месячный файл ────────────────────────────────────────────────────

def _folder(name: str, parent_id: str) -> str:
    return gdrive.get_or_create_folder(name, parent_id)


def _find_in_folder(name: str, parent_id: str, mime: str | None = None) -> str | None:
    q = f"name = '{name}' and '{parent_id}' in parents and trashed = false"
    if mime:
        q += f" and mimeType = '{mime}'"
    resp = _drive().files().list(q=q, fields="files(id)", pageSize=1).execute()
    files = resp.get("files", [])
    return files[0]["id"] if files else None


def month_file_name(point: cfg.Point, year: int, month: int) -> str:
    return f"Отчёт по сменам — {point.title} — {year:04d}-{month:02d}"


def ensure_month_file(point: cfg.Point, year: int, month: int) -> str:
    """
    Находит или создаёт месячную Google-таблицу точки (копией мастер-шаблона),
    проставляет даты месяца и очищает фактовые ячейки. Возвращает spreadsheetId.
    Структура папок: <Аналитика>/<точка>/<год>/<файл месяца>.
    """
    root = os.environ.get("REPORTS_ROOT_FOLDER_ID", "").strip()
    template_id = os.environ.get("REPORT_TEMPLATE_ID", "").strip()
    if not root:
        raise RuntimeError("Не задан REPORTS_ROOT_FOLDER_ID")
    if not template_id:
        raise RuntimeError("Не задан REPORT_TEMPLATE_ID (создайте шаблон: python -m coffee_reports.setup_template)")

    point_folder = _folder(point.drive_folder_name or point.title, root)
    year_folder = _folder(str(year), point_folder)

    name = month_file_name(point, year, month)
    existing = _find_in_folder(name, year_folder, "application/vnd.google-apps.spreadsheet")
    if existing:
        return existing

    # Копия шаблона в папку года
    copied = _drive().files().copy(
        fileId=template_id,
        body={"name": name, "parents": [year_folder]},
        fields="id",
    ).execute()
    sid = copied["id"]
    _prepare_month(sid, year, month)
    logger.info("Создан месячный файл %s (%s)", name, sid)
    return sid


def _prepare_month(spreadsheet_id: str, year: int, month: int):
    """Проставить даты месяца в столбец B и очистить старые фактовые ячейки."""
    import calendar
    days = calendar.monthrange(year, month)[1]

    for layout in tmpl.SHEETS:
        # 1) даты: верхняя строка каждого дня (смена 1)
        date_data = []
        for day in range(1, days + 1):
            top = tmpl.expected_row(layout, day, 1)
            d = _dt.date(year, month, day)
            date_data.append({"range": f"{layout.name}!{layout.date_col}{top}",
                              "values": [[d.isoformat()]]})
        if date_data:
            _sheets().spreadsheets().values().batchUpdate(
                spreadsheetId=spreadsheet_id,
                body={"valueInputOption": "USER_ENTERED", "data": date_data},
            ).execute()
        # 2) очистить фактовые ячейки во всём блоке данных (на 31 день)
        if layout.fact_cells:
            last = tmpl.expected_row(layout, 31, 2)
            ranges = [f"{layout.name}!{col}{layout.first_data_row}:{col}{last}"
                      for col in layout.fact_cells]
            _sheets().spreadsheets().values().batchClear(
                spreadsheetId=spreadsheet_id, body={"ranges": ranges},
            ).execute()


def spreadsheet_url(spreadsheet_id: str) -> str:
    return f"https://docs.google.com/spreadsheets/d/{spreadsheet_id}/edit"
