"""
Анализ переписки рабочих групп через Claude API.
Формирует структурированный отчёт: задачи, договорённости, ответственные,
сроки, нерешённые вопросы, важные сообщения, статусы.
"""

import os
import requests

ANTHROPIC_API_KEY = os.getenv("ANTHROPIC_API_KEY", "")
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", "claude-sonnet-5")
API_URL = "https://api.anthropic.com/v1/messages"

SYSTEM_PROMPT = """Ты — операционный аналитик. Тебе дают переписку рабочего чата за день.
Проанализируй её и составь краткий деловой отчёт на русском языке строго по разделам:

📌 ОСНОВНЫЕ ЗАДАЧИ
— перечисли задачи, которые обсуждались/ставились (кратко, по пунктам).

🤝 ДОГОВОРЁННОСТИ
— к чему пришли, какие решения приняты.

👤 ОТВЕТСТВЕННЫЕ И СРОКИ
— кто за что отвечает и к какому сроку (если указано). Формат: «Задача — Имя — срок».

📊 СТАТУСЫ ЗАДАЧ
— ✅ Выполнено / 🔄 В работе / ⏰ Просрочено или под угрозой срыва.
   Определяй статус по контексту переписки.

❓ НЕРЕШЁННЫЕ ВОПРОСЫ
— что осталось без ответа, требует решения.

⚠️ ВАЖНЫЕ СООБЩЕНИЯ
— ключевые/срочные моменты, на которые стоит обратить внимание руководителю.

Правила:
- Пиши сжато и по делу, без воды.
- Если раздел пустой — напиши «— нет».
- Не выдумывай факты, опирайся только на переписку.
- Имена бери из переписки как есть.
"""


def analyze_messages(messages: list, chat_title: str, day: str) -> str:
    """messages — список dict с полями user_name, text, created_at."""
    if not ANTHROPIC_API_KEY:
        return "⚠️ Не задан ANTHROPIC_API_KEY — анализ недоступен."

    if not messages:
        return f"📭 За {day} в чате «{chat_title}» сообщений не было."

    # Собираем переписку в текст
    lines = []
    for m in messages:
        t = (m.get("created_at") or "")[11:16]  # HH:MM
        name = m.get("user_name") or "?"
        text = m.get("text") or ""
        lines.append(f"[{t}] {name}: {text}")
    conversation = "\n".join(lines)

    # Ограничиваем объём (защита от переполнения)
    if len(conversation) > 60000:
        conversation = conversation[-60000:]

    user_msg = (
        f"Чат: «{chat_title}»\nДата: {day}\nВсего сообщений: {len(messages)}\n\n"
        f"ПЕРЕПИСКА:\n{conversation}"
    )

    resp = requests.post(
        API_URL,
        headers={
            "x-api-key": ANTHROPIC_API_KEY,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": CLAUDE_MODEL,
            "max_tokens": 2000,
            "system": SYSTEM_PROMPT,
            "messages": [{"role": "user", "content": user_msg}],
        },
        timeout=120,
    )
    resp.raise_for_status()
    data = resp.json()
    return "".join(block.get("text", "") for block in data.get("content", []))
