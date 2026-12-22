"""Deep casting: listen to each speaker and to many candidate voices, compare them side by side, and test a voice before it
is chosen.

1. The speaker: about 30 s of their own voice is measured (pitch, how much it moves, brightness, roughness) and the AI helper
   listens to it and writes a voice profile in numbers and words (pitch, depth, texture, age, energy, seriousness, menace,
   how comic it sounds, the main emotion...). Kept on the speaker (settings.voice_traits).
2. A wide pool of voices (POOL, the best by the ordinary score) is measured and listened to the same way from their free
   preview clips. Kept on the voice (caps.traits, caps.features), so each voice is heard once.
3. The pool is re-ordered by how close each voice is to the speaker, by profile and by measurement.
4. Side by side: the best COMPARE_N clips are heard together with the original by the strongest AI model, which scores how
   believable each one is as the same character. Free: no voice is generated.
5. Final test: the best voice reads about 30 s of the speaker's lines in the dub language, in the character's mood. It must
   pass two checks: the strongest AI model hears it against the original and must give PASS_MATCH or more, and the measured
   pitch and brightness must be close to the original. On a fail the next voice is tested (at most MAX_TESTS paid tests per
   speaker). When none passes, the best-scoring test is kept and the speaker is clearly flagged.

Nothing here ever stops the dub: anything that cannot be done leaves the ordinary casting as it was.
"""
from __future__ import annotations

import logging
import shutil
import uuid
from pathlib import Path

from sqlalchemy.orm import Session

from app.models import Project, Segment, Speaker, Voice

log = logging.getLogger("voice_audition")

# numeric traits (1-10) and how much each counts when two voices are compared: the body of the voice counts most
WEIGHTS = {"pitch": 3.0, "depth": 3.0, "texture": 2.0, "age": 2.0, "seriousness": 2.0, "comic": 2.0, "menace": 1.5, "energy": 1.0,
           "warmth": 1.0, "polish": 1.0, "authority": 1.0, "breathiness": 0.5, "pace": 0.5}
TRAITS_VERSION = 2  # profiles made by an older, weaker listener are made again
POOL = 24  # voices listened to per speaker (free preview clips, one AI call each, once per voice)
COMPARE_N = 5  # heard side by side with the original
MAX_TESTS = 3  # paid test recordings per speaker
PASS_MATCH = 80
SAMPLE_CHARS = 420  # about 30 s of speech
SAMPLE_S = 30.0
MIN_LINE_CHARS = 120  # a speaker with fewer characters of their own borrows lines from the scene for the test
ACTED = {"acting", "conversational"}
# measured limits between the test recording and the original (same lines, same mood): beyond them it is another voice
PITCH_RATIO_MAX = 1.3
BRIGHT_RATIO_MAX = 1.4
LISTEN_UNITS, JUDGE_UNITS = 2, 10
MIN_VOICED_S = 1.5  # less clear voice than this (a scream, one short word) and the measurements say little: they are not used
SHOUT_RATIO = 1.2  # median pitch this far above the base pitch: the speaker shouts or is excited, so the base pitch is their voice
# cartoons are voiced in a made-up, often exaggerated pitch (Subandi: the grown-up teacher speaks at about 250 Hz, as high as the
# boy): the dub follows the character (a grown man), so pitch distance to the original is not used there
STYLISED_KINDS = {"kids_animation", "animation"}  # cost estimate in units of the AI helper's rate: a better model costs more per call


def _num(d: dict, k: str) -> float | None:
    try:
        x = float(d.get(k))
    except (TypeError, ValueError):
        return None
    return x if x == x else None


def _vec(t: dict) -> dict[str, float]:
    out = {}
    for k in WEIGHTS:
        if k == "age":
            a = _num(t, "age_years")
            if a is not None:
                out[k] = max(1.0, min(10.0, a / 7.0))  # 7 years a step: 35 and 49 are two steps apart
            continue
        x = _num(t, k)
        if x is not None:
            out[k] = max(1.0, min(10.0, x))
    return out


def similarity(spk: dict, voice: dict) -> float | None:
    """How close two voice profiles are, 0 (nothing alike) to 1 (the same); None when they share no trait."""
    a, b = _vec(spk), _vec(voice)
    keys = [k for k in a if k in b]
    if not keys:
        return None
    w = sum(WEIGHTS[k] for k in keys)
    return round(1.0 - sum(WEIGHTS[k] * abs(a[k] - b[k]) for k in keys) / (9.0 * w), 3)


