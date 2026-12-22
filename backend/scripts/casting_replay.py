"""Replay voice casting on saved projects, offline: no paid call, no network, the real database is never changed.

It reads a COPY of the database (made in a temp folder) and runs the casting score again for every speaker of the chosen
projects, with what was already saved: the speaker profiles, the content profile, the library voices found earlier and,
where they exist, the voice profiles heard earlier (deep casting). The side-by-side AI comparison and the paid final test
are not replayed. With --measure, the speakers' own audio (separated vocals) is measured again with today's code.

It then checks the result against what people said about earlier picks (scripts/casting_verdicts.json): a "good" voice
should be near the top, a "bad" voice should not be offered at all near the top.

    python scripts/casting_replay.py                       # every project in the verdicts file
    python scripts/casting_replay.py --project "breaking bad 2" --top 8 --measure
    python scripts/casting_replay.py --json out.json       # the full result, to compare two versions of the code

Exit code 0 always (it is a report); the summary line says how many checks passed.
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sqlite3
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parent
sys.path.insert(0, str(BACKEND))


def _copy_db(src: Path, dst: Path) -> None:
    """A consistent copy of a live SQLite database (its -wal file included), read-only on the source."""
    s = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
    d = sqlite3.connect(str(dst))
    try:
        s.backup(d)
    finally:
        d.close()
        s.close()


def _matches(name: str, wanted: list[str]) -> bool:
    n = name.lower()
    return any(n.startswith(w.lower()) for w in wanted)


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--db", default=str(BACKEND / "data" / "dubbing.db"), help="database to copy (default: data/dubbing.db)")
    ap.add_argument("--data-dir", default=str(BACKEND / "data"), help="where project media and the preview cache are (read only)")
    ap.add_argument("--verdicts", default=str(HERE / "casting_verdicts.json"))
    ap.add_argument("--project", action="append", help="project name (repeat); default: every project in the verdicts file")
    ap.add_argument("--top", type=int, default=6)
    ap.add_argument("--measure", action="store_true", help="measure each speaker's own voice again from the project audio")
    ap.add_argument("--json", help="write the full result here")
    args = ap.parse_args()

    tmp = Path(tempfile.mkdtemp(prefix="casting_replay_"))
    db_copy = tmp / "replay.db"
    _copy_db(Path(args.db), db_copy)
    # the app reads its settings from the environment: point it at the copy; media stays where it is (read only)
    os.environ["DATABASE_URL"] = f"sqlite:///{db_copy.as_posix()}"
    os.environ["DATA_DIR"] = str(Path(args.data_dir).resolve())

    from sqlalchemy.orm import Session

    from app.db.base import get_engine
    from app.models import Project, Segment, Speaker, Voice  # noqa: F401
    from app.services import voice_audition as aud
    from app.services import voice_match as vm
    from app.services import voices as vsvc

    # nothing may reach the network: voices not measured or heard before simply stay unmeasured
    vsvc.measure_pitch = lambda db, voices: 0
    aud.voice_traits = lambda db, p, voices, job_id=None: 0

    verdicts = json.loads(Path(args.verdicts).read_text(encoding="utf-8")) if Path(args.verdicts).exists() else {}
    names = args.project or [k for k in verdicts if not k.startswith("_")]
    out: dict = {}
    checks = passed = 0
    with Session(get_engine()) as db:
        try:
            cands = vm.candidates(db, include_library=True)
            for pname in names:
                p = db.query(Project).filter_by(name=pname).first()
                if not p:
                    print(f"\n## {pname}: not in this database, skipped")
                    continue
                content = vm.project_content(p)
                print(f"\n## {pname}  ({vm.content_kind(content) or 'unknown kind'}, dub {p.dub_lang})")
                spks = db.query(Speaker).filter_by(project_id=p.id).order_by(Speaker.label).all()
                lines = {s.id: db.query(Segment).filter_by(speaker_id=s.id).count() for s in spks}
                taken: set[str] = set()
                chosen: dict[str, object] = {}
                res_p: dict = {}
                for s in sorted(spks, key=lambda x: -lines[x.id]):  # same order as the real casting
                    if args.measure:
                        audio = aud._speaker_audio(db, p, s)
                        if audio:
                            from app.audio.pitch import voice_features

                            t = dict((s.settings or {}).get("voice_traits") or {})
                            if t:
                                t["measured"] = voice_features(audio)
                                nat = getattr(aud, "natural_pitch", lambda m: m.get("pitch_hz"))(t["measured"])
                                t["pitch_hz"] = nat or t.get("pitch_hz")
                                s.settings = {**(s.settings or {}), "voice_traits": t}
                            res_p.setdefault("_measured", {})[s.label] = voice_features(audio)
                            Path(audio).unlink(missing_ok=True)
                    order = vm.ranked(cands, s, p.dub_lang, taken, content)
                    others = {k: x for k, x in chosen.items() if k != s.id}
                    try:
                        ok, _short = vm._shortlist(order, s, taken, content, others)
                    except TypeError:  # an older casting code without the speaker contrast
                        ok, _short = vm._shortlist(order, s, taken, content)
                    deep = bool((s.settings or {}).get("voice_traits"))
                    if deep:
                        ok = aud.rerank(db, p, s, ok[: aud.POOL], (s.settings or {})["voice_traits"]) + ok[aud.POOL:]
                    top = ok[: args.top]
                    if top:
                        taken.add(top[0][0].id)
                        chosen[s.id] = (s.name, top[0][0])
                    v = verdicts.get(pname, {}).get(s.label, {})
                    good, bad = v.get("good", []), v.get("bad", [])
                    names_top = [t[0].name for t in top]
                    rank_good = next((i + 1 for i, t in enumerate(ok) if _matches(t[0].name, good)), None) if good else None
                    bad_top = [n for n in names_top[:5] if _matches(n, bad)]
                    print(f"\n- {s.label} ({s.gender} {s.age}; {s.notes or ''}){' [deep profile]' if deep else ''}")
                    for i, (vv, pts, why) in enumerate(top):
                        mark = " GOOD" if _matches(vv.name, good) else " BAD" if _matches(vv.name, bad) else ""
                        print(f"    {i + 1}. {vv.name}  {pts:.0f}{mark}  | {'; '.join(why[-4:])[:150]}")
                    verdict = []
                    if good:
                        checks += 1
                        okg = rank_good is not None and rank_good <= 3
                        passed += okg
                        verdict.append(f"best liked voice at #{rank_good}" + (" (ok)" if okg else " (FAIL: want top 3)"))
                    if bad:
                        checks += 1
                        passed += not bad_top
                        verdict.append("no rejected voice in top 5 (ok)" if not bad_top else f"FAIL: rejected in top 5: {', '.join(bad_top)}")
                    if verdict:
                        print("    -> " + "; ".join(verdict))
                    res_p[s.label] = {"top": [{"voice": t[0].name, "score": round(t[1], 1), "why": t[2]} for t in top],
                                      "good_rank": rank_good, "bad_in_top5": bad_top}
                out[pname] = res_p
        finally:
            db.rollback()  # the copy is thrown away anyway
    get_engine().dispose()
    print(f"\nSUMMARY: {passed}/{checks} checks passed")
    if args.json:
        Path(args.json).write_text(json.dumps(out, indent=1, ensure_ascii=False), encoding="utf-8")
    shutil.rmtree(tmp, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
