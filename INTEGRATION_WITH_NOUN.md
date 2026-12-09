# Integration with Noun
Mount the router (`app.main` prefix `/api/dub/v2`) in Noun's backend; replace `LocalAuthProvider` with Noun's auth by implementing `AuthProvider`; point `DATABASE_URL` at Noun's Postgres (add Alembic first); copy `frontend/src` routes under Noun's shell using its `--kt-*` tokens. Nothing in the existing Transcribe code was modified.