def _ratio(a: float | None, b: float | None) -> float | None:
    if not a or not b or a <= 0 or b <= 0:
        return None
    return max(a, b) / min(a, b)


def reliable(meas: dict | None) -> bool:
    """Enough clear voice was measured for the numbers to mean something (old measurements without voiced_s count as enough)."""
    m = meas or {}
    if not m:
        return False
    v = _num(m, "voiced_s")
    return v is None or v >= MIN_VOICED_S


def natural_pitch(meas: dict | None) -> float | None:
    """The speaker's natural speaking pitch: the median, or the base pitch when shouting pushed the median up. None when too
    little clear voice was measured."""
    m = meas or {}
    if not reliable(m):
        return None
    hz, base = _num(m, "pitch_hz"), _num(m, "base_pitch_hz")
    if hz and base and hz / base >= SHOUT_RATIO:
        return round(base * 1.08, 1)  # the low end sits a little under the natural voice
    return hz


def stylised(content: dict | None) -> bool:
    from app.services.voice_match import content_kind

    return content_kind(content) in STYLISED_KINDS


def trait_fit(spk: dict, voice: dict, spk_hz: float | None = None, voice_hz: float | None = None) -> tuple[float, list[str]]:
    """Points (and plain reasons) for how well a voice's profile matches the speaker's."""
    sim = similarity(spk, voice)
    if sim is None:
        return 0.0, []
    pts = round(120 * (sim - 0.65), 1)  # 0.9 alike: +30; 0.5: -18; 0.3: -42
    why = [f"sounds like the original ({round(sim * 100)}% alike)" if sim >= 0.75 else f"sounds different from the original ({round(sim * 100)}% alike)"]
    a, b = _vec(spk), _vec(voice)
    if "comic" in a and "comic" in b and b["comic"] - a["comic"] >= 3:
        pts -= 40
        why.append("too comic for this character")
    if "seriousness" in a and "seriousness" in b and a["seriousness"] - b["seriousness"] >= 3:
        pts -= 25
        why.append("too light for a serious character")
    if "depth" in a and "depth" in b and a["depth"] - b["depth"] >= 3:
        pts -= 20
        why.append("much thinner than the original voice")
    s_style, v_style = str(spk.get("style", "")).lower(), str(voice.get("style", "")).lower()
    if s_style in ACTED:
        if v_style in ("comedy", "cartoon"):
            pts -= 40
            why.append(f"a {v_style} voice for an acted character")
        elif v_style in ("narration", "announcer"):
            pts -= 20
            why.append(f"a {v_style} voice, not an actor")
    r = _ratio(spk_hz, voice_hz) if (spk_hz or 0) > 60 and (voice_hz or 0) > 60 else None
    if r and r > 1.3:
        pts -= min(40.0, (r - 1.3) * 100)
        why.append(f"pitch far from the original ({voice_hz:.0f} Hz against {spk_hz:.0f} Hz)")
    return pts, why


def feature_fit(spk: dict, voice: dict) -> tuple[float, list[str]]:
    """Points for what was measured (no AI): a voice much brighter or much smoother than the original is another voice. Preview
    clips are read calmly, so only big differences count."""
    pts, why = 0.0, []
    br = _ratio(_num(spk, "brightness_hz"), _num(voice, "brightness_hz"))
    if br and br > 1.5:
        pts -= min(30.0, (br - 1.5) * 60)
        brighter = (_num(voice, "brightness_hz") or 0) > (_num(spk, "brightness_hz") or 0)
        why.append("measured much " + ("brighter, lighter" if brighter else "darker") + " than the original")
    ns, nv = _num(spk, "noisiness"), _num(voice, "noisiness")
    if ns and nv and ns - nv > 0.08:
        pts -= 10
        why.append("measured much smoother than the rough original")
    return pts, why


def _short_traits(t: dict) -> dict:
    keep = ("pitch", "depth", "texture", "age_years", "energy", "seriousness", "menace", "comic", "polish", "style", "timbre", "can_play",
            "cannot_play", "summary", "pitch_hz", "emotion")
    out = {k: t[k] for k in keep if t.get(k) not in (None, "", [])}
    for k, v in (t.get("measured") or {}).items():
        out[f"measured_{k}"] = v
    return out


