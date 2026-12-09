@echo off
cd backend
set EMBEDDED_WORKER=1
start "api" .venv\Scripts\python -m uvicorn app.main:app --port 8000
cd ..rontend
npm run dev
