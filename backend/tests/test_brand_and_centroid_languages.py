"""No outside service names reach the screen; every Centroid language is offered (fake services only, no paid calls)."""
from app.connectors.base import PermanentError, TransientError
from app.core.brand import label, scrub
from app.services.languages import LANGUAGES, can_transcribe, can_voice, normalize, registry
from tests.helpers import make_user
from tests.test_api import client, login  # noqa: F401  (client is a fixture)

API = "/api/dub/v2"
VENDORS = ("elevenlabs", "eleven labs", "gemini", "demucs", "scribe", "google")

# Centroid's own list (Verbocat client/src/constants/languages.js, Dec 2026); regional variants share the base language.
CENTROID = ("af sq am ar-SA ar-EG ar-SY ar hy as az eu be bn bs bg my ca ceb zh zh-CN zh-TW hr cs da nl dz en en-GB en-US et "
            "fil fi fr fr-CA gl ka de el gu ht ha he hi hu is ig id ga it ja jv kn ks kk km rw kok ko ku ckb ky lo la lv lt lb mk "
            "mai mg ms ml mt mr mni mn ne no or om ps fa pl pt-BR pt-PT pt pa ro ru sa sr sd si sk sl so es es-419 su sw sv tg ta "
            "tt te th bo ti tr tk uk ur ug uz vi cy xh yi yo zu").split()


def _clean(text: str) -> bool:
    return not any(v in text.lower() for v in VENDORS)


def test_every_centroid_language_is_offered():
    codes = {x["code"] for x in registry()}
    assert [c for c in CENTROID if normalize(c) not in codes] == []
    assert len(codes) >= 114
    # the 85 the voice service speaks keep working as dub languages; the new ones are subtitles only
    assert can_voice("hi") and can_voice("zh") and can_voice("yue")
    assert not can_voice("sq") and not can_voice("zu") and not can_voice("ckb")
    assert can_transcribe("zu") and not can_transcribe("sq")
    assert sum(1 for x in LANGUAGES.values() if x.voice) == 85
    item = next(x for x in registry() if x["code"] == "am")
    assert item["voice"] is False and item["transcribe"] is True and item["script"] == "Ethiopic"


def test_scrub_removes_service_names():
    for raw in ["ElevenLabs rejected the request (401): invalid key", "ElevenLabs temporary error 503", "Demucs failed: out of memory",
                "Google rejected the request (403)", "Install google-auth to use Google connectors.", "gemini-3.5-flash-lite: quota",
                "model eleven_v3 not found", "see https://api.elevenlabs.io/v1/voices/abc", "ElevenLabs Scribe could not read the file"]:
        out = scrub(raw)
        assert _clean(out), (raw, out)
        assert out[:1].isupper() or not raw[:1].isupper()
    assert scrub("Centroid did not answer") == "Centroid did not answer"  # Noun's own service may be named
    assert scrub("") == "" and scrub(None) == ""
    assert label("tts:elevenlabs_tts") == "Studio voice engine" and label("gemini") == "Studio AI helper"
    assert _clean(label("google_voices")) and _clean(label("separation:local_demucs"))


def test_service_errors_reach_the_user_without_names(client):  # noqa: F811
    from app.main import app

    @app.get("/__t/refuse")
    def _refuse():
        raise PermanentError("ElevenLabs rejected the request (401): bad key")

    @app.get("/__t/busy")
    def _busy():
        raise TransientError("Gemini temporary error 503")

    for path in ("/__t/refuse", "/__t/busy"):
        r = client.get(path)
        assert r.status_code in (502, 503)
        assert _clean(r.json()["detail"]), r.json()["detail"]


def test_dub_language_that_cannot_be_spoken_is_refused_clearly(client):  # noqa: F811
    make_user("coord2@example.com", "coordinator")
    login(client, "coord2@example.com")
    r = client.post(f"{API}/projects", json={"name": "Alb", "source_lang": "en", "dub_lang": "sq"})
    assert r.status_code == 400 and r.json()["code"] == "dub_language_unsupported"
    assert "Albanian" in r.json()["detail"] and _clean(r.json()["detail"])
    r = client.post(f"{API}/projects", json={"name": "Lat", "source_lang": "la", "dub_lang": "hi"})
    assert r.status_code == 400 and r.json()["code"] == "source_language_unsupported"
    # as subtitles they are fine, and a heard-but-not-spoken language can be the video's language
    r = client.post(f"{API}/projects", json={"name": "Ok", "source_lang": "zu", "dub_lang": "hi", "subtitle_langs": ["sq", "la", "km"]})
    assert r.status_code == 200, r.text
    p = r.json()
    assert p["subtitle_langs"] == ["sq", "la", "km"]
    r = client.patch(f"{API}/projects/{p['id']}", json={"dub_lang": "km"})
    assert r.status_code == 400 and r.json()["code"] == "dub_language_unsupported"
    assert client.get(f"{API}/projects/{p['id']}").json()["dub_lang"] == "hi"  # refused change was not saved
    r = client.patch(f"{API}/projects/{p['id']}", json={"name": "Renamed"})
    assert r.status_code == 200  # other edits still work on a project whose source is subtitles-capable only


def test_admin_shows_service_labels_not_ids(client):  # noqa: F811
    make_user("admin9@example.com", "admin")
    login(client, "admin9@example.com")
    d = client.get(f"{API}/admin/connectors").json()
    assert all("label" in h and _clean(h["label"]) and _clean(h.get("detail") or "") for h in d["health"])
    assert all(_clean(v) for k in d["kinds"] for v in k["labels"].values())
