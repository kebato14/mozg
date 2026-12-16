"""
MCP-сервер для iiko (iikoOffice Server API) — «iiko УЦЦП».

Подключается к Claude как удалённый коннектор (Streamable HTTP) и даёт
возможность доставать данные из iiko прямо в чате: продажи, закупочные цены,
номенклатуру и сохранённые OLAP-отчёты.

Работает ТОЛЬКО на чтение.

Запуск:
    uvicorn iiko_mcp:app --host 0.0.0.0 --port 9000
или:
    python iiko_mcp.py

Переменные окружения:
    IIKO_SERVER_URL   — напр. https://hd-moose-co.iiko.it:443   (обязательно)
    IIKO_LOGIN        — логин пользователя API                  (обязательно)
    IIKO_PASSWORD     — пароль пользователя API                 (обязательно)
    MCP_AUTH_TOKEN    — секрет для защиты сервера (рекомендуется).
                        Если задан, доступ к /mcp требует этот токен
                        (заголовок Authorization: Bearer <token>,
                         заголовок X-API-Key: <token> или ?token=<token>).
    MCP_PORT          — порт (по умолчанию 9000).
"""

import json
import logging
import os

import requests
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import JSONResponse, PlainTextResponse

from mcp.server.fastmcp import FastMCP
from iiko_client import IikoClient

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("iiko_mcp")

AUTH_TOKEN = os.environ.get("MCP_AUTH_TOKEN", "").strip()
PORT = int(os.environ.get("MCP_PORT", "9000"))

# ─── Клиент iiko (ленивая инициализация, авто-переавторизация) ───────────────

_client: IikoClient | None = None


def _get_client() -> IikoClient:
    global _client
    if _client is None:
        url = os.environ.get("IIKO_SERVER_URL", "").strip()
        login = os.environ.get("IIKO_LOGIN", "").strip()
        password = os.environ.get("IIKO_PASSWORD", "").strip()
        if not (url and login and password):
            raise RuntimeError(
                "Не заданы IIKO_SERVER_URL / IIKO_LOGIN / IIKO_PASSWORD в окружении."
            )
        _client = IikoClient(url, login, password)
    return _client


def _call(fn):
    """Выполнить операцию, при 401 (протух токен) — переавторизоваться и повторить."""
    c = _get_client()
    try:
        return fn(c)
    except requests.HTTPError as e:
        if e.response is not None and e.response.status_code == 401:
            logger.info("Токен iiko протух — переавторизация")
            c.authenticate()
            return fn(c)
        raise


def _json(obj) -> str:
    return json.dumps(obj, ensure_ascii=False, default=str)


# ─── MCP ─────────────────────────────────────────────────────────────────────

mcp = FastMCP("iiko-ussp", host="0.0.0.0", port=PORT)


# Понятные псевдонимы -> поля OLAP SALES
_SALES_GROUP = {
    "dish": "DishName", "товар": "DishName", "блюдо": "DishName", "название": "DishName",
    "group": "DishGroup", "группа": "DishGroup",
    "category": "DishCategory", "категория": "DishCategory",
    "department": "Department", "подразделение": "Department", "точка": "Department", "юнит": "Department",
    "store": "Store.Name", "склад": "Store.Name",
    "day": "OpenDate.Typed", "день": "OpenDate.Typed", "дата": "OpenDate.Typed", "date": "OpenDate.Typed",
    "month": "OpenDate.OperDayFilter", "месяц": "OpenDate.OperDayFilter",
    "waiter": "WaiterName", "официант": "WaiterName",
    "paytype": "PayTypes.Combo", "оплата": "PayTypes.Combo",
}
_SALES_MEASURE = {
    "amount": "DishAmountInt", "количество": "DishAmountInt", "кол-во": "DishAmountInt", "qty": "DishAmountInt",
    "sum": "DishSumInt", "сумма": "DishSumInt",
    "revenue": "DishDiscountSumInt", "выручка": "DishDiscountSumInt", "net": "DishDiscountSumInt",
    "cost": "ProductCostBase.ProductCost", "себестоимость": "ProductCostBase.ProductCost",
    "guests": "GuestNum", "гости": "GuestNum",
    "checks": "UniqOrderId.OrdersCount", "чеки": "UniqOrderId.OrdersCount",
}


def _map(values, table, default_passthrough=True):
    out = []
    for v in values:
        key = str(v).strip()
        out.append(table.get(key.lower(), key if default_passthrough else key))
    return out


@mcp.tool()
def check_connection() -> str:
    """Проверить связь с сервером iiko и авторизацию. Вернёт OK и адрес сервера."""
    c = _get_client()
    _call(lambda cl: cl.authenticate())
    return f"OK. Подключено к iiko: {c.server_url}"


@mcp.tool()
def list_reports() -> str:
    """
    Список сохранённых в iiko настраиваемых OLAP-отчётов (пресетов):
    их названия и тип. Эти отчёты можно выполнить через run_report.
    """
    rows = _call(lambda c: c.list_presets())
    return _json(rows)


@mcp.tool()
def run_report(name: str, date_from: str, date_to: str) -> str:
    """
    Выполнить сохранённый в iiko OLAP-отчёт по его точному названию за период.

    name       — название отчёта ровно как в iiko (см. list_reports).
    date_from  — начало периода "YYYY-MM-DD" (включительно).
    date_to    — конец периода "YYYY-MM-DD" (включительно).

    Фильтры (склады, товары и т.п.) берутся из самого отчёта, меняется только период.
    """
    rows = _call(lambda c: c.run_olap_preset(name, date_from, date_to))
    return _json({"name": name, "from": date_from, "to": date_to, "rows": len(rows), "data": rows[:2000]})


