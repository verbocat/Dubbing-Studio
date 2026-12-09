# Architecture
- **API** `backend/app/api/*` under `/api/dub/v2`; cookie session + `X-CSRF-Token`; central RBAC in `app/auth/provider.py` (`project_access`). Errors are `{detail, code}`.
- **Jobs** DB-backed queue with leases (`app/jobs/queue.py`); separate worker `python -m app.jobs.worker`, or `EMBEDDED_WORKER=1`.
- **Pipeline** 14 idempotent, checkpointed steps (`app/pipeline/runner.py`): upload, extract, separate, transcribe, speakers, segment, translate, fit_text, review, voice, fit_audio, mix, qc_export, download. Chained steps use a Merkle-style hash; done markers are `__done__:<step>` artifacts; re-run from a step clears later markers.
- **Connectors** interfaces + fakes + real adapters behind `run_connector` (cache, budget guard, kill switch, circuit breaker, retries on transient errors, call log).
- **Audio** integer-ms timebase; block-wise sample-accurate mixer, one static master gain so stems sum to the mix; ffmpeg ebur128 loudness.
- **Fit ladder** native rate (≤1.25) → tempo (≤1.15) → borrow gap → shorten via LLM → needs review.
- **Storage** local, keys validated, HMAC-signed expiring URLs with Range support.
- **Frontend** React 19 + Vite + Tailwind 4; virtualised list, canvas timeline, central shortcut registry.
