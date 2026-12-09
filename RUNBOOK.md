# Runbook
- Health: `/health`, `/ready`. Connector health: Admin page.
- Stuck job: worker lease expires and another worker resumes; finished steps are skipped. Cancel from the processing view.
- Spend: Admin → budget caps and kill switch (`data/runtime.json`).
- Re-run: processing view → re-run from step (`from_step`, `force`).
- Backup: copy `data/` (SQLite + media). Postgres via `DATABASE_URL`.
- **Security:** `backend/.env.bak_before_centroid_key` in the existing Transcribe repo holds live keys. It was never read. Rotate those keys and purge the file from git history.
