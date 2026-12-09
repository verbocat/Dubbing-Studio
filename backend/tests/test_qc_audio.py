"""QC checks against known-bad audio fixtures, loudness profiles, drift, delivery adapters."""
import numpy as np
import pytest
import soundfile as sf

from app.audio import loudness, mixer
from app.audio.mixer import ClipSpec, MixOptions, TrackSpec
from app.connectors.base import Delivery, TTSRequest
from app.connectors.real.elevenlabs import ElevenLabsTTS
from app.core.text import strip_tags
from app.core.timebase import SR
from app.qc import engine

T = np.arange(SR * 2) / SR


def wav(path, x):
    sf.write(path, x.astype(np.float32), SR)
    return str(path)


def speechlike(amp=0.3):
    return amp * np.sin(2 * np.pi * 300 * T) * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * T))


def test_clip_checks_detect_clipping_silence_dropout_clicks(tmp_path):
    good = engine.clip_stats(wav(tmp_path / "g.wav", speechlike()))
    assert good["peak"] < 0.9 and not good["dropout"] and good["clicks"] == 0
    clipped = engine.clip_stats(wav(tmp_path / "c.wav", np.clip(speechlike(2.5), -1, 1)))
    assert clipped["peak"] >= 0.999
    silent = engine.clip_stats(wav(tmp_path / "s.wav", np.zeros(SR * 2)))
    assert silent["rms_db"] < -60
    drop = speechlike()
    drop[int(0.5 * SR):int(1.7 * SR)] = 0  # a long hole inside the clip
    assert engine.clip_stats(wav(tmp_path / "d.wav", drop))["dropout"]
    click = speechlike(0.1)
    click[SR:SR + 3] = [0.9, -0.9, 0.9]
    click[SR + 3000:SR + 3003] = [0.9, -0.9, 0.9]
    click[SR + 6000:SR + 6003] = [0.9, -0.9, 0.9]
    click[SR + 9000:SR + 9003] = [0.9, -0.9, 0.9]
    assert engine.clip_stats(wav(tmp_path / "k.wav", click))["clicks"] > 3


def test_loudness_profiles_and_normalisation(tmp_path):
    p = loudness.get_profile("netflix")
    assert (p.target_lufs, p.tol_lu, p.true_peak_max) == (-27.0, 2.0, -2.0)
    assert loudness.get_profile("ebu_r128").target_lufs == -23.0
    wavp = wav(tmp_path / "t.wav", np.stack([speechlike(0.05)] * 2, axis=1))
    sf.write(wavp, np.tile(np.stack([speechlike(0.05)] * 2, axis=1), (3, 1)).astype(np.float32), SR)
    for prof in ("web", "ebu_r128", "netflix"):
        r = mixer.render(6000, [TrackSpec("t")], [ClipSpec("t", 0, wavp)], None, str(tmp_path / prof), MixOptions(profile=prof))
        pr = loudness.get_profile(prof)
        assert abs(r.final["lufs"] - pr.target_lufs) <= 0.6, (prof, r.final)
        assert r.final["true_peak"] <= pr.true_peak_max + 0.1


def test_mix_checks_flag_off_loudness_and_clipping(tmp_path):
    quiet = wav(tmp_path / "q.wav", np.tile(np.stack([speechlike(0.02)] * 2, axis=1), (3, 1)))
    r = mixer.render(6000, [TrackSpec("t")], [ClipSpec("t", 0, quiet)], None, str(tmp_path / "o"), MixOptions(normalize=False))
    info = {"mix": r.mix, "dialogue": r.dialogue, "bed": r.bed, "me_bed": r.me_bed, "stems": r.stems, "final": loudness.measure(r.mix)}

    class P:  # minimal project stand-in
        dub_lang = "hi"

    issues = engine.check_mix(P(), info, "web", None, 6000, None)
    assert any(i.check == "loudness" for i in issues)
    # a loud, clipping mix is a blocker
    loud = wav(tmp_path / "l.wav", np.clip(np.tile(np.stack([speechlike(3.0)] * 2, axis=1), (3, 1)), -1, 1))
    r2 = mixer.render(6000, [TrackSpec("t")], [ClipSpec("t", 0, loud)], None, str(tmp_path / "o2"), MixOptions(normalize=False))
    info2 = {"mix": r2.mix, "dialogue": r2.dialogue, "bed": r2.bed, "me_bed": r2.me_bed, "stems": r2.stems, "final": loudness.measure(r2.mix)}
    issues2 = engine.check_mix(P(), info2, "web", None, 6000, None)
    assert any(i.check in ("clipping", "true_peak") and i.severity == "blocker" for i in issues2)


def test_wrong_duration_is_blocker(tmp_path):
    x = wav(tmp_path / "a.wav", np.tile(np.stack([speechlike(0.2)] * 2, axis=1), (3, 1)))
    r = mixer.render(6000, [TrackSpec("t")], [ClipSpec("t", 0, x)], None, str(tmp_path / "o"), MixOptions())
    info = {"mix": r.mix, "dialogue": r.dialogue, "bed": r.bed, "me_bed": r.me_bed, "stems": r.stems, "final": r.final}
    issues = engine.check_mix(type("P", (), {})(), info, "web", None, 9000, None)
    assert any(i.check == "total_duration" and i.severity == "blocker" for i in issues)


