"""Any source and dub language, and subtitles in many languages (fake services only, no paid calls)."""
import json
import subprocess

from app.core.text import glossary_pairs, numbers
from app.exports import subtitles
from app.models import Voice
from app.services import tts as tsvc
from app.services.languages import LANGUAGES, get_language, name_of, normalize, registry
from tests.helpers import make_user, sample_video
from tests.test_api import client, drain, login, upload  # noqa: F401  (client is a fixture)

API = "/api/dub/v2"


def test_registry_covers_many_languages():
    codes = {x["code"] for x in registry()}
    assert len(codes) >= 80
    assert {"en", "hi", "es", "fr", "de", "ar", "ur", "bn", "ta", "te", "zh", "ja", "ko", "ru", "pt", "id", "th", "vi"} <= codes
    assert registry()[0]["code"] == "en" and registry()[1]["code"] == "hi"
    assert get_language("ar").rtl and get_language("he").rtl and not get_language("fr").rtl
    assert not get_language("ja").spaces and get_language("ja").cps < get_language("es").cps


def test_normalize_codes():
    assert normalize("HIN") == "hi" and normalize("eng") == "en" and normalize("hi-IN") == "hi"
    assert normalize("zh-TW") == "zh" and normalize("cmn") == "zh" and normalize("tl") == "fil" and normalize("nb") == "no"
    assert normalize("") == "" and normalize("xx") == "xx"
    assert name_of("pt") == "Portuguese" and name_of("xx") == "xx"
    assert get_language("xx").code == "xx"  # unknown language still works with safe defaults


def test_numbers_in_native_digits_match():
    assert numbers("Room ४२ at ٣ pm") == ["42", "3"]
    assert set(numbers("I have 42 apples")) == set(numbers("मेरे पास ४२ सेब हैं"))


def test_glossary_both_key_styles():
    assert glossary_pairs([{"source": "Noun", "target": "नाउन"}, {"src": "Kai", "dst": "काई"}, {"source": "x"}]) == [("Noun", "नाउन"), ("Kai", "काई")]


def test_subtitles_wrap_languages_without_spaces():
    text = "今日はとても良い天気ですね。公園に行きましょう。そこでお弁当を食べて、ゆっくり休みたいです。"
    cues = subtitles.build_cues([(0, 6000, text, "a")], "ja")
    L = get_language("ja")
    assert cues
    for c in cues:
        assert all(len(line) <= L.max_cpl for line in c.text.split("\n")), c.text
        assert c.text.count("\n") + 1 <= L.max_lines
    assert "".join(c.text.replace("\n", "") for c in cues) == text  # nothing lost or added
    en = subtitles.build_cues([(0, 3000, "Hello there, how are you doing today my friend?", "b")], "en")
    assert all(" " in c.text for c in en)


def test_speaking_speed_is_per_language():
    v = Voice(provider="fake", provider_voice_id="v", name="V", caps={}, cps=0.0)
    assert tsvc.cps_for(v, "ja") == get_language("ja").cps
    tsvc.calibrate(v, "नमस्ते आप कैसे हैं", 1500, "hi")
    hi = tsvc.cps_for(v, "hi")
    assert abs(hi - len("नमस्ते आप कैसे हैं") / 1.5) < 0.01
    assert tsvc.cps_for(v, "ja") == get_language("ja").cps  # a Hindi measurement says nothing about Japanese
    old = Voice(provider="fake", provider_voice_id="w", name="W", caps={}, cps=13.5)  # measured before per-language speeds
    assert tsvc.cps_for(old, "hi") == 13.5 and tsvc.cps_for(old, "zh") == get_language("zh").cps


def test_create_project_languages(client):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    r = client.post(f"{API}/projects", json={"name": "X", "source_lang": "es", "dub_lang": "es"})
    assert r.status_code == 400 and r.json()["code"] == "same_language"
    r = client.post(f"{API}/projects", json={"name": "X", "source_lang": "auto", "dub_lang": "ja-JP", "subtitle_langs": ["fr", "ja", "fr", "auto"],
                                            "glossary": [{"source": "Noun", "target": "ナウン"}]})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["source_lang"] == "auto" and p["dub_lang"] == "ja" and p["subtitle_langs"] == ["fr"]
    assert p["settings"]["auto_source"] is True
    assert p["glossary"][0]["src"] == "Noun" and p["glossary"][0]["target"] == "ナウン"
    r = client.patch(f"{API}/projects/{p['id']}", json={"subtitle_langs": ["de", "ja", "de"]})
    assert r.status_code == 200 and r.json()["subtitle_langs"] == ["de"]
    langs = client.get(f"{API}/languages").json()["items"]
    assert len(langs) >= 80 and all("name" in x and "code" in x for x in langs)


