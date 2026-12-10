"""ffmpeg / ffprobe helpers. Argument lists only (never shell=True), `file` protocol only, process-tree kill on cancel."""
from __future__ import annotations

import json
import os
import subprocess
import threading
import time
from collections.abc import Callable
from pathlib import Path

import numpy as np
import soundfile as sf
import soxr

from app.core.timebase import SR

SAFE = ["-hide_banner", "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file,pipe"]


class FFError(Exception):
    pass


def kill_tree(p: subprocess.Popen) -> None:
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True, timeout=10)
        else:
            p.kill()
    except Exception:
        pass


def run(args: list[str], timeout: float = 3600, cancelled: Callable[[], bool] | None = None) -> str:
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE, stdin=subprocess.DEVNULL)
    out: dict[str, bytes] = {}

    def _drain():
        out["o"], out["e"] = p.communicate()

    t = threading.Thread(target=_drain, daemon=True)
    t.start()
    t0 = time.time()
    while t.is_alive():
        t.join(0.2)
        if cancelled and cancelled():
            kill_tree(p)
            raise FFError("cancelled")
        if time.time() - t0 > timeout:
            kill_tree(p)
            raise FFError("The media tool took too long and was stopped.")
    if p.returncode != 0:
        raise FFError((out.get("e", b"").decode("utf-8", "replace") or "media tool failed")[-400:])
    return out.get("o", b"").decode("utf-8", "replace")


def ffmpeg(args: list[str], **kw) -> str:
    return run(["ffmpeg", "-y", *SAFE, *args], **kw)


def probe(path: str | Path) -> dict:
    """Validate with ffprobe, not extension/MIME. Returns normalised facts."""
    try:
        raw = run(["ffprobe", "-v", "error", "-protocol_whitelist", "file", "-print_format", "json",
                   "-show_format", "-show_streams", str(path)], timeout=60)
    except FFError as e:
        raise FFError("That file is not a valid video or audio file.") from e
    d = json.loads(raw or "{}")
    streams = d.get("streams", [])
    a = next((s for s in streams if s.get("codec_type") == "audio"), None)
    v = next((s for s in streams if s.get("codec_type") == "video" and s.get("disposition", {}).get("attached_pic") != 1), None)
    if not a:
        raise FFError("The file has no audio track to dub.")
    fmt = d.get("format", {})
    dur = float(fmt.get("duration") or a.get("duration") or 0)
    fps = 0.0
    if v and v.get("r_frame_rate", "0/0") != "0/0":
        n, dn = v["r_frame_rate"].split("/")
        fps = float(n) / float(dn) if float(dn) else 0.0
    avg = 0.0
    if v and v.get("avg_frame_rate", "0/0") != "0/0":
        n, dn = v["avg_frame_rate"].split("/")
        avg = float(n) / float(dn) if float(dn) else 0.0
    return {
        "duration_ms": int(round(dur * 1000)), "has_video": bool(v), "fps": round(avg or fps or 25.0, 3),
        "vfr": bool(v and fps and avg and abs(fps - avg) > 0.5),
        "start_offset_ms": int(round(float(a.get("start_time") or 0) * 1000)),
        "sample_rate": int(a.get("sample_rate") or 0), "channels": int(a.get("channels") or 0),
        "width": int(v.get("width", 0)) if v else 0, "height": int(v.get("height", 0)) if v else 0,
        "format": fmt.get("format_name", ""),
    }


def extract_audio(src: str, out_wav: str, sr: int, channels: int, cancelled=None) -> None:
    ffmpeg(["-i", src, "-vn", "-map", "0:a:0", "-ac", str(channels), "-ar", str(sr), "-c:a", "pcm_s16le", out_wav], cancelled=cancelled)


# ---- numpy wav helpers (blockwise where size matters) ---------------------


def read_wav(path: str | Path, sr: int = SR, mono: bool = False) -> np.ndarray:
    """Returns float32 (n, ch) at `sr`. Use only for short clips; long files go through blocks()."""
    data, rate = sf.read(str(path), dtype="float32", always_2d=True)
    if rate != sr:
        data = soxr.resample(data, rate, sr, quality="HQ")
    if mono:
        data = data.mean(axis=1, keepdims=True)
    return data


def read_slice(path: str | Path, start_ms: int, end_ms: int, sr: int = SR) -> np.ndarray:
    """Just the part of a long file between two times, mono float32 (n, 1) at `sr`: never loads the whole file."""
    with sf.SoundFile(str(path)) as f:
        rate = f.samplerate
        f.seek(max(0, min(f.frames, int(start_ms * rate / 1000))))
        data = f.read(max(0, int((end_ms - start_ms) * rate / 1000)), dtype="float32", always_2d=True)
    data = data.mean(axis=1, keepdims=True)
    return soxr.resample(data, rate, sr, quality="HQ") if rate != sr else data


def write_wav(path: str | Path, data: np.ndarray, sr: int = SR, subtype: str = "PCM_16") -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    tmp = str(path) + ".part.wav"
    sf.write(tmp, data, sr, subtype=subtype)
    os.replace(tmp, path)


def wav_info(path: str | Path) -> sf._SoundFileInfo:
    return sf.info(str(path))


def duration_ms(path: str | Path) -> int:
    i = sf.info(str(path))
    return int(round(i.frames * 1000 / i.samplerate))


def peaks(path: str | Path, buckets: int = 2000) -> list[float]:
    """Cached by the caller. Streams the file in blocks."""
    info = sf.info(str(path))
    per = max(1, info.frames // buckets)
    out: list[float] = []
    with sf.SoundFile(str(path)) as f:
        while True:
            block = f.read(per * 256, dtype="float32", always_2d=True)
            if not len(block):
                break
            m = np.abs(block).max(axis=1)
            for i in range(0, len(m), per):
                out.append(float(m[i:i + per].max()))
    return [round(x, 3) for x in out[:buckets + 1]]


def trim_silence(x: np.ndarray, thresh_db: float = -50.0, pad_ms: int = 25, sr: int = SR) -> np.ndarray:
    m = np.abs(x).max(axis=1)
    thr = 10 ** (thresh_db / 20)
    idx = np.nonzero(m > thr)[0]
    if not len(idx):
        return x
    pad = int(sr * pad_ms / 1000)
    return x[max(0, idx[0] - pad): min(len(x), idx[-1] + pad + 1)]


def fade_edges(x: np.ndarray, ms: float = 8, sr: int = SR) -> np.ndarray:
    n = min(int(sr * ms / 1000), len(x) // 2)
    if n < 2:
        return x
    x = x.copy()
    ramp = np.linspace(0, 1, n, dtype=np.float32)[:, None]
    x[:n] *= ramp
    x[-n:] *= ramp[::-1]
    return x


def tempo(x: np.ndarray, factor: float, sr: int = SR) -> np.ndarray:
    """Pitch-preserving tempo change via ffmpeg atempo (factor 0.5..2)."""
    import tempfile

    if abs(factor - 1.0) < 1e-3:
        return x
    with tempfile.TemporaryDirectory() as d:
        a, b = Path(d, "a.wav"), Path(d, "b.wav")
        write_wav(a, x, sr)
        ffmpeg(["-i", str(a), "-filter:a", f"atempo={factor:.5f}", str(b)])
        return read_wav(b, sr)
