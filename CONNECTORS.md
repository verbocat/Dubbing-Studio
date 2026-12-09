# Connectors
Set in `backend/connectors.yaml`. All default to `fake`.
| Kind | Implementations |
|---|---|
| separation | fake, local Demucs, Inworld (stub), remote_http |
| transcription | fake, ElevenLabs Scribe, Google STT v2 |
| translation | fake, Google Translate v3 |
| llm | fake, Gemini |
| tts | fake, ElevenLabs v3/v4, Google TTS |
| voices | fake, ElevenLabs (consent-gated cloning), Google stub |
Env var names: see `.env.example`. Contract tests (`tests/test_contracts.py`) run against every implementation; real ones only with `RUN_REAL=1`. **Real adapters are unverified with live keys.** Never run live-key smoke tests from CI.
