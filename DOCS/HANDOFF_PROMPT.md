# Noun Dubbing Studio: handoff prompt for a new chat

Paste everything below the line into a new chat, or tell the new chat to read this file first.
It was written on 2026-12-14 from the full build and test history. Where something is unverified, it says so.

---

## 0. How to work with me (read first)

- **Language:** short, plain, simple English. I often ask for "very simple language". Step-by-step commands in separate fenced `powershell` blocks.
- **Be honest:** never say "tests pass" without a real exit code. Say what you did not run or did not see in a browser.
- **Spending:** anything that calls a paid service (ElevenLabs, Gemini, Centroid) needs my go-ahead. Tests must use the fake connectors only.
- **Secrets:** never open, print or ask for `backend/.env`. It holds my real keys (ELEVENLABS_API_KEY, GEMINI_API_KEY, CENTROID_API_URL, CENTROID_API_KEY). Never ask me to paste keys in chat. Use env var NAMES only.
- **My running servers:** I run the backend (port 8000) and the frontend (port 5173) in my own PowerShell windows. Never kill them. Only stop test servers you started yourself (I used 8001 and 5180 for isolated test stacks).
- **Restarts:** the backend has no auto-reload. After any backend code change tell me to restart it. The frontend hot-reloads, so I only refresh the page.
- **Old repo rule:** the old `Transcribe` folder is read-only inspiration. Do not modify it. Do not read `Transcribe/backend/.env*`. `.env.bak_before_centroid_key` there holds live keys: they need rotating and purging from git history.
- **Commits:** local only, never pushed. Commit messages end with the `Co-Authored-By` trailer the session gives you. Commit only when I ask.
- **Don't break working code:** I have said many times "don't disturb code that can create new issues". Make small, targeted changes and run the related tests.

## 1. What this is

An AI dubbing studio to be integrated into my company's product "Noun" later. A user uploads a video. The system transcribes the speech, translates it, makes a new voice track in the target language, mixes it with the original background sound and exports video, audio, subtitles, script spreadsheet and a QC report. Source language is usually English and the target is Hindi.

- **Location:** `C:\Users\lover\Agentic Project\noun-dubbing` (own git repo, local commits only). It started inside `Transcribe\noun-dubbing` and was moved out. An empty `Transcribe\noun-dubbing` folder may remain and can be deleted.
- **Original brief:** `C:\Users\lover\OneDrive\Desktop\Noun-Dubbing-Build-Prompt-v2.md`.
- **Stack:** backend FastAPI + SQLAlchemy + SQLite (Python 3.11 venv at `backend/.venv`, the brief said 3.13), frontend React 19 + Vite + Tailwind 4 + TypeScript. API prefix `/api/dub/v2/`. Mutating calls need an `X-CSRF-Token` header. Vite proxies `/api` to port 8000.
- **Docs in the repo:** `README.md`, `ARCHITECTURE.md`, `CONNECTORS.md`, `DECISIONS.md`, `RUNBOOK.md`, `QC_SPEC.md`, `CONSENT_AND_RIGHTS.md`, `INTEGRATION_WITH_NOUN.md`, `INSPECTION_NOTES.md`, `DOCS/DATA_FLOW.md`, and an architecture diagram `DOCS/dubbing_studio_diagram.png` and `.svg`.

## 2. How it runs (my commands)

Backend, in one PowerShell window:
```powershell
cd "C:\Users\lover\Agentic Project\noun-dubbing\backend"
$env:EMBEDDED_WORKER="1"; .\.venv\Scripts\python -m uvicorn app.main:app --port 8000
```
Frontend, in another:
```powershell
cd "C:\Users\lover\Agentic Project\noun-dubbing\frontend"
npm run dev
```
Open http://127.0.0.1:5173. Create a login once with `backend\scripts\create_user.py <email> "<name>" admin "<password>"`. `scripts\make_sample_media.py` makes a synthetic test video. If Vite says another dev process exists, stop the old node process.

Checks: backend `.\.venv\Scripts\python -m ruff check .` and `-m pytest -p no:warnings -q` (a full run takes about 8 minutes; always read the real exit code). Frontend `npx tsc -b`, `npm run lint` (4 harmless warnings in Timeline.tsx, hooks.ts, ScriptTab.tsx), `npm test` (vitest, 33 tests), `npm run build`.

## 3. Architecture

