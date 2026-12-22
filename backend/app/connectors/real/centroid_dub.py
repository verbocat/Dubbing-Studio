"""Centroid's dubbing engine (POST /api/v2/dubbing/adapt): natural, lip-sync-aware dub lines for the whole script.

OFF by default. Used only when DUB_ENGINE=centroid_dub (or a project's settings.dub_engine is "centroid_dub") AND it
is configured. Any failure falls back to the normal translation route (see app/services/dub_engine.py).

Env var NAMES: CENTROID_DUB_URL (defaults to CENTROID_API_URL), CENTROID_DUB_KEY (the studio key Centroid's engine
accepts; NOT the normal CENTROID_API_KEY), CENTROID_DUB_TIMEOUT_SEC (default 600).
"""
from __future__ import annotations

import os

import httpx

from app.connectors.base import Connector, PermanentError, TransientError


def _url() -> str:
    return (os.environ.get("CENTROID_DUB_URL") or os.environ.get("CENTROID_API_URL") or "").rstrip("/")


class CentroidDubEngine(Connector):
    kind = "translation"
    name = "centroid_dub"
    cost_per_unit_usd = 0.0  # billed on Centroid's side; the reply carries a cost estimate in "usage"
    concurrency = 1          # one script at a time: the engine keeps only a few job slots for the whole studio
    timeout_s = float(os.environ.get("CENTROID_DUB_TIMEOUT_SEC") or 600)

    def health(self) -> dict:  # configuration check only: never calls the service
        ok = bool(_url() and os.environ.get("CENTROID_DUB_KEY"))
        return {"ok": ok, "detail": "configured" if ok else "CENTROID_DUB_URL / CENTROID_DUB_KEY missing"}

    # kept separate so tests can replace the network call
    def _post(self, body: dict) -> dict:
        headers = {"X-Dubbing-Studio-Key": os.environ.get("CENTROID_DUB_KEY", ""), "Content-Type": "application/json"}
        try:
            with httpx.Client(timeout=self.timeout_s) as c:
                r = c.post(f"{_url()}/api/v2/dubbing/adapt", json=body, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            raise TransientError(f"Centroid dubbing engine did not answer ({type(e).__name__})") from e
        if r.status_code != 200:
            # 404 switched off, 401/403 key, 502 its AI failed, 503 busy, 504 too slow: never retried here, the
            # caller falls back to the normal route at once
            raise PermanentError(f"Centroid dubbing engine answered {r.status_code}: {r.text[:200]}")
        return r.json()

    def adapt(self, body: dict) -> dict:
        if not self.health()["ok"]:
            raise PermanentError("The Centroid dubbing engine is not configured (CENTROID_DUB_URL / CENTROID_DUB_KEY).")
        data = self._post({**body, "client": "dubbing-studio"})
        if not isinstance(data, dict) or not isinstance(data.get("lines"), list):
            raise PermanentError("The Centroid dubbing engine sent an unexpected reply.")
        return data
