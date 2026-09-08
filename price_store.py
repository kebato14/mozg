"""Хранение последних известных цен закупки по продуктам (JSON-снимок на диске)."""

import json
import os

_DATA_DIR = os.getenv("DATA_DIR", ".")
_SNAPSHOT_PATH = os.path.join(_DATA_DIR, "price_snapshot.json")


def load_snapshot() -> dict:
    if not os.path.exists(_SNAPSHOT_PATH):
        return {}
    with open(_SNAPSHOT_PATH, "r", encoding="utf-8") as f:
        return json.load(f)


def save_snapshot(snapshot: dict):
    os.makedirs(_DATA_DIR, exist_ok=True)
    with open(_SNAPSHOT_PATH, "w", encoding="utf-8") as f:
        json.dump(snapshot, f, ensure_ascii=False, indent=2)


# ─── Универсальные именованные снимки ────────────────────────────────────────

def load(name: str) -> dict:
    p = os.path.join(_DATA_DIR, name)
    if not os.path.exists(p):
        return {}
    with open(p, "r", encoding="utf-8") as f:
        return json.load(f)


def save(name: str, data: dict):
    os.makedirs(_DATA_DIR, exist_ok=True)
    with open(os.path.join(_DATA_DIR, name), "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
