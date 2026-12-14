"""ElevenLabs connectors: Scribe (transcription), TTS (eleven_v3 / eleven_v4 tags), voices + cloning.

NOTE: written against the public API docs; NOT exercised with a real key in this build. Run scripts/smoke_real.py.
Key comes from ELEVENLABS_API_KEY (never logged).
"""
from __future__ import annotations

import os
from pathlib import Path

import httpx
import numpy as np
import soxr

from app.audio import ff
from app.connectors.base import (
    AudioEvent,
    PermanentError,
    TranscriptionConnector,
    TranscriptResult,
    TransientError,
    TTSConnector,
    TTSRequest,
    TTSResult,
    VoiceCaps,
    VoiceInfo,
    VoiceProvider,
    Word,
)
from app.core.text import strip_tags
from app.core.timebase import SR
from app.services import tone

BASE = "https://api.elevenlabs.io"
TAG_MODELS = ("eleven_v3", "eleven_v4")


def _key() -> str:
    k = os.environ.get("ELEVENLABS_API_KEY", "")
    if not k:
        raise PermanentError("ELEVENLABS_API_KEY is not set. Add it to your .env file.")
    return k


def _check(r: httpx.Response) -> httpx.Response:
    if r.status_code in (408, 409, 425, 429) or r.status_code >= 500:
        raise TransientError(f"ElevenLabs temporary error {r.status_code}")
    if r.status_code >= 400:
        raise PermanentError(f"ElevenLabs rejected the request ({r.status_code}): {r.text[:200]}")
    return r


def _client(timeout: float) -> httpx.Client:
    return httpx.Client(base_url=BASE, headers={"xi-api-key": _key()}, timeout=timeout)


def _health() -> dict:
    ok = bool(os.environ.get("ELEVENLABS_API_KEY"))
    return {"ok": ok, "detail": "key present" if ok else "ELEVENLABS_API_KEY missing"}  # no paid call


class ElevenLabsScribe(TranscriptionConnector):
    name = "elevenlabs_scribe"
    cost_per_unit_usd = 0.40 / 3600  # per audio second (approximate; verify against your plan)

    def health(self):
        return _health()

    def transcribe(self, audio_path, language, diarize=True) -> TranscriptResult:
        data = {"model_id": self.cfg.get("model", "scribe_v2"), "diarize": str(diarize).lower(),
                "timestamps_granularity": "word", "tag_audio_events": "true"}
        if language:
            data["language_code"] = language
        with _client(self.timeout_s * 10) as c, open(audio_path, "rb") as f:
            r = _check(c.post("/v1/speech-to-text", data=data, files={"file": (Path(audio_path).name, f, "audio/wav")}))
        j = r.json()
        words, events = [], []
        for w in j.get("words", []):
            s, e = int(w.get("start", 0) * 1000), int(w.get("end", 0) * 1000)
            if w.get("type") == "audio_event":
                events.append(AudioEvent(label=w.get("text", ""), start_ms=s, end_ms=e))
            elif w.get("type", "word") == "word":
                lp = w.get("logprob")
                words.append(Word(text=w["text"], start_ms=s, end_ms=e, speaker=w.get("speaker_id") or "speaker_0",
                                  confidence=float(np.exp(lp)) if lp is not None else 1.0))
        return TranscriptResult(words=words, events=events, language=j.get("language_code", language), has_diarization=diarize)


_SOUNDS = (("laugh", "ha ha ha"), ("chuckle", "heh heh"), ("giggle", "hee hee"), ("sigh", "hah"), ("gasp", "oh"),
           ("cough", "ahem"), ("scream", "ah"), ("cry", "hmm"), ("sob", "hmm"))


def _sound_for(tag_text: str) -> str:
    low = tag_text.lower()
    return next((s for k, s in _SOUNDS if k in low), "hmm")


