# Noun Dubbing Studio - frontend

React 19, Vite, Tailwind 4, TypeScript. Talks to the FastAPI backend in `../backend` through `/api/dub/v2` (cookie session plus CSRF header).

## Run it

1. Backend (from `noun-dubbing/backend`):

   ```
   set EMBEDDED_WORKER=1
   .venv\Scripts\python scripts/create_user.py you@example.com "Your Name" admin "YourPassw0rd1"
   .venv\Scripts\python -m uvicorn app.main:app --port 8000
   ```

   To use a throwaway database set `DATA_DIR` and `DATABASE_URL` (for example `sqlite:///C:/tmp/dub/dubbing.db`) before both commands.
   A 20 second sample video: `.venv\Scripts\python scripts/make_sample_media.py sample.mp4`.

2. Frontend (from `noun-dubbing/frontend`):

   ```
   npm install
   npm run dev        # http://127.0.0.1:5173, /api is proxied to http://127.0.0.1:8000
   ```

## Scripts

| Command | What it does |
| --- | --- |
| `npm run build` | type-check and production build |
| `npm run lint` | ESLint |
| `npm test` | Vitest (shortcut registry, typing safety, API client, timeline maths) |
| `npm run e2e` | Optional Playwright smoke test; needs `npx playwright install chromium` and both servers running. Skips itself when the app is not reachable. |

## Layout

- `src/lib` API client, upload, SSE, stores, IndexedDB buffer, shared AudioContext
- `src/keyboard` shortcut registry, keymap store (presets, remapping), dispatcher, cheat sheet and palette
- `src/studio` editor: segment list, player, canvas timeline, inspector tabs, autosave controller
- `src/pages` dashboard, new project, processing, linguist, voices, labs, admin, QC report, cast sheet, keyboard settings

## Keyboard

Press `?` for every shortcut and `Ctrl+K` (Cmd on Mac) for the palette. Single-key shortcuts never fire while you type in a field, and they can be switched off in Keyboard settings. Rebinding is in Keyboard settings; the keymap is saved to your account and to localStorage.
Browsers keep some combinations for themselves (Ctrl+W, Ctrl+T, Ctrl+N, Ctrl+Shift+N, Ctrl+Tab, F5, Ctrl+L). The defaults avoid them, but a custom binding to one of these may never reach the app.
