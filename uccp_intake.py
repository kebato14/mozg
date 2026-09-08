"""
Разбор и проверка заявок для УЦЦП (подаются в личке боту).

Формат:
    ЗАЯВКА ДЛЯ УЦЦП
    Заявка: что необходимо сделать
    Точка: к какой торговой точке / объекту относится
    Срок: до какой даты и времени

Все три поля обязательны. «Кто оставил заявку» бот подставляет сам
из профиля верифицированного сотрудника.
"""

import re

FIELD_ALIASES = {
    "task": ["заявка", "задача", "что сделать", "описание", "суть"],
    "point": ["точка", "торговая точка", "объект", "заведение", "тт"],
    "deadline": ["срок", "дедлайн", "срок выполнения", "когда", "до"],
}

LABELS = {
    "task": "описание заявки (что необходимо сделать)",
    "point": "торговую точку / объект",
    "deadline": "срок выполнения",
}

REQUIRED = ["task", "point", "deadline"]

TEMPLATE = (
    "📋 *Заявка для УЦЦП*\n\nСкопируйте, заполните и отправьте одним сообщением 👇\n"
    "```\nЗАЯВКА ДЛЯ УЦЦП\nЗаявка:\nТочка:\nСрок:\n```\n"
    "Все три поля обязательны. Поле «Кто оставил заявку» бот заполнит автоматически."
)

# триггер: в первой строке должно быть «УЦЦП»
_TRIGGER = re.compile(r"^\s*[^\n]*уццп", re.IGNORECASE)

_KEY_TO_FIELD = {}
for _f, _aliases in FIELD_ALIASES.items():
    for _a in _aliases:
        _KEY_TO_FIELD[_a] = _f


def is_uccp(text: str) -> bool:
    """Заявка для УЦЦП распознаётся по слову «УЦЦП» в первой строке."""
    return bool(text and _TRIGGER.match(text.strip()))


def parse(text: str) -> dict:
    fields = {}
    if not text:
        return fields
    for raw in text.splitlines():
        if ":" not in raw:
            continue
        key, _, value = raw.partition(":")
        key = key.strip().lower().lstrip("#").strip()
        value = value.strip()
        if not value:
            continue
        field = _KEY_TO_FIELD.get(key)
        if field and field not in fields:
            fields[field] = value
    return fields


def missing_fields(fields: dict) -> list:
    return [f for f in REQUIRED if not fields.get(f)]


def format_incomplete(missing: list) -> str:
    labels = [LABELS[m] for m in missing]
    return (
        "⚠️ *Заявка не принята — заполнены не все обязательные поля.*\n"
        f"Добавьте: {', '.join(labels)}.\n\n"
        "Отправьте заявку заново в формате:\n"
        "```\nЗАЯВКА ДЛЯ УЦЦП\nЗаявка:\nТочка:\nСрок:\n```"
    )


def format_accepted(o: dict) -> str:
    return (
        f"✅ *Заявка для УЦЦП принята* — №{o['number']}\n\n"
        f"📝 Заявка: {o['task']}\n"
        f"🏢 Точка: {o['point']}\n"
        f"🗓 Срок: {o['deadline_text']}\n"
        f"👤 Кто оставил: {o['author_name']}"
    )
