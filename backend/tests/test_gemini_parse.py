from app.connectors.real.google import Gemini


def _g(monkeypatch, payload):
    g = Gemini()
    monkeypatch.setattr(g, "_json", lambda *a, **k: payload)
    return g


def test_list_instead_of_object_is_unwrapped(monkeypatch):
    g = _g(monkeypatch, [{"emotion": "happy", "intensity": 2, "confidence": 0.8}])
    d = g.analyze_delivery(None, "hi", "नमस्ते", [], None)
    assert d.emotion == "happy" and d.intensity == 2


def test_garbage_gives_neutral_low_confidence(monkeypatch):
    for bad in ([], "nonsense", [1, 2], {"intensity": "very high"}):
        d = _g(monkeypatch, bad).analyze_delivery(None, "hi", "x", [], None)
        assert d.confidence == 0.0 or d.emotion == "neutral"
    assert _g(monkeypatch, [{"gender": "female"}]).speaker_profile(None, "x").gender == "female"
