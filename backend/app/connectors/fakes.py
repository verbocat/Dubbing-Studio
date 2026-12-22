"""Deterministic fake connectors. First-class: power the whole test suite and zero-spend demos.

cfg["mode"]: ok | slow | fail | garbage | wrong_length   (and cfg["delay_s"] for slow)
"""
from __future__ import annotations

import hashlib
import re
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np

from app.audio import ff
from app.connectors.base import (
    BackTranslation,
    ContentProfile,
    CueIn,
    Delivery,
    LLMConnector,
    PermanentError,
    SeparationConnector,
    SepResult,
    SpeakerProfile,
    TranscriptionConnector,
    TranscriptResult,
    TransientError,
    TranslationConnector,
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
from app.services.languages import get_language, normalize, script_ranges

EN = ("welcome to the show we have a lot to talk about today and I think you will enjoy every minute of it "
      "so please sit back relax and listen closely because this story starts with a small town and a big idea").split()
HI = ("नमस्ते आप सभी का स्वागत है आज हमारे पास बात करने के लिए बहुत कुछ है और मुझे लगता है कि आपको यह पसंद आएगा "
      "तो आराम से बैठिए और ध्यान से सुनिए क्योंकि यह कहानी एक छोटे शहर और एक बड़े विचार से शुरू होती है").split()
BANKS = {"en": EN, "hi": HI}


def _bank(dst: str) -> list[str]:
    """Test words for any language: real sample words for English and Hindi, made-up words in the language's own
    script for the rest (so the script check and subtitles behave as they would with real text)."""
    code = normalize(dst)
    if code in BANKS:
        return BANKS[code]
    rr = script_ranges(code)
    if not rr or get_language(code).script == "Latin":
        return EN
    lo, hi = rr[0]
    return ["".join(chr(lo + (_h(w + str(i)) % (hi - lo + 1))) for i in range(max(2, len(w) // 2))) for w in EN]


def _h(s: str) -> int:
    return int(hashlib.md5(s.encode()).hexdigest()[:8], 16)


class _Fake:
    def _mode(self) -> str:
        return self.cfg.get("mode", "ok")

    def _faults(self) -> None:
        m = self._mode()
        if m == "slow":
            time.sleep(float(self.cfg.get("delay_s", 0.5)))
        if m == "fail":
            raise TransientError("fake connector failure")


class FakeSeparation(_Fake, SeparationConnector):
    name = "fake"

    def separate(self, audio_path, out_dir, progress=None, cancelled=None) -> SepResult:
        self._faults()
        out = Path(out_dir)
        out.mkdir(parents=True, exist_ok=True)
        v, b = out / "vocals.wav", out / "background.wav"
        if progress:
            progress(0.1)
        ff.ffmpeg(["-i", audio_path, "-af", "highpass=f=300", str(v)], cancelled=cancelled)
        if progress:
            progress(0.6)
        ff.ffmpeg(["-i", audio_path, "-af", "lowpass=f=300", str(b)], cancelled=cancelled)
        if self._mode() == "garbage":
            ff.write_wav(v, np.zeros((SR, 2), dtype=np.float32))
        if progress:
            progress(1.0)
        return SepResult(vocals=str(v), background=str(b), device="fake")


class FakeTranscription(_Fake, TranscriptionConnector):
    """Energy-based speech finder + canned words, so any real clip yields a plausible transcript."""

    name = "fake"

    def transcribe(self, audio_path, language, diarize=True) -> TranscriptResult:
        self._faults()
        # Round trip on a generated clip: the sidecar holds what the fake TTS 'said'.
        side = Path(str(audio_path) + ".txt")
        data = ff.read_wav(audio_path, 16000, mono=True)[:, 0]
        dur = int(len(data) * 1000 / 16000)
        if side.exists():
            txt = side.read_text(encoding="utf-8").split()
            n = max(1, len(txt))
            return TranscriptResult(words=[
                Word(text=w, start_ms=int(dur * i / n), end_ms=int(dur * (i + 1) / n), confidence=0.97)
                for i, w in enumerate(txt)], language=language)
        hop = 160
        e = np.sqrt(np.convolve(data**2, np.ones(hop) / hop, "same"))[::hop]
        thr = max(0.01, float(e.max()) * 0.15) if len(e) else 1
        active = e > thr
        regions, start, gap = [], None, 0
        for i, a in enumerate(active):
            if a and start is None:
                start = i
            if a:
                gap = 0
            elif start is not None:
                gap += 1
                if gap > 40:  # 0.4 s of silence ends a region
                    regions.append((start * 10, (i - gap) * 10))
                    start = None
        if start is not None:
            regions.append((start * 10, len(active) * 10))
        bank = _bank(language)
        words: list[Word] = []
        k = 0
        for ri, (a, b) in enumerate(regions):
            if b - a < 250:
                continue
            spk = f"speaker_{(ri // 2) % 2}" if diarize else "speaker_0"
            n = max(2, int((b - a) / 1000 * 2.6))
            for j in range(n):
                s = a + (b - a) * j // n
                en = a + (b - a) * (j + 1) // n - 30
                w = bank[k % len(bank)]
                k += 1
                words.append(Word(text=w + ("." if j == n - 1 else ""), start_ms=s, end_ms=en, speaker=spk, confidence=0.95))
        return TranscriptResult(words=words, language=language, has_diarization=diarize)


class FakeTranslation(_Fake, TranslationConnector):
    name = "fake"

    def translate(self, cues, src, dst, glossary) -> list[str]:
        self._faults()
        bank = _bank(dst)
        out = []
        for c in cues:
            ws = c.text.split()
            tr = []
            for w in ws:
                if re.search(r"\d", w) or w[:1].isupper() and len(w) > 1:
                    tr.append(w)  # numbers and names preserved
                else:
                    tr.append(bank[_h(w) % len(bank)])
            for g in glossary:
                pass
            text = " ".join(tr)
            if c.max_chars and self._mode() == "ok" and len(text) > c.max_chars * 3:
                text = text[: c.max_chars * 3]
            out.append(text)
        if self._mode() == "garbage":
            return ["" for _ in cues]
        return out


class FakeLLM(_Fake, LLMConnector):
    name = "fake"

    def shorten(self, text, target_chars, language, mode="shorten", tone="", context=None, glossary=None, n=1, hint="", source=""):
        self._faults()
        text = strip_tags(text)
        outs = []
        for i in range(n):
            if mode == "lengthen":
                outs.append((text + " " + " ".join(_bank(language)[:3 + i]))[: max(target_chars, len(text))])
                continue
            tgt = int(target_chars * (0.92 - 0.05 * i))
            if len(text) <= tgt:
                outs.append(text)
                continue
            cut = text[:tgt].rsplit(" ", 1)[0] or text[:tgt]
            outs.append(cut.rstrip(",;:") )
        return outs

    def analyze_delivery(self, audio_path, text, translation, context, profile) -> Delivery:
        self._faults()
        t = translation or text
        if "!" in t:
            return Delivery(emotion="excited", intensity=2, pace="fast", volume="normal", tags=["excited"], confidence=0.7)
        if "?" in t:
            return Delivery(emotion="curious", intensity=1, pace="normal", tags=["curious"], confidence=0.65)
        return Delivery(emotion="neutral", intensity=1, pace="normal", confidence=0.6)

    def back_translate(self, source, translation, src, dst) -> BackTranslation:
        self._faults()
        bad = "[[BAD]]" in translation or not translation.strip()
        return BackTranslation(back_text=source if not bad else "", fidelity=0.35 if bad else 0.95,
                               issues=["meaning lost"] if bad else [])

    def content_profile(self, script, clips=None) -> ContentProfile:
        self._faults()
        return ContentProfile(tone="neutral", summary="test video", confidence=0.5, source="ai")  # no opinion: casting tests stay stable

    def speaker_profile(self, audio_path, sample_text, context="", clips=None, production=None) -> SpeakerProfile:
        return SpeakerProfile(gender="female" if _h(sample_text) % 2 else "male", age="adult", tone="warm", confidence=0.9, source="ai",
                              profession="", voice_style="clear", casting_brief="a warm adult voice")

    def rank_voices(self, speaker, candidates, language) -> list[dict]:
        self._faults()
        return [{"id": c["id"], "reason": "fake helper keeps the local order"} for c in candidates[:3]]

    def transcribe_overlap(self, audio_path, speakers):
        return {s: f"(line {i + 1})" for i, s in enumerate(speakers)}


FAKE_VOICES = [
    ("fake_aarav", "Aarav", "male", True), ("fake_meera", "Meera", "female", True),
    ("fake_rohan", "Rohan", "male", False), ("fake_sara", "Sara", "female", False),
]


class FakeTTS(_Fake, TTSConnector):
    name = "fake"
    cost_per_unit_usd = 0.0

    def voice_caps(self, voice_id, model="") -> VoiceCaps:
        tags = next((t for v, _, _, t in FAKE_VOICES if v == voice_id), True)
        return VoiceCaps(supports_tags=tags, supports_rate=True, supports_pitch=False, supports_style_prompt=False)

    def adapt_text(self, req: TTSRequest) -> str:
        caps = self.voice_caps(req.voice_id)
        text = req.text
        if caps.supports_tags and req.delivery and req.delivery.tags:
            text = "".join(f"[{t}] " for t in req.delivery.tags[:2]) + text
        return text

    def synthesize(self, req: TTSRequest, out_path: str) -> TTSResult:
        self._faults()
        plain = strip_tags(req.text)
        cps = float(self.cfg.get("cps", 14.0))
        dur_s = max(0.3, len(plain) / cps) / max(0.5, req.rate)
        if self._mode() == "wrong_length":
            dur_s *= float(self.cfg.get("stretch", 2.5))
        if self._mode() == "garbage":
            plain_said = "zzz qqq"
        else:
            plain_said = plain
        n = int(dur_s * SR)
        t = np.arange(n) / SR
        f0 = 110 + (_h(req.voice_id) % 120) + req.pitch * 5
        syl = 0.5 + 0.5 * np.sin(2 * np.pi * 4.5 * t)  # ~syllable rhythm
        sig = sum(np.sin(2 * np.pi * f0 * k * t) / k for k in (1, 2, 3, 4)) * 0.18 * syl
        sig = (sig * np.minimum(1, np.minimum(t, dur_s - t) * 40)).astype(np.float32)
        ff.write_wav(out_path, sig[:, None])
        Path(str(out_path) + ".txt").write_text(plain_said, encoding="utf-8")
        return TTSResult(wav_path=out_path, duration_ms=int(dur_s * 1000), applied_rate=req.rate, sent_text=self.adapt_text(req))


FAKE_VOICE_LOOK = {"fake_aarav": ("adult", "warm calm narration"), "fake_meera": ("adult", "warm friendly"),
                   "fake_rohan": ("young", "energetic playful youthful"), "fake_sara": ("young", "cheerful energetic bright")}


class FakeVoices(_Fake, VoiceProvider):
    name = "fake"

    def __init__(self, **cfg):
        super().__init__(**cfg)
        self._clones: set[str] = set()

    def list_voices(self, language="", filters=None) -> list[VoiceInfo]:
        self._faults()
        out = []
        langs = ["en", "hi"] + ([normalize(language)] if language and normalize(language) not in ("en", "hi") else [])  # test voices speak any language
        for vid, name, g, tags in FAKE_VOICES:
            age, style = FAKE_VOICE_LOOK.get(vid, ("adult", ""))
            out.append(VoiceInfo(provider="fake", provider_voice_id=vid, name=name, languages=langs, gender=g,
                                 age=age, style=style, accent="neutral", licence="test voice",
                                 caps=VoiceCaps(supports_tags=tags, supports_rate=True)))
        return [v for v in out if not language or normalize(language) in v.languages]

    def add_to_account(self, provider_voice_id: str, name: str = "") -> str:
        return provider_voice_id

    def create_clone(self, name, sample_paths, language, consent_ref) -> str:
        if not consent_ref:
            raise PermanentError("Consent is required before cloning a voice.")
        if self._mode() == "fail":
            raise PermanentError("fake clone failure")
        vid = "fakeclone_" + hashlib.md5((name + consent_ref).encode()).hexdigest()[:10]
        self._clones.add(vid)
        return vid

    def delete_clone(self, provider_voice_id: str) -> None:
        self._clones.discard(provider_voice_id)


_ = (Callable, subprocess, CueIn)
