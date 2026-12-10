"""Select connectors by configuration (connectors.yaml). Pipeline code never imports a vendor module."""
from __future__ import annotations

from app.connectors.base import Connector
from app.core.config import load_connector_config
from app.core.errors import ApiError

_CLASSES = {
    "separation": {"fake": "app.connectors.fakes:FakeSeparation", "local_demucs": "app.connectors.real.separation:LocalDemucs",
                   "local_inworld": "app.connectors.real.separation:LocalInworld", "remote_http": "app.connectors.real.separation:RemoteHttpSeparation"},
    "transcription": {"fake": "app.connectors.fakes:FakeTranscription", "elevenlabs_scribe": "app.connectors.real.elevenlabs:ElevenLabsScribe",
                      "google_stt": "app.connectors.real.google:GoogleSTT"},
    "translation": {"fake": "app.connectors.fakes:FakeTranslation", "google_translate": "app.connectors.real.google:GoogleTranslate",
                    "centroid": "app.connectors.real.centroid:CentroidTranslation"},
    "llm": {"fake": "app.connectors.fakes:FakeLLM", "gemini": "app.connectors.real.google:Gemini"},
    "tts": {"fake": "app.connectors.fakes:FakeTTS", "elevenlabs_tts": "app.connectors.real.elevenlabs:ElevenLabsTTS",
            "google_tts": "app.connectors.real.google:GoogleTTS"},
    "voices": {"fake": "app.connectors.fakes:FakeVoices", "elevenlabs_voices": "app.connectors.real.elevenlabs:ElevenLabsVoices",
               "google_voices": "app.connectors.real.google:GoogleVoices"},
}
_cache: dict[tuple[str, str], Connector] = {}
_override: dict[str, str] = {}
_extra: dict[str, dict] = {}


def set_extra(kind: str, **cfg) -> None:
    """Tests / fault injection: merge options (e.g. mode='slow') into the configured connector."""
    _extra[kind] = cfg
    _cache.clear()


def set_override(kind: str, name: str | None) -> None:
    """Tests / labs: force an implementation regardless of the yaml."""
    if name is None:
        _override.pop(kind, None)
    else:
        _override[kind] = name
    _cache.clear()


def reset() -> None:
    _override.clear()
    _extra.clear()
    _cache.clear()
    from app.connectors import base

    base._breakers.clear()


def configured_name(kind: str) -> str:
    cfg = load_connector_config()
    return _override.get(kind) or (cfg.get(kind) or {}).get("use") or "fake"


def get(kind: str, name: str | None = None, **extra) -> Connector:
    name = name or configured_name(kind)
    key = (kind, name + repr(sorted(extra.items())))
    if key not in _cache:
        spec = _CLASSES.get(kind, {}).get(name)
        if not spec:
            raise ApiError(400, f"The {kind} service '{name}' is not available. Check connectors.yaml.", "unknown_connector")
        mod, cls = spec.split(":")
        import importlib

        conf = dict(((load_connector_config().get(kind) or {}).get("options") or {}).get(name) or {})
        conf.update(_extra.get(kind, {}))
        conf.update(extra)
        _cache[key] = getattr(importlib.import_module(mod), cls)(**conf)
    return _cache[key]


def names(kind: str) -> list[str]:
    return list(_CLASSES[kind])


def health_all() -> list[dict]:
    out = []
    for kind in _CLASSES:
        name = configured_name(kind)
        try:
            h = get(kind, name).health()
        except Exception as e:  # noqa: BLE001
            h = {"ok": False, "detail": str(e)[:120]}
        out.append({"kind": kind, "name": name, **h})
    return out


def uses_external_services() -> bool:
    """True when any configured connector sends data outside this machine (i.e. is not a fake)."""
    return any(configured_name(k) != "fake" for k in _CLASSES)
