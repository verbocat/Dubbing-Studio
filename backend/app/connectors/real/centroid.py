"""Centroid (Noun's in-house translation service) as the translation connector.

Request format taken from Noun's existing Transcribe client (read for inspiration only):
POST {CENTROID_API_URL}/api/v1/subtitles/translate with header `x-api-key`, body
{source_lang, target_langs, cues:[{index,start,end,text,speaker,speaker_gender}], context, constraints, client}
and a reply of {results: {<lang>: {cues: [{index, target, ...}]}}}.

Env var NAMES: CENTROID_API_URL, CENTROID_API_KEY (optional: CENTROID_TIMEOUT_SEC). UNVERIFIED against the live service.
"""
from __future__ import annotations

import os
from typing import Any

import httpx

from app.connectors.base import CueIn, PermanentError, TransientError, TranslationConnector
from app.core.text import glossary_pairs
from app.services.languages import get_language

BATCH = 400  # lines per request; Centroid's own limit is far higher


def _url() -> str:
    return (os.environ.get("CENTROID_API_URL") or "").rstrip("/")


class CentroidTranslation(TranslationConnector):
    name = "centroid"
    cost_per_unit_usd = 0.0  # in-house: not billed per call; usage is tracked on Centroid's side
    concurrency = 2
    timeout_s = float(os.environ.get("CENTROID_TIMEOUT_SEC") or 600)

    def health(self) -> dict:  # configuration check only: never calls the service
        ok = bool(_url() and os.environ.get("CENTROID_API_KEY"))
        return {"ok": ok, "detail": "configured" if ok else "CENTROID_API_URL / CENTROID_API_KEY missing"}

    # kept separate so tests can replace the network call
    def _post(self, body: dict) -> dict:
        if not self.health()["ok"]:
            raise PermanentError("Centroid is not configured. Set CENTROID_API_URL and CENTROID_API_KEY.")
        headers = {"x-api-key": os.environ["CENTROID_API_KEY"], "Content-Type": "application/json"}
        try:
            with httpx.Client(timeout=self.timeout_s) as c:
                r = c.post(f"{_url()}/api/v1/subtitles/translate", json=body, headers=headers)
        except (httpx.TimeoutException, httpx.TransportError) as e:
            raise TransientError(f"Centroid did not answer ({type(e).__name__})") from e
        if r.status_code in (408, 429) or r.status_code >= 500:
            raise TransientError(f"Centroid temporary error {r.status_code}")
        if r.status_code == 401:
            raise PermanentError("Centroid rejected the API key.")
        if r.status_code >= 400:
            raise PermanentError(f"Centroid rejected the request ({r.status_code}): {r.text[:200]}")
        return r.json()

    def _context(self, dub_text: bool, glossary: list[dict]) -> dict[str, Any]:
        notes = ("These lines are spoken by a voice actor, not shown as subtitles. Write natural spoken language, no stiff words. "
                 "Keep names, brand names and numbers; write numbers as spoken words. Each line must be speakable in its time slot: "
                 "shorten by rephrasing, never by dropping the key meaning. No stage directions, speaker labels or quotes.")
        terms = "; ".join(f"{s} = {d}" for s, d in glossary_pairs(glossary))
        if terms:
            notes += f" Always use these terms: {terms}."
        return {"content_type": "voice-over dubbing script" if dub_text else "subtitles", "tone": "Natural spoken conversation",
                "numbers": "words", "notes": notes}

    def translate(self, cues: list[CueIn], src: str, dst: str, glossary: list[dict]) -> list[str]:
        timed = any(c.end_ms > c.start_ms for c in cues)  # dubbing lines carry timing; extra subtitle languages do not
        cps = get_language(dst).cps
        out: list[str] = []
        for b in range(0, len(cues), BATCH):
            chunk = cues[b:b + BATCH]
            body_cues = []
            for n, c in enumerate(chunk, start=1):
                item: dict[str, Any] = {"index": n, "start": c.start_ms / 1000, "end": c.end_ms / 1000, "text": c.text}
                if c.speaker:
                    item["speaker"] = c.speaker
                if c.speaker_gender in ("male", "female"):
                    item["speaker_gender"] = c.speaker_gender
                body_cues.append(item)
            body = {"source_lang": src, "target_langs": [dst], "cues": body_cues, "context": self._context(timed, glossary),
                    "constraints": {"max_cps": cps, "max_lines": 4, "max_cpl": 100}, "client": "lowerthird"}
            data = self._post(body)
            got = ((data.get("results") or {}).get(dst) or {}).get("cues") or []
            by_index = {int(x.get("index", 0)): x for x in got if isinstance(x, dict)}
            for n in range(1, len(chunk) + 1):
                hit = by_index.get(n)
                text = " ".join(str((hit or {}).get("target") or "").split())  # line breaks mean nothing to a voice
                out.append("" if (hit or {}).get("align_error") else text)  # empty = flagged for review by the pipeline
        return out
