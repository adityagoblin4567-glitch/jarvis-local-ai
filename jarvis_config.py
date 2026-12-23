"""Shared config & .env loader for all Jarvis Phase 1-4 modules.

Zero external dependencies; never hardcodes secrets or personal data.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Dict

JARVIS_DIR = Path(os.environ.get("JARVIS_DIR", Path(__file__).resolve().parent)).resolve()
ENV_PATH = JARVIS_DIR / ".env"
CONFIG_DIR = JARVIS_DIR / "config"
LOGS_DIR = JARVIS_DIR / "logs"
UPLOADS_DIR = JARVIS_DIR / "uploads"
HUD_DIR = JARVIS_DIR / "hud"

for _d in (CONFIG_DIR, LOGS_DIR, UPLOADS_DIR, HUD_DIR):
    _d.mkdir(parents=True, exist_ok=True)

_ENV_CACHE: Dict[str, str] = {}
_ENV_MTIME: float = 0.0


def load_env(force: bool = False) -> Dict[str, str]:
    """Load key=value pairs from .env without overriding real os.environ."""
    global _ENV_CACHE, _ENV_MTIME
    if not ENV_PATH.exists():
        return dict(os.environ)
    mtime = ENV_PATH.stat().st_mtime
    if not force and _ENV_CACHE and mtime == _ENV_MTIME:
        merged = dict(_ENV_CACHE)
        merged.update(os.environ)
        return merged

    parsed: Dict[str, str] = {}
    for raw in ENV_PATH.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        v = v.strip().strip('"').strip("'")
        if k:
            parsed[k] = v
    _ENV_CACHE = parsed
    _ENV_MTIME = mtime
    merged = dict(parsed)
    merged.update(os.environ)
    return merged


def get_env(key: str, default: str = "") -> str:
    return load_env().get(key, default)


def get_int(key: str, default: int) -> int:
    try:
        return int(get_env(key, str(default)))
    except ValueError:
        return default


def get_float(key: str, default: float) -> float:
    try:
        return float(get_env(key, str(default)))
    except ValueError:
        return default


def get_bool(key: str, default: bool = False) -> bool:
    raw = get_env(key, "true" if default else "false").strip().lower()
    return raw in ("1", "true", "yes", "on")


def load_json_config(filename: str, default):
    path = CONFIG_DIR / filename
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return default

