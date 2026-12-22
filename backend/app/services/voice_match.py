"""Automatic voice casting: give every speaker the best-fitting voice from the catalog.

Inputs per speaker: gender, age group (child / young / adult / senior) and a few tone words, found in step 5 from the
audio. Inputs per voice: the labels the voice service gives it (gender, age, accent, language, style words).
Every candidate gets a score with a plain-language reason for each part, so the choice can be explained and changed.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path

from sqlalchemy.orm import Session

from app.connectors.base import PermanentError, TransientError
from app.models import Project, Segment, Speaker, Voice
from app.services import voices as vsvc

log = logging.getLogger("voice_match")

AGE_RANK = {"child": 0, "kid": 0, "teen": 1, "young": 1, "youth": 1, "adult": 2, "middle_aged": 2, "middle-aged": 2, "middle aged": 2,
            "senior": 3, "old": 3, "elderly": 3}
CHILD_WORDS = {"child", "childlike", "kid", "boy", "girl", "boyish", "girlish", "cartoon", "animated", "youthful", "playful", "cute",
               "quirky", "bubbly", "teen", "young", "youth"}
# words that say a voice is made to sound like a child (a voice "for children" can be a grown-up storyteller, so not those)
KID_VOICE_WORDS = {"kid", "kids", "child", "childlike", "boy", "girl", "boyish", "girlish", "baby", "toddler"}
# a voice whose TITLE says it is a child character ("Amit - Children Cartoon Character"), not one made for children's stories
CHILD_TITLE_WORDS = {"child", "children", "kid", "kids", "boy", "girl", "baby"}
# a young-labelled voice with these words is a youthful cartoon voice
YOUNG_TOON_WORDS = {"cartoon", "cute", "childlike", "boyish", "girlish", "kid", "kids", "teen", "teenage", "squeaky"}
# words that describe a grown-up, serious voice: wrong for a child or a young speaker
MATURE_WORDS = {"mature", "wise", "deep", "authoritative", "resonant", "husky", "gravelly", "broadcaster", "reassuring", "educator",
                "knowledgeable", "professional", "velvety", "formal", "commanding", "narrator", "documentary"}
TONE_GROUPS = [
    {"warm", "welcoming", "friendly", "kind", "gentle", "soft", "caring", "pleasant"},
    {"energetic", "excited", "upbeat", "lively", "cheerful", "enthusiastic", "enthusiast", "playful", "bright", "happy", "joyful", "quirky", "fun"},
    {"calm", "soothing", "relaxed", "peaceful", "steady", "smooth"},
    {"serious", "authoritative", "firm", "deep", "confident", "strong", "commanding", "formal"},
    CHILD_WORDS,
    {"narrator", "narration", "storytelling", "documentary", "story"},
    {"sad", "somber", "melancholic", "emotional"},
    {"angry", "intense", "aggressive", "harsh", "gravelly", "raspy"},
    {"menacing", "threatening", "sinister", "gritty", "tough", "rough", "villain", "gangster", "dark", "street", "rugged"},
]
# The real speaking pitch of a voice (median, measured from its preview clip) settles what its labels cannot: grown men speak at
# about 85-165 Hz, women at 165-255 Hz, children higher. A library voice labelled "male" at 300 Hz sounds like a woman or a child.
MAN_MAX_HZ = 185.0  # a grown man's voice above this sounds like a woman or a child (room left for loud, comic delivery)
YOUNG_MAN_MAX_HZ = 240.0  # a teenage or young man
WOMAN_MIN_HZ = 150.0  # a woman's voice below this sounds like a man
CHILD_HIGH_HZ = 230.0  # a child's voice is usually above this
CHILD_SQUEAK_HZ = 360.0  # above this a voice sounds squeaky, more a cartoon effect than a child (Amit 340 Hz was liked)
CHILD_LOW_HZ = 150.0  # and never this low
INDIAN_LANGS = {"hi", "bn", "ta", "te", "mr", "gu", "kn", "ml", "pa", "ur", "or", "as"}
GENDERS = {"male", "female"}


def _words(text: str) -> set[str]:
    return set(re.findall(r"[a-z]+", (text or "").lower().replace("_", " ")))


def _age_rank(age: str) -> int | None:
    a = (age or "").strip().lower()
    return AGE_RANK.get(a) if a in AGE_RANK else next((r for k, r in AGE_RANK.items() if k in a), None)


def voice_text(v: Voice) -> str:
    caps = v.caps or {}
    return " ".join([v.name, v.accent, v.age, str(caps.get("style", "")), " ".join(v.tags or []), v.notes or ""])


# how a voice actor for a criminal is listed in the library
VILLAIN_WORDS = {"villain", "gangster", "menacing", "gritty", "raspy", "rough", "tough", "dark", "intense", "street", "angry", "fierce",
                 "hoarse", "rugged", "gravelly", "threatening", "sinister"}
# what a speaker does says a lot about the voice to look for: a teacher and a news reader sound grown-up and clear
ROLE_WORDS = {
    "teacher": {"educator", "teacher", "clear", "calm", "mature", "professional"}, "professor": {"educator", "mature", "wise", "deep"},
    "student": {"young", "youthful", "energetic", "playful"}, "doctor": {"calm", "professional", "reassuring"},
    "narrator": {"narrator", "narration", "storytelling", "documentary"}, "reporter": {"news", "broadcaster", "professional", "clear"},
    "anchor": {"news", "broadcaster", "professional"}, "villain": {"deep", "intense", "dark", "gravelly", "menacing", "villain", "gritty", "raspy"},
    "criminal": VILLAIN_WORDS, "gangster": VILLAIN_WORDS, "dealer": VILLAIN_WORDS, "mafia": VILLAIN_WORDS, "enforcer": VILLAIN_WORDS,
    "thug": VILLAIN_WORDS, "goon": VILLAIN_WORDS, "smuggler": VILLAIN_WORDS, "henchman": VILLAIN_WORDS, "don": VILLAIN_WORDS,
    "grandmother": {"old", "elderly", "warm", "gentle"}, "grandfather": {"old", "elderly", "wise", "deep"},
    "mother": {"warm", "caring", "gentle"}, "father": {"warm", "deep", "calm"}, "police": {"firm", "authoritative", "serious"},
    "officer": {"firm", "authoritative", "serious"}, "boss": {"confident", "authoritative"}, "host": {"energetic", "friendly", "upbeat"},
}


# How each kind of production wants its voices to sound, in the library's own words (use case and one-word descriptive).
# "use": points for a voice made for that use; "like" / "dislike": the voice's descriptive word and its description.
CONTENT_RULES: dict[str, dict] = {
    "kids_animation": {"use": {"characters_animation": 20, "entertainment_tv": 8, "social_media": 2, "narrative_story": -10,
                               "informative_educational": -12, "advertisement": -10},
                       "like": {"modulated", "upbeat", "excited", "cute", "casual", "sassy", "pleasant", "hyped", "playful", "animated",
                                "cartoon", "character", "characters", "funny", "comic", "expressive", "bubbly", "quirky"},
                       "dislike": {"deep", "mature", "formal", "serious", "meditative", "professional", "classy", "intense", "booming",
                                   "gravelly", "documentary", "news", "corporate", "authoritative", "husky", "trailer"},
                       "label": "children's animation"},
    "kids": {"use": {"characters_animation": 10, "entertainment_tv": 8, "conversational": 4, "narrative_story": 2, "informative_educational": -4},
             "like": {"upbeat", "pleasant", "cute", "casual", "excited", "warm", "friendly", "gentle", "expressive", "playful"},
             "dislike": {"deep", "intense", "formal", "meditative", "gravelly", "booming", "corporate", "trailer", "documentary"},
             "label": "children's content"},
    "animation": {"use": {"characters_animation": 15, "entertainment_tv": 6, "narrative_story": -2},
                  "like": {"modulated", "expressive", "character", "characters", "animated", "upbeat", "intense", "sassy"},
                  "dislike": {"meditative", "corporate", "news"}, "label": "animation"},
    "documentary": {"use": {"narrative_story": 15, "informative_educational": 10, "characters_animation": -8, "social_media": -4},
                    "like": {"calm", "deep", "mature", "professional", "confident", "documentary", "narrator", "narration"},
                    "dislike": {"hyped", "cute", "sassy", "cartoon", "childlike", "excited"}, "label": "documentary"},
    "news": {"use": {"informative_educational": 12, "narrative_story": 4, "characters_animation": -10},
             "like": {"professional", "crisp", "formal", "confident", "news", "broadcaster", "clear"},
             "dislike": {"cute", "sassy", "hyped", "chill", "cartoon", "whispery"}, "label": "news"},
    "e_learning": {"use": {"informative_educational": 15, "conversational": 6, "narrative_story": 3},
                   "like": {"pleasant", "crisp", "calm", "professional", "clear", "friendly", "educator"},
                   "dislike": {"intense", "hyped", "gravelly", "sassy"}, "label": "e-learning"},
    "advertisement": {"use": {"advertisement": 15, "social_media": 5, "conversational": 3},
                      "like": {"upbeat", "confident", "excited", "energetic", "crisp"}, "dislike": {"meditative", "sad", "sleepy"},
                      "label": "advertisement"},
    "vlog_social": {"use": {"social_media": 12, "conversational": 8},
                    "like": {"casual", "upbeat", "chill", "friendly", "relaxed"}, "dislike": {"formal", "meditative", "documentary"},
                    "label": "vlog or social video"},
    "interview_podcast": {"use": {"conversational": 15, "social_media": 3},
                          "like": {"casual", "relaxed", "pleasant", "calm", "natural", "conversational"}, "dislike": {"hyped", "cartoon", "trailer"},
                          "label": "interview or podcast"},
    "live_action_drama": {"use": {"entertainment_tv": 10, "conversational": 10, "characters_animation": 4, "narrative_story": -12,
                                  "informative_educational": -12, "advertisement": -8},
                          "like": {"natural", "expressive", "intense", "emotional", "raw", "gritty"},
                          "dislike": {"cartoon", "corporate", "childlike", "cute", "bubbly"}, "label": "drama"},
}
CHILD_AUDIENCES = {"children", "kids", "kid", "child", "preschool", "toddlers"}


def content_kind(content: dict | None) -> str:
    """The rule set for this production, from the content profile."""
    c = content or {}
    kind, aud = str(c.get("content_type", "")), str(c.get("audience", ""))
    animated = bool(c.get("animated")) or "anim" in kind or "cartoon" in kind
    young = aud in CHILD_AUDIENCES or (aud == "family" and animated)
    if young:
        return "kids_animation" if animated else "kids"
    if animated:
        return "animation"
    if not kind:
        return ""
    synonyms = {"documentary": ("documentary", "nature", "history"), "news": ("news", "report", "bulletin"),
                "e_learning": ("e_learning", "learning", "educational", "tutorial", "lecture", "course", "explainer"),
                "advertisement": ("advert", "commercial", "promo", "marketing"), "vlog_social": ("vlog", "social", "reel", "short"),
                "interview_podcast": ("interview", "podcast", "talk_show", "discussion"),
                "live_action_drama": ("drama", "film", "movie", "series", "live_action", "sitcom", "web_series")}
    for k, words in synonyms.items():
        if any(w in kind for w in words):
            return k
    return ""


def voice_tags(v: Voice) -> tuple[str, str]:
    """(use case, descriptive) of a library voice. Older cached voices only have them as the first two words of their style text."""
    from app.connectors.base import USE_CASES

    caps = v.caps or {}
    uc, de = str(caps.get("use_case") or "").lower(), str(caps.get("descriptive") or "").lower()
    if not uc or not de:
        first = str(caps.get("style", "")).split()[:2]
        if len(first) == 2 and first[1].lower() in USE_CASES:
            de, uc = de or first[0].lower(), uc or first[1].lower()
    return uc, de


def _stem(w: str) -> str:
    return w[:5]


# a speaker whose own part is to tell the story or present it may have the voice the rest of the production should not have
NARRATOR_ROLES = {"narrator", "narration", "storyteller", "storytelling", "host", "presenter", "announcer", "voiceover"}
NARRATOR_WORDS = {"narrator", "narration", "audiobook", "storyteller", "storytelling", "documentary"}


def exempt_words(profession: str = "", role: str = "") -> set[str]:
    """Voice words the production would mark down that still suit THIS speaker (the narrator of a cartoon may sound like one)."""
    return set(NARRATOR_WORDS) if (_words(profession) | _words(role)) & NARRATOR_ROLES else set()


def unwanted_words(content: dict | None, exempt: set[str] | None = None) -> set[str]:
    """Words of a voice that feel wrong for this production: its rule's dislikes and the AI's 'avoid' list."""
    c = content or {}
    out = set(CONTENT_RULES.get(content_kind(c), {}).get("dislike", set()))
    ex = exempt or set()
    for phrase in c.get("avoid") or []:
        pw = {w for w in _words(phrase) if len(w) > 2}
        if not pw & ex:
            out |= pw
    return out - ex


def content_fit(v: Voice, content: dict | None, text_words: set[str] | None = None, exempt: set[str] | None = None) -> tuple[float, list[str]]:
    """How well the voice suits the whole production (type, audience, the AI's voice direction). 0 when nothing is known.
    exempt: voice words that suit this speaker even though they would not suit the rest of the production."""
    c = content or {}
    ex = exempt or set()
    kind = content_kind(c)
    rule = CONTENT_RULES.get(kind, {})
    if not rule and not c.get("preferred_use_cases") and not c.get("avoid"):
        return 0.0, []
    uc, de = voice_tags(v)
    words = (text_words if text_words is not None else _words(voice_text(v))) | ({de} if de else set())
    pts, why = 0.0, []
    use_pts = rule.get("use", {}).get(uc, 0)
    if uc and uc in (c.get("preferred_use_cases") or []) and use_pts >= 0:  # the AI's wish never turns a wrong kind of voice right
        use_pts = max(use_pts, 12)
    if use_pts:
        pts += use_pts
        why.append(("made for " if use_pts > 0 else "made for other work: ") + uc.replace("_", " "))
    like = rule.get("like", set()) & words
    if like:
        pts += min(6 * len(like), 18)
        why.append("fits " + rule.get("label", "this video") + " (" + ", ".join(sorted(like)[:3]) + ")")
    bad = (rule.get("dislike", set()) - ex) & words
    if de and de in rule.get("dislike", set()) - ex:
        pts -= 10  # the voice's own one-word label is the strongest sign
    if bad:
        pts -= min(8 * len(bad), 24)
        why.append("wrong feel for " + rule.get("label", "this video") + " (" + ", ".join(sorted(bad)[:3]) + ")")
    stems = {_stem(w) for w in words}
    hit = []
    for phrase in c.get("avoid") or []:
        pw = [w for w in _words(phrase) if len(w) > 2]
        if set(pw) & ex:
            continue  # "deep narrator" is no fault in the narrator's own voice
        if pw and all(_stem(w) in stems for w in pw):
            hit.append(phrase)
    if hit:
        pts -= min(12 * len(hit), 24)
        why.append("the video calls to avoid: " + ", ".join(hit[:2]))
    return pts, why


# Productions where every speaker is a CHARACTER who acts a scene: a voice made to read stories, audiobooks or documentaries
# aloud sounds slow, mature and "narrated" there (Breaking Bad: a drug dealer got a horror-story narrator), unless the speaker is the narrator.
# Cartoons already have their own rules (CONTENT_RULES: character voices, no deep narrators) that cast well (Subandi 4/5: Vedish
# for the teacher); this extra rule only covers live action, where a reader's voice was the problem.
ACTING_KINDS = {"live_action_drama"}
READER_USES = {"narrative_story", "informative_educational"}
READER_WORDS = {"narrator", "narration", "narrating", "audiobook", "audiobooks", "storyteller", "storytelling", "documentary", "mythology",
                "folklore", "meditation", "devotional", "podcast", "educational", "explainer"}
ACTOR_WORDS = {"actor", "acting", "character", "characters", "dialogue", "dialogues", "film", "films", "movie", "movies", "scene",
               "scenes", "conversational", "dubbing", "villain", "hero", "theatre", "raw", "unscripted", "street"}
# words of a voice that sound older than a grown-up character (25-45)
OLD_WORDS = {"old", "elderly", "aged", "veteran", "grandfather", "grandpa", "grandma", "grandmother", "senior", "wise", "mature", "grand"}


def acting_fit(v: Voice, content: dict | None, text_words: set[str], exempt: set[str], age_rank: int | None, wanted: set[str]) -> tuple[float, list[str]]:
    """In a scene with characters: points for a voice made to act, fewer for one made to read aloud, and fewer for one that
    sounds older than the character. Nothing changes for documentaries, news, lessons or an unknown kind of video."""
    if content_kind(content) not in ACTING_KINDS:
        return 0.0, []
    pts, why = 0.0, []
    uc, _ = voice_tags(v)
    reads = (text_words & READER_WORDS) - exempt
    if not exempt and (uc in READER_USES or (reads and uc not in ("characters_animation", "conversational"))):
        # made to read aloud; a character voice that only mentions audiobooks among its uses is still an actor
        pts -= 20 if uc in READER_USES else 10
        why.append("made to read stories aloud, not to act a character" + (f" ({', '.join(sorted(reads)[:2])})" if reads else ""))
    acts = text_words & ACTOR_WORDS
    if acts:
        pts += min(6 * len(acts), 18)
        why.append("made to act (" + ", ".join(sorted(acts)[:3]) + ")")
    old = (text_words & OLD_WORDS) - wanted
    if age_rank is not None and age_rank <= 2 and (old or v.age == "old"):
        pts -= 15
        why.append("sounds older than the character" + (f" ({', '.join(sorted(old)[:2])})" if old else ""))
    return pts, why


def native_language(v: Voice) -> str:
    """The language the voice was made for, when the service says so."""
    return str((v.caps or {}).get("primary_language") or "").lower()


def voice_pitch(v: Voice) -> float | None:
    """The voice's measured speaking pitch in Hz, when it was measured (and had a clear voice)."""
    hz = (v.caps or {}).get("pitch_hz")
    return float(hz) if hz else None


def pitch_clash(v: Voice, gender: str, age: str) -> str:
    """Why this voice cannot play a speaker of this gender and age, judged by how it really sounds (its measured pitch), or ""
    when it can or nothing was measured. A child's gender cannot be heard from pitch, so a child never clashes here."""
    hz = voice_pitch(v)
    g, r = (gender or "").lower(), _age_rank(age)
    if not hz or g not in GENDERS or r == 0:
        return ""
    if g == "male" and r is not None and r >= 2 and hz >= MAN_MAX_HZ:
        return f"sounds too high for a grown man ({hz:.0f} Hz)"
    if g == "male" and r == 1 and hz >= YOUNG_MAN_MAX_HZ:
        return f"sounds too high for a young man ({hz:.0f} Hz)"
    if g == "female" and r != 0 and hz < WOMAN_MIN_HZ:
        return f"sounds like a man ({hz:.0f} Hz)"
    return ""


def unfit(v: Voice, spk: Speaker, taken: set[str]) -> bool:
    """Never offered for this speaker: taken by another speaker, labelled the other gender, or sounds like the other gender."""
    return (v.id in taken or (spk.gender in GENDERS and v.gender in GENDERS and v.gender != spk.gender)
            or bool(pitch_clash(v, spk.gender, spk.age)))


def profile_of(spk: Speaker) -> dict:
    return (spk.settings or {}).get("profile") or {}


def score(v: Voice, *, gender: str, age: str, tone: str, lang: str, taken: set[str], profession: str = "", brief: str = "",
          content: dict | None = None, role: str = "") -> tuple[float, list[str]]:
    pts, why = 0.0, []
    exempt = exempt_words(profession, role)
    g = (gender or "").lower()
    if g in GENDERS:
        if v.gender == g:
            pts += 50
            why.append(f"{g} voice")
        elif v.gender in GENDERS:
            pts -= 100
            why.append(f"wrong gender ({v.gender})")
    clash = pitch_clash(v, gender, age)
    if clash:
        pts -= 150
        why.append(clash)
    text_words = _words(voice_text(v))
    want, have = _age_rank(age), _age_rank(v.age)
    hz = voice_pitch(v)
    if want == 0 and hz:
        if CHILD_HIGH_HZ <= hz <= CHILD_SQUEAK_HZ:
            pts += 15
            why.append(f"high like a child's voice ({hz:.0f} Hz)")
        elif hz > CHILD_SQUEAK_HZ:
            pts += 3
            why.append(f"very high, may sound squeaky ({hz:.0f} Hz)")
        elif hz < CHILD_LOW_HZ:
            pts -= 25
            why.append(f"too low for a child ({hz:.0f} Hz)")
    if want is not None:
        if want == 0:  # a child is rare in a voice library: reward anything that sounds young or says so
            if text_words & CHILD_WORDS:
                pts += 30
                why.append("sounds childlike")
            if _words(v.name) & CHILD_TITLE_WORDS:  # its own title says it is a child's voice: the strongest label there is
                pts += 12
                why.append("made as a child's voice")
            if text_words & MATURE_WORDS:
                pts -= 45
                why.append("sounds too grown-up")
            if have is not None:
                pts -= 12 * abs(have - 1)
        elif have is not None:
            d = abs(want - have)
            pts += 20 - 12 * d
            why.append("matching age" if d == 0 else "close in age" if d == 1 else "different age")
            if want == 1 and text_words & MATURE_WORDS:
                pts -= 15
            # a grown-up character with a young cartoon voice sounds like a boy playing a man (Subandi: "Chintu" for the teacher)
            young_toon = text_words & YOUNG_TOON_WORDS
            if want >= 2 and have <= 1 and young_toon:
                pts -= 12
                why.append(f"sounds younger than the character ({', '.join(sorted(young_toon)[:2])})")
        if want is not None and want >= 2 and text_words & KID_VOICE_WORDS:
            pts -= 30  # a grown-up (a teacher in a cartoon too) must not get a voice made to sound like a child
            why.append("sounds like a child")
    langs = [x.lower() for x in (v.languages or [])]
    native = native_language(v)
    if langs or native:
        if lang in langs or native == lang:
            pts += 25
            why.append(f"speaks {lang}")
            # made for this language, not an English voice that can also manage it
            if lang != "en" and (native == lang or (not native and set(langs) == {lang})):
                pts += 35
                why.append(f"native {lang} voice")
        elif native and native != lang:
            pts -= 20  # made for another language: its accent shows
        else:
            pts -= 5  # the label lists verified languages only; multilingual models speak more
    if lang in INDIAN_LANGS and "indian" in (v.accent or "").lower():
        pts += 15
        why.append("Indian accent")
    # a tone or role word that is wrong for this production (a "deep" voice for a strict teacher in a children's cartoon) earns
    # nothing here: the production decides how a strict teacher should sound
    off = unwanted_words(content, exempt)
    fits = text_words - off
    tw = _words(tone) - off
    groups = TONE_GROUPS if want is None or want <= 1 else [g for g in TONE_GROUPS if g is not CHILD_WORDS]
    hits = [grp for grp in groups if tw & grp and fits & grp]
    if hits:
        pts += 10 * min(len(hits), 3)
        why.append("tone fits (" + ", ".join(sorted((tw & hits[0]) | (fits & hits[0]))[:3]) + ")")
    role = _words(profession)
    want_words = set().union(*(ROLE_WORDS[w] for w in role if w in ROLE_WORDS)) if role else set()
    want_words |= (_words(brief) - off) & set().union(*TONE_GROUPS, MATURE_WORDS)
    fit = want_words & fits
    if fit:
        pts += min(5 * len(fit), 15)
        why.append("suits the role (" + ", ".join(sorted(fit)[:3]) + ")")
    cp, cwhy = content_fit(v, content, text_words, exempt)
    pts += cp
    why += cwhy
    ap, awhy = acting_fit(v, content, text_words, exempt, want, want_words)
    pts += ap
    why += awhy
    if v.id in taken:
        pts -= 80
        why.append("already used by another speaker")
    if v.source == "clone":
        pts -= 20
    return pts, why


def candidates(db: Session, *, include_library: bool) -> list[Voice]:
    return [v for v in db.query(Voice).all() if vsvc.usable(v) and v.source != "clone" and (include_library or v.in_account)]


def ranked(cands: list[Voice], spk: Speaker, lang: str, taken: set[str], content: dict | None = None) -> list[tuple[Voice, float, list[str]]]:
    """Every candidate with its score, best first (ties by name, so the choice is stable)."""
    prof = profile_of(spk)
    out = []
    for v in cands:
        pts, why = score(v, gender=spk.gender, age=spk.age, tone=" ".join(filter(None, [spk.notes, prof.get("voice_style", "")])), lang=lang,
                         taken=taken, profession=prof.get("profession", ""), brief=prof.get("casting_brief", ""), content=content,
                         role=prof.get("role", ""))
        out.append((v, pts, why))
    out.sort(key=lambda t: (-t[1], t[0].name, t[0].id))
    return out


def pick(cands: list[Voice], spk: Speaker, lang: str, taken: set[str], content: dict | None = None) -> tuple[Voice, float, list[str]] | None:
    r = ranked(cands, spk, lang, taken, content)
    return r[0] if r else None


SHORTLIST = 12
EXTRA_STYLE = 4


def project_content(p: Project) -> dict:
    return (p.settings or {}).get("content_profile") or {}


def _speaker_brief(spk: Speaker, content: dict | None = None) -> dict:
    prof = profile_of(spk)
    out = {"gender": spk.gender or "unknown", "age": spk.age or "unknown", "manner": spk.notes or "", "profession": prof.get("profession", ""),
           "role_in_story": prof.get("role", ""), "wanted_dub_voice": prof.get("voice_style", ""), "casting_brief": prof.get("casting_brief", ""),
           "original_voice": prof.get("source_voice", ""), "evidence": prof.get("evidence", "")}
    heard = (spk.settings or {}).get("voice_traits") or {}
    if heard:  # how the original voice really sounds, as the AI helper heard it
        from app.services.voice_audition import _short_traits

        out["original_voice_profile"] = _short_traits(heard)
    c = content or {}
    if c:
        out["production"] = {k: c.get(k) for k in ("content_type", "animated", "audience", "genre", "tone", "summary", "voice_direction", "avoid")
                             if c.get(k) not in (None, "", [])}
    return out


def _voice_brief(i: int, v: Voice) -> dict:
    uc, de = voice_tags(v)
    out = {"id": str(i), "name": v.name, "gender": v.gender, "age": v.age, "accent": v.accent, "made_for_language": native_language(v),
           "made_for_use": uc, "sound": de, "languages": (v.languages or [])[:6], "description": str((v.caps or {}).get("style", ""))[:260]}
    if voice_pitch(v):
        out["measured_pitch_hz"] = round(voice_pitch(v))
    heard = (v.caps or {}).get("traits") or {}
    if heard:  # how the voice really sounds, heard from its sample
        from app.services.voice_audition import _short_traits

        out["heard_profile"] = _short_traits(heard)
    return out


def ai_choice(db: Session, p: Project, spk: Speaker, short: list[tuple[Voice, float, list[str]]], job_id: str | None = None) -> tuple[int, str] | None:
    """Ask the AI helper to choose from the shortlist the voice that best fits this speaker's profile and the dub language.
    Returns (index in the shortlist, reason) or None when it gives no usable answer. Never raises: the local score is the fallback."""
    if len(short) < 2:
        return None
    from app.connectors import registry
    from app.connectors.base import run_connector
    from app.db.base import share_session

    try:
        llm = registry.get("llm")
        cands = [_voice_brief(i, v) for i, (v, _, _) in enumerate(short)]
        with share_session(db):
            got = run_connector(llm, "rank_voices", lambda: llm.rank_voices(_speaker_brief(spk, project_content(p)), cands, p.dub_lang), units=1, project_id=p.id,
                                job_id=job_id, retries=1)
    except Exception as exc:  # noqa: BLE001  the AI helper is optional here
        log.warning("AI voice choice skipped for %s: %s", spk.name, exc)
        return None
    for g in got or []:
        try:
            i = int(str(g.get("id", "")).strip())
        except (TypeError, ValueError, AttributeError):
            continue
        if 0 <= i < len(short):
            return i, str(g.get("reason", "") or "")[:160]
    return None


def wants_library(p: Project) -> bool:
    """Search the provider's whole library for native voices in the dub language, for every language (English too: the best fit for a
    child or a teacher is rarely among the few voices already in the account)."""
    return vsvc.active_provider() == "elevenlabs" and (p.settings or {}).get("library_voices", True)


LIBRARY_PAGES = 2  # 100 voices a page, most used first


def style_uses(content: dict | None) -> list[str]:
    """The library use cases worth a search of their own for this production, best first."""
    rule = CONTENT_RULES.get(content_kind(content), {}).get("use", {})
    out = [u for u in (content or {}).get("preferred_use_cases") or [] if rule.get(u, 1) > 0]
    out += [u for u, n in sorted(rule.items(), key=lambda t: -t[1]) if n >= 10 and u not in out]
    return out[:2]


ROLE_SEARCH = {"villain": "villain", "criminal": "villain", "gangster": "gangster", "dealer": "gangster", "mafia": "gangster",
               "enforcer": "villain", "thug": "gangster", "goon": "gangster", "smuggler": "gangster", "henchman": "villain", "don": "gangster"}


def role_search(s: Speaker, content: dict | None) -> str:
    """One word the library lists this kind of character under (a drug dealer: "gangster"), for an acted production only."""
    if content_kind(content) not in ACTING_KINDS:
        return ""
    prof = profile_of(s)
    words = _words(" ".join([prof.get("profession", ""), prof.get("role", "")]))
    return next((ROLE_SEARCH[w] for w in sorted(words) if w in ROLE_SEARCH), "")


def _searches(s: Speaker | None, content: dict | None = None) -> list[dict]:
    """The library searches that fit one speaker: gender and age group, voices made for this kind of production (character voices
    for a cartoon), for a child also the words a child's voice is listed under, then gender alone."""
    if s is None:
        return [{}]
    base: dict = {}
    if s.gender in GENDERS:
        base["gender"] = s.gender
    rank = _age_rank(s.age)
    if rank is not None:
        base["age"] = {0: "young", 1: "young", 2: "middle_aged", 3: "old"}[rank]
    out = [base]
    for uc in style_uses(content):
        out.append({**base, "use_case": uc})
        if "age" in base:
            out.append({"gender": base["gender"], "use_case": uc} if "gender" in base else {"use_case": uc})
    if rank == 0:
        out += [{**base, "q": "child"}, {**base, "q": "kid"}]
    term = role_search(s, content)
    if term:
        out.append({k: v for k, v in base.items() if k == "gender"} | {"q": term})
    if base:
        out.append({k: v for k, v in base.items() if k == "gender"})  # the service's age labels are loose: also look without them
    return out


def search_library(db: Session, p: Project, speakers: list[Speaker]) -> int:
    """Look in the provider's voice library for voices made for the project's language, a few searches per kind of speaker
    (gender, age, a child). Nothing is added to the account here. Never raises: if the library cannot be searched (plan, network)
    the voices already known are used.

    The searches are sent at the same time (a page at a time, the second page only where there is one) and stored in the same
    order as one after another, stopping at the first search that fails, exactly like a plain loop: only faster."""
    from app.connectors import registry
    from app.connectors.base import run_parallel
    from app.db.base import share_session

    seen: set[tuple] = set()
    filters: list[dict] = []
    content = project_content(p)
    for s in speakers or [None]:
        for flt in _searches(s, content):
            key = tuple(sorted(flt.items()))
            if key not in seen:
                seen.add(key)
                filters.append(flt)
    vp = registry.get("voices")
    lang = p.dub_lang
    pages: dict[tuple[int, int], tuple] = {}  # (filter index, page) -> (infos, more) or the error
    wanted = list(range(len(filters)))
    for page in range(LIBRARY_PAGES):
        if not wanted:
            break
        with share_session(db):  # the call log goes through this session: no SQLite lock wait
            got = run_parallel(lambda i, pg=page: vsvc.fetch_library_page(vp, lang, {**filters[i], "page_size": 100}, pg), wanted)
        nxt = []
        for i, (res, err) in zip(wanted, got):
            pages[(i, page)] = err if err is not None else res
            if err is None and res[1]:
                nxt.append(i)
        first_bad = min((i for i, _ in zip(wanted, got) if isinstance(pages[(i, page)], Exception)), default=None)
        wanted = [i for i in nxt if first_bad is None or i < first_bad]  # a plain loop would have stopped at the failure
    found = 0
    for i in range(len(filters)):
        for page in range(LIBRARY_PAGES):
            r = pages.get((i, page))
            if r is None:
                break
            if isinstance(r, Exception):
                if not isinstance(r, (PermanentError, TransientError)):
                    raise r
                log.warning("voice library search skipped: %s", r)
                db.flush()
                return found
            rows = vsvc.store_library_page(db, r[0])
            found += len(rows)
            if not r[1]:
                break
    db.flush()
    return found


def voice_family(v: Voice) -> str:
    """The voice actor behind a library voice: the library lists one actor many times ("Vedish - Deep and Authoritative",
    "Vedish - Expressive, Clear and Dramatic"), and those voices sound like the same person."""
    base = re.split(r"\s+[-\u2013\u2014|:]\s+|\s*\(", (v.name or "").strip(), maxsplit=1)[0]
    return " ".join(base.lower().split())


def _workspace(v: Voice) -> str:
    """The library account a voice was published from, when its sample link shows it ("" when it does not)."""
    m = re.search(r"/workspace/([0-9a-f]{16,})/", v.preview_url or "")
    return m.group(1) if m else ""


def same_actor(a: Voice, b: Voice) -> bool:
    """Probably the same voice actor: the same name before the dash, and not published from two different library accounts
    (two different men called "Amit" publish from different accounts)."""
    fa, fb = voice_family(a), voice_family(b)
    if not fa or fa != fb:
        return False
    wa, wb = _workspace(a), _workspace(b)
    return not (wa and wb and wa != wb)


def _sounds_alike(a: Voice, b: Voice) -> bool:
    """Two voices heard (and measured) as very close: the audience would hardly tell them apart."""
    from app.services.voice_audition import similarity

    ha, hb = voice_pitch(a), voice_pitch(b)
    if not ha or not hb or max(ha, hb) / min(ha, hb) > 1.07:
        return False
    ta, tb = (a.caps or {}).get("traits") or {}, (b.caps or {}).get("traits") or {}
    sim = similarity(ta, tb) if ta and tb else None
    return sim is not None and sim >= 0.9


def contrast(entries: list[tuple], others: dict[str, tuple[str, Voice]] | None) -> list[tuple]:
    """Points off a voice that would make this speaker sound like another speaker of the same video: the same voice actor
    under another name, or a voice heard and measured as nearly the same. Different characters must be told apart by ear.
    others: voice id -> (the other speaker's name, the voice). Returns the entries again, best first."""
    if not others:
        return entries
    out = []
    for v, pts, why in entries:
        twin = next((name for name, o in others.values() if o.id != v.id and same_actor(v, o)), None)
        if twin:
            out.append((v, pts - 60, why + [f"same voice actor as {twin}"]))
            continue
        near = next((name for name, o in others.values() if o.id != v.id and _sounds_alike(v, o)), None)
        if near:
            out.append((v, pts - 15, why + [f"sounds close to {near}'s voice"]))
            continue
        out.append((v, pts, why))
    out.sort(key=lambda t: (-t[1], t[0].name, t[0].id))
    return out


def _shortlist(order: list[tuple[Voice, float, list[str]]], s: Speaker, taken: set[str], content: dict | None,
               others: dict[str, tuple[str, Voice]] | None = None) -> tuple[list, list]:
    """(every voice that may play this speaker, best first; the shortlist the AI helper chooses from).
    others: the voices of the other speakers, so this one does not sound like them."""
    content = content or {}
    ok = contrast([t for t in order if not unfit(t[0], s, taken)], others)
    short = ok[:SHORTLIST]
    # a few more voices made for this kind of production, so the AI helper always sees the right style of voice
    rule = CONTENT_RULES.get(content_kind(content), {}).get("use", {})
    want = {u for u in set(rule) | set(content.get("preferred_use_cases") or []) if rule.get(u, 1) > 0}
    short += [t for t in ok[SHORTLIST:] if voice_tags(t[0])[0] in want][:EXTRA_STYLE]
    return ok, short


def auto_assign(db: Session, p: Project, speakers: list[Speaker], *, include_library: bool = False, only_missing: bool = False,
                reset_lines: bool = False, dry_run: bool = False, use_ai: bool = True, job_id: str | None = None,
                avoid: dict[str, set[str]] | None = None, deep: bool = False, fresh_listen: bool = False,
                deep_limit: int | None = None, weight: dict[str, float] | None = None, no_deep: set[str] | None = None) -> list[dict]:
    """Cast all given speakers together so no two of them end up with the same voice. Speakers whose voice is locked keep it.
    A library voice is added to the account only when it is really chosen; if the account refuses it (plan, slots) the next best is used.
    avoid: per speaker id, voices the user turned down for that speaker (never offered to them again).
    deep: listen to each speaker and the best voices, compare how they sound, and test the best voice with the speaker's own lines
    before it is chosen (paid: see app/services/voice_audition.py). fresh_listen: listen to the speakers again.
    deep_limit: only this many speakers (the heaviest by `weight`, else by number of lines) are cast deeply; the others are cast
    the ordinary way, so the money for the dub itself is kept (services/budget_plan.py). None = all.
    no_deep: speakers who never get the deep listening (too little speech to measure: a 3-word speaker made a 2 minute video wait
    two more minutes for a test nobody could judge)."""
    from app.services import voice_audition as aud

    cands = candidates(db, include_library=include_library)
    content = project_content(p)
    everyone = db.query(Speaker).filter_by(project_id=p.id).all()
    todo = []
    for s in speakers:
        cur = db.get(Voice, s.voice_id) if s.voice_id else None
        if s.voice_locked or (only_missing and cur and vsvc.usable(cur)):
            continue
        todo.append(s)
    taken = {s.voice_id for s in everyone if s.voice_id and s not in todo}
    lines = {s.id: db.query(Segment).filter_by(speaker_id=s.id).count() for s in todo}
    order_todo = sorted(todo, key=lambda x: -((weight or {}).get(x.id, 0.0) + lines[x.id]))  # the speaker with the most lines chooses first
    eligible = [s for s in order_todo if s.id not in (no_deep or set())]
    deep_ids = {s.id for s in eligible[:deep_limit]} if deep and deep_limit is not None else {s.id for s in eligible}
    if deep and deep_ids:
        # every voice the deep speakers will be compared with is listened to NOW, all at the same time (before: one speaker
        # after another, about a minute each). The same voices are heard and kept as before, so the choices do not change.
        try:
            warm: dict[str, Voice] = {}
            for s in order_todo:
                if s.id in deep_ids:
                    for v, _, _ in ranked(cands, s, p.dub_lang, taken | set((avoid or {}).get(s.id) or ()), content)[:aud.POOL]:
                        warm[v.id] = v
            aud.voice_traits(db, p, list(warm.values()), job_id)
        except Exception as exc:  # noqa: BLE001  the speakers are listened to one by one below, as before
            log.warning("voices not listened to ahead: %s", exc)
    picks: dict[str, tuple | None] = {}
    notes: dict[str, list[str]] = {s.id: [] for s in order_todo}
    ai_picks: dict[str, tuple[str, str] | None] = {}
    checks: dict[str, dict] = {}
    # the voices the other speakers keep (and, as the loop goes, the ones just chosen): nobody should sound like them
    kept: dict[str, tuple[str, Voice]] = {}
    for o in everyone:
        if o not in todo and o.voice_id and (ov := db.get(Voice, o.voice_id)):
            kept[o.id] = (o.name, ov)
    for s in order_todo:
        got, ai_pick = None, None
        off = taken | set((avoid or {}).get(s.id) or ())  # voices of other speakers, and ones the user turned down for this one
        others = {k: x for k, x in kept.items() if k != s.id}
        order = ranked(cands, s, p.dub_lang, off, content)
        # the best voices are checked by ear (their real pitch, from the free preview clip) before anything is chosen: a voice
        # labelled "male" that sounds like a woman is never offered for a man. Measured once per voice, then kept.
        ok, short = _shortlist(order, s, off, content, others)
        for _ in range(3):
            if not vsvc.measure_pitch(db, [t[0] for t in short]):
                break
            order = ranked(cands, s, p.dub_lang, off, content)
            ok, short = _shortlist(order, s, off, content, others)
        # nothing fits that is free: share a voice as before, but never offer one the user turned down
        got = ok[0] if ok else (order[0] if order and not (avoid or {}).get(s.id) else None)
        report: dict = {}
        if got and deep and ok and s.id in deep_ids:
            # listen to the speaker and the best voices: the voices that sound most like the original come first
            # a wide pool, not only the shortlist: a voice whose labels say little may still sound exactly right
            ok, report = aud.deep_cast(db, p, s, ok, content, job_id, fresh_listen)
            short = ok[:SHORTLIST]
            got = ok[0]
        if got and use_ai and not report.get("compared"):  # voices heard side by side beat a choice made from their descriptions
            # the AI helper reads the speaker's profile and the best few voices, and chooses: never a wrong gender or a taken voice
            ch = ai_choice(db, p, s, short, job_id)
            if ch:
                i, reason = ch
                got = short[i]
                ai_pick = (got[0].id, f"chosen by the AI helper from the best {len(short)}" + (f": {reason}" if reason else ""))
        if got and report.get("listened"):
            # final test: the voice reads this speaker's own lines; the AI helper compares it with the original and the character
            ordered = [got] + [t for t in short if t[0].id != got[0].id]
            try:
                chosen, rep = aud.final_check(db, p, s, ordered, report.get("original"), content, job_id)
            finally:
                if report.get("original"):
                    Path(report["original"]).unlink(missing_ok=True)
            if chosen:
                got = chosen
            checks[s.id] = rep
        elif report.get("original"):
            Path(report["original"]).unlink(missing_ok=True)
        picks[s.id], ai_picks[s.id] = got, ai_pick
        if got:
            taken.add(got[0].id)
            kept[s.id] = (s.name, got[0])
        if job_id and not dry_run:
            db.commit()  # a long open write lock stops the job's heartbeat (see jobs/worker.py): save what was learned so far
    if not dry_run:
        _add_chosen(db, p, order_todo, picks, notes, cands, taken)
    out: list[dict] = []
    for s in order_todo:
        got = picks[s.id]
        if not got:
            out.append({"id": s.id, "name": s.name, "voice": None, "reasons": ["no usable voice found"], "changed": False})
            continue
        v, pts, why = got
        extra = list(notes[s.id])
        ai_pick = ai_picks.get(s.id)
        if ai_pick and ai_pick[0] == v.id:
            extra.insert(0, ai_pick[1])
        chk = checks.get(s.id) or {}
        why = aud.check_lines(chk)[:1] + why + extra + aud.check_lines(chk)[1:] if chk.get("flag") else why + extra + aud.check_lines(chk)
        changed = s.voice_id != v.id
        out.append({"id": s.id, "name": s.name, "gender": s.gender, "age": s.age, "tone": s.notes, "voice": {"id": v.id, "name": v.name},
                    "score": round(pts, 1), "reasons": why, "changed": changed, "in_account": v.in_account,
                    "check": {k: chk.get(k) for k in ("passed", "flag", "tests", "note") if k in chk} or None})
        if dry_run:
            continue
        s.voice_id = v.id
        s.settings = {**(s.settings or {}), "voice_match": {"auto": True, "score": round(pts, 1), "reasons": why, "voice": v.name,
                                                            **({"check": out[-1]["check"]} if out[-1]["check"] else {})}}
        q = db.query(Segment).filter_by(speaker_id=s.id)
        if reset_lines:  # lines that were given their own voice use the speaker's voice again
            q.filter(Segment.voice_override_id.isnot(None), Segment.voice_override_id != v.id).update({"voice_override_id": None, "audio_stale": True})
            q.filter(Segment.voice_override_id == v.id).update({"voice_override_id": None})
        if changed:
            q.filter(Segment.voice_override_id.is_(None)).update({"audio_stale": True})
    return out


def _add_chosen(db: Session, p: Project, order_todo: list[Speaker], picks: dict, notes: dict, cands: list[Voice], taken: set[str]) -> None:
    """Add the chosen library voices to the account, all at the same time. A voice the account refuses (plan, slots) is replaced
    for its speaker by the next best voice by score, added one at a time as before, never one another speaker has."""
    from app.connectors.base import run_parallel

    need = [(s, picks[s.id][0]) for s in order_todo if picks.get(s.id) and not picks[s.id][0].in_account]
    if not need:
        return
    if len(need) == 1:  # nothing to wait for together: the plain way
        res = [(None, None)]
        try:
            vsvc.ensure_in_account(db, need[0][1])
        except Exception as exc:  # noqa: BLE001  sorted out below, like the parallel case
            res = [(None, exc)]
    else:
        from app.db.base import share_session

        jobs = [(vsvc.provider_of(v), v.provider_voice_id, v.name) for _, v in need]  # plain values: the workers never touch the session
        with share_session(db):
            res = run_parallel(lambda j: vsvc.add_remote(*j), jobs)
    failed: list[Speaker] = []
    for (s, v), (new_id, err) in zip(need, res):
        if err is None:
            if not v.in_account:
                vsvc.mark_added(db, v, new_id)
            notes[s.id].append("added to your voice account")
            continue
        if not isinstance(err, (PermanentError, TransientError)):
            raise err
        log.warning("could not add voice %s to the account: %s", v.name, err)
        cands[:] = [c for c in cands if c.id != v.id]
        taken.discard(v.id)
        failed.append(s)
    for s in failed:  # the next best voice by score, as before (the AI helper was already asked once)
        content = project_content(p)
        got = None
        while True:
            order = ranked(cands, s, p.dub_lang, taken, content)
            got = order[0] if order else None
            if not got or got[0].in_account:
                break
            try:
                vsvc.ensure_in_account(db, got[0])
                notes[s.id].append("added to your voice account")
                break
            except (PermanentError, TransientError) as exc:
                log.warning("could not add voice %s to the account: %s", got[0].name, exc)
                cands[:] = [c for c in cands if c.id != got[0].id]
        picks[s.id] = got
        if got:
            taken.add(got[0].id)
