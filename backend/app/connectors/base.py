"""Connector interfaces (Pydantic in/out) and the shared runtime: timeout, retry, circuit breaker,
concurrency limits, content-hash cache, cost logging and the budget guard.

Pipeline code only ever talks to these interfaces, never to a vendor SDK.
"""
from __future__ import annotations

import hashlib
import json
import random
import threading
import time
from abc import ABC, abstractmethod
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field, field_validator
from sqlalchemy import func

from app.core.config import get_settings
from app.core.errors import ApiError
from app.db.base import session_scope
from app.models import ConnectorCall
from app.models.core import now

# ---------------------------------------------------------------- errors


class TransientError(Exception):
    """Retry-able (timeouts, 429, 5xx)."""


class CircuitOpen(TransientError):
    """The connector's circuit breaker is open: the job is retried later rather than failed outright."""


class PermanentError(Exception):
    """Do not retry (bad request, auth, invalid media)."""


class BudgetExceeded(ApiError):
    def __init__(self, detail: str = "The spending limit for this project or day has been reached."):
        super().__init__(402, detail, "budget_exceeded")


# ---------------------------------------------------------------- data models


class Word(BaseModel):
    text: str
    start_ms: int
    end_ms: int
    speaker: str = "speaker_0"
    confidence: float = 1.0


class AudioEvent(BaseModel):
    label: str
    start_ms: int
    end_ms: int


class TranscriptResult(BaseModel):
    words: list[Word]
    events: list[AudioEvent] = []
    language: str = ""
    has_diarization: bool = True
    overlaps: list[tuple[int, int]] = []


class SepResult(BaseModel):
    vocals: str
    background: str
    device: str = "cpu"


class CueIn(BaseModel):
    id: str
    text: str
    max_chars: int = 0
    context_before: list[str] = []
    context_after: list[str] = []
    start_ms: int = 0  # optional timing and speaker, used by providers that translate for dubbing (e.g. Centroid)
    end_ms: int = 0
    speaker: str = ""
    speaker_gender: str = ""


class Delivery(BaseModel):
    emotion: str = "neutral"
    intensity: int = Field(1, ge=0, le=3)
    pace: str = "normal"  # slow|normal|fast
    volume: str = "normal"  # whisper|normal|shout
    notes: str = ""
    tags: list[str] = []
    source: str = "ai"
    confidence: float = 0.5


class BackTranslation(BaseModel):
    back_text: str
    fidelity: float  # 0..1
    issues: list[str] = []


class SpeakerProfile(BaseModel):
    gender: str = ""
    age: str = ""
    tone: str = ""
    confidence: float = 0.0  # how sure the judge is (0 to 1)
    evidence: str = ""  # one short sentence: what told it (picture, voice, how the others address them...)
    source: str = ""  # "ai" or "pitch"

    @field_validator("gender", "age", mode="before")
    @classmethod
    def _plain(cls, v):
        v = str(v or "").strip().lower()
        return "" if v in ("unknown", "unsure", "none", "n/a", "neutral") else v

    @field_validator("confidence", mode="before")
    @classmethod
    def _conf(cls, v):
        try:
            return max(0.0, min(1.0, float(v)))
        except (TypeError, ValueError):
            return 0.0


class VoiceCaps(BaseModel):
    supports_tags: bool = False
    supports_style_prompt: bool = False
    supports_rate: bool = False
    supports_pitch: bool = False
    supports_ssml: bool = False


class VoiceInfo(BaseModel):
    provider: str
    provider_voice_id: str
    name: str
    languages: list[str] = []
    gender: str = ""
    age: str = ""
    accent: str = ""
    style: str = ""  # free words the service gives a voice: "warm, calm, narration"
    preview_url: str = ""
    licence: str = ""
    caps: VoiceCaps = VoiceCaps()
    needs_add_to_account: bool = False


class TTSRequest(BaseModel):
    text: str
    language: str
    voice_id: str  # provider voice id
    model: str = ""
    delivery: Delivery | None = None
    rate: float = 1.0
    pitch: float = 0.0
    target_ms: int = 0  # slot, informational (fakes use it for wrong-length tests)
    pronunciations: list[dict] = []


class TTSResult(BaseModel):
    wav_path: str  # 48 kHz mono WAV in a temp location (runtime moves it to the cache)
    duration_ms: int
    applied_rate: float = 1.0
    sent_text: str = ""


# ---------------------------------------------------------------- interfaces