# ---------------------------------------------------------------- listening


def _llm():
    from app.connectors import registry

    return registry.get("llm")


def _speaker_audio(db: Session, p: Project, spk: Speaker) -> str | None:
    """About 30 s of this speaker's own voice (from the separated vocals); a speaker with very little speech gives what there is."""
    from app.pipeline.steps_media import _load_transcript, _voice_sample

    try:
        tr = _load_transcript(db, p.id)
        return _voice_sample(p.id, tr.words, spk.label, max_s=SAMPLE_S, min_s=0.3, events=tr.events)
    except Exception as exc:  # noqa: BLE001
        log.warning("no voice sample for %s: %s", spk.label, exc)
        return None


def speaker_traits(db: Session, p: Project, spk: Speaker, audio: str | None, job_id: str | None = None, fresh: bool = False) -> dict:
    """The speaker's voice profile, kept on the speaker. {} when the AI helper cannot hear it."""
    from app.audio.pitch import median_pitch, voice_features
    from app.connectors.base import run_connector
    from app.db.base import share_session

    have = (spk.settings or {}).get("voice_traits") or {}
    if have and not fresh and have.get("v") == TRAITS_VERSION:
        return have
    if not audio:
        return {}
    measured = voice_features(audio)
    prof = (spk.settings or {}).get("profile") or {}
    about = {"kind": "speaker", "gender": spk.gender, "age": spk.age, "manner": spk.notes, "role": prof.get("role", ""),
             "profession": prof.get("profession", ""), **{f"measured_{k}": v for k, v in measured.items()}}
    try:
        llm = _llm()
        with share_session(db):
            t = run_connector(llm, "voice_traits", lambda: llm.voice_traits(audio, about), units=LISTEN_UNITS, project_id=p.id,
                              job_id=job_id, retries=2)
    except Exception as exc:  # noqa: BLE001  the ordinary casting still works without it
        log.warning("speaker voice not analysed for %s: %s", spk.label, exc)
        return {}
    if not isinstance(t, dict) or not _vec(t):
        return {}
    hz = natural_pitch(measured) if measured else median_pitch(audio)
    if hz:
        t["pitch_hz"] = round(float(hz), 1)
    t["measured"], t["v"] = measured, TRAITS_VERSION
    spk.settings = {**(spk.settings or {}), "voice_traits": t}
    db.flush()
    return t


def preview_wav(vp, url: str, key: str) -> str | None:
    """The voice's free preview clip as 16 kHz mono WAV, kept on disk so it is fetched once. Safe in a worker thread."""
    from app.audio import ff
    from app.core.config import get_settings

    out = get_settings().data_dir / "cache" / "previews" / f"{key}.wav"
    if out.exists() and out.stat().st_size > 1000:
        return str(out)
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = get_settings().tmp_dir / f"prev_{key}_{uuid.uuid4().hex[:8]}"
    try:
        if not vp.preview_audio(url, str(tmp)):
            return None
        part = out.with_suffix(f".{uuid.uuid4().hex[:6]}.wav")
        ff.ffmpeg(["-i", str(tmp), "-ac", "1", "-ar", "16000", "-t", "40", str(part)], timeout=60)
        part.replace(out)
        return str(out)
    finally:
        tmp.unlink(missing_ok=True)


def _listen_one(vp, llm, url: str, key: str, about: dict, pid: str, job_id: str | None, need_traits: bool) -> tuple[dict, dict]:
    """(profile, measurements) of one voice from its preview clip. Plain values only: safe in a worker thread."""
    from app.audio.pitch import voice_features
    from app.connectors.base import run_connector

    wav = preview_wav(vp, url, key)
    if not wav:
        return {}, {}
    feats = voice_features(wav)
    t = {}
    if need_traits:
        info = {**about, **{f"measured_{k}": v for k, v in feats.items()}}
        t = run_connector(llm, "voice_traits", lambda: llm.voice_traits(wav, info), units=LISTEN_UNITS, project_id=pid, job_id=job_id,
                          retries=2)
    return t, feats


