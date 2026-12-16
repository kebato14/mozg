"""
Клиент iikoRMS/iikoOffice Server API (resto/api).

Цены закупки берутся напрямую из позиций приходных накладных
(documents/export/incomingInvoice) — это фактическая цена за единицу,
указанная в накладной, без единичного шума OLAP-подхода (Сумма/Количество).
Имена товаров резолвятся через справочник /resto/api/products.
"""

import hashlib
import json
import logging
import time
import xml.etree.ElementTree as ET
from datetime import date as _date, timedelta as _timedelta

import requests

logger = logging.getLogger(__name__)

# Кэш справочника товаров (GUID → имя): большой, тянем не чаще раза в 6 часов.
_PRODUCTS_TTL = 6 * 3600
_products_cache = {"ts": 0.0, "names": {}}


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]  # отбрасываем namespace, если есть


def _ctext(elem, *names):
    for child in elem:
        if _local(child.tag) in names and child.text:
            return child.text.strip()
    return None


class IikoClient:
    def __init__(self, server_url: str, login: str, password: str):
        self.server_url = server_url.rstrip("/")
        self.login = login
        self.password = password
        self._token = None

    def authenticate(self) -> str:
        password_sha1 = hashlib.sha1(self.password.encode("utf-8")).hexdigest()
        resp = requests.get(
            f"{self.server_url}/resto/api/auth",
            params={"login": self.login, "pass": password_sha1},
            timeout=30,
        )
        resp.raise_for_status()
        self._token = resp.text.strip()
        return self._token

    def logout(self):
        if not self._token:
            return
        try:
            requests.get(
                f"{self.server_url}/resto/api/logout",
                params={"key": self._token},
                timeout=10,
            )
        except requests.RequestException:
            logger.warning("Не удалось выполнить logout из iiko")
        self._token = None

    def _get(self, path: str, params: dict) -> str:
        resp = requests.get(f"{self.server_url}/resto/api/{path}", params=params, timeout=60)
        resp.raise_for_status()
        return resp.text

    def _load_products(self, needed_ids: set) -> dict:
        cache = _products_cache
        fresh = (time.time() - cache["ts"]) < _PRODUCTS_TTL
        if fresh and needed_ids <= set(cache["names"]):
            return cache["names"]
        try:
            root = ET.fromstring(self._get("products", {"key": self._token, "includeDeleted": "false"}))
        except Exception as e:
            logger.warning(f"Не удалось загрузить справочник товаров iiko: {e}")
            return cache["names"]
        names = {}
        for prod in root:
            pid = _ctext(prod, "id")
            name = _ctext(prod, "name")
            if pid and name:
                names[pid] = name
        cache["names"] = names
        cache["ts"] = time.time()
        return names

    def get_incoming_prices(self, date_from: str, date_to: str) -> list[dict]:
        """
        Возвращает фактическую цену закупки по каждому товару за период —
        из последней по дате накладной, где товар встречается.
        date_from/date_to — строки "YYYY-MM-DD" (включительно).
        Каждый элемент: {"product": str, "date": str, "price": float, "code": str}

        Цена = Σsum / Σamount по товару за период (взвешенная себестоимость
        в базовой единице товара). Поле price из накладной ненадёжно — его
        заводят то за штуку, то за упаковку; а amount всегда в базовой единице,
        поэтому sum/amount даёт сопоставимую цену без единичного шума.
        """
        if not self._token:
            self.authenticate()

        xml_text = self._get(
            "documents/export/incomingInvoice",
            {"from": date_from, "to": date_to, "key": self._token},
        )
        root = ET.fromstring(xml_text)

        # product_id → [Σsum, Σamount, последняя дата, код]
        agg = {}
        for doc in root.iter():
            if _local(doc.tag) != "document":
                continue
            date = _ctext(doc, "dateIncoming") or ""
            for items in doc:
                if _local(items.tag) != "items":
                    continue
                for item in items:
                    pid = _ctext(item, "product")
                    s_raw = _ctext(item, "sum")
                    a_raw = _ctext(item, "amount")
                    if not pid or s_raw is None or a_raw is None:
                        continue
                    try:
                        s = float(s_raw)
                        a = float(a_raw)
                    except ValueError:
                        continue
                    if a <= 0:
                        continue
                    rec = agg.get(pid)
                    if rec is None:
                        agg[pid] = [s, a, date, _ctext(item, "code", "productArticle") or ""]
                    else:
                        rec[0] += s
                        rec[1] += a
                        if date > rec[2]:
                            rec[2] = date

        names = self._load_products(set(agg)) if agg else {}
        rows = []
        for pid, (tot_sum, tot_amount, date, code) in agg.items():
            rows.append({
                "product": names.get(pid) or code or pid,
                "date": date,
                "price": round(tot_sum / tot_amount, 4),
                "code": code,
            })
        return rows

    def incoming_prices_by_store(self, date_from: str, date_to: str, store_ids=None) -> list[dict]:
        """
        Входные (приходные) цены оприходованных товаров с разбивкой по складам.
        store_ids — множество GUID складов-получателей (None = все).
        Цена = Σsum / Σamount по (склад, товар) за период (базовая единица).
        Каждый элемент: {"store_id","product","code","price","amount","date"}.
        """
        if not self._token:
            self.authenticate()

        xml_text = self._get(
            "documents/export/incomingInvoice",
            {"from": date_from, "to": date_to, "key": self._token},
        )
        root = ET.fromstring(xml_text)

        # (store_id, product_id) → [Σsum, Σamount, послед.дата, код]
        agg = {}
        for doc in root.iter():
            if _local(doc.tag) != "document":
                continue
            store = _ctext(doc, "defaultStore") or ""
            if store_ids is not None and store not in store_ids:
                continue
            date = (_ctext(doc, "dateIncoming") or "")[:10]
            for items in doc:
                if _local(items.tag) != "items":
                    continue
                for item in items:
                    pid = _ctext(item, "product")
                    s_raw = _ctext(item, "sum")
                    a_raw = _ctext(item, "amount")
                    if not pid or s_raw is None or a_raw is None:
                        continue
                    try:
                        s = float(s_raw)
                        a = float(a_raw)
                    except ValueError:
                        continue
                    if a <= 0:
                        continue
                    key = (store, pid)
                    rec = agg.get(key)
                    if rec is None:
                        agg[key] = [s, a, date, _ctext(item, "code", "productArticle") or ""]
                    else:
                        rec[0] += s
                        rec[1] += a
                        if date > rec[2]:
                            rec[2] = date

        names = self._load_products({pid for _, pid in agg}) if agg else {}
        rows = []
        for (store, pid), (tot_sum, tot_amount, date, code) in agg.items():
            rows.append({
                "store_id": store,
                "product": names.get(pid) or code or pid,
                "code": code,
                "price": round(tot_sum / tot_amount, 2),
                "amount": round(tot_amount, 3),
                "date": date,
            })
        return rows

    # ─── Справочник номенклатуры ─────────────────────────────────────────────

    def search_products(self, query: str, limit: int = 50) -> list[dict]:
        """
        Поиск товаров по подстроке имени или кода/артикула.
        Пустой query -> первые `limit` позиций.
        Каждый элемент: {"id","name","num","code"}.
        """
        if not self._token:
            self.authenticate()
        root = ET.fromstring(self._get("products", {"key": self._token, "includeDeleted": "false"}))
        q = (query or "").lower().strip()
        out = []
        for prod in root:
            name = _ctext(prod, "name") or ""
            num = _ctext(prod, "num") or ""
            code = _ctext(prod, "code") or ""
            if not q or q in name.lower() or q in num.lower() or q in code.lower():
                out.append({
                    "id": _ctext(prod, "id"),
                    "name": name,
                    "num": num,
                    "code": code,
                })
                if len(out) >= limit:
                    break
        return out

    # ─── Произвольный OLAP-отчёт (без сохранённого пресета) ───────────────────

    def run_olap(
        self,
        report_type: str,
        group_by_row_fields: list[str],
        aggregate_fields: list[str],
        date_from: str,
        date_to: str,
        group_by_col_fields: list[str] | None = None,
        extra_filters: dict | None = None,
        date_field: str | None = None,
    ) -> list[dict]:
        """
        Выполняет OLAP-отчёт v2 с заданной структурой за период (включительно).
        report_type: "SALES" | "TRANSACTIONS" | "DELIVERIES" ...
        date_field: поле-фильтр по дате. По умолчанию:
            SALES -> "OpenDate.Typed", иначе -> "DateTime.OperDayFilter".
        date_from / date_to: "YYYY-MM-DD".
        Возвращает список строк (как присылает iiko в поле "data").
        """
        if not self._token:
            self.authenticate()
        if date_field is None:
            date_field = "OpenDate.Typed" if report_type.upper() == "SALES" else "DateTime.OperDayFilter"
        hi = (_date.fromisoformat(date_to) + _timedelta(days=1)).isoformat()
        filters = {
            date_field: {
                "filterType": "DateRange",
                "from": f"{date_from}T00:00:00.000",
                "to": f"{hi}T00:00:00.000",
                "includeLow": True,
                "includeHigh": False,
                "periodType": "CUSTOM",
            }
        }
        if extra_filters:
            filters.update(extra_filters)
        body = {
            "reportType": report_type,
            "buildSummary": False,
            "groupByRowFields": group_by_row_fields,
            "groupByColFields": group_by_col_fields or [],
            "aggregateFields": aggregate_fields,
            "filters": filters,
        }
        resp = requests.post(
            f"{self.server_url}/resto/api/v2/reports/olap",
            params={"key": self._token},
            json=body,
            timeout=120,
        )
        resp.raise_for_status()
        return resp.json().get("data", [])

    def olap_columns(self, report_type: str = "SALES") -> dict:
        """
        Список доступных полей OLAP-отчёта данного типа
        (GET /v2/reports/olap/columns?reportType=...). Нужен, чтобы сверить
        точные имена полей (помеченные в ТЗ «проверить») на сервере сети.
        Возвращает словарь, как присылает iiko: {fieldId: {...}}.
        """
        if not self._token:
            self.authenticate()
        return json.loads(self._get("v2/reports/olap/columns", {"key": self._token, "reportType": report_type}))

    def list_presets(self) -> list[dict]:
        """Список сохранённых OLAP-отчётов: [{"name","reportType"}]."""
        if not self._token:
            self.authenticate()
        presets = json.loads(self._get("v2/reports/olap/presets", {"key": self._token}))
        return [{"name": p.get("name"), "reportType": p.get("reportType")} for p in presets]

    # ─── Сохранённые «Настраиваемые отчёты» (OLAP-пресеты) ───────────────────

    def get_preset(self, name: str):
        """Возвращает конфиг сохранённого OLAP-отчёта по его названию (или None)."""
        if not self._token:
            self.authenticate()
        presets = json.loads(self._get("v2/reports/olap/presets", {"key": self._token}))
        for p in presets:
            if p.get("name") == name:
                return p
        return None

    def run_olap_preset(self, name: str, date_from: str, date_to: str) -> list[dict]:
        """
        Выполняет сохранённый OLAP-отчёт за период и возвращает строки данных.
        Фильтры (склады, товары и т.д.) берутся из самого отчёта; подменяется
        только период (операционный день), date_from/date_to — "YYYY-MM-DD" вкл.
        """
        preset = self.get_preset(name)
        if not preset:
            raise RuntimeError(f"Настраиваемый отчёт '{name}' не найден в iiko")

        filters = dict(preset.get("filters") or {})
        hi = (_date.fromisoformat(date_to) + _timedelta(days=1)).isoformat()
        filters["DateTime.OperDayFilter"] = {
            "filterType": "DateRange",
            "from": f"{date_from}T00:00:00",
            "to": f"{hi}T00:00:00",
            "includeLow": True,
            "includeHigh": False,
            "periodType": "CUSTOM",
        }
        body = {
            "reportType": preset["reportType"],
            "buildSummary": False,
            "groupByRowFields": preset["groupByRowFields"],
            "groupByColFields": preset.get("groupByColFields", []),
            "aggregateFields": preset["aggregateFields"],
            "filters": filters,
        }
        resp = requests.post(
            f"{self.server_url}/resto/api/v2/reports/olap",
            params={"key": self._token},
            json=body,
            timeout=120,
        )
        resp.raise_for_status()
        return resp.json().get("data", [])