class Connector(ABC):
    kind: str = ""
    name: str = ""
    cost_per_unit_usd: float = 0.0
    concurrency: int = 4
    timeout_s: float = 120.0

    def __init__(self, **cfg: Any):
        self.cfg = cfg

    def health(self) -> dict:  # no paid call
        return {"ok": True, "detail": "ready"}


class SeparationConnector(Connector):
    kind = "separation"

    @abstractmethod
    def separate(self, audio_path: str, out_dir: str, progress: Callable[[float], None] | None = None,
                 cancelled: Callable[[], bool] | None = None) -> SepResult: ...


class TranscriptionConnector(Connector):
    kind = "transcription"

    @abstractmethod
    def transcribe(self, audio_path: str, language: str, diarize: bool = True) -> TranscriptResult: ...


class TranslationConnector(Connector):
    kind = "translation"

    @abstractmethod
    def translate(self, cues: list[CueIn], src: str, dst: str, glossary: list[dict]) -> list[str]: ...


class LLMConnector(Connector):
    kind = "llm"

    @abstractmethod
    def shorten(self, text: str, target_chars: int, language: str, mode: str = "shorten", tone: str = "",
                context: list[str] | None = None, glossary: list[dict] | None = None, n: int = 1, hint: str = "") -> list[str]: ...

    @abstractmethod
    def analyze_delivery(self, audio_path: str | None, text: str, translation: str, context: list[str],
                         profile: SpeakerProfile | None) -> Delivery: ...

    @abstractmethod
    def back_translate(self, source: str, translation: str, src: str, dst: str) -> BackTranslation: ...

    @abstractmethod
    def speaker_profile(self, audio_path: str | None, sample_text: str, context: str = "", clips: list[str] | None = None) -> SpeakerProfile: ...

    def transcribe_overlap(self, audio_path: str, speakers: list[str]) -> dict[str, str]:  # assisted split
        return {}

    def adapt_dialogue(self, lines: list[dict], src: str, dst: str, glossary: list[dict] | None = None) -> dict[str, str]:
        """Rewrite literal translations the way a native speaker would say them (id -> text). Default: leave them as they are."""
        return {}


class TTSConnector(Connector):
    kind = "tts"

    @abstractmethod
    def synthesize(self, req: TTSRequest, out_path: str) -> TTSResult: ...

    @abstractmethod
    def voice_caps(self, voice_id: str, model: str = "") -> VoiceCaps: ...

    def adapt_text(self, req: TTSRequest) -> str:
        """Turn text + delivery into the provider's format (tags / style prompt / hints). Default: plain text."""
        return req.text


class VoiceProvider(Connector):
    kind = "voices"

    @abstractmethod
    def list_voices(self, language: str = "", filters: dict | None = None) -> list[VoiceInfo]: ...

    @abstractmethod
    def add_to_account(self, provider_voice_id: str) -> str: ...

    @abstractmethod
    def create_clone(self, name: str, sample_paths: list[str], language: str, consent_ref: str) -> str: ...

    @abstractmethod
    def delete_clone(self, provider_voice_id: str) -> None: ...


class OverlapSeparator(Connector):
    kind = "overlap"

    def split(self, audio_path: str, out_dir: str) -> list[str]:  # stub for a future speech-separation model
        raise PermanentError("No overlap separation model is configured.")


# ---------------------------------------------------------------- runtime


class CircuitBreaker:
    def __init__(self, threshold: int = 5, cooldown_s: float = 30.0):
        self.threshold, self.cooldown = threshold, cooldown_s
        self.failures, self.opened_at = 0, 0.0
        self.lock = threading.Lock()

    def check(self, name: str) -> None:
        with self.lock:
            if self.failures >= self.threshold:
                if time.time() - self.opened_at < self.cooldown:
                    raise CircuitOpen(f"{name} is temporarily unavailable after repeated errors. Try again shortly.")
                self.failures = self.threshold - 1  # half-open

    def ok(self) -> None:
        with self.lock:
            self.failures = 0

    def fail(self) -> None:
        with self.lock:
            self.failures += 1
            if self.failures >= self.threshold:
                self.opened_at = time.time()


_breakers: dict[str, CircuitBreaker] = {}
_sems: dict[str, threading.BoundedSemaphore] = {}
_glock = threading.Lock()


def _get(d: dict, key: str, make):
    with _glock:
        if key not in d:
            d[key] = make()
        return d[key]