@mcp.tool()
def sales(
    date_from: str,
    date_to: str,
    group_by: list[str] | None = None,
    measures: list[str] | None = None,
    department: str | None = None,
    top: int = 100,
    sort_desc: bool = True,
) -> str:
    """
    Отчёт о продажах из iiko (OLAP SALES) за период.

    date_from / date_to — "YYYY-MM-DD" (включительно).
    group_by  — разрезы. Псевдонимы: dish/товар, group/группа, category/категория,
                department/точка, store/склад, day/день, month/месяц, waiter/официант,
                paytype/оплата. По умолчанию ["dish"]. Можно передавать и сырые поля iiko.
    measures  — показатели. Псевдонимы: amount/количество, sum/сумма, revenue/выручка,
                cost/себестоимость, guests/гости, checks/чеки.
                По умолчанию ["amount","revenue"].
    department — отфильтровать по конкретному подразделению/точке (точное имя из iiko).
    top       — сколько строк вернуть (после сортировки). По умолчанию 100.
    sort_desc — сортировать по первому показателю по убыванию (топ). По умолчанию True.
    """
    group_fields = _map(group_by or ["dish"], _SALES_GROUP)
    measure_fields = _map(measures or ["amount", "revenue"], _SALES_MEASURE)
    extra = None
    if department:
        extra = {"Department": {"filterType": "IncludeValues", "values": [department]}}

    rows = _call(lambda c: c.run_olap(
        report_type="SALES",
        group_by_row_fields=group_fields,
        aggregate_fields=measure_fields,
        date_from=date_from,
        date_to=date_to,
        extra_filters=extra,
    ))

    if sort_desc and rows and measure_fields:
        key = measure_fields[0]
        try:
            rows.sort(key=lambda r: float(r.get(key) or 0), reverse=True)
        except (TypeError, ValueError):
            pass

    return _json({
        "from": date_from, "to": date_to,
        "group_by": group_fields, "measures": measure_fields,
        "department": department,
        "rows": len(rows), "data": rows[: max(1, top)],
    })


@mcp.tool()
def purchase_prices(date_from: str, date_to: str, by_store: bool = False) -> str:
    """
    Фактические закупочные цены товаров из приходных накладных за период
    (взвешенная себестоимость в базовой единице: Σсумма ÷ Σколичество).

    date_from / date_to — "YYYY-MM-DD" (включительно).
    by_store — True: отдельно по каждому складу-получателю; False: сводно по товару.
    """
    if by_store:
        rows = _call(lambda c: c.incoming_prices_by_store(date_from, date_to))
    else:
        rows = _call(lambda c: c.get_incoming_prices(date_from, date_to))
    return _json({"from": date_from, "to": date_to, "by_store": by_store,
                  "rows": len(rows), "data": rows[:3000]})


@mcp.tool()
def find_product(query: str, limit: int = 50) -> str:
    """
    Найти товары в номенклатуре iiko по подстроке имени или кода/артикула.
    Полезно, чтобы уточнить точное название перед запросом продаж/цен.
    query — что ищем (пусто = первые позиции). limit — максимум строк.
    """
    rows = _call(lambda c: c.search_products(query, limit=limit))
    return _json({"query": query, "rows": len(rows), "data": rows})


@mcp.tool()
def olap_query(
    report_type: str,
    group_by_row_fields: list[str],
    aggregate_fields: list[str],
    date_from: str,
    date_to: str,
    group_by_col_fields: list[str] | None = None,
    date_field: str | None = None,
) -> str:
    """
    Произвольный OLAP-отчёт iiko (для продвинутых запросов, когда sales/run_report не хватает).

    report_type — напр. "SALES", "TRANSACTIONS", "DELIVERIES".
    group_by_row_fields / aggregate_fields — СЫРЫЕ поля iiko (напр. "DishName", "DishAmountInt").
    date_from / date_to — "YYYY-MM-DD" (включительно).
    date_field — поле-фильтр по дате; если не задано: SALES->OpenDate.Typed, иначе DateTime.OperDayFilter.
    Если iiko вернёт ошибку по имени поля — поправь названия полей и повтори.
    """
    rows = _call(lambda c: c.run_olap(
        report_type=report_type,
        group_by_row_fields=group_by_row_fields,
        aggregate_fields=aggregate_fields,
        date_from=date_from,
        date_to=date_to,
        group_by_col_fields=group_by_col_fields,
        date_field=date_field,
    ))
    return _json({"report_type": report_type, "from": date_from, "to": date_to,
                  "rows": len(rows), "data": rows[:3000]})


# ─── HTTP-приложение: /mcp (MCP) + / и /health (health check) + авторизация ──

class AuthMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request, call_next):
        path = request.url.path
        if AUTH_TOKEN and path.startswith("/mcp"):
            provided = None
            auth = request.headers.get("authorization", "")
            if auth.lower().startswith("bearer "):
                provided = auth[7:].strip()
            provided = provided or request.headers.get("x-api-key") or request.query_params.get("token")
            if provided != AUTH_TOKEN:
                return JSONResponse({"error": "unauthorized"}, status_code=401)
        return await call_next(request)


async def _health(request):
    return PlainTextResponse("iiko-mcp ok")


app = mcp.streamable_http_app()
app.add_route("/", _health, methods=["GET"])
app.add_route("/health", _health, methods=["GET"])
if AUTH_TOKEN:
    app.add_middleware(AuthMiddleware)
else:
    logger.warning("MCP_AUTH_TOKEN не задан — сервер открыт без авторизации!")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=PORT)
