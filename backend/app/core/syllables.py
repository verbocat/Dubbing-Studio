"""Language-generic syllable estimate, used for the lip-sync length budget. (Same counting as the dubbing engine in
Centroid, pyserver2/app/dubbing_engine/syllables.py: keep the two in step so voice rates mean the same on both sides.)

Characters are a poor guide to speaking time (Hindi matras and conjuncts, Chinese characters, Arabic without vowels),
so the engine counts approximate syllables by script:
- Brahmic scripts (Devanagari, Bengali, Tamil ...): one syllable per akshara: an independent vowel, or a consonant that
  is not silenced by a virama (a consonant cluster counts once). For languages that drop the word-final inherent vowel
  (Hindi, Marathi, Punjabi, Gujarati, Urdu-in-Devanagari: देश = "desh"), a bare final consonant of a longer word is
  not counted. Other schwa deletion inside words is ignored (small overcount).
- Han, kana, Hangul: one per character (one syllable or mora).
- Thai, Lao, Khmer, Myanmar: about 0.6 per letter.
- Arabic, Hebrew (vowels mostly unwritten): about one per 1.8 letters.
- Alphabets (Latin, Cyrillic, Greek ...): vowel groups per word, with a silent final "e" rule for Latin script.
- Digits: about 1.5 per digit, since numbers are spoken as words.
The estimate is calibrated per voice on the studio side; here it only has to be consistent within a language.
"""
from __future__ import annotations

import math
import re
import unicodedata
from functools import lru_cache

_BRAHMIC = ("DEVANAGARI", "BENGALI", "GURMUKHI", "GUJARATI", "ORIYA", "TAMIL", "TELUGU", "KANNADA", "MALAYALAM",
            "SINHALA", "TIBETAN")
_ONE_PER_CHAR = ("CJK", "HIRAGANA", "KATAKANA", "HANGUL")
_SE_ASIAN = ("THAI", "LAO", "KHMER", "MYANMAR")
_ABJAD = ("ARABIC", "HEBREW", "SYRIAC")
_VOWELS = set("aeiouyàáâãäåæèéêëìíîïòóôõöøùúûüýÿœıąęėīōūăőűаеёиоуыэюяіїєѣαεηιουωάέήίόύώ")
_TAGS = re.compile(r"\[[^\]]{1,40}\]|<[^>]{1,40}>")  # [laughs], <break/> and similar


@lru_cache(maxsize=4096)
def script_of(ch: str) -> str:
    """First word of the Unicode name ('DEVANAGARI', 'LATIN', 'CJK' ...), '' for unnamed characters."""
    try:
        return unicodedata.name(ch).split(" ")[0]
    except ValueError:
        return ""


def _is_virama(ch: str) -> bool:
    try:
        n = unicodedata.name(ch)
    except ValueError:
        return False
    return "VIRAMA" in n or n.endswith("SIGN AL-LAKUNA") or "PULLI" in n


def _alpha_word(word: str, latin: bool) -> int:
    w = word.lower()
    groups, prev = 0, False
    for ch in w:
        v = ch in _VOWELS
        if v and not prev:
            groups += 1
        prev = v
    if latin and len(w) > 2 and w.endswith("e") and not w.endswith(("le", "ee", "ye")) and groups > 1:
        groups -= 1
    return max(1, groups) if any(c.isalpha() for c in w) else 0


# Languages whose word-final inherent vowel is not spoken
FINAL_SCHWA_DROP = {"hi", "mr", "pa", "gu", "ur", "bho", "mai", "raj"}


def _vowel_sign(ch: str) -> bool:
    try:
        return "VOWEL SIGN" in unicodedata.name(ch)
    except ValueError:
        return False


