"""Runtime-adjustable settings (budget caps, kill switch) persisted in data/runtime.json."""
from __future__ import annotations

import json

from app.core.config import get_settings

KEYS = {"daily_budget_usd": float, "project_budget_usd": float, "kill_switch": bool, "workspace_consent": bool}


def _file():
    return get_settings().data_dir / "runtime.json"


def load() -> None:
    s = get_settings()
    f = _file()
    if f.exists():
        for k, v in json.loads(f.read_text()).items():
            if k in KEYS:
                setattr(s, k, KEYS[k](v))


def update(changes: dict) -> dict:
    s = get_settings()
    for k, v in changes.items():
        if k in KEYS:
            setattr(s, k, KEYS[k](v))
    _file().write_text(json.dumps({k: getattr(s, k) for k in KEYS}))
    return {k: getattr(s, k) for k in KEYS}


def current() -> dict:
    s = get_settings()
    return {k: getattr(s, k) for k in KEYS}