def voice_traits(db: Session, p: Project, voices: list[Voice], job_id: str | None = None) -> int:
    """Measure and listen to every voice that was not done yet (from its free preview clip), all at the same time; keep both on
    the voice. Returns how many were listened to now. Never raises."""
    from app.connectors.base import run_parallel
    from app.db.base import share_session
    from app.services import voices as vsvc

    def need(v: Voice) -> bool:
        return ((v.caps or {}).get("traits") or {}).get("v") != TRAITS_VERSION

    todo = list({v.id: v for v in voices if v.preview_url and (need(v) or "features" not in (v.caps or {}))}.values())
    if not todo:
        return 0
    try:
        llm = _llm()
        jobs = [(vsvc.provider_of(v), v.preview_url, v.id, {"kind": "voice", "name": v.name, "gender": v.gender, "age": v.age,
                                                              "description": str((v.caps or {}).get("style", ""))[:200]}, need(v)) for v in todo]
        with share_session(db):
            got = run_parallel(lambda j: _listen_one(j[0], llm, j[1], j[2], j[3], p.id, job_id, j[4]), jobs, max_workers=10)
    except Exception as exc:  # noqa: BLE001
        log.warning("library voices not analysed: %s", exc)
        return 0
    n = 0
    for v, (res, err) in zip(todo, got):
        if err is not None:
            log.warning("voice %s not analysed: %s", v.name, err)
            continue
        t, feats = res
        caps = dict(v.caps or {})
        if feats:
            caps["features"] = feats
        if isinstance(t, dict) and _vec(t):
            caps["traits"] = {**t, "v": TRAITS_VERSION}
            n += 1
        v.caps = caps
    db.flush()
    return n


def rerank(db: Session, p: Project, spk: Speaker, pool: list[tuple], spk_traits: dict, job_id: str | None = None) -> list[tuple]:
    """The pool again, best first, now with how close each voice sounds to the speaker (profile and measurements)."""
    if not spk_traits or not pool:
        return pool
    from app.services.voice_match import project_content, voice_pitch

    voice_traits(db, p, [t[0] for t in pool[:POOL]], job_id)
    spk_meas = spk_traits.get("measured") or {}
    styl = stylised(project_content(p))
    # the measured pitch is compared only when it means something: enough clear voice, not a cartoon's made-up pitch, and
    # the natural voice rather than a shout (old profiles without measurements keep the pitch the AI helper noted)
    spk_hz = None if styl else (natural_pitch(spk_meas) if spk_meas else _num(spk_traits, "pitch_hz"))
    use_feats = reliable(spk_meas) and not styl
    out = []
    for v, pts, why in pool:
        vt = (v.caps or {}).get("traits") or {}
        if vt:
            add, more = trait_fit(spk_traits, vt, spk_hz, voice_pitch(v))
            if spk_meas and not reliable(spk_meas):  # heard from a second of speech or a scream: a weak guide
                add = round(add * 0.5, 1)
            fadd, fmore = feature_fit(spk_meas, (v.caps or {}).get("features") or {}) if use_feats else (0.0, [])
            out.append((v, pts + add + fadd, why + more + fmore))
        else:
            out.append((v, pts - 40, why + ["not listened to"]))  # a voice that could not be heard is no safer bet
    out.sort(key=lambda t: (-t[1], t[0].name, t[0].id))
    return out


def compare(db: Session, p: Project, spk: Speaker, ordered: list[tuple], original: str, content: dict, job_id: str | None = None) -> tuple[list[tuple], bool]:
    """The best few voices heard side by side with the original by the strongest AI model; its verdict re-orders them.
    Returns (the order, whether the AI helper answered)."""
    from app.connectors.base import run_connector
    from app.db.base import share_session
    from app.services import voices as vsvc

    top = []
    for t in ordered:
        if len(top) >= COMPARE_N:
            break
        v = t[0]
        if not v.preview_url:
            continue
        try:
            wav = preview_wav(vsvc.provider_of(v), v.preview_url, v.id)
        except Exception as exc:  # noqa: BLE001
            log.warning("no preview for %s: %s", v.name, exc)
            continue
        if wav:
            top.append((t, wav))
    if len(top) < 2:
        return ordered, False
    cands = [{"id": str(i), "name": t[0].name, "_path": wav, "heard_profile": _short_traits((t[0].caps or {}).get("traits") or {})}
             for i, (t, wav) in enumerate(top)]
    try:
        llm = _llm()
        with share_session(db):
            got = run_connector(llm, "compare_voices", lambda: llm.compare_voices(original, cands, _brief(spk, content)),
                                units=JUDGE_UNITS, project_id=p.id, job_id=job_id, retries=2)
    except Exception as exc:  # noqa: BLE001
        log.warning("voices not compared for %s: %s", spk.label, exc)
        return ordered, False
    seen: dict[int, tuple[float, str]] = {}
    for g in got or []:
        try:
            i = int(str(g.get("id", "")).strip())
            sv = float(g.get("same_voice"))
        except (TypeError, ValueError, AttributeError):
            continue
        if 0 <= i < len(top) and i not in seen:
            seen[i] = (sv, str(g.get("reason", ""))[:120])
    if not seen:
        return ordered, False
    rescored = []
    for i, (t, _) in enumerate(top):
        sv, reason = seen.get(i, (30.0, "not judged"))
        rescored.append((t[0], t[1] + (sv - 50) * 1.5, t[2] + [f"heard side by side with the original: {round(sv)}/100" + (f" ({reason})" if reason else "")]))
    rescored.sort(key=lambda t: (-t[1], t[0].name, t[0].id))
    ids = {t[0].id for t in rescored}
    return rescored + [t for t in ordered if t[0].id not in ids], True