def count(text: str, lang: str = "") -> float:
    text = _TAGS.sub(" ", text or "")
    drop_final = (lang or "").lower().split("-")[0] in FINAL_SCHWA_DROP
    total = 0.0
    brahmic_open = False   # previous char was a virama: the next consonant joins the cluster
    b_word = 0             # aksharas in the current Brahmic word
    b_bare = False         # the last akshara is a consonant with no vowel sign
    abjad = 0
    se_asian = 0
    word: list = []
    word_latin = False

    def flush_brahmic():
        nonlocal total, b_word, b_bare
        if drop_final and b_word >= 2 and b_bare:
            total -= 1
        b_word, b_bare = 0, False

    def flush_word():
        nonlocal total, word, word_latin
        if word:
            total += _alpha_word("".join(word), word_latin)
        word = []
        word_latin = False

    for ch in text:
        if ch.isdigit():
            flush_word()
            total += 1.5
            brahmic_open = False
            continue
        cat = unicodedata.category(ch)
        sc = script_of(ch)
        if sc in _BRAHMIC and cat != "Po":
            flush_word()
            if _is_virama(ch):
                brahmic_open = True
                b_bare = False
                continue
            if cat == "Lo":
                vowel_letter = "LETTER" in unicodedata.name(ch, "") and any(
                    v in unicodedata.name(ch, "") for v in (" LETTER A", " LETTER I", " LETTER U", " LETTER E", " LETTER O",
                                                             " LETTER AI", " LETTER AU", " LETTER VOCALIC"))
                if not brahmic_open:
                    total += 1
                    b_word += 1
                b_bare = not vowel_letter
                brahmic_open = False
            elif _vowel_sign(ch):
                b_bare = False
            continue
        if b_word:
            flush_brahmic()
        brahmic_open = False
        if sc in _ONE_PER_CHAR and cat.startswith("L"):
            flush_word()
            total += 1
        elif sc in _SE_ASIAN and cat == "Lo":
            flush_word()
            se_asian += 1
        elif sc in _ABJAD and cat == "Lo":
            flush_word()
            abjad += 1
        elif cat.startswith("L") or (cat == "Mn" and word):
            word.append(ch)
            word_latin = word_latin or sc == "LATIN"
        else:
            flush_word()
    flush_word()
    flush_brahmic()
    total += se_asian * 0.6 + abjad / 1.8
    return round(total, 1)


def budget(duration_sec: float, rate: float) -> int:
    """Target syllables for a slot: duration x speaking rate, at least 1."""
    return max(1, int(math.floor(max(0.0, duration_sec) * max(rate, 0.5) + 0.5)))


def slack_for(rate: float) -> float:
    """Syllables a voice says in about 0.45 s: dub and original may differ by up to 0.5 s at each end, so a line this
    much off is still in sync. On a one-word line this is what keeps the grammatically right word (Hindi "Me?" ->
    "मुझे?", 2 syllables against a target of 1) from being 'too long' and repaired into a wrong one ("मैं?")."""
    return 0.45 * max(rate or 0.0, 0.0)


def fit_band(est: float, target: int, slack: float = 0.0) -> str:
    """short (mouth keeps moving with no sound), good, tight (fits with a light speed-up), long (needs a rewrite).
    slack: syllables of allowed difference on top of the ratios (see slack_for)."""
    if target <= 0:
        return "good"
    if est < 0.7 * target - slack:
        return "short"
    if est <= 1.08 * target + slack:
        return "good"
    if est <= 1.22 * target + slack:
        return "tight"
    return "long"


def fit_score(est: float, target: int, slack: float = 0.0) -> float:
    """1.0 inside the good band, falling off on both sides (a long line hurts more than a short one). The full-score
    floor is 86 % of the target: the studio can slow a line by up to 14 %, more than that leaves the mouth moving."""
    if target <= 0:
        return 1.0
    lo, hi = 0.86 * target - slack, 1.08 * target + slack
    if lo <= est <= hi:
        return 1.0
    if est > hi:
        return max(0.0, 1.0 - (est - hi) / target * 2.5)
    return max(0.0, 1.0 - (lo - est) / target * 1.8)
