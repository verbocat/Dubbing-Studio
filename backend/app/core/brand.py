"""Keep outside service names out of everything a user can read.

Users only ever see Dubbing Studio / Noun branding. Code, config, logs and the database keep the real connector
names (elevenlabs_tts, gemini, ...) because engineers need them; text that goes to the screen (error details, job
errors, health notes) passes through scrub() first. Centroid is Noun's own service, so it may be named.
"""
from __future__ import annotations

import re

# Longest / most specific first: "ElevenLabs Scribe" must become one phrase, not "voice engine transcription".
_RULES: list[tuple[re.Pattern[str], str]] = [(re.compile(p, re.I), r) for p, r in [
    (r"\bhttps?://\S*(?:elevenlabs|googleapis|google|gemini|generativelanguage)\S*", "the service address"),
    (r"\b(?:api\.)?elevenlabs\.io\b", "the voice service"),
    (r"\bElevenLabs[\s_-]*Scribe\b|\bScribe(?:[\s_-]*v\d+)?\b", "the transcription service"),
    (r"\beleven_(?:multilingual_|turbo_|flash_)?v\d+(?:_\w+)?\b|\bEleven\s+(?:Multilingual\s+|Turbo\s+|Flash\s+)?v\d+\b", "the voice model"),
    (r"\bElevenLabs(?:'s?)?\b|\bEleven[\s_-]?Labs\b|\belevenlabs_\w+", "the voice service"),
    (r"\bGemini[\s_-]*TTS\b|\bChirp[\s_-]*\d*(?:[\s_-]*HD)?\b", "the voice service"),
    (r"\bgemini[\w.-]*\b", "the AI helper"),
    (r"\bGoogle[\s_-]*(?:Cloud[\s_-]*)?(?:Speech[\s_-]*to[\s_-]*Text|STT)(?:[\s_-]*v\d+)?\b|\bgoogle_stt\b", "the transcription service"),
    (r"\bGoogle[\s_-]*(?:Cloud[\s_-]*)?Translat\w*(?:[\s_-]*v\d+)?\b|\bgoogle_translate\b", "the translation service"),
    (r"\bgoogle_tts\b", "the voice service"),
    (r"\bgoogle[\s_-]*auth\b|\bgoogle\b(?:_\w+)?", "the cloud service"),
    (r"\b(?:ht)?demucs\w*\b", "the voice separation"),
    (r"\bInworld\b", "the voice separation"),
    (r"\bOpenAI\b|\bWhisper\b", "the AI service"),
]]

# Connector ids -> names a user may see (admin pages, cost tables, voice details).
LABELS: dict[str, str] = {
    "fake": "Built-in test service (free)",
    "local_demucs": "Studio voice separation",
    "local_inworld": "Studio voice separation (alternative)",
    "remote_http": "Remote voice separation",
    "elevenlabs_scribe": "Studio transcription",
    "google_stt": "Studio transcription (alternative)",
    "centroid": "Centroid translation",
    "centroid_dub": "Centroid dubbing engine",
    "google_translate": "Studio translation (alternative)",
    "gemini": "Studio AI helper",
    "elevenlabs_tts": "Studio voice engine",
    "google_tts": "Studio voice engine (alternative)",
    "elevenlabs_voices": "Studio voice library",
    "elevenlabs": "Studio voice library",
    "google_voices": "Studio voice library (alternative)",
    "google": "Studio voice library (alternative)",
}


def scrub(text: str | None) -> str:
    """Replace outside service names in text meant for users. None stays ''."""
    if not text:
        return text or ""
    out = text
    for pat, rep in _RULES:
        out = pat.sub(rep, out)
    out = re.sub(r"\b(the [a-z ]+?)( \1)+\b", r"\1", out)  # "the voice service the voice service" -> once
    if out != text and out[:1].islower() and text[:1].isupper():
        out = out[:1].upper() + out[1:]  # a message that started with a name still starts with a capital
    return out


def label(name: str | None) -> str:
    """User-facing name of a connector id ('elevenlabs_tts' -> 'Studio voice engine')."""
    n = (name or "").strip()
    if n in LABELS:
        return LABELS[n]
    base = n.split(":")[-1]  # call-log rows say "tts:elevenlabs_tts"
    if base in LABELS:
        return LABELS[base]
    return scrub(n)
