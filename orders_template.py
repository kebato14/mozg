"""
Единый шаблон оформления заявки: информационное сообщение для рабочих групп.

Бот публикует его при добавлении в новую группу, а администратор может
разослать во все известные группы командой /shablon.
"""

import os
import sqlite3

_DATA_DIR = os.getenv("DATA_DIR", os.path.dirname(__file__))
REGISTRY_DB = os.path.join(_DATA_DIR, "registry.db")

TEMPLATE_MESSAGE = (
    "📋 *Как оформлять заявки в этой группе*\n\n"
    "Пишите заявку строго по шаблону — бот зафиксирует её и передаст исполнителю:\n"
    "```\n"
    "ЗАЯВКА\n"
    "Точка:\n"
    "Проблема:\n"
    "Приоритет: высокий / средний / низкий\n"
    "Срок: дата и время выполнения\n"
    "Исполнитель:\n"
    "Фото/видео: при наличии\n"
    "```\n"
    "⚠️ *Обязательно:* Точка, Проблема и Срок. Фото/видео — по желанию.\n"
    "Если чего-то не хватает — бот напишет в группе и попросит дополнить.\n"
    "Если заявка не по профилю этой группы — бот подскажет, куда её направить."
)


def known_groups() -> list:
    """Все группы, которые бот уже видел: [(chat_id, title)]."""
    if not os.path.exists(REGISTRY_DB):
        return []
    conn = sqlite3.connect(REGISTRY_DB)
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT chat_id, MAX(chat_title) AS t FROM group_messages GROUP BY chat_id"
        ).fetchall()
    except sqlite3.OperationalError:
        return []
    finally:
        conn.close()
    return [(r["chat_id"], r["t"] or str(r["chat_id"])) for r in rows]
