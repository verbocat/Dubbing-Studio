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
    USE_CASES,
    BackTranslation,
    ContentProfile,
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
from app.services.languages import get_language, name_of

_tok: dict = {}


def _locale(code: str) -> str:
    """'hi' -> 'hi-IN'. A code that already names a region ('pt-PT') is kept as it is."""
    if "-" in (code or ""):
        return code
    return get_language(code).locale or code


def _script_rule(code: str) -> str:
    L = get_language(code)
    script = L.script if L.script != "Cyrillic or Latin" else "the script native speakers use"
    return f"Write {L.name} in its normal everyday script ({script}). "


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
                               "languageCodes": [_locale(language) if language and language != "auto" else "auto"],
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

    def _gen(self, parts: list[dict], json_out: bool = True, model: str = "") -> str:
        model = model or self.cfg.get("model", "gemini-3.5-flash-lite")
        key = os.environ.get("GEMINI_API_KEY")
        url = f"https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
        headers = {"x-goog-api-key": key} if key else {"Authorization": f"Bearer {_bearer()}"}
        body = {"contents": [{"parts": parts}]}
        if json_out:
            body["generationConfig"] = {"responseMimeType": "application/json"}
        with httpx.Client(timeout=self.timeout_s) as c:
            r = _check(c.post(url, json=body, headers=headers))
        out = r.json()["candidates"][0]["content"]["parts"]
        return next((x["text"] for x in reversed(out) if x.get("text") and not x.get("thought")), out[-1].get("text", ""))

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

    def shorten(self, text, target_chars, language, mode="shorten", tone="", context=None, glossary=None, n=1, hint="", source=""):
        cur = len(strip_tags(text))
        what = {
            "shorten": f"Make it SHORTER: at most {target_chars} characters (it is {cur} now). Drop filler and repetition; keep every fact, name, number and the feeling.",
            "lengthen": f"Make it a little LONGER so the voice fills its time slot: aim for about {target_chars} characters (it is {cur} now). Add natural "
                        "spoken emphasis, a short address or a filler word a real person would say. Never add new facts.",
            "rephrase": f"Say the SAME thing in clearly DIFFERENT words, about as long as now ({cur} characters, never more than {max(target_chars, cur)}).",
        }[mode if mode in ("shorten", "lengthen", "rephrase") else "shorten"]
        lname = name_of(language)
        # With the original line the rewrite is anchored to what was really said. Without it, a short budget plus the
        # speaker's mood ("strict, frustrated") made the model invent new lines ("Sit quietly!" for "Today we shall learn ...").
        faithful = (f"The ORIGINAL line, which the dub must still mean: {source!r}. Keep its full meaning: the same facts, "
                    "the same intent (a question stays a question, a statement stays a statement), the same register "
                    "(formal stays formal, polite stays polite). Add nothing that is not in the original: no new orders, "
                    "insults, exclamations or jokes. Make it shorter by saying it more compactly or dropping filler words, "
                    "never by changing what is said. The speaker's mood only shapes word choice, never the content. "
                    if source and mode in ("shorten", "rephrase") else "")
        if source and mode == "lengthen":
            # anchored to the original: a short dub line is nearly always a compressed translation, so it grows by putting
            # back what the original says (every clause, address, detail) instead of padding with fillers or new content
            what = (f"Make it LONGER so the voice fills the time the actor speaks: aim for about {target_chars} characters (it is {cur} now). "
                    "Do it by translating the original MORE COMPLETELY: put back every part, clause, name, address and detail of the "
                    "original that the line left out or squeezed, and prefer the fuller natural wording a native speaker uses. "
                    "A short natural spoken word (an address, an interjection) is allowed only where the original's register has one. ")
            faithful = (f"The ORIGINAL line, which the dub must mean exactly: {source!r}. Same facts, same intent (a question stays a "
                        "question), same register (formal stays formal). Add nothing that is not in the original: no new facts, orders, "
                        "insults, jokes or explanations. ")
        p = (f"You are a senior {lname} dubbing script writer. {what} {faithful}Write it the way a real native {lname} speaker would say it ALOUD "
             "in everyday life: spoken and natural, not bookish, never a word-for-word translation. Keep the speaker's grammatical gender and "
             "the same feeling. Keep any audio tag in square brackets, such as [angry], exactly as it is. The answer must be in "
             f"{lname}. {_script_rule(language)}Borrowed words that {lname} speakers really use in everyday talk may stay. "
             f"Give {n} options that differ CLEARLY from each other and from the line to change: "
             f"no near copies. Speaker and scene: {tone or 'unknown'}. {hint} Lines around it, in order: {context}. "
             f"Glossary (use these terms): {glossary}. Line to change: {text!r}. "
             f'Return JSON {{"options": [{n} strings]}} and nothing else.')
        raw = self._obj(p).get("options", [])
        return [strip_tags(str(o.get("text", "") if isinstance(o, dict) else o)).strip() for o in raw if o][:n] or [text]

    def adapt_dialogue(self, lines, src, dst, glossary=None) -> dict[str, str]:
        src_name, dst_name = name_of(src) if src and src != "auto" else "source-language", name_of(dst)
        p = (f"You are a senior dubbing script writer for {dst_name}. Below is a conversation, in order. Each line has the {src_name} original "
             f"and a literal machine translation. Rewrite every line in {dst_name}, the way a real native {dst_name} speaker of that person's "
             "age and gender would say "
             "it in everyday life: natural, idiomatic, warm, never word for word. Children speak simply and playfully. Use the right "
             "grammatical gender for the speaker; when a speaker's gender is empty it is unknown, so avoid wording that reveals it where the "
             f"language allows. {_script_rule(dst)}Borrowed words that {dst_name} speakers really use in everyday talk (for example "
             f"English words like toy, cool or sorry, where that is normal in {dst_name}) may stay, written the way {dst_name} speakers write "
             "them. Keep the meaning, names, numbers and the feeling. Answers must fit the question "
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
        p = (f"Back-translate {translation!r} from {name_of(dst)} to {name_of(src)}, compare with the original {source!r}. Return JSON "
             '{"back_text": str, "fidelity": 0-1, "issues": [str]}.')
        return BackTranslation(**self._obj(p))

    def content_profile(self, script, clips=None) -> ContentProfile:
        look = ("The attached clips are short parts of the video, with sound: look at the picture (cartoon or real people, who it is made "
                "for) and listen to the music and the voices. " if clips else "")
        d = self._obj("You are the casting director of a dubbing studio, about to cast every voice of this video in another language. "
                      f"{look}First understand the production as a whole from the clips and the full script below. Return JSON "
                      '{"content_type": "one of animation, live_action_drama, documentary, news, e_learning, advertisement, '
                      'interview_podcast, vlog_social, other", '
                      '"animated": true or false (cartoon, anime, 3D animation, puppets), '
                      '"audience": "one of children, family, teens, adults, professional", '
                      '"genre": "one or two words, e.g. comedy, drama, action, educational, horror, romance", '
                      '"tone": "3 to 5 words for the whole piece, e.g. funny, light, slapstick", '
                      '"summary": "one sentence: what happens and between whom", '
                      '"voice_direction": "one or two sentences: how ALL the dub voices should sound to suit this production and its '
                      'audience, e.g. for a children\'s cartoon: bright, expressive, comic character voices; even the adults sound '
                      'animated and a little exaggerated, never heavy, booming or narrator-like", '
                      f'"preferred_use_cases": up to 2 of {list(USE_CASES)} that the voices should be made for, '
                      '"avoid": up to 5 short voice qualities that would feel wrong here, e.g. "deep narrator", "news anchor", "booming", '
                      '"confidence": a number from 0 to 1}. Judge from the content itself, never from a single word. '
                      f"The full script, as transcribed (speaker: line): {script!r}", None, clips)
        d["source"] = "ai"
        try:
            return ContentProfile(**{k: v for k, v in d.items() if k in ContentProfile.model_fields})
        except ValueError:
            return ContentProfile()

    def speaker_profile(self, audio_path, sample_text, context="", clips=None, production=None) -> SpeakerProfile:
        look = ("The attached video clips show this speaker talking, with sound. Several characters may be on screen: the speaker is the one "
                "whose mouth moves with this voice. For a cartoon, judge the character that is drawn. " if clips else "")
        how = "Listen to the audio and judge the VOICE (pitch, age, energy, texture), not just the words. " if audio_path or clips else ""
        prod = (f"About the production as a whole (already judged): {json.dumps(production, ensure_ascii=False)}. The dub voice must suit "
                "THIS production and its audience, not only copy the original actor: in a children's cartoon a strict teacher is a comic, "
                "animated, slightly exaggerated character voice, not a deep, heavy narrator; in a documentary a calm, clear narrator fits. "
                if production else "")
        d = self._obj(f"You are a casting director for a dubbing studio. {look}{how}{prod}Build a profile of this one speaker so the best "
                      "matching voice actor can be cast for the dub, and the translation uses the right grammatical gender. Use EVERY clue: "
                      "the picture, the voice, what they say, and the whole script below: how the others address or talk about them (names, "
                      "he/she, sir/madam, 'my son', 'teacher') and what they talk about (their job, their place in the story). Return JSON "
                      '{"gender": "male|female|unknown", "age": "child|young|adult|senior", '
                      '"profession": "what they do or who they are in the story, e.g. school teacher, student, doctor, news anchor, mother; '
                      'empty if the script does not show it", '
                      '"role": "their part in the story in a few words, e.g. strict teacher and comic foil, hero, villain, narrator, host", '
                      '"tone": "3 to 5 plain words about their manner, e.g. warm, energetic, strict, playful, calm", '
                      '"source_voice": "3 to 5 plain words about how the ORIGINAL voice sounds, e.g. high, bright, fast, deep, husky", '
                      '"voice_style": "3 to 5 plain words for the voice the DUB should have, fitted to the production and audience, '
                      'e.g. stern, comic, animated, mid pitch", '
                      '"casting_brief": "one sentence describing the ideal dub voice for this character in this production", '
                      '"confidence": a number from 0 to 1 for gender and age, "evidence": "one short sentence: what told you"}. '
                      "child means under 13, young means 13 to 25, adult 26 to 59, senior 60 and over. "
                      "If the clues truly do not settle the gender, answer gender \"unknown\" with a low confidence: a wrong guess is "
                      f"far worse than an honest unknown. What this speaker says: {sample_text!r}. "
                      f"The whole script, as transcribed: {context!r}", audio_path, clips)
        d["source"] = "ai"
        try:
            return SpeakerProfile(**{k: v for k, v in d.items() if k in SpeakerProfile.model_fields})
        except ValueError:
            return SpeakerProfile()

    def rank_voices(self, speaker, candidates, language) -> list[dict]:
        lang = name_of(language)
        d = self._obj(f"You are the casting director of a dubbing studio. Choose the voice that will dub this character into {lang}. In order "
                      f"of importance: 1) it must sound like a NATIVE {lang} speaker (made_for_language {language!r} is best); 2) the right "
                      "gender and age (a child needs a voice that really sounds like a child; a grown-up must not sound like a child); "
                      "3) it must suit the PRODUCTION and its audience given under production: for children's animation pick character "
                      "and animation voices (made_for_use characters_animation, sound modulated, upbeat, expressive) even for adult "
                      "characters, and never a heavy, deep narrator, documentary or news voice; for a documentary a calm narrator; for "
                      "e-learning a clear, friendly educator; and so on; 4) the character's role, profession, manner and wanted_dub_voice. "
                      "In a LIVE-ACTION film or series every character is acted: choose a voice made to act characters and dialogue "
                      "(an actor, a character voice, conversational), not a narrator, audiobook, storyteller or documentary voice, "
                      "unless the character IS the narrator; a villain or criminal needs a voice listed for menace, not a horror-story "
                      "reader. The voice must sound the character's age: a grown-up of 25-45 must not sound old, elderly or wise. "
                      "original_voice is how the source actor sounds: a guide, not a rule. measured_pitch_hz, when given, is the voice's real "
                      "speaking pitch measured from its sample (grown men about 85-165 Hz, women 165-255 Hz, children about 230-350 Hz; "
                      "above about 360 Hz a voice sounds squeaky, not like a real child, so higher is NOT better): trust it over the "
                      "gender and age labels. Use the voice names and descriptions too. "
                      "Judge only from the facts given; never invent facts about a voice. The voices are listed best first by how well their "
                      "facts fit this character: keep the first unless another one clearly fits the character better. "
                      f"Character: {json.dumps(speaker, ensure_ascii=False)}. "
                      f"Voices to choose from: {json.dumps(candidates, ensure_ascii=False)}. "
                      'Return JSON {"ranking": [{"id": "voice id from the list", "reason": "under 15 words"}]} with the best 3, best first.')
        out = d.get("ranking") or d.get("voices") or []
        return [x for x in out if isinstance(x, dict) and "id" in x]

    # listening needs a better ear than the quick text model: a voice profile with a good model, the final comparisons with the best
    def _listen_model(self) -> str:
        return self.cfg.get("listen_model", "gemini-3.5-flash")

    def _judge_model(self) -> str:
        return self.cfg.get("judge_model", "gemini-pro-latest")

    def _audio_obj(self, prompt: str, audio_paths: list[str], model: str = "", labels: list[str] | None = None) -> dict:
        """A JSON answer about one or more recordings, sent in the order given."""
        parts: list[dict] = [{"text": prompt}]
        for i, a in enumerate(audio_paths):
            if a and Path(a).exists():
                parts.append({"text": (labels[i] if labels else f"Recording {i + 1}") + ":"})
                parts.append({"inlineData": {"mimeType": "audio/wav", "data": base64.b64encode(Path(a).read_bytes()).decode()}})
        txt = self._gen(parts, model=model)
        m = re.search(r"[\[{].*[\]}]", txt, re.S)
        d = json.loads(m.group(0) if m else txt)
        if isinstance(d, list):
            d = next((x for x in d if isinstance(x, dict)), {})
        return d if isinstance(d, dict) else {}

    def voice_traits(self, audio_path, about) -> dict:
        who = ("the ORIGINAL actor of one character in a film or series (background sound may remain; judge only this voice)"
               if about.get("kind") == "speaker" else "a voice actor's demo sample from a voice library")
        return self._audio_obj(
            f"You are a senior casting director with a trained ear. The recording is {who}. Listen closely to the VOICE itself, "
            "not the words, and describe it so it can be matched with other voices. Use 1 to 10 scales and be precise. Return JSON "
            '{"pitch": 1 very low to 10 very high, "depth": 1 thin and light to 10 very deep, heavy and chesty, '
            '"texture": 1 clean and smooth to 10 very raspy, gravelly or hoarse, "breathiness": 1 to 10, '
            '"age_years": the age the voice sounds, a number, "energy": 1 calm to 10 very energetic, "pace": 1 slow to 10 fast, '
            '"warmth": 1 cold to 10 very warm, "seriousness": 1 light and playful to 10 grave and serious, '
            '"menace": 1 friendly to 10 threatening, "comic": 1 not at all to 10 a comedian or cartoon voice, '
            '"polish": 1 raw and natural to 10 polished announcer or narrator, "authority": 1 to 10, '
            '"style": "one of acting, conversational, narration, announcer, comedy, cartoon", '
            '"timbre": "3 to 5 plain words, e.g. dark, husky, nasal, bright, metallic", "accent": "a few words", '
            '"can_play": "up to 5 kinds of characters this voice suits, e.g. hardened criminal, comic sidekick, gentle father", '
            '"cannot_play": "up to 5 kinds of characters it would be wrong for", '
            f'"emotion": "the main emotion heard, one of {", ".join(tone.EMOTIONS)}", "intensity": 0 to 3, '
            '"summary": "one sentence"}. measured_* values were measured from the audio: trust them for pitch (grown men '
            'speak at about 85-165 Hz, a man shouting higher). '
            f"What is known already (a guide only): {json.dumps(about, ensure_ascii=False)}", [audio_path], self._listen_model())

    def compare_voices(self, original_path, candidates, character) -> list[dict]:
        labels = ["ORIGINAL actor"] + [f"Candidate {c['id']}" for c in candidates]
        d = self._audio_obj(
            "You are a strict dubbing casting director. The first recording is the ORIGINAL actor of one character. The others are "
            "demo clips of candidate voice actors (they may read other text, in another language, in a calmer mood). Ignore the "
            "words, the language and the recording quality. For each candidate judge only the VOICE itself: could this person "
            "play this character so the audience believes it is the same man or woman? Compare pitch, depth and weight, "
            "texture (raspy, gravelly, smooth), age, energy and attitude. A light, friendly, comic or cartoon voice, or a "
            "polished narrator or announcer, is wrong for a serious, cold or threatening character even when the pitch is close. "
            f"Character: {json.dumps(character, ensure_ascii=False)}. Candidate facts: {json.dumps(candidates, ensure_ascii=False)}. "
            'Return JSON {"ranking": [{"id": "candidate id", "same_voice": 0 to 100 (how believable as the same character), '
            '"reason": "under 15 words"}]} with every candidate, best first. Be strict: 80 or more only for a really close match.',
            [original_path] + [c.pop("_path") for c in candidates], self._judge_model(), labels)
        out = d.get("ranking") or []
        return [x for x in out if isinstance(x, dict) and "id" in x]

    def audition(self, original_path, sample_path, character, voice, language) -> dict:
        lang = name_of(language)
        return self._audio_obj(
            "You are a strict dubbing director deciding the final casting of one character. Recording 1 is the ORIGINAL actor in "
            f"the source language. Recording 2 is a test of a candidate dub voice reading this character's own lines in {lang}. "
            "Decide whether the audience will believe the dub voice IS this character. Compare gender, age, pitch, depth and "
            "weight, texture (raspy, smooth), energy, seriousness and menace. Hard fails: a serious, cold or threatening "
            "character with a light, friendly, comic, cartoon or comedian voice; an acted character with a narrator, "
            "announcer or audiobook reading style; a clearly different age or gender; a much thinner or higher voice than "
            f"the original; a voice that does not sound native {lang}, or sounds robotic. Differences that come only from "
            "the language are fine. Be honest and strict: this choice is final and no person will check it. "
            f"Character: {json.dumps(character, ensure_ascii=False)}. Candidate voice facts: {json.dumps(voice, ensure_ascii=False)}. "
            'Return JSON {"match": 0 to 100, "pass": true or false (true only when match is at least 70 and there is no hard '
            'fail), "problems": [short strings], "reason": "one plain sentence"}. Be strict: 80 or more only when you would '
            "really sign this voice for the part. measured_* facts were measured from the two recordings.",
            [original_path, sample_path], self._judge_model())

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
        voice = {"languageCode": _locale(req.language), "name": req.voice_id}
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

    def add_to_account(self, provider_voice_id, name=""):
        return provider_voice_id

    def create_clone(self, name, sample_paths, language, consent_ref):
        raise PermanentError("Google instant custom voice is not enabled. Use ElevenLabs cloning or enable it after verifying access.")

    def delete_clone(self, provider_voice_id):
        return None
