"""Delivery notes: validation and provider adaptation helpers. Delivery lives in segment data only."""
from __future__ import annotations

from app.connectors.base import Delivery
from app.core.text import ALLOWED_TAG, sanitize

EMOTION_TAGS = ["neutral", "happy", "sad", "angry", "excited", "whispers", "laughs", "sighs", "curious", "sarcastic", "fearful", "calm"]
PACES = ("slow", "normal", "fast")
VOLUMES = ("whisper", "normal", "shout")


def clean(d: dict | None, source: str = "human") -> dict:
    d = d or {}
    tags = []
    for t in d.get("tags", []):
        t = sanitize(str(t)).strip("[]").lower()[:30]
        if t and ALLOWED_TAG.match(f"[{t}]"):
            tags.append(t)
    out = Delivery(
        emotion=sanitize(str(d.get("emotion", "neutral")))[:30] or "neutral",
        intensity=max(0, min(3, int(d.get("intensity", 1) or 0))),
        pace=d.get("pace") if d.get("pace") in PACES else "normal",
        volume=d.get("volume") if d.get("volume") in VOLUMES else "normal",
        notes=sanitize(str(d.get("notes", "")))[:300], tags=tags[:6], source=source,
        confidence=float(d.get("confidence", 1.0 if source == "human" else 0.5)),
    )
    return out.model_dump()


def effective(d: dict | None, min_conf: float = 0.4) -> Delivery:
    """Low-confidence AI delivery defaults to neutral."""
    if not d:
        return Delivery()
    dd = Delivery(**{k: v for k, v in d.items() if k in Delivery.model_fields})
    if dd.source == "ai" and dd.confidence < min_conf:
        return Delivery()
    return dd


def rate_hint(d: Delivery) -> float:
    return {"slow": 0.92, "normal": 1.0, "fast": 1.08}[d.pace]