def test_any_language_pair_with_extra_subtitles(client, tmp_path):  # noqa: F811
    """Spanish video dubbed into Japanese, with French subtitles chosen at upload and German added later in the studio."""
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    r = client.post(f"{API}/projects", json={"name": "Multi", "mode": "ai_only", "source_lang": "es", "dub_lang": "ja", "subtitle_langs": ["fr", "es"]})
    assert r.status_code == 200, r.text
    pid = r.json()["id"]
    assert r.json()["subtitle_langs"] == ["fr"]  # the original language never needs translating
    assert upload(client, pid, sample_video(tmp_path)).status_code == 200
    assert client.post(f"{API}/projects/{pid}/jobs", json={}).status_code == 200
    drain()
    segs = client.get(f"{API}/projects/{pid}/segments").json()["items"]
    assert segs and all(s["translation"] for s in segs if s["kind"] == "dialogue")
    # the dub is in Japanese script (the fake writes made-up words in the target script)
    assert any(0x3040 <= ord(ch) <= 0x30FF for ch in segs[0]["translation"])

    tracks = client.get(f"{API}/projects/{pid}/subtitles").json()
    kinds = {t["code"]: t for t in tracks["items"]}
    assert set(kinds) == {"ja", "es", "fr"}
    assert kinds["ja"]["kind"] == "dub" and kinds["es"]["kind"] == "source" and kinds["fr"]["kind"] == "extra"
    assert all(t["ready"] for t in tracks["items"])
    for code in ("ja", "es", "fr"):
        cues = client.get(f"{API}/projects/{pid}/subtitles/{code}").json()["cues"]
        assert cues and all(c["text"] for c in cues), code

    r = client.post(f"{API}/projects/{pid}/subtitles/de/generate")
    assert r.status_code == 200, r.text
    assert {t["code"] for t in r.json()["items"]} == {"ja", "es", "fr", "de"} and r.json()["translated"] > 0
    assert client.get(f"{API}/projects/{pid}/subtitles/de").json()["cues"]
    assert client.post(f"{API}/projects/{pid}/subtitles/es/generate").json()["translated"] == 0  # the original: nothing to do

    assert client.put(f"{API}/projects/{pid}/subtitles/default", json={"lang": "it"}).status_code == 400
    assert client.put(f"{API}/projects/{pid}/subtitles/default", json={"lang": "fr"}).json()["default"] == "fr"

    # export: every subtitle language as a file and as a track inside the video, French switched on
    r = client.post(f"{API}/projects/{pid}/jobs", json={"from_step": "qc_export"})
    assert r.status_code == 200, r.text
    drain()
    ex = {e["name"]: e for e in client.get(f"{API}/projects/{pid}/exports").json()["items"]}
    assert {"subtitles_ja_dub.srt", "subtitles_es_source.srt", "subtitles_fr.srt", "subtitles_de.srt", "dubbed_video.mp4"} <= set(ex)
    from app.storage.local import get_storage

    path = get_storage().path(f"p/{pid}/export/dubbed_video.mp4")
    info = json.loads(subprocess.run(["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", str(path)],
                                     capture_output=True, text=True, check=True).stdout)
    subs = [s for s in info["streams"] if s["codec_type"] == "subtitle"]
    assert {s["tags"]["language"] for s in subs} == {"jpn", "spa", "fra", "deu"}
    assert [s["tags"]["language"] for s in subs if s["disposition"]["default"]] == ["fra"]
    assert any(s["codec_type"] == "video" for s in info["streams"]) and any(s["codec_type"] == "audio" for s in info["streams"])


def test_auto_detect_source_language(client, tmp_path, monkeypatch):  # noqa: F811
    from app.connectors import fakes

    real = fakes.FakeTranscription.transcribe

    def heard(self, audio_path, language, diarize=True):
        assert language == ""  # nothing forced: the service listens for the language
        res = real(self, audio_path, language, diarize)
        res.language = "spa"  # what a real service answers
        return res

    monkeypatch.setattr(fakes.FakeTranscription, "transcribe", heard)
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    r = client.post(f"{API}/projects", json={"name": "Auto", "mode": "ai_only", "source_lang": "auto", "dub_lang": "hi", "subtitle_langs": ["es", "en"]})
    pid = r.json()["id"]
    assert upload(client, pid, sample_video(tmp_path)).status_code == 200
    client.post(f"{API}/projects/{pid}/jobs", json={})
    drain()
    p = client.get(f"{API}/projects/{pid}").json()
    assert p["source_lang"] == "es" and p["subtitle_langs"] == ["en"]
    assert {t["code"] for t in client.get(f"{API}/projects/{pid}/subtitles").json()["items"]} == {"hi", "es", "en"}


def test_every_language_has_sane_numbers():
    for L in LANGUAGES.values():
        assert 3 <= L.cps <= 20 and 10 <= L.max_cpl <= 50 and L.name and L.locale, L