# ---------------------------------------------------------------- the final test


def sample_text(db: Session, p: Project, spk: Speaker, job_id: str | None = None) -> str:
    """About 30 s of lines in the dub language for the test: this speaker's own lines, plus lines from the scene when they say
    very little. Uses the translated lines when there are some; before the translation step the AI helper translates them (kept
    on the speaker, so it is done once)."""
    segs = db.query(Segment).filter_by(project_id=p.id, kind="dialogue").order_by(Segment.start_ms).all()
    own = [s for s in segs if s.speaker_id == spk.id]
    done = [s.translation.strip() for s in own if (s.translation or "").strip()]
    if done and sum(len(x) for x in done) >= MIN_LINE_CHARS:
        return _take(done)
    kept = (spk.settings or {}).get("audition_text")
    if kept:
        return kept
    if own and sum(len(s.translation or "") for s in own) < MIN_LINE_CHARS and segs:
        others = [s.translation.strip() for s in segs if s.speaker_id != spk.id and (s.translation or "").strip()]
        if done or others:
            return _take(done + others)
    src = [s.text.strip() for s in own if (s.text or "").strip()] or _source_lines(db, p, spk.label)
    if sum(len(x) for x in src) < MIN_LINE_CHARS:  # says very little: borrow lines from the scene, only to hear the voice
        src = src + [s.text.strip() for s in segs if s.speaker_id != spk.id and (s.text or "").strip()]
    src_txt = _take(src, SAMPLE_CHARS * 3 // 4)
    if not src_txt:
        return ""
    from app.connectors.base import run_connector
    from app.db.base import share_session

    lines = [{"id": "1", "speaker": spk.name, "gender": spk.gender, "original": src_txt, "max_chars": int(len(src_txt) * 1.4)}]
    try:
        llm = _llm()
        with share_session(db):
            got = run_connector(llm, "adapt_dialogue", lambda: llm.adapt_dialogue(lines, p.source_lang or "auto", p.dub_lang),
                                units=1, project_id=p.id, job_id=job_id, retries=2)
    except Exception as exc:  # noqa: BLE001
        log.warning("test lines not translated for %s: %s", spk.label, exc)
        return ""
    txt = str((got or {}).get("1", "")).strip()
    if txt:
        spk.settings = {**(spk.settings or {}), "audition_text": txt}
        db.flush()
    return txt


def _take(lines: list[str], limit: int = SAMPLE_CHARS) -> str:
    out, n = [], 0
    for t in lines:
        if n >= limit:
            break
        out.append(t)
        n += len(t) + 1
    return " ".join(out)[: limit + 120]


def _source_lines(db: Session, p: Project, label: str) -> list[str]:
    from app.pipeline.steps_media import _load_transcript

    try:
        tr = _load_transcript(db, p.id)
    except Exception:  # noqa: BLE001
        return []
    lines: list[list] = []
    for w in sorted((w for w in tr.words if w.speaker == label), key=lambda w: w.start_ms):
        if lines and w.start_ms - lines[-1][0] < 900:
            lines[-1][0] = w.end_ms
            lines[-1][1].append(w.text)
        else:
            lines.append([w.end_ms, [w.text]])
    return [" ".join(x[1]).replace(" ,", ",").replace(" .", ".").strip() for x in lines]


def _brief(spk: Speaker, content: dict) -> dict:
    prof = (spk.settings or {}).get("profile") or {}
    out = {"gender": spk.gender, "age": spk.age, "manner": spk.notes, "role": prof.get("role", ""), "profession": prof.get("profession", ""),
           "original_voice": prof.get("source_voice", ""), "casting_brief": prof.get("casting_brief", ""),
           "voice_profile": _short_traits((spk.settings or {}).get("voice_traits") or {})}
    if content:
        out["production"] = {k: content.get(k) for k in ("content_type", "genre", "tone", "voice_direction") if content.get(k)}
    return out


def _mood(spk: Speaker):
    """How the test is read: in the character's own main mood, so it is compared with the original fairly."""
    from app.connectors.base import Delivery
    from app.services import tone

    t = (spk.settings or {}).get("voice_traits") or {}
    emo = str(t.get("emotion") or "").lower()
    if emo not in tone.EMOTIONS or emo == "neutral":
        return None
    try:
        n = int(float(t.get("intensity") or 2))
    except (TypeError, ValueError):
        n = 2
    return Delivery(emotion=emo, intensity=max(1, min(3, n)), confidence=0.8)


def measured_problems(orig: dict, test: dict, stylised_pitch: bool = False) -> list[str]:
    """Differences between the test recording and the original that the measurements show beyond doubt. The original's own
    range (calm base pitch to its median, which shouting raises) is allowed, with PITCH_RATIO_MAX room on each side. Nothing
    is judged on too little clear voice, and a cartoon's made-up pitch is not compared."""
    out: list[str] = []
    if not reliable(orig) or not reliable(test):
        return out
    hz, th = _num(orig, "pitch_hz"), _num(test, "pitch_hz")
    lo = _num(orig, "base_pitch_hz") or hz
    if hz and th and lo and not stylised_pitch:
        lo, hi = min(lo, hz) / PITCH_RATIO_MAX, max(lo, hz) * PITCH_RATIO_MAX
        if th < lo or th > hi:
            higher = th > hi
            out.append(f"measured pitch {th:.0f} Hz against {hz:.0f} Hz in the original ("
                       + ("much higher" if higher else "much lower") + ")")
    br = _ratio(_num(orig, "brightness_hz"), _num(test, "brightness_hz"))
    if br and br > BRIGHT_RATIO_MAX and not stylised_pitch:
        brighter = (_num(test, "brightness_hz") or 0) > (_num(orig, "brightness_hz") or 0)
        out.append("measured tone much " + ("brighter and lighter" if brighter else "darker") + " than the original")
    return out


def test_voice(db: Session, p: Project, spk: Speaker, v: Voice, text: str, original: str, content: dict,
               job_id: str | None = None) -> dict:
    """Record the test with this voice and judge it. Raises on a failed paid call (the caller moves on)."""
    from app.audio import ff
    from app.audio.pitch import voice_features
    from app.connectors.base import run_connector
    from app.core.config import get_settings
    from app.db.base import share_session
    from app.pipeline.steps_media import work
    from app.services import tts as tts_svc
    from app.services import voices as vsvc
    from app.storage.local import get_storage

    vsvc.ensure_in_account(db, v)
    with share_session(db):
        res = tts_svc.synth(p, text, v, _mood(spk), 1.0, job_id=job_id)
    keep = get_storage().path(work(p.id, f"audition/{spk.label}_{v.id}.wav"))
    keep.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(res.wav_path, keep)
    Path(res.wav_path).unlink(missing_ok=True)
    small = get_settings().tmp_dir / f"aud_{uuid.uuid4().hex[:8]}.wav"
    try:
        ff.ffmpeg(["-i", str(keep), "-ac", "1", "-ar", "16000", str(small)], timeout=60)
        meas = voice_features(str(small))
        orig = ((spk.settings or {}).get("voice_traits") or {}).get("measured") or {}
        from app.services.voice_match import project_content

        probs_m = measured_problems(orig, meas, stylised(project_content(p))) if len(orig) and len(meas) else []
        facts = {"name": v.name, "gender": v.gender, "age": v.age, **{f"measured_test_{k}": x for k, x in meas.items()},
                 **{f"measured_original_{k}": x for k, x in orig.items()}, "voice_profile": _short_traits((v.caps or {}).get("traits") or {})}
        llm = _llm()
        with share_session(db):
            got = run_connector(llm, "audition", lambda: llm.audition(original, str(small), _brief(spk, content), facts, p.dub_lang),
                                units=JUDGE_UNITS, project_id=p.id, job_id=job_id, retries=2)
    finally:
        small.unlink(missing_ok=True)
    got = got if isinstance(got, dict) else {}
    match = _num(got, "match")
    probs = got.get("problems") or []
    if isinstance(probs, str):
        probs = [probs]
    ok = bool(got.get("pass")) and match is not None and match >= PASS_MATCH and not probs_m
    return {"voice_id": v.id, "voice": v.name, "match": round(match) if match is not None else None, "pass": ok,
            "heard": bool(got), "reason": str(got.get("reason", ""))[:240],
            "problems": (probs_m + [str(x)[:120] for x in probs])[:6], "measured": meas, "sample": keep.name}


def final_check(db: Session, p: Project, spk: Speaker, ordered: list[tuple], original: str | None, content: dict,
                job_id: str | None = None) -> tuple[tuple | None, dict]:
    """Test the voices in this order (at most MAX_TESTS); the first that passes is chosen. Returns (the chosen entry or None
    when nothing could be tested, what happened)."""
    from app.connectors.base import BudgetExceeded

    report: dict = {"tests": []}
    if not ordered or not original:
        return None, report
    text = sample_text(db, p, spk, job_id)
    if not text:
        report["note"] = "no lines to test with"
        return None, report
    tests: list[tuple[tuple, dict]] = []
    for entry in ordered:
        if len(tests) >= MAX_TESTS:
            break
        try:
            r = test_voice(db, p, spk, entry[0], text, original, content, job_id)
        except Exception as exc:  # noqa: BLE001  a voice that cannot be tested is skipped; spending stops at a budget limit
            log.warning("voice test failed for %s with %s: %s", spk.label, entry[0].name, exc)
            if isinstance(exc, BudgetExceeded):
                report["note"] = "spending limit reached"
                break
            continue
        if not r["heard"]:  # the AI helper gave no opinion: nothing to decide on
            report["note"] = "the final check gave no answer"
            break
        tests.append((entry, r))
        report["tests"].append(r)
        if r["pass"]:
            report["passed"] = True
            return entry, report
    if not tests:
        return None, report
    best = max(tests, key=lambda t: (t[1]["match"] or 0) - 15 * len([x for x in t[1]["problems"] if x.startswith("measured")]))
    report["passed"] = False
    report["flag"] = (f"No voice passed the final listening test; the closest ({best[1]['voice']}, {best[1]['match']}/100) is used. "
                      "Please listen to this speaker.")
    return best[0], report


# ---------------------------------------------------------------- one speaker, start to end


def deep_cast(db: Session, p: Project, spk: Speaker, pool: list[tuple], content: dict, job_id: str | None = None,
              fresh: bool = False) -> tuple[list[tuple], dict]:
    """Listen to the speaker and the pool, then hear the best side by side with the original. Returns (the pool re-ordered,
    the report: "original" is the speaker's audio for the final test). Never raises."""
    report: dict = {}
    try:
        audio = _speaker_audio(db, p, spk)
        report["original"] = audio
        t = speaker_traits(db, p, spk, audio, job_id, fresh)
        if t:
            pool = rerank(db, p, spk, pool[:POOL], t, job_id) + pool[POOL:]
            report["listened"] = True
            pool, report["compared"] = compare(db, p, spk, pool, audio, content, job_id)
    except Exception as exc:  # noqa: BLE001
        log.warning("deep casting skipped for %s: %s", spk.label, exc)
    return pool, report


def check_lines(report: dict) -> list[str]:
    """Plain reasons for the casting note."""
    out = []
    if report.get("flag"):
        out.append(report["flag"])
    for r in report.get("tests") or []:
        verdict = "passed" if r["pass"] else "failed"
        extra = r["reason"] or ""
        if not r["pass"] and r.get("problems"):
            extra = "; ".join(r["problems"][:2])
        out.append(f"{r['voice']} {verdict} the final listening test ({r['match']}/100)" + (f": {extra}" if extra else ""))
    return out
