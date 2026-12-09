from __future__ import annotations

import logging
import os
import shutil
import time
import uuid
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api import admin, auth_routes, projects, segments, studio, voices
from app.core import runtime
from app.core.config import get_settings
from app.core.errors import install_handlers
from app.db.base import SessionLocal, init_db

PREFIX = "/api/dub/v2"
log = logging.getLogger("app")
JSON_LIMIT = 2 * 1024 * 1024


class _Json(logging.Formatter):
    def format(self, r):
        import json

        d = {"t": self.formatTime(r), "lvl": r.levelname, "log": r.name, "msg": r.getMessage()}
        if hasattr(r, "cid"):
            d["cid"] = r.cid
        return json.dumps(d)


def _banner() -> None:
    log.warning("Demucs model weights are NOT bundled and carry their own licence: clear the licence before commercial use. "
                "Inworld Voice Isolator (Apache-2.0) is the documented permissive alternative.")


@asynccontextmanager
async def lifespan(app: FastAPI):
    h = logging.StreamHandler()
    h.setFormatter(_Json())
    logging.getLogger().handlers = [h]
    logging.getLogger().setLevel(logging.INFO)
    get_settings()
    init_db()
    runtime.load()
    if get_settings().secret_key == "dev-only-change-me" and get_settings().environment != "dev":
        raise RuntimeError("Set SECRET_KEY in your environment before running outside development.")
    _banner()
    worker = None
    if os.environ.get("EMBEDDED_WORKER") == "1":
        from app.jobs.worker import Worker

        worker = Worker().start()
    yield
    if worker:
        worker.shutdown(10)


app = FastAPI(title="Noun Dubbing Studio", version="1.0.0", openapi_url=f"{PREFIX}/openapi.json", docs_url=f"{PREFIX}/docs", lifespan=lifespan)
install_handlers(app)
app.add_middleware(CORSMiddleware, allow_origins=get_settings().cors_list, allow_credentials=True, allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
                   allow_headers=["Content-Type", "X-CSRF-Token", "Upload-Offset", "Last-Event-ID"])


@app.middleware("http")
async def guard(request: Request, call_next):
    cid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    is_chunk = request.method == "PUT" and "/upload/" in request.url.path
    is_multipart = "multipart/form-data" in request.headers.get("content-type", "")
    try:
        n = int(request.headers.get("content-length", "0"))
    except ValueError:
        n = 0
    if not is_chunk and not is_multipart and n > JSON_LIMIT:
        return JSONResponse({"detail": "That request is too large.", "code": "too_large"}, status_code=413)
    t0 = time.time()
    resp = await call_next(request)
    resp.headers.update({"X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "same-origin", "X-Request-ID": cid,
                         "Content-Security-Policy": "frame-ancestors 'none'", "Permissions-Policy": "microphone=(self), camera=()"})
    if request.url.path.startswith(PREFIX) and "/events" not in request.url.path:
        log.info("%s %s %s %dms", request.method, request.url.path, resp.status_code, int((time.time() - t0) * 1000), extra={"cid": cid})
    return resp


for r in (auth_routes.router, projects.router, segments.router, studio.router, studio.files_router, voices.router, admin.router):
    app.include_router(r, prefix=PREFIX)


@app.get("/health")
def health():
    return {"ok": True}


@app.get("/ready")
def ready():
    s = get_settings()
    try:
        db = SessionLocal()
        db.execute(__import__("sqlalchemy").text("select 1"))
        db.close()
        free = shutil.disk_usage(s.data_dir).free
        ok = free > s.min_free_disk_bytes
        return JSONResponse({"ok": ok, "db": True, "free_disk_mb": free // 2**20, "ffmpeg": bool(shutil.which("ffmpeg"))}, status_code=200 if ok else 503)
    except Exception:  # noqa: BLE001
        return JSONResponse({"ok": False, "db": False}, status_code=503)
