"""Separation connectors: local Demucs (default, GPU worker subprocess), local Inworld (optional), remote HTTP.

Demucs weights are NOT bundled. Check the Demucs/HTDemucs weights licence before commercial use.
"""
from __future__ import annotations

import logging
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import numpy as np

from app.audio import ff
from app.connectors.base import PermanentError, SeparationConnector, SepResult, TransientError
from app.core.config import get_settings
from app.core.timebase import SR

log = logging.getLogger("separation")
_gpu_lock = threading.Lock()  # one separation job at a time on this machine


def pick_device(pref: str = "auto") -> str:
    if pref != "auto":
        return pref
    try:
        r = subprocess.run([sys.executable, "-c", "import torch;print(torch.cuda.is_available())"],
                           capture_output=True, text=True, timeout=60)
        dev = "cuda" if r.stdout.strip() == "True" else "cpu"
    except Exception:
        dev = "cpu"
    log.warning("Separation device selected: %s", dev)
    return dev


def validate_stems(src: str, vocals: str, bg: str, tol_ms: int = 300) -> None:
    d0 = ff.duration_ms(src)
    for name, p in (("voice", vocals), ("background", bg)):
        i = ff.wav_info(p)
        if abs(ff.duration_ms(p) - d0) > tol_ms:
            raise PermanentError(f"Separated {name} track has the wrong length.")
        if i.samplerate != SR or i.channels != 2:
            raise PermanentError(f"Separated {name} track has an unexpected format.")
    x = ff.read_wav(vocals)
    if float(np.abs(x).max()) < 1e-4 and float(np.abs(ff.read_wav(src)).max()) > 1e-3:
        raise PermanentError("Voice separation produced a silent voice track.")


class LocalDemucs(SeparationConnector):
    name = "local_demucs"
    concurrency = 1

    def health(self):
        try:
            r = subprocess.run([sys.executable, "-c", "import demucs"], capture_output=True, timeout=60)
            return {"ok": r.returncode == 0, "detail": "demucs importable" if r.returncode == 0 else
                    "demucs not installed (pip install demucs torch)"}
        except Exception as e:
            return {"ok": False, "detail": str(e)[:100]}

    def separate(self, audio_path, out_dir, progress=None, cancelled=None) -> SepResult:
        model = self.cfg.get("model", "htdemucs")
        device = pick_device(self.cfg.get("device", "auto"))
        seg = str(min(7, max(1, int(self.cfg.get("segment", 7) if device == "cuda" else 7))))
        tmp = Path(tempfile.mkdtemp(prefix="demucs_", dir=get_settings().tmp_dir))
        cmd = [sys.executable, "-m", "demucs.separate", "--two-stems=vocals", "-n", model, "-d", device,
               "--segment", seg, "-j", "1", "-o", str(tmp), str(audio_path)]
        with _gpu_lock:
            p = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, errors="replace")
            tail: list[str] = []

            def _read():
                for line in p.stdout:  # type: ignore[union-attr]
                    tail.append(line)
                    m = re.search(r"(\d+)%", line)
                    if m and progress:
                        progress(min(0.95, int(m.group(1)) / 100))

            t = threading.Thread(target=_read, daemon=True)
            t.start()
            while p.poll() is None:
                time.sleep(0.3)
                if cancelled and cancelled():
                    ff.kill_tree(p)
                    shutil.rmtree(tmp, ignore_errors=True)
                    raise ff.FFError("cancelled")
            t.join(2)
        try:
            if p.returncode != 0:
                msg = "".join(tail[-5:])
                if "out of memory" in msg.lower():
                    raise PermanentError("The GPU ran out of memory. Lower separation chunk size or use CPU.")
                raise TransientError(f"Demucs failed: {msg[-200:]}")
            stem = next(tmp.glob(f"{model}/*/vocals.wav"))
            out = Path(out_dir)
            out.mkdir(parents=True, exist_ok=True)
            v, b = out / "vocals.wav", out / "background.wav"
            for src, dst in ((stem, v), (stem.parent / "no_vocals.wav", b)):
                ff.ffmpeg(["-i", str(src), "-ar", str(SR), "-ac", "2", "-c:a", "pcm_s16le", str(dst)])
            validate_stems(audio_path, str(v), str(b))
            if progress:
                progress(1.0)
            return SepResult(vocals=str(v), background=str(b), device=device)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class LocalInworld(SeparationConnector):
    """Inworld Voice Isolator (Apache-2.0). Optional install, guarded import. Background = original - isolated voice."""

    name = "local_inworld"
    concurrency = 1

    def health(self):
        try:
            import inworld_voice_isolator  # noqa: F401  (package name to be confirmed at install time)
            return {"ok": True, "detail": "installed"}
        except ImportError:
            return {"ok": False, "detail": "optional package not installed"}

    def separate(self, audio_path, out_dir, progress=None, cancelled=None) -> SepResult:
        try:
            import inworld_voice_isolator as iso  # noqa: F401
        except ImportError as e:
            raise PermanentError("Inworld Voice Isolator is not installed. See CONNECTORS.md.") from e
        raise PermanentError("Inworld adapter needs the installed package's API wired in (see CONNECTORS.md).")


class RemoteHttpSeparation(SeparationConnector):
    """Generic worker contract: POST {url}/jobs (audio) -> {id}; GET /jobs/{id} -> {status, progress};
    GET /jobs/{id}/vocals and /background -> wav."""

    name = "remote_http"

    def health(self):
        url = self.cfg.get("url")
        if not url:
            return {"ok": False, "detail": "url not configured"}
        try:
            return {"ok": httpx.get(url.rstrip("/") + "/health", timeout=5).status_code < 400, "detail": url}
        except Exception as e:
            return {"ok": False, "detail": str(e)[:100]}

    def separate(self, audio_path, out_dir, progress=None, cancelled=None) -> SepResult:
        base = self.cfg["url"].rstrip("/")
        hdr = {"Authorization": f"Bearer {self.cfg['token']}"} if self.cfg.get("token") else {}
        with httpx.Client(timeout=300, headers=hdr) as c, open(audio_path, "rb") as f:
            jid = c.post(f"{base}/jobs", files={"audio": f}).json()["id"]
            while True:
                if cancelled and cancelled():
                    c.delete(f"{base}/jobs/{jid}")
                    raise ff.FFError("cancelled")
                j = c.get(f"{base}/jobs/{jid}").json()
                if progress:
                    progress(float(j.get("progress", 0)))
                if j["status"] == "done":
                    break
                if j["status"] == "failed":
                    raise PermanentError("The remote separation worker failed.")
                time.sleep(2)
            out = Path(out_dir)
            out.mkdir(parents=True, exist_ok=True)
            paths = {}
            for k in ("vocals", "background"):
                raw = out / f"{k}.raw"
                raw.write_bytes(c.get(f"{base}/jobs/{jid}/{k}").content)
                paths[k] = out / f"{k}.wav"
                ff.ffmpeg(["-i", str(raw), "-ar", str(SR), "-ac", "2", "-c:a", "pcm_s16le", str(paths[k])])
                raw.unlink()
        validate_stems(audio_path, str(paths["vocals"]), str(paths["background"]))
        return SepResult(vocals=str(paths["vocals"]), background=str(paths["background"]), device="remote")