class ElevenLabsTTS(TTSConnector):
    name = "elevenlabs_tts"
    cost_per_unit_usd = 0.30 / 1000  # per character (approximate)
    concurrency = 4

    def health(self):
        return _health()

    def _model(self, m: str = "") -> str:
        return m or self.cfg.get("model", "eleven_v3")

    def voice_caps(self, voice_id, model="") -> VoiceCaps:
        tags = self._model(model) in TAG_MODELS
        return VoiceCaps(supports_tags=tags, supports_rate=True, supports_ssml=False)

    def adapt_text(self, req: TTSRequest) -> str:
        text = strip_tags(req.text)
        if not text and req.text.strip():  # a sound line such as "[laughs]": the tag IS the text
            if not self.voice_caps(req.voice_id, req.model).supports_tags:
                raise PermanentError("This voice model cannot perform sounds like [laughs]. Use eleven_v3 or later, or keep the original sound.")
            return f"{req.text.strip()} {_sound_for(req.text)}"  # the service rejects a line that is only a tag
        for p in req.pronunciations:  # respelling fallback (provider dictionaries need a pre-created locator)
            if p.get("word") and p.get("say"):
                text = text.replace(p["word"], p["say"])
        if self.voice_caps(req.voice_id, req.model).supports_tags and req.delivery:
            d = req.delivery
            text = "".join(f"[{t}] " for t in tone.tags_for(d)) + tone.punctuate(text, d)
        return text

    def synthesize(self, req: TTSRequest, out_path: str) -> TTSResult:
        sent = self.adapt_text(req)
        body = {"text": sent, "model_id": self._model(req.model),
                "voice_settings": {"speed": max(0.7, min(1.2, req.rate))}}
        if req.delivery:  # angry and shouted lines must not come out casual: let the voice act (see services/tone.py)
            tagged = self._model(req.model) in TAG_MODELS
            stab = tone.stability(req.delivery, tagged)
            if stab is not None:
                body["voice_settings"]["stability"] = stab
            if not tagged and (sty := tone.style(req.delivery)):
                body["voice_settings"]["style"] = sty
        if req.language and self._model(req.model) not in TAG_MODELS:
            body["language_code"] = req.language
        with _client(self.timeout_s) as c:
            r = _check(c.post(f"/v1/text-to-speech/{req.voice_id}", params={"output_format": "pcm_24000"}, json=body))
        pcm = np.frombuffer(r.content, dtype="<i2").astype(np.float32) / 32768.0
        x = soxr.resample(pcm, 24000, SR, quality="HQ")[:, None]
        ff.write_wav(out_path, x)
        return TTSResult(wav_path=out_path, duration_ms=int(len(x) * 1000 / SR), applied_rate=body["voice_settings"]["speed"], sent_text=sent)


class ElevenLabsVoices(VoiceProvider):
    name = "elevenlabs_voices"

    def health(self):
        return _health()

    def _info(self, v: dict, shared: bool = False) -> VoiceInfo:
        lab = v.get("labels") or {}
        langs = [v["language"]] if v.get("language") else [x.get("language", "") for x in v.get("verified_languages", [])]
        return VoiceInfo(
            provider="elevenlabs", provider_voice_id=v.get("voice_id", ""), name=v.get("name", ""),
            languages=[x for x in langs if x], gender=lab.get("gender", v.get("gender", "")),
            age=lab.get("age", v.get("age", "")), accent=lab.get("accent", v.get("accent", "")),
            style=" ".join(str(x) for x in (lab.get("descriptive", v.get("descriptive", "")), lab.get("use_case", v.get("use_case", "")),
                                            lab.get("description", ""), v.get("description", "")) if x)[:300],
            preview_url=v.get("preview_url", ""), licence=("library voice: check licence" if shared else "account voice"),
            caps=VoiceCaps(supports_tags=True, supports_rate=True), needs_add_to_account=shared)

    def list_voices(self, language="", filters=None) -> list[VoiceInfo]:
        f = filters or {}
        out: list[VoiceInfo] = []
        with _client(self.timeout_s) as c:
            r = _check(c.get("/v2/voices", params={"search": f.get("q", ""), "page_size": 100}))
            out += [self._info(v) for v in r.json().get("voices", [])]
            if f.get("library"):
                # most used in the past year first: a proven voice beats the newest upload. Age is scored here, not asked of the service.
                params = {"page_size": 100, "sort": "usage_character_count_1y", "language": language or None, "gender": f.get("gender"),
                          "age": f.get("age"), "accent": f.get("accent"), "use_cases": f.get("use_case"), "search": f.get("q")}
                r = _check(c.get("/v1/shared-voices", params={k: v for k, v in params.items() if v}))
                for v in r.json().get("voices", []):
                    vi = self._info(v, shared=True)
                    vi.provider_voice_id = f'{v.get("public_owner_id")}/{v.get("voice_id")}'
                    out.append(vi)
        return out

    def add_to_account(self, provider_voice_id: str) -> str:
        if "/" not in provider_voice_id:
            return provider_voice_id
        owner, vid = provider_voice_id.split("/", 1)
        with _client(self.timeout_s) as c:
            _check(c.post(f"/v1/voices/add/{owner}/{vid}", json={"new_name": f"nd_{vid[:8]}"}))
        return vid

    def create_clone(self, name, sample_paths, language, consent_ref) -> str:
        if not consent_ref:
            raise PermanentError("Consent is required before cloning a voice.")
        files = [("files", (Path(p).name, open(p, "rb"), "audio/wav")) for p in sample_paths]
        try:
            with _client(self.timeout_s * 3) as c:
                r = _check(c.post("/v1/voices/add", data={"name": name, "remove_background_noise": "false"}, files=files))
        finally:
            for _, (_, fh, _) in files:
                fh.close()
        return r.json()["voice_id"]

    def delete_clone(self, provider_voice_id: str) -> None:
        with _client(self.timeout_s) as c:
            r = c.delete(f"/v1/voices/{provider_voice_id}")
            if r.status_code != 404:
                _check(r)
