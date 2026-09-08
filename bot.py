"""
Агент УЦЦП — Telegram-бот для управления задачами через YouGile
@OtabekMOS_bot
"""

import os
import functools
import logging
import re
import tempfile
import threading
import asyncio
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, date, time, timedelta
from http.server import HTTPServer, BaseHTTPRequestHandler
import requests
from dotenv import load_dotenv
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import (
    ApplicationBuilder, CommandHandler, MessageHandler,
    CallbackQueryHandler, ChatMemberHandler, ContextTypes, filters,
    ApplicationHandlerStop
)
import registry
from iiko_client import IikoClient
import price_store
import orders_intake
import orders_routing
import orders_template
import users_db
import work_orders
import uccp_intake
import uccp_orders

_executor = ThreadPoolExecutor(max_workers=4)

# ─── Категории документов ────────────────────────────────────────────────────
# code → (название для реестра, название папки в Google Drive)
DOC_CATEGORIES = {
    "letters":   ("📨 Служебные письма", "Служебные письма"),
    "contracts": ("📑 Договоры", "Договоры"),
    "advance":   ("💵 Авансовые отчёты", "Авансовые отчёты"),
}

# Ожидающие выбора категории фото: {user_id: {file_id, ext, mimetype, caption}}
_pending_photos = {}

load_dotenv()

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
YOUGILE_API_KEY = os.getenv("YOUGILE_API_KEY")
YOUGILE_COMPANY_ID = os.getenv("YOUGILE_COMPANY_ID")

YOUGILE_PROJECT_ID = "fda81eb4-8535-4af7-ac4e-606666d668de"
YOUGILE_BOARD_ID = "6cd0ab65-c652-4126-be39-3f58c9536070"

YOUGILE_BASE = "https://ru.yougile.com/api-v2"
HEADERS = {
    "Authorization": f"Bearer {YOUGILE_API_KEY}",
    "Content-Type": "application/json"
}

IIKO_SERVER_URL = os.getenv("IIKO_SERVER_URL")
IIKO_LOGIN = os.getenv("IIKO_LOGIN")
IIKO_PASSWORD = os.getenv("IIKO_PASSWORD")
IIKO_CHECK_TIME = os.getenv("IIKO_CHECK_TIME", "09:00")
IIKO_CHAT_ID = os.getenv("IIKO_CHAT_ID")
# Порог значимого изменения цены (%). Меньшие колебания игнорируются как шум.
IIKO_MIN_PCT = float(os.getenv("IIKO_MIN_PCT", "1"))

# Кому слать отчёты по группам (по умолчанию — тот же chat, что и iiko-уведомления)
REPORT_CHAT_ID = os.getenv("REPORT_CHAT_ID", IIKO_CHAT_ID)
# Время ежедневного отчёта по группам
GROUP_REPORT_TIME = os.getenv("GROUP_REPORT_TIME", "20:00")

# Главные администраторы (полный доступ). telegram_id через запятую.
ADMIN_IDS = {int(x) for x in os.getenv("ADMIN_IDS", REPORT_CHAT_ID or "").replace(" ", "").split(",") if x.strip().isdigit()}

# Настраиваемый отчёт «Ликвидность» (сохранён в iiko). Рассылается по расписанию.
IIKO_LIQUIDITY_REPORT = os.getenv("IIKO_LIQUIDITY_REPORT", "Отчот ликвидность Чамшед Гуляев")
IIKO_LIQUIDITY_TIME = os.getenv("IIKO_LIQUIDITY_TIME", IIKO_CHECK_TIME)  # ЧЧ:ММ, по понедельникам
IIKO_LIQUIDITY_TOP = int(os.getenv("IIKO_LIQUIDITY_TOP", "30"))         # сколько товаров в сводке

# Склады-получатели для отчёта входных (приходных) цен (GUID → название)
IIKO_INCOMING_STORES = {
    "ba144d03-0377-4c40-9bd8-2386aa2a6750": "Центральный склад",
    "a0a1832d-5214-4a64-909e-6e0505c10d10": "Цех заготовок",
    "e5733dc0-4089-4ed1-bfd8-4e972b79b60d": "Цех кондитерки",
}

logging.basicConfig(
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    level=logging.INFO
)
logger = logging.getLogger(__name__)

# ─── Шаблон задачи ──────────────────────────────────────────────────────────

TASK_TEMPLATE = """📋 *Новая задача:*

Скопируйте и заполните 👇

```
Задача:
Срок:
```"""

# ─── Направления и парсинг ──────────────────────────────────────────────────

DIRECTIONS = {
    "📦 Закупки": ["закуп", "поставщик", "тендер", "заказ", "контракт"],
    "🏭 Склад": ["склад", "остаток", "инвентар", "хранен", "приход", "расход", "запас"],
    "🚚 Логистика": ["логистик", "доставк", "машин", "водител", "маршрут", "перевоз"],
    "🏪 Франчайзинг": ["франч", "партнер", "франшиз", "роялти"],
    "💰 Себестоимость": ["себестоим", "стоимост", "маржа", "затрат"],
    "🏗 Открытие точек": ["открыт", "ремонт", "новая точка", "запуск", "строит", "помещен"],
}

PRIORITY_EMOJI = {
    "срочно": "🔴",
    "важно": "🟡",
    "обычно": "🟢",
    "высокий": "🔴",
    "средний": "🟡",
    "низкий": "🟢",
}

user_data_store = {}


def parse_template(text: str) -> dict:
    """Парсит заполненный шаблон задачи"""
    fields = {
        "title": "",
        "direction": "",
        "deadline": "",
        "priority": "🟢 Обычно",
        "assignee": "",
        "comment": "",
    }

    title_match = re.search(r"Задача:\s*(.+)", text, re.IGNORECASE)
    deadline_match = re.search(r"Срок:\s*(.+)", text, re.IGNORECASE)

    if title_match:
        fields["title"] = title_match.group(1).strip()
    if deadline_match:
        fields["deadline"] = deadline_match.group(1).strip()

    return fields


def deadline_to_timestamp(deadline_str: str):
    """Конвертирует строку даты в timestamp (мс)"""
    if not deadline_str:
        return None
    formats = ["%d.%m.%Y", "%d/%m/%Y", "%Y-%m-%d", "%d.%m.%y"]
    for fmt in formats:
        try:
            dt = datetime.strptime(deadline_str.strip(), fmt)
            return int(dt.timestamp() * 1000)
        except ValueError:
            continue
    return None


def create_yougile_task(fields: dict) -> dict:
    """Создаёт задачу в YouGile"""
    cols_resp = requests.get(
        f"{YOUGILE_BASE}/columns?boardId={YOUGILE_BOARD_ID}",
        headers=HEADERS
    )
    columns = cols_resp.json().get("content", [])
    if not columns:
        return {"error": "Нет колонок на доске"}

    column_id = columns[0]["id"]

    title = f"[{fields['direction']}] {fields['title']}" if fields.get("direction") else fields["title"]

    description_parts = []
    if fields.get("assignee"):
        description_parts.append(f"👤 Ответственный: {fields['assignee']}")
    if fields.get("priority"):
        description_parts.append(f"⚡ Приоритет: {fields['priority']}")
    if fields.get("comment"):
        description_parts.append(f"💬 {fields['comment']}")
    description_parts.append("📱 Создано через Агент УЦЦП")

    payload = {
        "title": title,
        "columnId": column_id,
        "description": "\n".join(description_parts),
    }

    ts = deadline_to_timestamp(fields.get("deadline", ""))
    if ts:
        payload["deadline"] = {"deadline": ts}

    resp = requests.post(f"{YOUGILE_BASE}/tasks", headers=HEADERS, json=payload)
    return resp.json()


# ─── Цены закупки iiko ───────────────────────────────────────────────────────

def format_price_change_message(change: dict) -> str:
    arrow = "📈" if change["delta"] > 0 else "📉"
    return (
        f"{arrow} *{change['product']}*\n"
        f"Старая цена: {change['old_price']:.2f}\n"
        f"Новая цена: {change['new_price']:.2f}\n"
        f"Изменение: {change['delta']:+.2f} ({change['pct']:+.1f}%)\n"
        f"Дата: {change['date']}"
    )


