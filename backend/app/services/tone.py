"""How a line should SOUND: turns the AI's reading of the original delivery (emotion, intensity, volume) into what ElevenLabs
understands: audio tags, how free the voice is to act (stability), and the end punctuation of a shout.

ElevenLabs v3 acts on tags such as [angry] or [whispers]; its "stability" has only three useful settings: 0.0 creative (acts
strongly), 0.5 natural, 1.0 robust (flat). Older models have no tags: they use stability and style instead.
"""
from __future__ import annotations

# the emotions the AI is asked to choose from (see the prompt in connectors/real/google.py)
EMOTIONS = ("neutral", "happy", "excited", "sad", "angry", "annoyed", "frustrated", "stern", "scared", "nervous", "surprised", "sarcastic",
            "tender", "hesitant", "embarrassed", "proud", "bored", "tired", "curious", "defiant")

# any word the AI may use -> the tag the voice understands best
_TAG = {
    "angry": "angry", "furious": "angry", "enraged": "angry", "outraged": "angry", "livid": "angry", "yelling": "angry",
    "annoyed": "annoyed", "irritated": "annoyed", "impatient": "annoyed", "exasperated": "annoyed", "agitated": "annoyed",
    "frustrated": "frustrated", "fed up": "frustrated",
    "stern": "stern", "authoritative": "stern", "commanding": "stern", "strict": "stern", "firm": "stern", "scolding": "stern",
    "disapproving": "stern", "reprimanding": "stern", "serious": "stern",
    "excited": "excited", "thrilled": "excited", "enthusiastic": "excited", "eager": "excited", "energetic": "excited",
    "happy": "happy", "cheerful": "happy", "joyful": "happy", "playful": "happy", "delighted": "happy", "amused": "happy",
    "sad": "sad", "sorrowful": "sad", "upset": "sad", "disappointed": "sad", "heartbroken": "sad", "gloomy": "sad",
    "scared": "scared", "afraid": "scared", "terrified": "scared", "fearful": "scared",
    "nervous": "nervous", "anxious": "nervous", "worried": "nervous", "uneasy": "nervous",
    "surprised": "surprised", "shocked": "surprised", "astonished": "surprised", "amazed": "surprised", "startled": "surprised",
    "sarcastic": "sarcastic", "mocking": "sarcastic", "teasing": "sarcastic", "ironic": "sarcastic",
    "curious": "curious", "inquisitive": "curious", "puzzled": "curious",
    "hesitant": "hesitant", "unsure": "hesitant", "confused": "hesitant", "embarrassed": "hesitant", "shy": "hesitant",
    "defiant": "defiant", "assertive": "defiant", "confident": "defiant", "determined": "defiant",
    "tender": "gently", "warm": "gently", "gentle": "gently", "loving": "gently", "caring": "gently", "soothing": "gently",
    "proud": "proud", "bored": "bored", "tired": "tired", "exhausted": "tired",
}
_NEUTRAL = {"", "neutral", "matter-of-fact", "calm", "casual", "normal", "flat", "informative", "plain"}
_HEATED = {"angry", "annoyed", "frustrated", "stern"}
# sounds the voice can really make: kept as they are when the AI lists them
_SOUNDS = {"laughs", "chuckles", "giggles", "sighs", "gasps", "groans", "sobs", "crying", "coughs", "clears throat", "sniffles", "exhales", "stuttering"}


def emotion_tag(d) -> str:
    e = (getattr(d, "emotion", "") or "").strip().lower()
    if e in _NEUTRAL or d.intensity <= 0:
        return ""
    return _TAG.get(e, e if len(e.split()) <= 2 else "")


def tags_for(d, limit: int = 3) -> list[str]:
    """Up to `limit` tags, the most important first: how they feel, how loud, then any real sound the AI heard."""
    out: list[str] = []

    def add(t: str) -> None:
        if t and t not in out:
            out.append(t)

    add(emotion_tag(d))
    for raw in d.tags or []:
        t = str(raw).strip().lower()
        if t in _SOUNDS:
            add(t)
    if d.volume == "shout" and "shouting" not in out:
        out.insert(min(1, len(out)), "shouting")  # loudness matters more than a side sound
    elif d.volume == "whisper":
        add("whispers")
    return out[:limit]


def strength(d) -> int:
    """0 plain, 1 mild, 2 strong, 3 very strong."""
    if d is None or (emotion_tag(d) == "" and d.volume == "normal"):
        return 0
    if d.intensity >= 3 or (d.volume == "shout" and d.intensity >= 2):
        return 3
    if d.intensity >= 2 or d.volume == "shout":
        return 2
    return 1


def stability(d, tagged_model: bool) -> float | None:
    """How free the voice is to act. None leaves the voice's own setting alone (no information, no change)."""
    if d is None:
        return None
    s = strength(d)
    if tagged_model:  # v3: creative 0.0 acts strongly, natural 0.5
        return 0.0 if s >= 3 else 0.5
    return {0: 0.5, 1: 0.4, 2: 0.3, 3: 0.2}[s]


def style(d) -> float | None:
    """Style exaggeration for models without tags."""
    if d is None:
        return None
    return {0: 0.0, 1: 0.2, 2: 0.45, 3: 0.65}[strength(d)]


def punctuate(text: str, d) -> str:
    """A shout or an angry line ends with '!', not a calm full stop."""
    if d is None or not text.strip():
        return text
    heated = emotion_tag(d) in _HEATED or emotion_tag(d) == "angry"
    if d.volume == "shout" or (heated and d.intensity >= 2):
        t = text.rstrip()
        if t and t[-1] in ".।":
            return t[:-1] + "!" + text[len(t):]
    return text
