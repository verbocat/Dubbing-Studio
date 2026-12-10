import pytest

from app.connectors import registry
from app.connectors.base import CueIn, PermanentError
from app.connectors.real.centroid import CentroidTranslation


def test_builds_dubbing_request_and_maps_results(monkeypatch):
    monkeypatch.setenv("CENTROID_API_URL", "http://centroid.test")
    monkeypatch.setenv("CENTROID_API_KEY", "x")
    seen = []

    def fake_post(self, body):
        seen.append(body)
        return {"results": {"hi": {"cues": [{"index": 2, "target": "दूसरा\nवाक्य"}, {"index": 1, "target": "पहला"}]}}}

    monkeypatch.setattr(CentroidTranslation, "_post", fake_post)
    cues = [CueIn(id="a", text="First", start_ms=1000, end_ms=2500, speaker="Asha", speaker_gender="female"),
            CueIn(id="b", text="Second", start_ms=3000, end_ms=4000)]
    out = registry.get("translation", "centroid").translate(cues, "en", "hi", [{"src": "Noun", "dst": "नाउन"}])
    assert out == ["पहला", "दूसरा वाक्य"]  # matched by index, line breaks removed
    b = seen[0]
    assert b["client"] == "lowerthird" and b["target_langs"] == ["hi"] and b["source_lang"] == "en"
    assert b["cues"][0] == {"index": 1, "start": 1.0, "end": 2.5, "text": "First", "speaker": "Asha", "speaker_gender": "female"}
    assert "Noun = नाउन" in b["context"]["notes"] and b["context"]["content_type"] == "voice-over dubbing script"


def test_missing_line_comes_back_empty_so_pipeline_flags_it(monkeypatch):
    monkeypatch.setenv("CENTROID_API_URL", "http://centroid.test")
    monkeypatch.setenv("CENTROID_API_KEY", "x")
    monkeypatch.setattr(CentroidTranslation, "_post", lambda self, body: {"results": {"hi": {"cues": [{"index": 1, "target": "ठीक"}]}}})
    out = CentroidTranslation().translate([CueIn(id="a", text="ok"), CueIn(id="b", text="two")], "en", "hi", [])
    assert out == ["ठीक", ""]


def test_not_configured_is_clear_and_health_never_calls(monkeypatch):
    monkeypatch.delenv("CENTROID_API_URL", raising=False)
    monkeypatch.delenv("CENTROID_API_KEY", raising=False)
    c = CentroidTranslation()
    assert c.health()["ok"] is False
    with pytest.raises(PermanentError):
        c.translate([CueIn(id="a", text="x")], "en", "hi", [])