def content_hash(*parts: Any) -> str:
    h = hashlib.sha256()
    for p in parts:
        h.update(json.dumps(p, sort_keys=True, default=str).encode())
    return h.hexdigest()


def file_hash(path: str | Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for c in iter(lambda: f.read(1 << 20), b""):
            h.update(c)
    return h.hexdigest()


def spend(project_id: str | None = None, since_hours: float | None = None) -> float:
    with session_scope() as s:
        q = s.query(func.coalesce(func.sum(ConnectorCall.cost_usd), 0.0)).filter(ConnectorCall.status == "ok")
        if project_id:
            q = q.filter(ConnectorCall.project_id == project_id)
        if since_hours:
            q = q.filter(ConnectorCall.created_at >= now() - timedelta(hours=since_hours))
        return float(q.scalar() or 0.0)


def guard_budget(estimate: float, project_id: str | None) -> None:
    cfg = get_settings()
    if cfg.kill_switch:
        raise BudgetExceeded("Paid services are switched off by an administrator.")
    if estimate <= 0:
        return
    if project_id and spend(project_id) + estimate > cfg.project_budget_usd:
        raise BudgetExceeded("This project has reached its spending limit. Ask an administrator to raise it.")
    if spend(since_hours=24) + estimate > cfg.daily_budget_usd:
        raise BudgetExceeded("The daily spending limit has been reached. Try again tomorrow or ask an administrator.")


def log_call(connector: str, op: str, status: str, *, units=0.0, cost=0.0, latency_ms=0, project_id=None, job_id=None):
    from sqlalchemy.exc import OperationalError

    for attempt in range(6):  # SQLite can be briefly busy while another thread commits
        try:
            with session_scope() as s:
                s.add(ConnectorCall(connector=connector, operation=op, units=units, cost_usd=cost, latency_ms=latency_ms,
                                    status=status, project_id=project_id, job_id=job_id))
            return
        except OperationalError:
            time.sleep(0.2 * (attempt + 1))


def cache_dir() -> Path:
    d = get_settings().data_dir / "cache"
    d.mkdir(parents=True, exist_ok=True)
    return d


def run_connector(
    c: Connector,
    op: str,
    fn: Callable[[], Any],
    *,
    cache_key: str | None = None,
    units: float = 0.0,
    est_cost: float | None = None,
    project_id: str | None = None,
    job_id: str | None = None,
    retries: int = 3,
    encode: Callable[[Any], bytes] | None = None,
    decode: Callable[[bytes], Any] | None = None,
) -> Any:
    """Wrap one connector call: cache -> budget -> breaker -> concurrency -> retry/backoff -> log."""
    name = f"{c.kind}:{c.name}"
    cost = est_cost if est_cost is not None else units * c.cost_per_unit_usd
    path = None
    if cache_key and encode and decode:
        cfg_hash = content_hash({k: v for k, v in c.cfg.items() if k != "token"})[:8]  # fault-injection modes must not share cache entries
        path = cache_dir() / f"{name.replace(':', '_')}_{op}_{cache_key[:40]}_{cfg_hash}"
        if path.exists():
            log_call(name, op, "cache_hit", project_id=project_id, job_id=job_id)
            return decode(path.read_bytes())
    try:
        guard_budget(cost, project_id)
    except BudgetExceeded:
        log_call(name, op, "blocked", project_id=project_id, job_id=job_id)
        raise
    br = _get(_breakers, name, CircuitBreaker)
    sem = _get(_sems, name, lambda: threading.BoundedSemaphore(max(1, c.concurrency)))
    br.check(name)
    attempt = 0
    t0 = time.time()
    while True:
        attempt += 1
        with sem:
            try:
                out = fn()
                br.ok()
                log_call(name, op, "ok", units=units, cost=cost, latency_ms=int((time.time() - t0) * 1000),
                         project_id=project_id, job_id=job_id)
                if path and encode:
                    tmp = path.with_suffix(".tmp")
                    tmp.write_bytes(encode(out))
                    tmp.replace(path)
                return out
            except TransientError:
                br.fail()
                if attempt >= retries:
                    log_call(name, op, "error", latency_ms=int((time.time() - t0) * 1000), project_id=project_id, job_id=job_id)
                    raise
            except Exception:
                log_call(name, op, "error", latency_ms=int((time.time() - t0) * 1000), project_id=project_id, job_id=job_id)
                raise
        time.sleep(min(8.0, (0.4 * 2 ** (attempt - 1))) * (0.5 + random.random()))