def check_iiko_price_changes() -> list[dict]:
    """Забирает свежие цены закупки из iiko, сравнивает со снимком, обновляет снимок."""
    client = IikoClient(IIKO_SERVER_URL, IIKO_LOGIN, IIKO_PASSWORD)
    try:
        client.authenticate()
        date_from = (date.today() - timedelta(days=1)).isoformat()
        date_to = date.today().isoformat()
        rows = client.get_incoming_prices(date_from, date_to)
    finally:
        client.logout()

    snapshot = price_store.load_snapshot()
    changes = []

    for row in rows:
        product = row["product"]
        new_price = row["price"]
        entry = {"price": new_price, "date": row["date"]}
        known = snapshot.get(product)

        if known is None:
            snapshot[product] = entry
            continue

        old_price = known["price"]
        delta = new_price - old_price
        pct = (delta / old_price * 100) if old_price else 0.0

        # Значимое изменение — обновляем базу и уведомляем.
        # Микроколебания ниже порога считаем шумом: базу не двигаем,
        # чтобы медленный дрейф в итоге накопился и сработал разом.
        if abs(pct) >= IIKO_MIN_PCT:
            changes.append({
                "product": product,
                "old_price": old_price,
                "new_price": new_price,
                "delta": delta,
                "pct": pct,
                "date": row["date"],
            })
            snapshot[product] = entry

    price_store.save_snapshot(snapshot)
    return changes


async def iiko_scheduled_check(context: ContextTypes.DEFAULT_TYPE):
    try:
        changes = check_iiko_price_changes()
    except Exception as e:
        logger.error(f"Ошибка проверки цен iiko: {e}")
        return

    chat_id = IIKO_CHAT_ID
    if not chat_id:
        logger.warning("IIKO_CHAT_ID не задан — уведомления о ценах некуда слать")
        return

    for change in changes:
        await context.bot.send_message(
            chat_id=chat_id,
            text=format_price_change_message(change),
            parse_mode="Markdown",
        )
    logger.info(f"Проверка цен iiko завершена: {len(changes)} изменени(й)")


async def iiko_check_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("⏳ Проверяю закупочные цены в iiko...")
    try:
        changes = check_iiko_price_changes()
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка: {e}")
        return

    if not changes:
        await update.message.reply_text("✅ Изменений закупочных цен не найдено.")
        return

    for change in changes:
        await update.message.reply_text(format_price_change_message(change), parse_mode="Markdown")


# ─── Настраиваемый отчёт «Ликвидность» ───────────────────────────────────────

def _fmt_qty(v: float) -> str:
    return f"{v:,.0f}".replace(",", " ") if abs(v) >= 100 else f"{v:.1f}"


def build_liquidity_report(date_from: str, date_to: str) -> str:
    """Формирует текстовую сводку по отчёту «Ликвидность» за период."""
    client = IikoClient(IIKO_SERVER_URL, IIKO_LOGIN, IIKO_PASSWORD)
    try:
        client.authenticate()
        rows = client.run_olap_preset(IIKO_LIQUIDITY_REPORT, date_from, date_to)
    finally:
        client.logout()

    # Суммируем по товару (в отчёте строки разбиты по складам)
    agg = {}
    for r in rows:
        name = r.get("Product.Name") or "—"
        a = agg.setdefault(name, {"start": 0.0, "in": 0.0, "out": 0.0, "final": 0.0})
        a["start"] += float(r.get("StartBalance.Amount") or 0)
        a["in"] += float(r.get("Amount.In") or 0)
        a["out"] += float(r.get("Amount.Out") or 0)
        a["final"] += float(r.get("FinalBalance.Amount") or 0)

    if not agg:
        return f"📊 *Ликвидность* ({date_from}…{date_to})\n\nНет данных за период."

    # Сортируем по остатку (сколько «лежит») — самые неликвидные сверху
    items = sorted(agg.items(), key=lambda kv: kv[1]["final"], reverse=True)
    top = items[:IIKO_LIQUIDITY_TOP]

    lines = [
        f"📊 *Ликвидность* ({date_from}…{date_to})",
        f"_ТОП-{len(top)} по остатку из {len(items)} товаров · приход/расход/остаток_",
        "",
    ]
    for name, a in top:
        lines.append(
            f"• *{name}*\n"
            f"  📥 {_fmt_qty(a['in'])}  📤 {_fmt_qty(a['out'])}  📦 {_fmt_qty(a['final'])}"
        )
    return "\n".join(lines)


async def liquidity_report_scheduled(context: ContextTypes.DEFAULT_TYPE):
    # run_daily запускается ежедневно; шлём только по понедельникам
    if date.today().weekday() != 0:
        return
    if not IIKO_CHAT_ID:
        logger.warning("IIKO_CHAT_ID не задан — отчёт «Ликвидность» слать некуда")
        return
    date_from = (date.today() - timedelta(days=7)).isoformat()
    date_to = (date.today() - timedelta(days=1)).isoformat()
    try:
        text = build_liquidity_report(date_from, date_to)
    except Exception as e:
        logger.error(f"Ошибка отчёта «Ликвидность»: {e}")
        return
    await context.bot.send_message(chat_id=IIKO_CHAT_ID, text=text, parse_mode="Markdown")
    logger.info("Отчёт «Ликвидность» отправлен")


async def liquidity_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("⏳ Формирую отчёт «Ликвидность» за прошлую неделю...")
    date_from = (date.today() - timedelta(days=7)).isoformat()
    date_to = (date.today() - timedelta(days=1)).isoformat()
    try:
        text = build_liquidity_report(date_from, date_to)
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка: {e}")
        return
    await update.message.reply_text(text, parse_mode="Markdown")


# ─── Входные (приходные) цены по складам ─────────────────────────────────────

async def _send_chunked(message, header: str, lines: list, chunk_chars: int = 3500):
    """Шлёт header + строки, разбивая на несколько сообщений под лимит Telegram."""
    buf = header
    for ln in lines:
        if len(buf) + len(ln) + 1 > chunk_chars:
            await message.reply_text(buf, parse_mode="Markdown")
            buf = ""
        buf += ("\n" if buf else "") + ln
    if buf:
        await message.reply_text(buf, parse_mode="Markdown")


async def incoming_prices_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if not IIKO_SERVER_URL:
        await update.message.reply_text("iiko не настроен.")
        return
    await update.message.reply_text("⏳ Собираю входные цены по складам за текущий месяц...")

    date_from = date.today().replace(day=1).isoformat()
    date_to = date.today().isoformat()
    client = IikoClient(IIKO_SERVER_URL, IIKO_LOGIN, IIKO_PASSWORD)
    try:
        client.authenticate()
        rows = client.incoming_prices_by_store(date_from, date_to, set(IIKO_INCOMING_STORES))
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка: {e}")
        return
    finally:
        client.logout()

    by_store = {}
    for r in rows:
        by_store.setdefault(r["store_id"], []).append(r)

    for sid, label in IIKO_INCOMING_STORES.items():
        items = sorted(by_store.get(sid, []), key=lambda r: r["product"])
        header = f"🏬 *{label}* — входные цены ({date_from}…{date_to})\nТоваров: {len(items)}\n"
        if not items:
            await update.message.reply_text(header + "\nНет оприходований за период.", parse_mode="Markdown")
            continue
        lines = [f"• {r['product']}: *{r['price']:.2f}*" for r in items]
        await _send_chunked(update.message, header, lines)


# ─── Изменение входных цен по складам (было → стало) ─────────────────────────

IIKO_INCOMING_SNAPSHOT = "incoming_prices_snapshot.json"


