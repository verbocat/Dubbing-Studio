import os

from app.core import config


def test_env_file_reaches_connectors_and_blanks_are_ignored(tmp_path, monkeypatch):
    f = tmp_path / ".env"
    f.write_text("CENTROID_API_KEY=abc\nELEVENLABS_API_KEY=\nSECRET_KEY=\n", encoding="utf-8")
    monkeypatch.delenv("CENTROID_API_KEY", raising=False)
    monkeypatch.delenv("ELEVENLABS_API_KEY", raising=False)
    config._load_env_file(f)
    assert os.environ["CENTROID_API_KEY"] == "abc"
    assert "ELEVENLABS_API_KEY" not in os.environ
    monkeypatch.delenv("CENTROID_API_KEY", raising=False)
