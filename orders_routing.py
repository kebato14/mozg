"""
Маршрутизация заявок по направлениям: определение типа проблемы
(сантехника / ремонт оборудования / электрика), исполнителя и нужной группы.

Источник правды по направлениям, группам и исполнителям. Классификация —
по ключевым словам (без ИИ), поэтому быстро и без затрат на API.
"""

import re

# ─── Направления и исполнители ───────────────────────────────────────────────

DIRECTIONS = {
    "plumbing": {
        "name": "Сантехнические работы",
        "keywords": [
            "сантех", "труб", "вода", "воды", "водо", "канализ", "смесител",
            "кран", "засор", "течь", "протеч", "утечк", "унитаз", "раковин",
            "слив", "бойлер", "водонагрев", "капает", "подтекает", "напор",
        ],
        "executor": {"name": "Асрор", "username": "@asrormoose", "phone": ""},
    },
    "equipment": {
        "name": "Т.О. и текущий ремонт оборудования",
        "keywords": [
            "оборуд", "обор-", "т.о", "тех.обслуж", "техобслуж", "печь", "печк",
            "гриль", "холодильник", "морозил", "витрин", "миксер", "тестомес",
            "фритюр", "плита", "плиту", "жарочн", "пароконвект",
            "слайсер", "блендер", "льдогенератор", "конвектор", "не работает аппарат",
            "вытяжк", "вентиляц", "кондиционер", "сплит", "компрессор", "мойка посуды",
            "посудомо", "тэн", "термостат", "агрегат", "аппарат",
        ],
        "executor": {"name": "Алишер (мастер Moose)", "username": "", "phone": "+992 985 154 270"},
    },
    "electric": {
        "name": "Электромонтажные работы",
        "keywords": [
            "электр", "провод", "розетк", "свет", "освещ", "щиток", "автомат",
            "напряж", "кабель", "лампа", "лампоч", "выключател", "замыкан",
            "искрит", "фаза", "нет тока", "вырубает", "коротит",
        ],
        "executor": {"name": "Назрулло (электрик)", "username": "", "phone": "+992 551 005 104"},
    },
    "it": {
        "name": "IT-обслуживание",
        "keywords": [
            "интернет", "wi-fi", "wifi", "вайфай", "роутер", "сеть", "сети",
            "компьютер", "ноутбук", "принтер", "чек", "чеков", "касса", "кассовый",
            "терминал", "эквайринг", "программа", "iiko", "айко", "сервер",
            "камера", "видеонаблюден", "монитор", "клавиатур", "сканер", "1с",
        ],
        "executor": {"name": "Абдурасул (IT)", "username": "", "phone": "+992 987 108 080"},
    },
    "coffee": {
        "name": "Техподдержка кофемашин",
        "keywords": [
            "кофемашин", "кофе-машин", "кофе машин", "кофемолк", "кофеварк",
            "эспрессо", "капучинатор", "портафильтр", "холдер", "бариста",
            "не варит кофе", "не льет кофе", "не льёт кофе",
        ],
        "executor": {"name": "Мурод", "username": "", "phone": "+992 918 925 630"},
    },
}

# ─── Рабочие группы (по названию чата) ────────────────────────────────────────
# brand: moose | hd | any
GROUPS = [
    {"title": "Услуги сантехника Мус и Цех Кондитерка", "direction": "plumbing", "brand": "moose"},
    {"title": "Услуги сантехника ХД и Пекарня",          "direction": "plumbing", "brand": "hd"},
    {"title": "Т.О./Тек.ремонт обор-ия Мус",             "direction": "equipment", "brand": "moose"},
    {"title": "Т.О./Тек.ремонт оборуд-ия ХД",            "direction": "equipment", "brand": "hd"},
    {"title": "Услуга электрика Мус/Цех кондитерка",     "direction": "electric",  "brand": "moose"},
    {"title": "Услуга электрика ХД/Офиса/Пекарня",       "direction": "electric",  "brand": "hd"},
    {"title": "IT мусс/Цех Кондитерки",                  "direction": "it",        "brand": "moose"},
    {"title": "Услуга IT ХД/Цех Пекарни",                "direction": "it",        "brand": "hd"},    {"title": "Техподдержка Кофемашин",                  "direction": "coffee",    "brand": "any"},
]

BRAND_NAMES = {"moose": "Moose", "hd": "Hotdogger", "any": ""}


def _norm(s: str) -> str:
    return (s or "").lower().replace("ё", "е")


def classify_problem(text: str):
    """Определяет направление по описанию проблемы. Возвращает ключ или None."""
    t = _norm(text)
    best, best_hits = None, 0
    for key, d in DIRECTIONS.items():
        hits = sum(1 for kw in d["keywords"] if kw in t)
        if hits > best_hits:
            best, best_hits = key, hits
    return best


def detect_brand(text: str):
    """Определяет бренд по тексту (точка/название). moose | hd | None."""
    t = _norm(text)
    if any(w in t for w in ("moose", "мус", "мусс")):
        return "moose"
    if any(w in t for w in ("hotdogger", "hd", "хотдоггер", "хд", "пекарн")):
        return "hd"
    return None


def _key(s: str) -> str:
    """Нормализация названия для сравнения: только буквы/цифры в нижнем регистре."""
    return "".join(ch for ch in _norm(s) if ch.isalnum())


def group_direction(chat_title: str):
    """По названию группы определяет (direction, brand).

    Сначала ищет точное совпадение с настроенными группами (тогда бренд берётся
    из конфига), иначе — эвристика по ключевым словам в названии.
    """
    k = _key(chat_title)
    if k:
        for g in GROUPS:
            gk = _key(g["title"])
            if k == gk or k in gk or gk in k:
                return g["direction"], g["brand"]

    t = _norm(chat_title)
    direction = None
    if "сантех" in t:
        direction = "plumbing"
    elif "электрик" in t or "электро" in t:
        direction = "electric"
    elif "обор" in t or "т.о" in t or "ремонт обор" in t:
        direction = "equipment"
    elif re.search(r"\bit\b", t) or "айти" in t:
        direction = "it"
    return direction, (detect_brand(chat_title) or "any")


def expected_group(direction: str, brand: str = None):
    """Возвращает название группы для направления (с учётом бренда, если есть)."""
    candidates = [g for g in GROUPS if g["direction"] == direction]
    if not candidates:
        return None
    if brand:
        for g in candidates:
            if g["brand"] == brand:
                return g["title"]
    # электрика (any) или бренд не определён — берём первую/any
    for g in candidates:
        if g["brand"] == "any":
            return g["title"]
    return candidates[0]["title"]


def executor_line(direction: str) -> str:
    ex = DIRECTIONS[direction]["executor"]
    if not ex.get("name"):
        return "не назначен — уточните у руководителя"
    parts = [ex["name"]]
    if ex.get("username"):
        parts.append(ex["username"])
    if ex.get("phone"):
        parts.append(ex["phone"])
    return " · ".join(parts)


def direction_name(direction: str) -> str:
    return DIRECTIONS[direction]["name"]
