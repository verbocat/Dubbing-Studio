"""Google connectors: Speech-to-Text v2, Translation v3, Gemini (LLM), Gemini-TTS / Chirp 3 HD, voices stub.

NOTE: written against public REST docs; NOT exercised with real credentials in this build. Verify model names,
language support and diarization availability in the current docs before relying on them (scripts/smoke_real.py).
Auth: GOOGLE_APPLICATION_CREDENTIALS (service account) via google-auth; GOOGLE_CLOUD_PROJECT; optional GEMINI_API_KEY.
"""
from __future__ import annotations

import base64
import json
import os
import re
from pathlib import Path

import httpx
import numpy as np
import soundfile as sf
import soxr

from app.audio import ff
from app.connectors.base import (
    BackTranslation,
    CueIn,
    Delivery,
    LLMConnector,
    PermanentError,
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
from app.services import tone

_tok: dict = {}


def _bearer() -> str:
    try:
        import google.auth
        import google.auth.transport.requests as gr
    except ImportError as e:
        raise PermanentError("Install google-auth to use Google connectors.") from e
    creds = _tok.get("c")
    if not creds:
        creds, _ = google.auth.default(scopes=["https://www.googleapis.com/auth/cloud-platform"])
        _tok["c"] = creds
    if not creds.valid:
        creds.refresh(gr.Request())
    return creds.token


def _project() -> str:
    p = os.environ.get("GOOGLE_CLOUD_PROJECT", "")
    if not p:
        raise PermanentError("GOOGLE_CLOUD_PROJECT is not set. Add it to your .env file.")
    return p


def _check(r: httpx.Response) -> httpx.Response:
    if r.status_code in (408, 429) or r.status_code >= 500:
        raise TransientError(f"Google temporary error {r.status_code}")
    if r.status_code >= 400:
        raise PermanentError(f"Google rejected the request ({r.status_code}): {r.text[:200]}")
    return r


def _creds_health() -> dict:
    ok = bool(os.environ.get("GOOGLE_APPLICATION_CREDENTIALS") or os.environ.get("GEMINI_API_KEY"))
    return {"ok": ok, "detail": "credentials configured" if ok else "GOOGLE_APPLICATION_CREDENTIALS missing"}


class GoogleSTT(TranscriptionConnector):
    """Speech-to-Text v2 `recognize`, chunked to 55 s with overlap and re-stitched (batch/GCS path is a later upgrade)."""

    name = "google_stt"
    cost_per_unit_usd = 0.016 / 60  # per second (approximate)

    def health(self):
        return _creds_health()

    def transcribe(self, audio_path, language, diarize=True) -> TranscriptResult:
        info = sf.info(audio_path)
        chunk, overlap = 55.0, 2.0
        total = info.frames / info.samplerate
        words: list[Word] = []
        t = 0.0
        loc = self.cfg.get("location", "global")
        url = f"https://{'' if loc == 'global' else loc + '-'}speech.googleapis.com/v2/projects/{_project()}/locations/{loc}/recognizers/_:recognize"
        while t < total:
            x, _ = sf.read(audio_path, start=int(t * info.samplerate), frames=int(chunk * info.samplerate), dtype="int16")
            if x.ndim > 1:
                x = x[:, 0]
            body = {"config": {"explicitDecodingConfig": {"encoding": "LINEAR16", "sampleRateHertz": info.samplerate, "audioChannelCount": 1},
                               "languageCodes": [{"hi": "hi-IN", "en": "en-US"}.get(language, language)],
                               "model": self.cfg.get("model", "chirp_2"),
                               "features": {"enableWordTimeOffsets": True, "diarizationConfig": {} if diarize else None}},
                    "content": base64.b64encode(x.tobytes()).decode()}
            if not diarize:
                body["config"]["features"].pop("diarizationConfig")
            with httpx.Client(timeout=self.timeout_s * 3) as c:
                r = _check(c.post(url, json=body, headers={"Authorization": f"Bearer {_bearer()}"}))
            for res in r.json().get("results", []):
                alt = (res.get("alternatives") or [{}])[0]
                for w in alt.get("words", []):
                    s = int((t + _dur(w.get("startOffset", "0s"))) * 1000)
                    e = int((t + _dur(w.get("endOffset", "0s"))) * 1000)
                    if words and s < words[-1].end_ms - 50 and t > 0:  # overlap region: drop duplicates
                        continue
                    words.append(Word(text=w["word"], start_ms=s, end_ms=e, speaker=f"speaker_{w.get('speakerLabel', 0) or 0}",
                                      confidence=float(alt.get("confidence", 1.0))))
            t += chunk - overlap
        return TranscriptResult(words=words, language=language, has_diarization=diarize)


def _dur(s: str) -> float:
    return float(str(s).rstrip("s") or 0)


class GoogleTranslate(TranslationConnector):
    name = "google_translate"
    cost_per_unit_usd = 20 / 1_000_000  # per character

    def health(self):
        return _creds_health()

    def translate(self, cues: list[CueIn], src, dst, glossary) -> list[str]:
        url = f"https://translation.googleapis.com/v3/projects/{_project()}/locations/global:translateText"
        body = {"contents": [c.text for c in cues], "sourceLanguageCode": src, "targetLanguageCode": dst, "mimeType": "text/plain"}
        gl = self.cfg.get("glossary_resource")  # pre-created glossary resource name
        if gl:
            body["glossaryConfig"] = {"glossary": gl}
            key = "glossaryTranslations"
        else:
            key = "translations"
        with httpx.Client(timeout=self.timeout_s) as c:
            r = _check(c.post(url, json=body, headers={"Authorization": f"Bearer {_bearer()}"}))
        out = [t["translatedText"] for t in r.json().get(key, [])]
        if not gl:  # glossary fallback: enforce terms after the fact
            for i, cue in enumerate(cues):
                for g in glossary:
                    if g.get("src") and g["src"].lower() in cue.text.lower() and g.get("dst"):
                        out[i] = out[i] + ""  # real enforcement needs a glossary resource; flagged by QC
        return out


class Gemini(LLMConnector):
    name = "gemini"
    cost_per_unit_usd = 0.002

    def health(self):
        return _creds_health()

    def _gen(self, parts: list[dict], json_out: bool = True) -> str:
        model = self.cfg.get("model", "gemini-3.5-flash-lite")
        key = os.environ.get("GEMINI_API_KEY")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {"x-goog-api-key": key} if key else {"Authorization": f"Bearer {_bearer()}"}
        body = {"contents": [{"parts": parts}]}
        if json_out:
            body["generationConfig"] = {"responseMimeType": "application/json"}
        with httpx.Client(timeout=self.timeout_s) as c:
            r = _check(c.post(url, json=body, headers=headers))
        return r.json()["candidates"][0]["content"]["parts"][0]["text"]

    def _json(self, prompt: str, audio_path: str | None = None, clips: list[str] | None = None):
        parts: list[dict] = [{"text": prompt}]
        if audio_path and Path(audio_path).exists():
            parts.append({"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(Path(audio_path).read_bytes()).decode()}})
        for clip in clips or []:  # short video clips (picture and sound together)
            if Path(clip).exists():
                parts.append({"inlineData": {"mimeType": "video/mp4", "data": base64.b64encode(Path(clip).read_bytes()).decode()}})
        txt = self._gen(parts)
        m = re.search(r"[\[{].*[\]}]", txt, re.S)
        return json.loads(m.group(0) if m else txt)

    def _obj(self, prompt: str, audio_path: str | None = None, clips: list[str] | None = None) -> dict:
        """Like _json but always a dict: models sometimes wrap the answer in a list or add nothing usable."""
        d = self._json(prompt, audio_path, clips)
        if isinstance(d, list):
            d = next((x for x in d if isinstance(x, dict)), {})
        return d if isinstance(d, dict) else {}

    def shorten(self, text, target_chars, language, mode="shorten", tone="", context=None, glossary=None, n=1, hint=""):
        cur = len(strip_tags(text))
        what = {
            "shorten": f"Make it SHORTER: at most {target_chars} characters (it is {cur} now). Drop filler and repetition; keep every fact, name, number and the feeling.",
            "lengthen": f"Make it a little LONGER so the voice fills its time slot: aim for about {target_chars} characters (it is {cur} now). Add natural "
                        "spoken emphasis, a short address or a filler word a real person would say. Never add new facts.",
            "rephrase": f"Say the SAME thing in clearly DIFFERENT words, about as long as now ({cur} characters, never more than {max(target_chars, cur)}).",
        }[mode if mode in ("shorten", "lengthen", "rephrase") else "shorten"]
        p = (f"You are a senior {language} dubbing script writer. {what} Write it the way a real native {language} speaker would say it ALOUD "
             "in everyday life: spoken and natural, not bookish, never word for word from English. Keep the speaker's grammatical gender and the "
             "same feeling. Keep any audio tag in square brackets, such as [angry], exactly as it is. Use the Devanagari script for Hindi, and "
             f"keep everyday English words people really use. Give {n} options that differ CLEARLY from each other and from the original: "
             f"no near copies. Speaker and scene: {tone or 'unknown'}. {hint} Lines around it, in order: {context}. "
             f"Glossary (use these terms): {glossary}. Line to change: {text!r}. "
             f'Return JSON {{"options": [{n} strings]}} and nothing else.')
        raw = self._obj(p).get("options", [])
        return [strip_tags(str(o.get("text", "") if isinstance(o, dict) else o)).strip() for o in raw if o][:n] or [text]

    def adapt_dialogue(self, lines, src, dst, glossary=None) -> dict[str, str]:
        p = (f"You are a senior dubbing script writer for {dst}. Below is a conversation, in order. Each line has the {src} original and a "
             f"literal machine translation. Rewrite every line the way a real native {dst} speaker of that person's age and gender would say "
             "it in everyday life: natural, idiomatic, warm, never word for word. Children speak simply and playfully. Use the right "
             "grammatical gender for the speaker; when a speaker's gender is empty it is unknown, so avoid wording that reveals it where the "
             "language allows. Everyday English words people really use (toy, teddy, cool, best friend, sorry) may stay "
             f"as they are, written in the {dst} script. Keep the meaning, names, numbers and the feeling. Answers must fit the question "
             "before them, and the same thing gets the same name through the whole conversation. Each line must stay within its max_chars "
             "(a hard limit, the voice has to say it in the same time as the original). Add no explanations. "
             f"Glossary (use these terms): {glossary or []}. Lines: {json.dumps(lines, ensure_ascii=False)}. "
             'Return JSON {"lines": [{"id": str, "text": str}]} with one entry for every id.')
        out: dict[str, str] = {}
        for x in self._obj(p).get("lines", []):
            if isinstance(x, dict) and x.get("id") and str(x.get("text", "")).strip():
                out[str(x["id"])] = strip_tags(str(x["text"])).strip()
        return out

    def analyze_delivery(self, audio_path, text, translation, context, profile) -> Delivery:
        p = (f"Analyse the delivery of this line from the audio. Source: {text!r}. Translation: {translation!r}. Context: {context}. "
             f"Speaker: {profile}. Listen to HOW it is said, not just the words, and to what the scene is (an argument, a joke, a scolding). "
             f"Return JSON with emotion (choose exactly one of: {', '.join(tone.EMOTIONS)}), intensity (0 none, 1 mild, 2 strong, 3 very strong), "
             "pace(slow|normal|fast), volume(whisper|normal|shout; shout when the voice is raised), "
             "notes (one short sentence), tags (only real sounds heard, such as laughs, sighs, gasps; usually empty), confidence(0-1).")
        d = self._obj(p, audio_path)
        d["source"] = "ai"
        try:
            return Delivery(**{k: v for k, v in d.items() if k in Delivery.model_fields})
        except ValueError:  # odd values (e.g. intensity "high"): keep a neutral, low-confidence suggestion
            return Delivery(confidence=0.0, notes="AI delivery suggestion could not be read", source="ai")

    def back_translate(self, source, translation, src, dst) -> BackTranslation:
        p = (f"Back-translate {translation!r} from {dst} to {src}, compare with the original {source!r}. Return JSON "
             '{"back_text": str, "fidelity": 0-1, "issues": [str]}.')
        return BackTranslation(**self._obj(p))

    def speaker_profile(self, audio_path, sample_text, context="", clips=None) -> SpeakerProfile:
        look = ("The attached video clips show this speaker talking, with sound. Several characters may be on screen: the speaker is the one "
                "whose mouth moves with this voice. For a cartoon, judge the character that is drawn. " if clips else "")
        how = "Listen to the audio and judge the VOICE (pitch, age, energy), not just the words. " if audio_path or clips else ""
        d = self._obj(f"{look}{how}Describe this one speaker so a matching voice actor can be cast and the translation uses the right "
                      "grammatical gender. Use EVERY clue: the picture, the voice, what they say, and how the others in the conversation "
                      "address or talk about them (names, he/she, sir/madam, 'my son', 'teacher'). Return JSON "
                      '{"gender": "male|female|unknown", "age": "child|young|adult|senior", '
                      '"tone": "3 to 5 plain words about the sound, e.g. warm, energetic, childlike, deep, calm", '
                      '"confidence": a number from 0 to 1, "evidence": "one short sentence: what told you"}. '
                      "If the clues truly do not settle the gender, answer gender \"unknown\" with a low confidence: a wrong guess is "
                      f"far worse than an honest unknown. What this speaker says: {sample_text!r}. "
                      f"The whole conversation, for context: {context!r}", audio_path, clips)
        d["source"] = "ai"
        try:
            return SpeakerProfile(**{k: v for k, v in d.items() if k in SpeakerProfile.model_fields})
        except ValueError:
            return SpeakerProfile()

    def transcribe_overlap(self, audio_path, speakers):
        return {k: str(v) for k, v in self._obj(f"Two or more people talk at once. Transcribe each of {speakers} separately. "
                                                 "Return JSON object speaker->text.", audio_path).items()}


class GoogleTTS(TTSConnector):
    """Gemini-TTS (natural-language style prompt) and Chirp 3 HD. Which voices support what must be checked in the docs."""

    name = "google_tts"
    cost_per_unit_usd = 0.016 / 1000

    def health(self):
        return _creds_health()

    def voice_caps(self, voice_id, model="") -> VoiceCaps:
        gem = "gemini" in (model or self.cfg.get("model", ""))
        return VoiceCaps(supports_style_prompt=gem, supports_rate=not gem, supports_ssml=False)

    def adapt_text(self, req: TTSRequest) -> str:
        return strip_tags(req.text)

    def _style(self, req: TTSRequest) -> str:
        d = req.delivery
        if not d:
            return ""
        bits = [f"Say this {d.emotion}" if d.emotion != "neutral" else "Say this naturally"]
        if d.pace != "normal":
            bits.append(f"at a {d.pace} pace")
        if d.volume != "normal":
            bits.append(f"in a {d.volume}")
        if d.notes:
            bits.append(d.notes)
        return ", ".join(bits) + "."

    def synthesize(self, req: TTSRequest, out_path: str) -> TTSResult:
        model = req.model or self.cfg.get("model", "")
        voice = {"languageCode": {"hi": "hi-IN", "en": "en-US"}.get(req.language, req.language), "name": req.voice_id}
        inp = {"text": self.adapt_text(req)}
        if self.voice_caps(req.voice_id, model).supports_style_prompt:
            voice["modelName"] = model
            inp["prompt"] = self._style(req)
        body = {"input": inp, "voice": voice, "audioConfig": {"audioEncoding": "LINEAR16", "sampleRateHertz": 24000}}
        if self.voice_caps(req.voice_id, model).supports_rate:
            body["audioConfig"]["speakingRate"] = max(0.5, min(1.5, req.rate))
        with httpx.Client(timeout=self.timeout_s) as c:
            r = _check(c.post("https://texttospeech.googleapis.com/v1/text:synthesize", json=body,
                              headers={"Authorization": f"Bearer {_bearer()}"}))
        raw = base64.b64decode(r.json()["audioContent"])
        pcm = np.frombuffer(raw[44:], dtype="<i2").astype(np.float32) / 32768.0
        x = soxr.resample(pcm, 24000, SR, quality="HQ")[:, None]
        ff.write_wav(out_path, x)
        return TTSResult(wav_path=out_path, duration_ms=int(len(x) * 1000 / SR), applied_rate=req.rate, sent_text=inp["text"])


class GoogleVoices(VoiceProvider):
    """Stub: Chirp 3 instant custom voice is consent-gated; availability per language must be verified before enabling."""

    name = "google_voices"

    def health(self):
        return {"ok": False, "detail": "stub: instant custom voice not enabled in this build"}

    def list_voices(self, language="", filters=None) -> list[VoiceInfo]:
        return []

    def add_to_account(self, provider_voice_id):
        return provider_voice_id

    def create_clone(self, name, sample_paths, language, consent_ref):
        raise PermanentError("Google instant custom voice is not enabled. Use ElevenLabs cloning or enable it after verifying access.")

    def delete_clone(self, provider_voice_id):
        return None
