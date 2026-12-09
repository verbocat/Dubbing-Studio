"""Create a small synthetic test video (tone 'speech' bursts over a low background bed). No real speech, no spend."""
import subprocess
import sys
from pathlib import Path

import numpy as np
import soundfile as sf

SR = 48000
BURSTS = [(0.5, 3.5), (4.2, 7.0), (7.4, 12.0), (13.0, 16.0), (16.3, 19.5)]


def make(out: str, seconds: float = 20.0, bursts=BURSTS) -> str:
    t = np.arange(int(seconds * SR)) / SR
    bg = 0.06 * np.sin(2 * np.pi * 110 * t) + 0.03 * np.sin(2 * np.pi * 165 * t)
    voice = np.zeros_like(t)
    for a, b in bursts:
        m = (t >= a) & (t < b)
        syl = 0.5 + 0.5 * np.sin(2 * np.pi * 4 * (t[m] - a))
        env = np.minimum(1, np.minimum(t[m] - a, b - t[m]) * 30)
        voice[m] = 0.25 * np.sin(2 * np.pi * 600 * t[m]) * syl * env + 0.1 * np.sin(2 * np.pi * 1200 * t[m]) * syl * env
    x = np.stack([bg + voice, bg + voice * 0.9], axis=1).astype(np.float32)
    wav = Path(out).with_suffix(".src.wav")
    sf.write(wav, x, SR)
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"color=c=0x10162f:s=320x180:r=25:d={seconds}",
           "-i", str(wav), "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", out]
    subprocess.run(cmd, check=True)
    wav.unlink()
    return out


if __name__ == "__main__":
    print(make(sys.argv[1] if len(sys.argv) > 1 else "sample.mp4"))