- **Pipeline:** 14 checkpointed steps run by a worker (embedded when `EMBEDDED_WORKER=1`). Each step stores its result so a retry resumes from the last finished step. Jobs can run `only_steps` (voice, fit_audio, mix, qc_export, download) for quick regenerations. Known steps: 3 separate voice from background, 4 transcribe, 5 detect speakers (profiles + voice casting), 6 cut into lines (segments), 7 translate, 8 timing fit (text), 10 generate voices, 11 timing fit (audio), then mix, QC and export. Other numbers are approximate: check `backend/app/pipeline/`.
- **Three modes:** `ai_only` (no review, no approval buttons), `ai_plus_linguist` (pauses for human review, edits, approval and sign-off), `full_linguist`.
- **Connector layer (`backend/app/connectors/`):** every outside call goes through one place: `base.py` (cache, budget guard `guard_budget`, kill switch, retries, consent), `registry.py` (maps `connectors.yaml` choices to classes), `fakes.py` (free test connectors), `real/` (google.py, elevenlabs.py, centroid, demucs and others). Six service types: separation, transcription, translation, llm, tts, voices. Switch a provider by changing one `use:` line in `backend/connectors.yaml` and restarting. Tests set `CONNECTORS_FILE` to a missing file so they always use fakes.
- **Chosen providers (decided with me):** separation = local Demucs (RTX 3050 4 GB, wired but see section 6), transcription = ElevenLabs Scribe, translation = Centroid (our in-house product), LLM = Gemini `gemini-3.5-flash-lite`, TTS and voices = ElevenLabs (v3/v4).
- **Budget:** per-project and daily caps live in `backend/data/runtime.json` and are edited in Admin. Costs are ESTIMATES from rates in code, not real bills. The privacy switch "workspace_consent" only applies when real connectors are on.
- **Data:** SQLite at `backend/data/dubbing.db` (or from `DATABASE_URL`), media under `backend/data/media/p/<projectId>/...` (export files in `export/`). `create_all` runs at startup; an Alembic initial migration `0001` exists for real deployments.
- **Segments:** statuses draft, translated, in_review, needs_review, approved, audio_rendered, changes_requested. Flags `audio_stale`, `revision`, `approved_revision`. `changed_since_approval` is computed in `seg_out` (`app/api/segments.py`). Voice generation is in `app/pipeline/steps_audio.py` (`run_voice`).
- **Voice casting:** `app/services/voice_match.py` scores voices on gender, age, language, Indian accent and tone, avoids two speakers sharing a voice. `app/audio/pitch.py` estimates pitch and is the fallback when Gemini cannot judge a speaker (>=245 Hz child, >=205 young female, >=165 adult female, else adult male). Speaker profiling uses a 20 s sample of each speaker's own voice.
- **Frontend studio (`frontend/src/studio/`):** `store.ts` (state, selection, undo/redo including split and merge, batch ops), `SegmentList.tsx` (virtualized list, `ROW_H`), `Timeline.tsx`, `Player.tsx` and `engine.ts` (audio/video playback and mix sync), `Studio.tsx` (shortcuts, job polling), `tabs/SegmentTab.tsx`, `merge.tsx` (new), `pages/Processing.tsx` (steps with a Details toggle). `state/ui.ts` has `toast` and `confirm`. Instant voice tweaks (volume, pitch, bass, treble, speed) are applied to existing audio with ffmpeg in `work/fx` and used by the mix and export.

## 4. Build history (short)

1. Built the whole system from the brief on fake connectors: models, auth/RBAC, connectors, 14-step pipeline, audio engine (fit ladder, loudness, mixing), QC, API, React frontend, docs, tests. First two commits: `3c59b76`, `d4f3e22`.
2. Added Alembic, word timings, segment fades, new-project cost estimate, loudness profiles endpoint, default `DATABASE_URL` inside `DATA_DIR`.
3. Added a Centroid translation connector, based only on how the old Transcribe code calls Centroid (never its `.env`). Added `.env.example` in `backend/` and made the app load `backend/.env`.
4. Moved the project out of `Transcribe`.
5. Real-service testing with me, one bug at a time (section 5). Then features I asked for: AI-only without approvals, automatic voice casting, same-speaker segment joining, natural Hindi rewrite via Gemini, instant voice tweaks, laugh/sound lines, split/merge undo, merge-two-lines.

## 5. Bugs found and how they were fixed

