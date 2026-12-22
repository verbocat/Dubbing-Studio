"""Where does a re-mix spend its time? Runs the real mix step of one saved project twice (free, local, no service is called)
and prints the seconds per part. The second run shows what pressing Regenerate on one line costs once the first is cached.

    .venv\\Scripts\\python scripts\\mix_profile.py --project "New pricipal"

It rebuilds the project's final mix exactly as "Apply and re-mix" does (same files), so nothing is lost by running it.
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", required=True)
    ap.add_argument("--runs", type=int, default=2)
    args = ap.parse_args()
    from app.core import runtime

    runtime.load()  # the limits saved in the admin page, as the server uses

    from app.db.base import bound_session
    from app.models import Project
    from app.pipeline import steps_audio
    from app.pipeline.context import Ctx

    class Quiet(Ctx):  # no job rows to update: this is a measurement
        def progress(self, *a, **kw):
            return None

        def check(self):
            return None

    with bound_session() as db:
        p = db.query(Project).filter_by(name=args.project).first()
        if not p:
            print(f"No project called {args.project!r}")
            return 1
        pid = p.id
    for i in range(args.runs):
        t = time.perf_counter()
        with bound_session() as db:
            info = steps_audio.run_mix(db, Quiet(project_id=pid, job_id="profile", step="mix", chain="profile"))
        print(f"run {i + 1}: {time.perf_counter() - t:.1f} s total; parts {info.get('seconds')}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
