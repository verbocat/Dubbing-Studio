"""Connector contract tests: the same suite runs against every implementation. Real ones only with RUN_REAL=1."""
import os

import numpy as np
import pytest
import soundfile as sf

from app.audio import ff
from app.connectors import registry
from app.connectors.base import CueIn, Delivery, SpeakerProfile, TTSRequest
from app.core.timebase import SR

REAL = os.environ.get("RUN_REAL") == "1"


def impls(kind):
    return [n for n in registry.names(kind) if n == "fake" or REAL]


@pytest.fixture()
def speech(tmp_path):
    t = np.arange(SR * 6) / SR
    x = np.zeros_like(t)
    for a, b in ((0.5, 2.5), (3.5, 5.5)):
        m = (t >= a) & (t < b)
        x[m] = 0.3 * np.sin(2 * np.pi * 500 * t[m]) * (0.6 + 0.4 * np.sin(2 * np.pi * 4 * t[m]))
    x += 0.05 * np.sin(2 * np.pi * 100 * t)
    p = tmp_path / "s.wav"
    sf.write(p, np.stack([x, x], axis=1).astype(np.float32), SR)
    return str(p)


@pytest.mark.parametrize("name", impls("separation"))
def test_separation_contract(name, speech, tmp_path):
    c = registry.get("separation", name)
    assert "ok" in c.health()
    seen = []
    r = c.separate(speech, str(tmp_path / "o"), seen.append)
    assert seen and seen[-1] == 1.0
    ff.wav_info(r.vocals), ff.wav_info(r.background)
    assert abs(ff.duration_ms(r.vocals) - 6000) < 300 and ff.wav_info(r.vocals).channels == 2


@pytest.mark.parametrize("name", impls("transcription"))
def test_transcription_contract(name, speech):
    r = registry.get("transcription", name).transcribe(speech, "en", True)
    assert r.words and all(w.end_ms > w.start_ms >= 0 for w in r.words)
    assert [w.start_ms for w in r.words] == sorted(w.start_ms for w in r.words)


@pytest.mark.parametrize("name", impls("translation"))
def test_translation_contract(name):
    cues = [CueIn(id="1", text="Hello there 42 friends", max_chars=60), CueIn(id="2", text="Goodbye", max_chars=20)]
    out = registry.get("translation", name).translate(cues, "en", "hi", [])
    assert len(out) == 2 and all(isinstance(x, str) and x for x in out)
    assert "42" in out[0]  # numbers preserved


@pytest.mark.parametrize("name", impls("llm"))
def test_llm_contract(name):
    c = registry.get("llm", name)
    sh = c.shorten("this is a rather long sentence that needs to be shortened please", 30, "en", n=2)
    assert sh and all(len(x) <= 40 for x in sh)
    d = c.analyze_delivery(None, "Wow!", "वाह!", [], SpeakerProfile())
    assert isinstance(d, Delivery) and 0 <= d.intensity <= 3 and 0 <= d.confidence <= 1
    bt = c.back_translate("Hello", "नमस्ते", "en", "hi")
    assert 0 <= bt.fidelity <= 1
    assert c.speaker_profile(None, "hello").gender in ("male", "female", "")


@pytest.mark.parametrize("name", impls("tts"))
def test_tts_contract(name, tmp_path):
    c = registry.get("tts", name)
    v = registry.get("voices", "fake").list_voices()[0].provider_voice_id if name == "fake" else os.environ.get("CONTRACT_VOICE_ID", "")
    req = TTSRequest(text="Hello there my friend", language="en", voice_id=v, delivery=Delivery(emotion="happy", tags=["laughs"]))
    r = c.synthesize(req, str(tmp_path / "t.wav"))
    assert r.duration_ms > 200 and abs(ff.duration_ms(r.wav_path) - r.duration_ms) < 100
    caps = c.voice_caps(v)
    assert hasattr(caps, "supports_tags") and hasattr(caps, "supports_style_prompt")
    assert "[" not in c.adapt_text(req) or caps.supports_tags  # tags only where supported


@pytest.mark.parametrize("name", impls("voices"))
def test_voices_contract(name):
    c = registry.get("voices", name)
    vs = c.list_voices("en")
    assert vs and all(v.provider_voice_id and v.name for v in vs)
    with pytest.raises(Exception):
        c.create_clone("x", [], "en", "")  # consent is mandatory at the connector level too
    cid = c.create_clone("x", ["a.wav"], "en", "consent-1")
    c.delete_clone(cid)


def test_unknown_connector_is_a_clear_error():
    with pytest.raises(Exception) as e:
        registry.get("tts", "nope")
    assert "not available" in str(e.value.detail)


def test_real_connectors_import_and_report_health_without_calls():
    for kind in registry._CLASSES:
        for n in registry.names(kind):
            c = registry.get(kind, n)
            h = c.health()  # must never make a paid call and never raise
            assert "ok" in h