def test_sync_check_detects_shifted_bed(tmp_path):
    rng = np.random.default_rng(1)
    env = np.repeat(rng.random(400), SR // 20)  # 20 s of blocky energy
    sig = (env * np.sin(2 * np.pi * 150 * np.arange(len(env)) / SR)).astype(np.float32)
    a, b = tmp_path / "a.wav", tmp_path / "b.wav"
    sf.write(a, np.stack([sig, sig], axis=1), SR)
    sf.write(b, np.stack([np.roll(sig, int(0.2 * SR)), np.roll(sig, int(0.2 * SR))], axis=1), SR)
    assert engine._bed_lag_ms(str(a), str(a)) == 0
    assert abs(abs(engine._bed_lag_ms(str(a), str(b))) - 200) <= 10


def test_per_track_mute_solo_gain_and_ducking(tmp_path):
    x = wav(tmp_path / "x.wav", np.stack([speechlike(0.3)] * 2, axis=1))
    bg = wav(tmp_path / "bg.wav", np.stack([0.2 * np.sin(2 * np.pi * 80 * T)] * 2, axis=1))
    o = MixOptions(normalize=False)
    clips = [ClipSpec("a", 0, x), ClipSpec("b", 0, x), ClipSpec("crowd", 0, x)]

    def level(tracks, name):
        r = mixer.render(2000, tracks, clips, bg, str(tmp_path / name), o)
        return r

    base = level([TrackSpec("a"), TrackSpec("b"), TrackSpec("crowd", ducks_background=False)], "base")
    muted = level([TrackSpec("a", mute=True), TrackSpec("b"), TrackSpec("crowd")], "muted")
    solo = level([TrackSpec("a", solo=True), TrackSpec("b"), TrackSpec("crowd")], "solo")
    peak = lambda p: float(np.abs(sf.read(p, dtype="float32")[0]).max())  # noqa: E731
    assert peak(muted.stems["a"]) == 0.0 and peak(base.stems["a"]) > 0.1
    assert peak(solo.stems["b"]) == 0.0 and peak(solo.stems["a"]) > 0.1
    # background ducked by dialogue tracks; a background_voices-only mix leaves it alone
    only_crowd = level([TrackSpec("a", mute=True), TrackSpec("b", mute=True), TrackSpec("crowd", ducks_background=False)], "oc")
    mid = int(SR * 1.0)
    d_base = abs(sf.read(base.bed, dtype="float32")[0][mid:mid + 4800]).max()
    d_crowd = abs(sf.read(only_crowd.bed, dtype="float32")[0][mid:mid + 4800]).max()
    assert d_base < d_crowd * 0.5
    # five tracks render with every stem the same length as the mix
    five = level([TrackSpec(i) for i in "abcde"], "five")
    assert len({sf.info(p).frames for p in [*five.stems.values(), five.mix, five.me_bed]}) == 1


def test_no_drift_over_ten_minutes(tmp_path):
    """Integer-sample placement: an impulse at 9:59.999 lands exactly where the one at 0 does (default 60 s; full run with -m slow)."""
    import os

    secs = 600 if os.environ.get("SLOW_DRIFT") else 60
    imp = np.zeros((480, 1), dtype=np.float32)
    imp[0] = 0.5
    p = tmp_path / "i.wav"
    sf.write(p, imp, SR)
    times = [0, 12345, secs * 1000 - 1001]
    r = mixer.render(secs * 1000, [TrackSpec("t")], [ClipSpec("t", t, str(p)) for t in times], None, str(tmp_path / "o"), MixOptions(normalize=False))
    with sf.SoundFile(r.mix) as f:
        found = []
        pos = 0
        while pos < f.frames:
            b = f.read(SR * 30, dtype="float32", always_2d=True)
            idx = np.nonzero(np.abs(b).max(axis=1) > 0.2)[0]
            found += [round((pos + i) * 1000 / SR) for i in idx]
            pos += len(b)
    assert sorted(set(found)) == times
    assert f.frames == secs * SR


def test_delivery_tags_adapter_and_never_in_text_outputs():
    tts = ElevenLabsTTS(model="eleven_v3")
    d = Delivery(emotion="excited", tags=["laughs"], volume="whisper")
    out = tts.adapt_text(TTSRequest(text="Hello world", language="en", voice_id="v", model="eleven_v3", delivery=d))
    assert out.startswith("[excited] [laughs] [whispers]") and out.endswith("Hello world")
    old = tts.adapt_text(TTSRequest(text="Hello world", language="en", voice_id="v", model="eleven_multilingual_v2", delivery=d))
    assert old == "Hello world"  # v2 does not support inline tags
    assert strip_tags(out) == "Hello world"
    from app.pipeline import timing

    assert timing.estimate_ms(out, 10.0) == timing.estimate_ms("Hello world", 10.0)  # tags never count toward duration


@pytest.mark.parametrize("bad", ["[not a tag!!]", "[x" + "y" * 50 + "]"])
def test_bad_tags_rejected(bad):
    from app.core.text import validate_tags

    assert validate_tags("hello " + bad)