def check_incoming_price_changes(date_from: str, date_to: str) -> dict:
    """Сверяет входные цены по 3 складам со снимком. Возвращает {store_id: [(product, old, new, pct)]}."""
    client = IikoClient(IIKO_SERVER_URL, IIKO_LOGIN, IIKO_PASSWORD)
    try:
        client.authenticate()
        rows = client.incoming_prices_by_store(date_from, date_to, set(IIKO_INCOMING_STORES))
    finally:
        client.logout()

    snap = price_store.load(IIKO_INCOMING_SNAPSHOT)
    changes = {}
    for r in rows:
        key = f"{r['store_id']}|{r['product']}"
        new_price = r["price"]
        known = snap.get(key)
        if known is None:
            snap[key] = {"price": new_price, "date": r["date"]}
            continue
        old_price = known["price"]
        if old_price == new_price:
            continue
        pct = (new_price - old_price) / old_price * 100 if old_price else 0.0
        if abs(pct) >= IIKO_MIN_PCT:
            changes.setdefault(r["store_id"], []).append((r["product"], old_price, new_price, pct))
            snap[key] = {"price": new_price, "date": r["date"]}

    price_store.save(IIKO_INCOMING_SNAPSHOT, snap)
    return changes


def format_incoming_changes(store_label: str, items: list) -> str:
    lines = [f"💱 *Изменение входных цен* — {store_label}", ""]
    for product, old, new, pct in sorted(items, key=lambda x: abs(x[3]), reverse=True):
        arrow = "🔺" if new > old else "🔻"
        lines.append(f"{arrow} {product}: было {old:.2f} → стало *{new:.2f}* ({pct:+.1f}%)")
    return "\n".join(lines)


async def incoming_price_changes_scheduled(context: ContextTypes.DEFAULT_TYPE):
    if not IIKO_CHAT_ID:
        logger.warning("IIKO_CHAT_ID не задан — изменения входных цен слать некуда")
        return
    date_from = (date.today() - timedelta(days=2)).isoformat()
    date_to = date.today().isoformat()
    try:
        changes = check_incoming_price_changes(date_from, date_to)
    except Exception as e:
        logger.error(f"Ошибка проверки входных цен: {e}")
        return
    total = 0
    for sid, label in IIKO_INCOMING_STORES.items():
        items = changes.get(sid)
        if items:
            total += len(items)
            await context.bot.send_message(
                chat_id=IIKO_CHAT_ID, text=format_incoming_changes(label, items), parse_mode="Markdown"
            )
    logger.info(f"Проверка входных цен: {total} изменени(й)")


async def incoming_changes_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text("⏳ Проверяю изменения входных цен по складам...")
    date_from = (date.today() - timedelta(days=7)).isoformat()
    date_to = date.today().isoformat()
    try:
        changes = check_incoming_price_changes(date_from, date_to)
    except Exception as e:
        await update.message.reply_text(f"❌ Ошибка: {e}")
        return
    if not any(changes.values()):
        await update.message.reply_text("✅ Изменений входных цен не найдено.")
        return
    for sid, label in IIKO_INCOMING_STORES.items():
        items = changes.get(sid)
        if items:
            await update.message.reply_text(format_incoming_changes(label, items), parse_mode="Markdown")


# ─── Обработчики ────────────────────────────────────────────────────────────

# ─── Доступ: идентификация, роли, права ──────────────────────────────────────

ADMIN_MENU = [
    [InlineKeyboardButton("📋 Новая задача", callback_data="new_task")],
    [InlineKeyboardButton("📊 Мои задачи", callback_data="list_tasks"),
     InlineKeyboardButton("📈 Отчёт", callback_data="report")],
    [InlineKeyboardButton("📂 Реестр документов", callback_data="docs_recent"),
     InlineKeyboardButton("📥 Выгрузить Excel", callback_data="export_docs")],
    [InlineKeyboardButton("👥 Пользователи", callback_data="usr:list")],
]

EMPLOYEE_MENU = [
    [InlineKeyboardButton("🔧 Оставить заявку на ремонт", callback_data="emp:repair")],
    [InlineKeyboardButton("📋 Заявка для УЦЦП", callback_data="emp:uccp")],
]

UCCP_TASK_TEMPLATE = uccp_intake.TEMPLATE

REPAIR_HINT = (
    "🔧 *Заявка на ремонт*\n\nСкопируйте и заполните 👇\n"
    "```\nЗАЯВКА\nТочка:\nПроблема:\nПриоритет: высокий / средний / низкий\nСрок:\n```\n"
    "Отправьте её в рабочую группу вашего направления — бот определит "
    "(сантехника / электрика / оборудование / IT / кофемашина) и передаст исполнителю.\n"
    "Фото/видео — по желанию."
)


def _tg_user(update):
    return update.effective_user


def _current(update):
    """Возвращает запись пользователя (может быть None)."""
    tg = _tg_user(update)
    return users_db.get_user(tg.id) if tg else None


async def _reply(update, text, **kw):
    if update.callback_query:
        await update.callback_query.answer()
        await update.callback_query.message.reply_text(text, **kw)
    elif update.message:
        await update.message.reply_text(text, **kw)


async def _reply_denied(update, user):
    if user is None or user.get("status") == users_db.ST_PENDING:
        text = users_db.PENDING_MESSAGE
    elif user.get("status") == users_db.ST_BLOCKED:
        text = users_db.BLOCKED_MESSAGE
    else:
        text = users_db.DENIED_MESSAGE
    await _reply(update, text)


async def notify_admins_new_user(context, user):
    """Сообщает администраторам о новом пользователе с кнопками подтверждения."""
    uid = user["telegram_id"]
    # кнопки строятся из списка назначаемых ролей — по две в ряд
    icons = {"employee": "👤", "manager": "🏪", "plumbing": "🚿", "equipment": "🔧",
             "electric": "⚡", "it": "💻", "coffee": "☕", "admin": "👑"}
    rows, row = [], []
    for r in users_db.ASSIGNABLE_ROLES:
        row.append(InlineKeyboardButton(
            f"{icons.get(r, '•')} {users_db.ROLE_NAMES[r].split(' (')[0]}",
            callback_data=f"usr:ok:{uid}:{r}"))
        if len(row) == 2:
            rows.append(row); row = []
    if row:
        rows.append(row)
    rows.append([InlineKeyboardButton("⛔ Отклонить", callback_data=f"usr:block:{uid}")])
    kb = InlineKeyboardMarkup(rows)
    uname = f" (@{user['username']})" if user.get("username") else ""
    text = (f"🆕 *Новый пользователь ожидает подтверждения*\n"
            f"{user.get('full_name') or '—'}{uname}\nID: `{uid}`\n\nНазначьте роль:")
    for aid in ADMIN_IDS:
        try:
            await context.bot.send_message(chat_id=aid, text=text,
                                           reply_markup=kb, parse_mode="Markdown")
        except Exception as e:
            logger.error(f"Не удалось уведомить админа {aid}: {e}")


