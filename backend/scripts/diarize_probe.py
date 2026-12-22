"""Who speaks when: try Scribe's speaker split at several sensitivities on one saved project's voice track. PAID, about 0.06 USD per
setting (the transcript service prices by audio length). Nothing in the project is changed; each answer is saved next to
the project's other work files as work/diarize_<threshold>.json and every call is logged against the project as usual.

    .venv\\Scripts\\python scripts\\diarize_probe.py --project "New pricipal" --thresholds 0.22 0.16 0.12 --max-usd 0.3

A lower threshold gives more speakers (less chance two people are merged, more chance one is split). For every setting the
script prints how many speakers came back, how much each says, and how many of them still sound like two people by pitch
(app/services/speaker_check.py), which is the measurable sign of a merge. Splits of one person show as speakers with a
very similar pitch and little speech.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--project", required=True)
    ap.add_argument("--thresholds", type=float, nargs="+", default=[0.22, 0.16, 0.12])
    ap.add_argument("--max-usd", type=float, default=0.3)
    ap.add_argument("--json", help="write the summary here")
    args = ap.parse_args()
    from app.core import runtime

    runtime.load()  # the limits saved in the admin page, as the server uses

    from app.connectors import base as cbase
    from app.connectors import registry
    from app.connectors.base import TranscriptResult, run_connector
    from app.db.base import session_scope
    from app.models import Project
    from app.pipeline.steps_media import work
    from app.services import speaker_check as sc
    from app.storage.local import get_storage

    summary = []
    with session_scope() as db:
        p = db.query(Project).filter_by(name=args.project).first()
        if not p:
            print(f"No project called {args.project!r}")
            return 1
        st = get_storage()
        audio = st.path(work(p.id, "voice16.wav"))
        vocals = st.path(work(p.id, "sep/vocals.wav"))
        if not audio.exists():
            print(f"No voice track at {audio}")
            return 1
        t = registry.get("transcription")
        spent = 0.0
        for th in args.thresholds:
            est = (p.duration_ms / 1000) * t.cost_per_unit_usd
            if spent + est > args.max_usd:
                print(f"threshold {th}: skipped, this check's own limit of ${args.max_usd:.2f} would be passed")
                continue
            t.cfg = {**t.cfg, "diarization_threshold": th}
            res: TranscriptResult = run_connector(
                t, "transcribe", lambda: t.transcribe(str(audio), p.source_lang, True), units=p.duration_ms / 1000, project_id=p.id,
                encode=lambda r: r.model_dump_json().encode(), decode=lambda b: TranscriptResult.model_validate_json(b))
            spent += est
            st.write_bytes(work(p.id, f"diarize_{th}.json"), res.model_dump_json().encode())
            labels = sorted({w.speaker for w in res.words})
            rows = []
            for lab in labels:
                words = sc.clean_words(res.words, lab, res.events)
                said = sum(b - a for a, b in sc.runs(words, lab)) / 1000
                tv = None
                if vocals.exists() and said >= 6:
                    tv = sc.two_voices(sc._run_voices(str(vocals), sc.runs(words, lab)))
                n = sum(1 for w in res.words if w.speaker == lab)
                rows.append({"speaker": lab, "words": n, "speech_s": round(said, 1), "two_voices": tv})
            merged = sum(1 for r in rows if r["two_voices"])
            print(f"\nthreshold {th}: {len(labels)} speakers, {merged} still sound like two people")
            for r in rows:
                print(f"  {r['speaker']}: {r['words']} words, {r['speech_s']} s" + (f"  TWO VOICES {r['two_voices']}" if r["two_voices"] else ""))
            summary.append({"threshold": th, "speakers": len(labels), "still_two_voices": merged, "rows": rows})
        print(f"\nThis check cost about ${spent:.2f} (our own price estimate; the real calls are in the project's usage list).")
    if args.json:
        Path(args.json).write_text(json.dumps(summary, indent=1), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
