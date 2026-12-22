"""ElevenLabs connectors: Scribe (transcription), TTS (eleven_v3 / eleven_v4 tags), voices + cloning.

NOTE: written against the public API docs; NOT exercised with a real key in this build. Run scripts/smoke_real.py.
Key comes from ELEVENLABS_API_KEY (never logged).
"""
from __future__ import annotations

import os
import re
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
from app.services.languages import normalize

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
        if diarize and self.cfg.get("diarization_threshold"):  # 0.1-0.4: lower = more speakers told apart (default about 0.22)
            data["diarization_threshold"] = str(self.cfg["diarization_threshold"])
        if language and language != "auto":  # empty or "auto": Scribe detects the language itself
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


FALLBACK_RATE = 24000  # every plan
HIFI_RATE = 44100  # full band (voice up to ~20 kHz instead of 12 kHz); some plans refuse it, then FALLBACK_RATE is used


class ElevenLabsTTS(TTSConnector):
    name = "elevenlabs_tts"
    cost_per_unit_usd = 0.30 / 1000  # per character (approximate)
    concurrency = 4
    _rate_refused = False  # set once the service refused HIFI_RATE for this account (per process)

    def _out_rate(self) -> int:
        """Sample rate to ask for: connectors.yaml elevenlabs_tts.sample_rate (default 44100), unless refused before."""
        try:
            want = int(self.cfg.get("sample_rate", HIFI_RATE))
        except (TypeError, ValueError):
            want = HIFI_RATE
        if want not in (16000, 22050, 24000, 44100, 48000):
            want = HIFI_RATE
        return FALLBACK_RATE if (want != FALLBACK_RATE and ElevenLabsTTS._rate_refused) else want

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
        lang = normalize(req.language) if req.language and req.language != "auto" else ""
        if lang:  # tells the model which language the text is in (eleven_v3 and the multilingual models take ISO 639-1 codes)
            body["language_code"] = lang
        rate_hz = self._out_rate()
        with _client(self.timeout_s) as c:
            def post():
                return c.post(f"/v1/text-to-speech/{req.voice_id}", params={"output_format": f"pcm_{rate_hz}"}, json=body)

            r = post()
            if rate_hz != FALLBACK_RATE and r.status_code in (400, 401, 403, 422) and "format" in r.text.lower():
                # the account's plan does not allow the full-band format: remember that and use 24 kHz (a refused call is not billed)
                ElevenLabsTTS._rate_refused = True
                rate_hz = FALLBACK_RATE
                r = post()
            if r.status_code in (400, 422) and "language" in r.text.lower() and "language_code" in body:
                body.pop("language_code")  # this model or language does not take the hint: say it without it (a rejected call is not billed)
                r = post()
            r = _check(r)
        pcm = np.frombuffer(r.content, dtype="<i2").astype(np.float32) / 32768.0
        x = soxr.resample(pcm, rate_hz, SR, quality="HQ")[:, None]
        ff.write_wav(out_path, x)
        return TTSResult(wav_path=out_path, duration_ms=int(len(x) * 1000 / SR), applied_rate=body["voice_settings"]["speed"], sent_text=sent)


# ElevenLabs library age words. Our speaker ages map onto them (the library has no "child": young is the nearest).
LIBRARY_AGE = {"child": "young", "kid": "young", "teen": "young", "young": "young", "adult": "middle_aged", "middle_aged": "middle_aged",
               "senior": "old", "old": "old", "elderly": "old"}
AUTO_NAME = re.compile(r"^nd_[A-Za-z0-9]{4,12}$")  # the placeholder name older builds gave a library voice when adding it


def is_placeholder_name(name: str) -> bool:
    return bool(AUTO_NAME.match(name or ""))


def _uniq(xs) -> list[str]:
    out: list[str] = []
    for x in xs:
        x = str(x or "").strip().lower()
        if x and x not in out:
            out.append(x)
    return out


