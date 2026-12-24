"""settings.py - small user settings (language, graphics card), stored next to the scan cache."""

from __future__ import annotations

import json
import os
import sys


def cache_path() -> str:
    env = os.environ.get("PHOTO_DEDUP_CACHE")
    if env:
        return env
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
        return os.path.join(base, "PhotoDeduplicator", "cache.db")
    return os.path.join(os.path.expanduser("~"), ".cache", "photo_deduplicator", "cache.db")


def folder() -> str:
    return os.path.dirname(os.path.abspath(cache_path()))


def load() -> dict:
    try:
        with open(os.path.join(folder(), "settings.json"), "r", encoding="utf-8") as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save(**values) -> None:
    try:
        data = load()
        data.update(values)
        os.makedirs(folder(), exist_ok=True)
        with open(os.path.join(folder(), "settings.json"), "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, indent=2)
    except Exception:
        pass  # not critical