def guard(feature):
    """Обёртка: пускает к функции только пользователей с нужным правом."""
    def deco(fn):
        @functools.wraps(fn)
        async def wrapper(update, context):
            tg = _tg_user(update)
            user = users_db.get_user(tg.id) if tg else None
            if user is None and tg:
                user = users_db.register_pending(tg.id, tg.full_name, tg.username or "")
                await notify_admins_new_user(context, user)
            if users_db.can(user, feature):
                return await fn(update, context)
            await _reply_denied(update, user)
        return wrapper
    return deco


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Идентификация и меню по роли."""
    tg = _tg_user(update)
    user = users_db.get_user(tg.id) if tg else None

    if user is None:
        user = users_db.register_pending(tg.id, tg.full_name, tg.username or "")
        await notify_admins_new_user(context, user)
        await update.message.reply_text(
            f"👋 Здравствуйте, {tg.full_name}!\n\n" + users_db.PENDING_MESSAGE +
            f"\n\nВаш ID: `{tg.id}`", parse_mode="Markdown")
        return

    if user["status"] == users_db.ST_BLOCKED:
        await update.message.reply_text(users_db.BLOCKED_MESSAGE); return
    if user["status"] != users_db.ST_APPROVED:
        await update.message.reply_text(users_db.PENDING_MESSAGE); return

    if users_db.is_admin(user):
        await update.message.reply_text(
            "👋 *Агент УЦЦП* — Хрокой Душанбе\n\nРежим: администратор (полный доступ)\n\n"
            "Выберите действие 👇",
            reply_markup=InlineKeyboardMarkup(ADMIN_MENU), parse_mode="Markdown")
    else:
        menu = [row[:] for row in EMPLOYEE_MENU]
        if users_db.is_executor(user):
            menu.insert(0, [InlineKeyboardButton("📌 Мои заявки",
                                                 callback_data="emp:myorders")])
        role_line = users_db.ROLE_NAMES.get(user.get("role"), "")
        await update.message.reply_text(
            f"👋 Здравствуйте, {user.get('full_name') or ''}!\n"
            f"Должность: {role_line}\n\nВам доступно 👇",
            reply_markup=InlineKeyboardMarkup(menu), parse_mode="Markdown")


async def user_admin_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Кнопки управления пользователями (только администратор)."""
    q = update.callback_query
    await q.answer()
    admin = _current(update)
    if not users_db.is_admin(admin):
        await q.message.reply_text(users_db.DENIED_MESSAGE); return

    parts = q.data.split(":")
    action = parts[1]

    if action == "list":
        users = users_db.list_users()
        if not users:
            await q.message.reply_text("Пользователей пока нет."); return
        lines = ["👥 *Пользователи бота:*", ""]
        for u in users:
            role = users_db.ROLE_NAMES.get(u.get("role") or "", "—")
            uname = f" @{u['username']}" if u.get("username") else ""
            lines.append(f"{users_db.STATUS_NAMES.get(u['status'], u['status'])} "
                         f"{u.get('full_name') or '—'}{uname}\n   `{u['telegram_id']}` · {role}")
        await q.message.reply_text("\n".join(lines), parse_mode="Markdown")
        return

    uid = int(parts[2])
    if action == "ok":
        role = parts[3]
        users_db.approve(uid, role, by=admin["telegram_id"])
        await q.message.reply_text(f"✅ Пользователь `{uid}` подтверждён как "
                                   f"«{users_db.ROLE_NAMES[role]}».", parse_mode="Markdown")
        try:
            menu = ADMIN_MENU if role == users_db.ROLE_ADMIN else EMPLOYEE_MENU
            await context.bot.send_message(
                chat_id=uid, text="✅ Ваш доступ подтверждён. Выберите действие 👇",
                reply_markup=InlineKeyboardMarkup(menu))
        except Exception as e:
            logger.error(f"Не удалось уведомить пользователя {uid}: {e}")
    elif action == "block":
        users_db.block(uid)
        await q.message.reply_text(f"⛔ Пользователю `{uid}` отказано в доступе.",
                                   parse_mode="Markdown")


async def employee_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Две функции обычного сотрудника."""
    q = update.callback_query
    await q.answer()
    user = _current(update)
    if q.data == "emp:repair":
        if not users_db.can(user, users_db.F_REPAIR):
            await q.message.reply_text(users_db.DENIED_MESSAGE); return
        await q.message.reply_text(REPAIR_HINT, parse_mode="Markdown")
    elif q.data == "emp:uccp":
        if not users_db.can(user, users_db.F_UCCP):
            await q.message.reply_text(users_db.DENIED_MESSAGE); return
        await q.message.reply_text(UCCP_TASK_TEMPLATE, parse_mode="Markdown")


async def send_template(update_or_query, context, is_callback=False):
    """Отправляет шаблон задачи"""
    if is_callback:
        await update_or_query.message.reply_text(
            TASK_TEMPLATE,
            parse_mode="Markdown"
        )
    else:
        await update_or_query.message.reply_text(
            TASK_TEMPLATE,
            parse_mode="Markdown"
        )


async def new_task_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(TASK_TEMPLATE, parse_mode="Markdown")


async def handle_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    if query.data == "new_task":
        await query.message.reply_text(TASK_TEMPLATE, parse_mode="Markdown")

    elif query.data == "list_tasks":
        await show_tasks(query.message)

    elif query.data == "report":
        await show_report(query.message)

    elif query.data == "docs_recent":
        await docs_recent_cmd_from_callback(query.message)

    elif query.data == "export_docs":
        await export_from_callback(query.message)

    elif query.data == "main_menu":
        keyboard = [
            [InlineKeyboardButton("📋 Новая задача", callback_data="new_task")],
            [InlineKeyboardButton("📊 Мои задачи", callback_data="list_tasks"),
             InlineKeyboardButton("📈 Отчёт", callback_data="report")],
        ]
        await query.message.reply_text(
            "Главное меню 👇",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="Markdown"
        )


async def handle_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Принимает заполненный шаблон"""
    text = update.message.text

    # Проверяем — это заполненный шаблон?
    if "Задача:" in text:
        fields = parse_template(text)

        if not fields["title"]:
            await update.message.reply_text(
                "⚠️ Не заполнено поле *Задача*. Попробуйте снова.",
                parse_mode="Markdown"
            )
            return

        # Показываем превью перед созданием
        keyboard = [
            [
                InlineKeyboardButton("✅ Создать", callback_data=f"confirm_{update.message.message_id}"),
                InlineKeyboardButton("❌ Отмена", callback_data="main_menu"),
            ]
        ]

        user_data_store[update.effective_user.id] = fields

        preview = (
            f"📋 *Проверьте задачу:*\n\n"
            f"📌 {fields['title']}\n"
            f"📅 {fields['deadline'] or 'без срока'}\n"
        )

        await update.message.reply_text(
            preview,
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="Markdown"
        )

    else:
        # Не шаблон — показываем подсказку
        keyboard = [[InlineKeyboardButton("📋 Открыть шаблон", callback_data="new_task")]]
        await update.message.reply_text(
            "Для создания задачи используйте шаблон 👇",
            reply_markup=InlineKeyboardMarkup(keyboard),
        )


