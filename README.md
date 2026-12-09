# Noun Dubbing Studio

AI dubbing studio built to merge into Noun later. Standalone app: FastAPI backend + React frontend. Runs end to end on **fake connectors with zero spend** by default.

## Quick start (Windows)
```powershell
cd backend
python -m venv .venv ; .\.venv\Scripts\pip install -r requirements.txt   # or requirements.in
.\.venv\Scripts\python scripts\create_user.py you@example.com "You" admin "Password123"
$env:EMBEDDED_WORKER="1"; .\.venv\Scripts\python -m uvicorn app.main:app --port 8000
# second terminal
cd frontend ; npm install ; npm run dev     # http://localhost:5173
```
Make a test video: `python scripts/make_sample_media.py sample.mp4`. ffmpeg must be on PATH.

## Tests
`cd backend; .\.venv\Scripts\python -m pytest tests` (44 tests, ~8 min) · `cd frontend; npm test; npm run build; npm run lint`.

## Modes
`ai_only`, `ai_plus_linguist` (pauses for human review), `full_linguist`. See ARCHITECTURE.md.

## Real services
Edit `backend/connectors.yaml` (`use: fake` → real) and set env var names from `.env.example`. Real connectors are written from vendor docs and **not yet verified with live keys**; see CONNECTORS.md.
