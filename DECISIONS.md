# Decisions
- Python 3.11 used (spec says 3.13; not installed). pip-tools since `uv` is absent.
- `create_all` used instead of Alembic migrations so far; add Alembic before any Postgres deployment.
- In `ai_plus_linguist` the review step renders a draft voice and fit so linguists can listen; resume after sign-off reruns from `voice`.
- Mixer applies one static linear master gain (no limiter pumping) so stems sum exactly to the mix.
- Circuit-open is a retryable error, so jobs back off instead of failing.
- Real connectors are written from docs and not verified with live keys.
- Timeline is a custom canvas; WaveSurfer only in the linguist player.
- Alembic: `alembic upgrade head` from `backend/` (initial migration 0001). `init_db()` still calls `create_all` for dev/tests; use Alembic for Postgres and any persistent deployment. DATABASE_URL defaults to SQLite inside DATA_DIR.