class ElevenLabsVoices(VoiceProvider):
    name = "elevenlabs_voices"
    MAX_ACCOUNT_PAGES = 20  # 100 voices a page: far more than any account holds

    def health(self):
        return _health()

    def _info(self, v: dict, shared: bool = False) -> VoiceInfo:
        lab = v.get("labels") or {}
        share = v.get("sharing") or {}
        verified = [x.get("language", "") for x in v.get("verified_languages") or [] if isinstance(x, dict)]
        primary = (v.get("language") or lab.get("language") or "").lower()
        langs = _uniq([primary, *verified])  # one entry per language (the service lists a language once per model)
        name = v.get("name", "")
        if is_placeholder_name(name) and share.get("name"):  # a library voice added under a placeholder: show its real name
            name = share["name"]
        bits = [lab.get("descriptive", v.get("descriptive", "")), lab.get("use_case", v.get("use_case", "")), lab.get("description", ""),
                v.get("description", "") or share.get("description", "")]
        return VoiceInfo(
            provider="elevenlabs", provider_voice_id=v.get("voice_id", ""), name=name or v.get("voice_id", ""),
            languages=langs, primary_language=primary, gender=(lab.get("gender") or v.get("gender") or "").lower(),
            age=(lab.get("age") or v.get("age") or "").lower(), accent=lab.get("accent") or v.get("accent") or "",
            style=" ".join(str(x) for x in bits if x)[:300],
            preview_url=v.get("preview_url") or "", licence=("library voice: check licence" if shared else "account voice"),
            caps=VoiceCaps(supports_tags=True, supports_rate=True), needs_add_to_account=shared,
            use_case=str(lab.get("use_case") or v.get("use_case") or "").lower(), descriptive=str(lab.get("descriptive") or v.get("descriptive") or "").lower())

    def _account(self, c: httpx.Client, q: str = "") -> list[VoiceInfo]:
        """Every voice in the account, page by page."""
        out: list[VoiceInfo] = []
        token = None
        for _ in range(self.MAX_ACCOUNT_PAGES):
            params = {"page_size": 100, "search": q or None, "next_page_token": token}
            body = _check(c.get("/v2/voices", params={k: v for k, v in params.items() if v})).json()
            out += [self._info(v) for v in body.get("voices", [])]
            token = body.get("next_page_token")
            if not body.get("has_more") or not token:
                break
        return out

    def _library_page(self, c: httpx.Client, language: str, f: dict, page: int) -> tuple[list[VoiceInfo], bool]:
        # most used in the past year first: a proven voice beats the newest upload
        params = {"page_size": max(1, min(int(f.get("page_size") or 100), 100)), "page": page, "sort": f.get("sort") or "usage_character_count_1y",
                  "language": language or None, "gender": f.get("gender"), "age": LIBRARY_AGE.get(str(f.get("age") or "").lower(), f.get("age")),
                  "accent": f.get("accent"), "use_cases": f.get("use_case"), "descriptives": f.get("descriptive"), "search": f.get("q")}
        body = _check(c.get("/v1/shared-voices", params={k: v for k, v in params.items() if v not in (None, "")})).json()
        out: list[VoiceInfo] = []
        for v in body.get("voices", []):
            vi = self._info(v, shared=True)
            vi.provider_voice_id = f'{v.get("public_owner_id")}/{v.get("voice_id")}'
            if v.get("is_added_by_user"):
                vi.account_voice_id = v.get("voice_id", "")
            out.append(vi)
        return out, bool(body.get("has_more"))

    def list_voices(self, language="", filters=None) -> list[VoiceInfo]:
        """The account's own voices; with filters["library"] the first page of the public library instead."""
        f = filters or {}
        with _client(self.timeout_s) as c:
            if f.get("library"):
                return self._library_page(c, language, f, 0)[0]
            return self._account(c, f.get("q", ""))

    def search_library(self, language="", filters=None, page=0) -> tuple[list[VoiceInfo], bool]:
        with _client(self.timeout_s) as c:
            return self._library_page(c, language, filters or {}, max(0, int(page)))

    def add_to_account(self, provider_voice_id: str, name: str = "") -> str:
        if "/" not in provider_voice_id:
            return provider_voice_id
        owner, vid = provider_voice_id.split("/", 1)
        with _client(self.timeout_s) as c:
            r = _check(c.post(f"/v1/voices/add/{owner}/{vid}", json={"new_name": (name or f"Library voice {vid[:8]}")[:100]}))
        try:
            return r.json().get("voice_id") or vid
        except ValueError:
            return vid

    def preview_audio(self, preview_url: str, out_path: str) -> bool:
        """The voice's public preview clip (free, no credits). The key goes only to ElevenLabs' own address."""
        if not preview_url.startswith("https://"):
            return False
        host = httpx.URL(preview_url).host or ""
        headers = {"xi-api-key": _key()} if host == "elevenlabs.io" or host.endswith(".elevenlabs.io") else {}
        with httpx.Client(timeout=20, follow_redirects=True, headers=headers) as c:
            r = _check(c.get(preview_url))
        Path(out_path).write_bytes(r.content)
        return bool(r.content)

    def rename_voice(self, voice_id: str, new_name: str) -> None:
        """Rename a voice in the account (free metadata edit, no generation)."""
        with _client(self.timeout_s) as c:
            _check(c.post(f"/v1/voices/{voice_id}/edit", data={"name": new_name[:100]}))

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