async def handle_confirm(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Подтверждение и создание задачи в YouGile"""
    query = update.callback_query
    await query.answer()

    user_id = query.from_user.id
    fields = user_data_store.get(user_id)

    if not fields:
        await query.edit_message_text("⚠️ Данные задачи не найдены. Создайте задачу заново.")
        return

    await query.edit_message_text("⏳ Создаю задачу в YouGile...")

    result = create_yougile_task(fields)

    if "id" in result:
        keyboard = [
            [InlineKeyboardButton("📋 Ещё задача", callback_data="new_task"),
             InlineKeyboardButton("📊 Все задачи", callback_data="list_tasks")]
        ]
        await query.edit_message_text(
            f"✅ *Задача создана в YouGile!*\n\n"
            f"📌 {fields['title']}\n"
            f"📅 {fields['deadline'] or 'без срока'}",
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="Markdown"
        )
        user_data_store.pop(user_id, None)
    else:
        await query.edit_message_text(f"❌ Ошибка: {result}")


async def show_tasks(message):
    resp = requests.get(
        f"{YOUGILE_BASE}/tasks?boardId={YOUGILE_BOARD_ID}",
        headers=HEADERS
    )
    tasks = [t for t in resp.json().get("content", []) if not t.get("deleted") and not t.get("completed")]

    if not tasks:
        await message.reply_text("📭 Активных задач нет.")
        return

    text = f"📊 *Активные задачи ({len(tasks)}):*\n\n"
    for t in tasks[:15]:
        title = t.get("title", "—")
        text += f"• {title}\n"

    keyboard = [[InlineKeyboardButton("📋 Новая задача", callback_data="new_task")]]
    await message.reply_text(text, parse_mode="Markdown", reply_markup=InlineKeyboardMarkup(keyboard))


async def show_report(message):
    resp = requests.get(f"{YOUGILE_BASE}/tasks?boardId={YOUGILE_BOARD_ID}", headers=HEADERS)
    tasks = resp.json().get("content", [])
    active = [t for t in tasks if not t.get("deleted") and not t.get("completed")]
    done = [t for t in tasks if t.get("completed")]

    by_dir = {d: 0 for d in DIRECTIONS}
    for t in active:
        title = t.get("title", "")
        for d in DIRECTIONS:
            if d in title:
                by_dir[d] += 1
                break

    text = f"📈 *Отчёт УЦЦП*\n\n✅ Выполнено: {len(done)}\n🔄 В работе: {len(active)}\n\n"
    for d, count in by_dir.items():
        if count > 0:
            text += f"{d}: {count} задач\n"

    await message.reply_text(text, parse_mode="Markdown")


async def list_tasks_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_tasks(update.message)


async def report_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_report(update.message)


# ─── Реестр документов ───────────────────────────────────────────────────────

def _sanitize_name(text: str) -> str:
    """Очищает подпись для использования в имени файла."""
    text = re.sub(r"[\\/:*?\"<>|\n\r\t]", " ", text).strip()
    text = re.sub(r"\s+", " ", text)
    return text[:80]


def _image_to_pdf(img_path: str, pdf_path: str):
    """Конвертирует изображение в PDF (одна страница)."""
    from PIL import Image
    img = Image.open(img_path)
    # PDF не поддерживает альфа-канал/палитру — приводим к RGB
    if img.mode in ("RGBA", "P", "LA"):
        img = img.convert("RGB")
    img.save(pdf_path, "PDF", resolution=100.0)


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Фото → PDF → загрузка во все три папки Google Drive."""
    user = update.effective_user
    msg = update.message

    # Определяем тип файла
    if msg.photo:
        file_id = msg.photo[-1].file_id
        src_ext = "jpg"
        is_image = True
        already_pdf = False
    elif msg.document:
        fname = (msg.document.file_name or "file")
        src_ext = fname.split(".")[-1].lower()
        file_id = msg.document.file_id
        mt = (msg.document.mime_type or "").lower()
        is_image = mt.startswith("image/") or src_ext in ("jpg", "jpeg", "png", "webp", "bmp", "tiff")
        already_pdf = (mt == "application/pdf") or src_ext == "pdf"
    else:
        await msg.reply_text("❌ Поддерживаются только фото и документы.")
        return

    if not is_image and not already_pdf:
        await msg.reply_text("⚠️ Пришлите фото или PDF — другие форматы пока не конвертирую.")
        return

    status = await msg.reply_text("⏳ Обрабатываю и конвертирую в PDF...")

    tmp_src = tmp_pdf = None
    try:
        # Получаем файл из Telegram
        file_obj = await context.bot.get_file(file_id, read_timeout=60, connect_timeout=30)

        # Номер и имя документа
        doc_number = registry.next_doc_number()
        caption = (msg.caption or "").strip()
        if caption:
            filename = f"{doc_number}_{_sanitize_name(caption)}.pdf"
        else:
            filename = f"{doc_number}_{datetime.now().strftime('%Y%m%d_%H%M%S')}.pdf"

        # Скачиваем исходник
        with tempfile.NamedTemporaryFile(suffix=f".{src_ext}", delete=False) as t:
            tmp_src = t.name
        await file_obj.download_to_drive(tmp_src, read_timeout=120, connect_timeout=30)

        # Конвертируем в PDF (если уже PDF — берём как есть)
        if already_pdf:
            tmp_pdf = tmp_src
        else:
            with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as t:
                tmp_pdf = t.name
            _image_to_pdf(tmp_src, tmp_pdf)

        await status.edit_text("⏳ Загружаю PDF в 3 папки Google Drive...")

        # Загружаем во все три папки
        from gdrive import upload_file
        loop = asyncio.get_event_loop()
        links = {}
        first_result = None
        for _code, (label, folder_name) in DOC_CATEGORIES.items():
            res = await loop.run_in_executor(
                _executor, upload_file, tmp_pdf, filename, "application/pdf", folder_name
            )
            links[label] = res["url"]
            if first_result is None:
                first_result = res

        # Регистрируем в реестре (один раз)
        full_name = f"{user.first_name or ''} {user.last_name or ''}".strip()
        registry.save_document(
            doc_number=doc_number,
            filename=filename,
            drive_id=first_result["id"],
            drive_url=first_result["url"],
            user_id=user.id,
            username=user.username or "",
            full_name=full_name,
            category="Все папки (Письма/Договоры/Авансовые)",
        )

        # Кнопки-ссылки на каждую папку
        keyboard = [[InlineKeyboardButton(f"📂 {label}", url=url)] for label, url in links.items()]

        await status.edit_text(
            f"✅ *PDF создан и загружен во все 3 папки*\n\n"
            f"📄 Номер: `{doc_number}`\n"
            f"📎 Файл: {filename}\n"
            f"📅 {datetime.now().strftime('%d.%m.%Y %H:%M')}\n"
            f"👤 {full_name or user.username or str(user.id)}\n"
            + (f"💬 {caption}\n" if caption else ""),
            reply_markup=InlineKeyboardMarkup(keyboard),
            parse_mode="Markdown"
        )

    except Exception as e:
        logger.error(f"Ошибка обработки документа: {e}")
        await status.edit_text(f"❌ Ошибка: {e}")
    finally:
        for p in (tmp_src, tmp_pdf):
            if p and os.path.exists(p):
                try:
                    os.unlink(p)
                except OSError:
                    pass


async def docs_search_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Поиск документа"""
    args = context.args
    if not args:
        await update.message.reply_text(
            "🔍 *Поиск документов*\n\n"
            "Используйте:\n"
            "`/find УЦЦП-2026-0001` — по номеру\n"
            "`/find 24.06.2026` — по дате\n"
            "`/find Алишер` — по пользователю\n"
            "`/find договоры` — по направлению",
            parse_mode="Markdown"
        )
        return

    query = " ".join(args)
    results = []

    # Названия категорий для распознавания поиска по направлению
    category_names = [folder.lower() for _, folder in DOC_CATEGORIES.values()]

    # Определяем тип поиска
    if re.match(r"\d{1,2}\.\d{2}\.\d{4}", query):
        results = registry.search_by_date(query)
        search_type = "дате"
    elif "УЦЦП" in query.upper() or re.match(r"\d{4}", query):
        results = registry.search_by_number(query)
        search_type = "номеру"
    elif any(query.lower() in c or c in query.lower() for c in category_names):
        results = registry.search_by_category(query)
        search_type = "направлению"
    else:
        results = registry.search_by_user(query)
        search_type = "пользователю"

    if not results:
        await update.message.reply_text(f"📭 По запросу «{query}» ничего не найдено.")
        return

    text = f"🔍 *Результаты поиска по {search_type}:* «{query}»\n\n"
    for doc in results:
        text += (
            f"📄 `{doc['doc_number']}`\n"
            f"📅 {doc['uploaded_at']}\n"
            f"👤 {doc['full_name'] or doc['username']}\n"
            f"🔗 [Открыть]({doc['drive_url']})\n\n"
        )

    await update.message.reply_text(text, parse_mode="Markdown", disable_web_page_preview=True)


async def docs_recent_cmd_from_callback(message):
    await show_recent_docs(message)


async def export_from_callback(message):
    await do_export(message)


async def export_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await do_export(update.message)


async def do_export(message):
    """Экспорт реестра в Excel"""
    stats = registry.get_stats()
    if stats["total"] == 0:
        await update.message.reply_text("📭 Реестр пуст — нечего экспортировать.")
        return

    await update.message.reply_text("⏳ Формирую Excel-файл...")

    try:
        from export_excel import export_to_excel
        file_path = export_to_excel()

        with open(file_path, "rb") as f:
            await update.message.reply_document(
                document=f,
                filename=os.path.basename(file_path),
                caption=(
                    f"📊 *Реестр документов УЦЦП*\n"
                    f"Всего: {stats['total']} документов\n"
                    f"Дата: {datetime.now().strftime('%d.%m.%Y %H:%M')}"
                ),
                parse_mode="Markdown"
            )

        os.unlink(file_path)

    except Exception as e:
        logger.error(f"Ошибка экспорта: {e}")
        await update.message.reply_text(f"❌ Ошибка: {e}")


async def show_recent_docs(message):
    docs = registry.get_recent(10)
    stats = registry.get_stats()

    if not docs:
        await message.reply_text("📭 Реестр пуст. Отправьте фото для загрузки.")
        return

    text = f"📂 *Реестр документов УЦЦП*\n_Всего: {stats['total']} | Сегодня: {stats['today']}_\n\n"
    for doc in docs:
        cat = doc["category"] if "category" in doc.keys() and doc["category"] else "—"
        text += (
            f"📄 `{doc['doc_number']}` — {doc['uploaded_at'][:10]}\n"
            f"🗂 {cat}\n"
            f"👤 {doc['full_name'] or doc['username']}\n\n"
        )

    keyboard = [[InlineKeyboardButton("📥 Выгрузить Excel", callback_data="export_docs")]]
    await message.reply_text(text, parse_mode="Markdown",
                             reply_markup=InlineKeyboardMarkup(keyboard))


async def docs_recent_cmd(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await show_recent_docs(update.message)


# ─── Анализ рабочих групп ────────────────────────────────────────────────────

async def log_group_message(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Сохраняет каждое текстовое сообщение из группы для последующего анализа."""
    msg = update.message
    if not msg or not msg.text:
        return
    user = msg.from_user
    name = ""
    if user:
        name = f"{user.first_name or ''} {user.last_name or ''}".strip() or (user.username or str(user.id))
    try:
        registry.log_group_message(
            chat_id=msg.chat_id,
            chat_title=msg.chat.title or "",
            msg_id=msg.message_id,
            user_id=user.id if user else 0,
            user_name=name,
            text=msg.text,
        )
    except Exception as e:
        logger.error(f"Ошибка сохранения сообщения группы: {e}")


async def _build_and_send_report(context, chat_id, chat_title, day, target_chat):
    """Анализирует день группы и шлёт отчёт в target_chat."""
    from chat_analyzer import analyze_messages
    msgs = registry.get_group_messages(chat_id, day)
    loop = asyncio.get_event_loop()
    report = await loop.run_in_executor(_executor, analyze_messages, msgs, chat_title, day)
    header = f"📋 *Отчёт по чату «{chat_title}»* за {day}\n_Сообщений: {len(msgs)}_\n\n"
    text = header + report
    # Разбиваем под лимит Telegram (4096)
    for i in range(0, len(text), 3900):
        await context.bot.send_message(chat_id=target_chat, text=text[i:i+3900], parse_mode="Markdown")


async def svodka_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/svodka — отчёт по переписке. В группе: по этой группе. В личке: по всем группам за сегодня."""
    from datetime import date as _date
    day = _date.today().isoformat()
    chat = update.effective_chat

    if chat.type in ("group", "supergroup"):
        await update.message.reply_text("⏳ Анализирую переписку за сегодня...")
        await _build_and_send_report(context, chat.id, chat.title or "Группа", day, update.effective_chat.id)
    else:
        groups = registry.list_active_groups(day)
        if not groups:
            await update.message.reply_text("📭 Сегодня в подключённых группах сообщений не было.")
            return
        await update.message.reply_text(f"⏳ Собираю отчёты по {len(groups)} группам за сегодня...")
        for g in groups:
            await _build_and_send_report(context, g["chat_id"], g["chat_title"] or "Группа", day, chat.id)


async def group_report_scheduled(context: ContextTypes.DEFAULT_TYPE):
    """Ежедневный отчёт по всем активным группам — в личку руководителю."""
    if not REPORT_CHAT_ID:
        return
    from datetime import date as _date
    day = _date.today().isoformat()
    groups = registry.list_active_groups(day)
    if not groups:
        return
    await context.bot.send_message(
        chat_id=int(REPORT_CHAT_ID),
        text=f"🌙 *Ежедневная сводка по группам* — {day}\nАктивных чатов: {len(groups)}",
        parse_mode="Markdown"
    )
    for g in groups:
        try:
            await _build_and_send_report(context, g["chat_id"], g["chat_title"] or "Группа", day, int(REPORT_CHAT_ID))
        except Exception as e:
            logger.error(f"Ошибка отчёта по группе {g['chat_id']}: {e}")


# ─── Health check сервер ─────────────────────────────────────────────────────

_bot_healthy = False


class HealthHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        stats = registry.get_stats()
        if _bot_healthy:
            body = f'{{"status":"ok","docs":{stats["total"]},"today":{stats["today"]}}}'.encode()
            self.send_response(200)
        else:
            body = b'{"status":"starting"}'
            self.send_response(503)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format, *args):
        pass


def start_health_server():
    port = int(os.getenv("HEALTH_PORT", 8080))
    server = HTTPServer(("0.0.0.0", port), HealthHandler)
    logger.info(f"Health check: http://0.0.0.0:{port}/")
    server.serve_forever()


# ─── Заявки: назначение исполнителю и жизненный цикл ─────────────────────────

_pending_propose = {}   # telegram_id → order_id (ждём предложенный срок)
_pending_done = {}      # telegram_id → {order_id, step, cost}


def _order_card(o) -> str:
    lines = [f"🆕 *НОВАЯ ЗАЯВКА* №{o['number']}"]
    if o.get("executor_name"):
        lines.append(f"{o['executor_name']}, вам назначена новая задача.")
    lines += ["",
              f"*Задача:* {o.get('problem') or '—'}",
              f"*Точка:* {o.get('point') or '—'}",
              f"*Срок:* {o.get('deadline_text') or '—'}",
              f"*Приоритет:* {o.get('priority') or '—'}",
              f"*Поставил:* {o.get('author_name') or '—'}"]
    return "\n".join(lines)


def _order_kb(oid):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("✅ Принять заявку", callback_data=f"ord:accept:{oid}")],
        [InlineKeyboardButton("🕒 Предложить другой срок", callback_data=f"ord:propose:{oid}")],
    ])


async def notify_executor(context, o) -> bool:
    if not o.get("executor_tg"):
        return False
    try:
        await context.bot.send_message(chat_id=o["executor_tg"], text=_order_card(o),
                                       reply_markup=_order_kb(o["id"]), parse_mode="Markdown")
        return True
    except Exception as e:
        logger.error(f"Заявка №{o['number']}: не доставлена исполнителю {o['executor_tg']}: {e}")
        return False


async def _say(context, chat_id, text):
    if not chat_id:
        return
    try:
        await context.bot.send_message(chat_id=chat_id, text=text)
    except Exception as e:
        logger.error(f"Не удалось написать в {chat_id}: {e}")


async def order_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Кнопки исполнителя: принять / предложить срок / выполнено."""
    q = update.callback_query
    await q.answer()
    _, action, oid = q.data.split(":")
    oid = int(oid)
    o = work_orders.get(oid)
    if not o:
        await q.message.reply_text("Заявка не найдена."); return
    tg = update.effective_user
    if o.get("executor_tg") and tg.id != o["executor_tg"] and tg.id not in ADMIN_IDS:
        await q.message.reply_text(users_db.DENIED_MESSAGE); return

    if action == "accept":
        work_orders.set_status(oid, work_orders.ST_ACCEPTED, tg.id, tg.full_name)
        await q.message.reply_text(
            f"✅ Заявка №{o['number']} принята.\nСрок: {o.get('deadline_text') or '—'}",
            reply_markup=InlineKeyboardMarkup(
                [[InlineKeyboardButton("🏁 Выполнено", callback_data=f"ord:done:{oid}")]]))
        await _say(context, o.get("author_tg"),
                   f"🤝 Ваша заявка №{o['number']} принята исполнителем {tg.full_name}.\n"
                   f"Срок выполнения: {o.get('deadline_text') or '—'}")
        await _say(context, o.get("group_chat_id"),
                   f"🤝 Заявка №{o['number']} принята исполнителем {tg.full_name}. "
                   f"Срок выполнения: {o.get('deadline_text') or '—'}.")

    elif action == "propose":
        _pending_propose[tg.id] = oid
        await q.message.reply_text(
            f"🕒 Напишите предлагаемый срок по заявке №{o['number']} одним сообщением.\n"
            "Например: «10.09.2026 до 12:00»")

    elif action == "done":
        _pending_done[tg.id] = {"order_id": oid, "step": "cost"}
        await q.message.reply_text(
            f"🏁 Заявка №{o['number']}.\nУкажите *стоимость работы* в TJS (числом).",
            parse_mode="Markdown")


async def executor_text_flow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Ответы исполнителя в личке: предложенный срок, стоимость, комментарий."""
    tg = update.effective_user
    msg = update.message
    if not tg or not msg or not msg.text:
        return False
    uid = tg.id

    if uid in _pending_propose:
        oid = _pending_propose.pop(uid)
        o = work_orders.get(oid)
        proposed = msg.text.strip()
        work_orders.update(oid, proposed_deadline=proposed)
        await msg.reply_text(f"🕒 Предложение по заявке №{o['number']} отправлено: {proposed}")
        await _say(context, o.get("author_tg"),
                   f"🕒 Исполнитель {tg.full_name} предлагает другой срок "
                   f"по заявке №{o['number']}: {proposed}")
        await _say(context, o.get("group_chat_id"),
                   f"🕒 По заявке №{o['number']} исполнитель {tg.full_name} "
                   f"предлагает срок: {proposed}")
        return True

    if uid in _pending_done:
        st = _pending_done[uid]
        o = work_orders.get(st["order_id"])
        if st["step"] == "cost":
            m = re.search(r"[\d]+(?:[.,][\d]+)?", msg.text.replace(" ", ""))
            if not m:
                await msg.reply_text("Введите стоимость числом, например: 150")
                return True
            st["cost"] = float(m.group(0).replace(",", "."))
            st["step"] = "comment"
            await msg.reply_text("💬 Теперь короткий комментарий: что было сделано.")
            return True
        if st["step"] == "comment":
            _pending_done.pop(uid, None)
            work_orders.update(o["id"], cost=st["cost"], comment=msg.text.strip())
            work_orders.set_status(o["id"], work_orders.ST_DONE, uid, tg.full_name)
            summary = (f"✅ *Заявка №{o['number']} выполнена*\n"
                       f"🏢 Точка: {o.get('point') or '—'}\n"
                       f"🛠 Работа: {o.get('problem') or '—'}\n"
                       f"👷 Исполнитель: {tg.full_name}\n"
                       f"💰 Стоимость: {st['cost']:.0f} TJS\n"
                       f"💬 {msg.text.strip()}")
            await msg.reply_text(summary, parse_mode="Markdown")
            await _say(context, o.get("group_chat_id"), summary.replace("*", ""))
            await _say(context, o.get("author_tg"),
                       f"✅ Ваша заявка №{o['number']} выполнена. "
                       f"Стоимость: {st['cost']:.0f} TJS. {msg.text.strip()}")
            return True
    return False


async def uccp_text_flow(update: Update, context: ContextTypes.DEFAULT_TYPE) -> bool:
    """Принимает заявку для УЦЦП из личных сообщений: проверяет 3 обязательных поля."""
    msg = update.message
    tg = update.effective_user
    if not msg or not msg.text or not tg:
        return False
    if not uccp_intake.is_uccp(msg.text):
        return False

    user = users_db.get_user(tg.id)
    if not users_db.can(user, users_db.F_UCCP):
        await msg.reply_text(users_db.PENDING_MESSAGE if not user or
                             user.get("status") == users_db.ST_PENDING
                             else users_db.DENIED_MESSAGE)
        return True

    fields = uccp_intake.parse(msg.text)
    missing = uccp_intake.missing_fields(fields)
    if missing:
        await msg.reply_text(uccp_intake.format_incomplete(missing), parse_mode="Markdown")
        return True

    # «Кто оставил» — из верифицированного профиля, а не из текста
    author = user.get("full_name") or tg.full_name
    o = uccp_orders.create(fields["task"], fields["point"], fields["deadline"],
                           tg.id, author)
    await msg.reply_text(uccp_intake.format_accepted(o), parse_mode="Markdown")

    for aid in ADMIN_IDS:
        await _say(context, aid,
                   f"📥 Новая заявка для УЦЦП №{o['number']}\n"
                   f"📝 {o['task']}\n🏢 {o['point']}\n🗓 {o['deadline_text']}\n"
                   f"👤 Оставил: {o['author_name']}")
    return True


async def executor_text_entry(update: Update, context: ContextTypes.DEFAULT_TYPE):
    if await executor_text_flow(update, context):
        raise ApplicationHandlerStop
    if await uccp_text_flow(update, context):
        raise ApplicationHandlerStop


async def my_orders_callback(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """«Мои заявки» — список открытых заявок исполнителя."""
    q = update.callback_query
    await q.answer()
    tg = update.effective_user
    orders = work_orders.list_for_executor(tg.id, only_open=True)
    if not orders:
        await q.message.reply_text("📭 Открытых заявок нет."); return
    for o in orders[:10]:
        em = work_orders.STATUS_EMOJI.get(o["status"], "•")
        text = (f"{em} *№{o['number']}* — {o['status']}\n"
                f"🛠 {o.get('problem') or '—'}\n🏢 {o.get('point') or '—'}\n"
                f"🗓 {o.get('deadline_text') or '—'}")
        kb = [[InlineKeyboardButton("🏁 Выполнено", callback_data=f"ord:done:{o['id']}")]]
        if o["status"] == work_orders.ST_NEW:
            kb.insert(0, [InlineKeyboardButton("✅ Принять", callback_data=f"ord:accept:{o['id']}")])
        await q.message.reply_text(text, reply_markup=InlineKeyboardMarkup(kb), parse_mode="Markdown")


async def order_deadline_job(context: ContextTypes.DEFAULT_TYPE):
    """Напоминает исполнителю о приближении срока и фиксирует просрочку."""
    try:
        for o in work_orders.due_for_reminder(within_hours=3):
            await _say(context, o["executor_tg"],
                       f"⏳ Напоминание: заявка №{o['number']} — срок {o.get('deadline_text') or '—'}.\n"
                       f"🛠 {o.get('problem') or '—'} · 🏢 {o.get('point') or '—'}")
            work_orders.update(o["id"], reminded_at=work_orders.now())

        for o in work_orders.newly_overdue():
            work_orders.set_status(o["id"], work_orders.ST_OVERDUE, note="просрочка по сроку")
            work_orders.update(o["id"], overdue_notified=1)
            txt = (f"⏰ *ПРОСРОЧЕНА* заявка №{o['number']}\n"
                   f"🛠 {o.get('problem') or '—'}\n🏢 {o.get('point') or '—'}\n"
                   f"🗓 Срок был: {o.get('deadline_text') or '—'}\n"
                   f"👷 Исполнитель: {o.get('executor_name') or '—'}")
            await _say(context, o.get("executor_tg"), txt.replace("*", ""))
            await _say(context, o.get("group_chat_id"), txt.replace("*", ""))
            for aid in ADMIN_IDS:
                await _say(context, aid, txt.replace("*", ""))
    except Exception as e:
        logger.error(f"Контроль сроков заявок: {e}")


# ─── Проверка заявок в группе ────────────────────────────────────────────────

async def zayavka_watch(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Если сообщение оформлено как «Заявка…», проверяет обязательные поля.
    При нехватке данных — просит дополнить прямо в группе."""
    msg = update.message
    if not msg:
        return
    text = msg.text or msg.caption or ""
    if not orders_intake.is_zayavka(text):
        return
    fields = orders_intake.parse_zayavka(text)
    has_photo = bool(msg.photo)
    missing = orders_intake.missing_fields(fields, has_photo)
    try:
        # 1) Неполная заявка — сразу просим дополнить
        if missing:
            await msg.reply_text(orders_intake.format_incomplete(missing), parse_mode="Markdown")
            return

        # 2) Определяем направление по описанию и куда попала заявка
        problem_text = f"{fields.get('description','')} {fields.get('point','')}"
        need = orders_routing.classify_problem(problem_text)
        here_dir, here_brand = orders_routing.group_direction(msg.chat.title or "")
        brand = orders_routing.detect_brand(fields.get("point", "")) or (
            here_brand if here_brand != "any" else None)

        # 3) Заявка не в ту группу — подсказываем адрес
        if need and here_dir and need != here_dir:
            target = orders_routing.expected_group(need, brand)
            await msg.reply_text(
                f"↪️ *Заявка не в эту группу.*\n"
                f"Похоже, это «{orders_routing.direction_name(need)}».\n"
                f"Пожалуйста, направьте её в группу «{target}».\n"
                f"Исполнитель: {orders_routing.executor_line(need)}",
                parse_mode="Markdown",
            )
            return

        # 4) Всё верно — регистрируем заявку и передаём исполнителю в личку
        assigned = need or here_dir
        author = msg.from_user
        execs = users_db.executors_for_direction(assigned) if assigned else []
        ex = execs[0] if execs else None
        o = work_orders.create(
            direction=assigned,
            point=fields.get("point"),
            problem=fields.get("description"),
            priority=fields.get("priority", orders_intake.PRIORITY_DEFAULT),
            deadline_text=fields.get("deadline"),
            group_chat_id=msg.chat_id,
            group_msg_id=msg.message_id,
            author_tg=author.id if author else None,
            author_name=(author.full_name if author else ""),
            executor_tg=ex["telegram_id"] if ex else None,
            executor_name=(ex.get("full_name") if ex else None),
        )
        extra = ""
        if assigned:
            extra += f"\n🧭 Направление: {orders_routing.direction_name(assigned)}"
        if ex:
            delivered = await notify_executor(context, o)
            extra += f"\n👷 Исполнитель: {ex.get('full_name')}"
            extra += ("\n📨 Уведомление отправлено исполнителю."
                      if delivered else "\n⚠️ Не удалось доставить уведомление исполнителю.")
        elif assigned:
            extra += f"\n👷 Исполнитель: {orders_routing.executor_line(assigned)}"
            extra += "\n⚠️ Исполнитель ещё не зарегистрирован в боте (нужен /start и роль)."
        await msg.reply_text(
            orders_intake.format_accepted(fields, number=o["number"]) + extra,
            parse_mode="Markdown")
    except Exception as e:
        logger.error(f"Ошибка обработки заявки: {e}")


# ─── Единый шаблон заявки в группах ──────────────────────────────────────────

def _is_admin(uid) -> bool:
    return uid in ADMIN_IDS


async def on_bot_added(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """При добавлении бота в группу публикует шаблон оформления заявки."""
    upd = update.my_chat_member
    if not upd or upd.chat.type not in ("group", "supergroup"):
        return
    if upd.new_chat_member.status not in ("member", "administrator"):
        return
    try:
        await context.bot.send_message(chat_id=upd.chat.id,
                                       text=orders_template.TEMPLATE_MESSAGE,
                                       parse_mode="Markdown")
        logger.info(f"Шаблон заявки отправлен в группу «{upd.chat.title}»")
    except Exception as e:
        logger.error(f"Не удалось отправить шаблон в {upd.chat.id}: {e}")


async def shablon_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """/shablon — разослать шаблон во все известные группы (только админ)."""
    uid = update.effective_user.id if update.effective_user else 0
    if not _is_admin(uid):
        await update.message.reply_text("⛔ Команда доступна только администратору.")
        return
    groups = orders_template.known_groups()
    if not groups:
        await update.message.reply_text("Пока нет известных групп.")
        return
    ok = fail = 0
    for chat_id, title in groups:
        try:
            await context.bot.send_message(chat_id=chat_id,
                                           text=orders_template.TEMPLATE_MESSAGE,
                                           parse_mode="Markdown")
            ok += 1
        except Exception as e:
            fail += 1
            logger.error(f"Шаблон в «{title}»: {e}")
    await update.message.reply_text(f"✅ Шаблон отправлен в {ok} групп(ы). Ошибок: {fail}")


# ─── Запуск ──────────────────────────────────────────────────────────────────

def main():
    users_db.init_db(ADMIN_IDS)
    work_orders.init_db()
    uccp_orders.init_db()

    app = (
        ApplicationBuilder()
        .token(TELEGRAM_TOKEN)
        .connect_timeout(30)
        .read_timeout(60)
        .write_timeout(120)
        .pool_timeout(30)
        .get_updates_read_timeout(60)
        .build()
    )

    # /start открыт всем (там же идёт идентификация), остальное — по правам
    app.add_handler(CommandHandler("start", start))
    app.add_handler(CommandHandler("new", guard(users_db.F_UCCP)(new_task_command)))
    app.add_handler(CommandHandler("tasks", guard(users_db.F_REPORTS)(list_tasks_cmd)))
    app.add_handler(CommandHandler("report", guard(users_db.F_REPORTS)(report_cmd)))
    app.add_handler(CommandHandler("find", guard(users_db.F_DOCS)(docs_search_cmd)))
    app.add_handler(CommandHandler("docs", guard(users_db.F_DOCS)(docs_recent_cmd)))
    app.add_handler(CommandHandler("export", guard(users_db.F_REPORTS)(export_cmd)))
    app.add_handler(CommandHandler("iiko_check", guard(users_db.F_IIKO)(iiko_check_command)))
    app.add_handler(CommandHandler("likvidnost", guard(users_db.F_IIKO)(liquidity_command)))
    app.add_handler(CommandHandler("vhodnye", guard(users_db.F_IIKO)(incoming_prices_command)))
    app.add_handler(CommandHandler("vhodnye_izm", guard(users_db.F_IIKO)(incoming_changes_command)))
    app.add_handler(CommandHandler("svodka", guard(users_db.F_REPORTS)(svodka_command)))

    # Управление пользователями и меню сотрудника
    app.add_handler(CallbackQueryHandler(user_admin_callback, pattern="^usr:"))
    app.add_handler(CallbackQueryHandler(my_orders_callback, pattern="^emp:myorders$"))
    app.add_handler(CallbackQueryHandler(employee_callback, pattern="^emp:"))
    app.add_handler(CallbackQueryHandler(order_callback, pattern="^ord:"))
    app.add_handler(CallbackQueryHandler(guard(users_db.F_REPORTS)(handle_confirm), pattern="^confirm_"))
    app.add_handler(CallbackQueryHandler(guard(users_db.F_REPORTS)(handle_callback)))

    # Ответы исполнителя (срок/стоимость/комментарий) — перехватываем первыми
    app.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND,
        executor_text_entry), group=-1)

    # Личка: фото → PDF, текст → задачи (только для тех, кому это разрешено)
    app.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & (filters.PHOTO | filters.Document.ALL),
        guard(users_db.F_DOCS)(handle_photo)))
    app.add_handler(MessageHandler(
        filters.ChatType.PRIVATE & filters.TEXT & ~filters.COMMAND,
        guard(users_db.F_UCCP)(handle_message)))

    # Группы: сохраняем всю переписку для анализа
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & filters.TEXT & ~filters.COMMAND, log_group_message))

    # Группы: проверка заявок (шаблон «Заявка…») — текст и подписи к фото
    app.add_handler(MessageHandler(
        filters.ChatType.GROUPS & (filters.TEXT | filters.CAPTION) & ~filters.COMMAND,
        zayavka_watch), group=1)

    # Шаблон заявки: при добавлении в группу и по команде админа
    app.add_handler(CommandHandler("shablon", shablon_command))
    app.add_handler(ChatMemberHandler(on_bot_added, ChatMemberHandler.MY_CHAT_MEMBER))

    if IIKO_SERVER_URL:
        hour, minute = (int(p) for p in IIKO_CHECK_TIME.split(":"))
        app.job_queue.run_daily(iiko_scheduled_check, time=time(hour=hour, minute=minute))

        lh, lm = (int(p) for p in IIKO_LIQUIDITY_TIME.split(":"))
        app.job_queue.run_daily(liquidity_report_scheduled, time=time(hour=lh, minute=lm))

        app.job_queue.run_daily(incoming_price_changes_scheduled, time=time(hour=hour, minute=minute))

    # Контроль сроков заявок
    app.job_queue.run_repeating(order_deadline_job, interval=900, first=60)

    # Ежедневный отчёт по группам
    if REPORT_CHAT_ID:
        gh, gm = (int(p) for p in GROUP_REPORT_TIME.split(":"))
        app.job_queue.run_daily(group_report_scheduled, time=time(hour=gh, minute=gm))

    # Запускаем health check в фоне
    threading.Thread(target=start_health_server, daemon=True).start()

    global _bot_healthy
    _bot_healthy = True
    logger.info("🤖 Агент УЦЦП запущен")
    app.run_polling()


if __name__ == "__main__":
    main()
