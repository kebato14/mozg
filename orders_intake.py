"""
Приём и валидация заявок из рабочих групп.

Заявка распознаётся по шаблону: сообщение (или подпись к фото) начинается со
слова «Заявка» либо содержит #заявка. Поля задаются строками «Ключ: значение».
Обязательные поля: торговая точка, описание проблемы, срок.
Фото/видео — по желанию.
Приоритет по умолчанию «средний», исполнитель необязателен.

Самодостаточный модуль: без Telegram/сети, легко тестируется.
"""

import re

# Синонимы ключей → внутреннее поле
FIELD_ALIASES = {
    "point": ["точка", "торговая точка", "тт", "заведение", "объект", "кафе"],
    "description": ["проблема", "описание", "суть", "что случилось", "неисправность"],
    "priority": ["приоритет", "срочность"],
    "deadline": ["срок", "дедлайн", "срок выполнения", "когда", "дата"],
    "assignee": ["исполнитель", "ответственный", "мастер"],
}

# Человеческие названия для сообщения о недостающем
LABELS = {
    "point": "торговую точку",
    "description": "описание проблемы",
    "deadline": "срок выполнения",
    "photo": "фото",
    "priority": "приоритет",
    "assignee": "исполнителя",
}

REQUIRED = ["point", "description", "deadline"]  # фото/видео — необязательно

PRIORITY_DEFAULT = "средний"
PRIORITIES = ["низкий", "средний", "высокий", "критический"]

_TRIGGER = re.compile(r"^\s*(#?\s*за[яйи]вка)\b", re.IGNORECASE)

# обратный индекс: слово-ключ → поле
_KEY_TO_FIELD = {}
for _f, _aliases in FIELD_ALIASES.items():
    for _a in _aliases:
        _KEY_TO_FIELD[_a] = _f


def is_zayavka(text: str) -> bool:
    """True, если текст/подпись оформлены как заявка."""
    return bool(text and _TRIGGER.match(text.strip()))


def parse_zayavka(text: str) -> dict:
    """Разбирает поля заявки из строк вида «Ключ: значение». Возвращает {field: value}."""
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
    # нормализация приоритета
    if "priority" in fields:
        p = fields["priority"].lower()
        fields["priority"] = next((x for x in PRIORITIES if x in p), fields["priority"])
    return fields


def missing_fields(fields: dict, has_photo: bool) -> list:
    """Список недостающих ОБЯЗАТЕЛЬНЫХ полей (внутренние коды)."""
    miss = []
    for f in REQUIRED:
        if f == "photo":
            if not has_photo:
                miss.append("photo")
        elif not fields.get(f):
            miss.append(f)
    return miss


def format_incomplete(missing: list) -> str:
    labels = [LABELS.get(m, m) for m in missing]
    return (
        "⚠️ *Заявка оформлена не полностью.*\n"
        f"Пожалуйста, добавьте недостающие данные: {', '.join(labels)}.\n"
        "После этого заявка будет принята в работу."
    )


def format_accepted(fields: dict, number: str = None) -> str:
    head = f"✅ *Заявка принята в работу*" + (f" — №{number}" if number else "")
    lines = [head]
    if fields.get("point"):
        lines.append(f"🏢 Точка: {fields['point']}")
    if fields.get("description"):
        lines.append(f"🛠 Проблема: {fields['description']}")
    lines.append(f"⚡ Приоритет: {fields.get('priority', PRIORITY_DEFAULT)}")
    if fields.get("deadline"):
        lines.append(f"🗓 Срок: {fields['deadline']}")
    if fields.get("assignee"):
        lines.append(f"👤 Исполнитель: {fields['assignee']}")
    return "\n".join(lines)