| Problem seen | Cause | Fix |
|---|---|---|
| "Consent" error when creating a project with fake services | privacy switch was enforced for fakes too | switch applies only to real connectors |
| Gemini model not found | model `gemini-2.5-flash` retired | now `gemini-3.5-flash-lite` in code and `connectors.yaml` |
| Dub stopped at speaker profiling | Gemini failure was fatal | profiling/delivery/shortening/translation-check calls are now non-fatal and skipped with a warning |
| Translation step failed and retried | Gemini returned a list where a single answer was expected | adapter accepts lists and odd replies; error type shown in the step message |
| Dub only silent | player destroyed and recreated by React StrictMode, the revived engine had cancelled requests | engine revived properly; media refreshes after jobs |
| Dub only still silent / no Hindi in export | the speaker's default voice was a fake "Aarav" that ElevenLabs does not know | voices must belong to the active service; clear error; missing audio now blocks export |
| Final mix was noise, not dub | mix file was never rebuilt after regenerate, and a seek loop in the player chopped it | regenerate rebuilds the mix; seek loop removed (`MIX_NUDGE_S`, `MIX_RESYNC_S`) |
| Video stuck and repeating | same seek loop in `syncMix` | fixed and verified in browser |
| Laugh segment missing | no speaker, and mix only has the background | sound lines get a speaker; tag sent with a short sound (`[laughs] ha ha ha`, a tag-only line is rejected); no-text sound lines keep the original sound |
| Wrong voices for two girls | Gemini had no credit, profiles empty | pitch fallback, re-judging of blind speakers, child scoring boost for female voices |
| Steps 1-9 had no tick after approval | skipped steps not drawn as done | shown as done "kept from earlier run" |
| Regenerate stuck on "Generating voice" | job failed by budget cap but the failure was never reported | UI polls jobs every 3 s and shows the real error |
| Gemini cost shown as $3 | priced per character instead of per call | `units=1`, test added. Old inflated rows in the log still count toward spend |
| Undo ignored split | split not on the undo stack | split and merge are undoable |
| Out of Gemini credit stopped the dub | shortening and translation check were fatal | non-fatal, line is flagged instead |
| Search box icon overlapped text | padding overridden | CSS rule fixed |
| Details list of 14 steps clutter | n/a | hidden behind a Details button |

## 6. Current state (be careful, check git first)

- **Committed up to `378836e`.**
- **UNCOMMITTED work in the tree (merge/tag/overlap task):** `backend/app/api/segments.py`, `backend/app/pipeline/steps_audio.py`, `backend/tests/test_extras.py`, `frontend/src/studio/SegmentList.tsx`, `Studio.tsx`, `Timeline.tsx`, `store.ts`, and the new `frontend/src/studio/merge.tsx`. Run `git status` and `git diff` before touching them.
  - **Merge lines:** new `POST /projects/{pid}/segments/merge-pair` (body `first`, `second`, `force`): different speakers -> 422 `different_speakers`; spoken vs sound line -> 422; lines more than 5 s apart -> 409 `far_apart` unless `force`. The earlier line keeps its id. Frontend: a "Merge lines" button (list header and timeline toolbar) -> click two lines -> dialogs for different speakers and for far apart; Esc cancels; undo restores the original end time (`firstEnd`).
  - **Yellow tags:** `changed_since_approval` is hidden in `ai_only`; `run_voice` syncs `approved_revision` and finishes AI-only lines after fresh voice; AI-only split/merge keep lines out of review.
  - **Row overlap:** list row height 112, time and badge group no longer wrap, row `overflow-hidden`.
  - **Verified:** I checked the merge dialogs, join and undo in a browser on an isolated copy. Two new backend tests and the related test files passed earlier (`test_extras`, `test_api`, `test_pipeline`). The last full backend run and the final frontend checks after the last edit were interrupted, so run them again before committing. `tsc` passed after the last edit.
- **Real services never fully proven:** Demucs is NOT installed or running (the app has used the fake separator, an ffmpeg filter that imitates the split). The ElevenLabs, Gemini and Centroid adapters ran on real keys in my tests but are written from documentation, so expect small fixes. The Gemini natural-rewrite step has only been tested against the fake.
- **Admin budget:** I tried raising the project budget to $4 but it was never saved, `runtime.json` still says 2.0. The inflated old Gemini cost rows (about $1.57 each) still count. The automated fix of those database rows was refused, so do not retry it without asking me.

## 7. To do and known risks

1. Re-run my test project (`Real Demo video 3`, id `01f1a37cc54e4f8b`) from step 5 and check the two child voices are young female voices; regenerate stale lines; listen to Final mix. Ask me before spending.
2. Install and test local Demucs (torch CUDA build, then `pip install demucs`, set separation to `local_demucs`). The source video has almost no background sound, so the mix is mostly voice.
3. Ideas I asked for earlier, not done: auto-retry failed voice lines (a transient ElevenLabs error left a line with no audio); speed-ups (separation in parallel with transcription, Gemini delivery analysis in parallel; a 1 minute video takes about 3 minutes); floating Batch window.
4. Leftovers: real-API smoke script, load and benchmark scripts, worker cleanup of old data, Playwright run, wiring the word-timing/estimate/loudness endpoints into the frontend, video thumbnails.
5. Risks: every retry re-runs Demucs separation; the mix is a large WAV (about 17 MB per minute); signed media links expire after 15 minutes and the mix element does not refresh; deleting a line is not undoable; undoing a split makes the merged line's audio stale; ElevenLabs cost rate (0.30 per 1000 characters) is a guess.
6. Handover reminders: rotate keys in `Transcribe\backend\.env.bak_before_centroid_key` and purge it from git history; `Transcribe` is not a git repo so a diff check was impossible; no existing Transcribe file was modified.
