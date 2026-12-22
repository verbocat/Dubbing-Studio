"""Run the full voice casting on one saved project with the REAL services and print what it would choose. PAID: the AI helper
listens to the speakers and the voices, and each final test records about 30 s with a voice.

Nothing is applied: the speakers keep their voices (dry run). A different voice is left as a suggestion on the Speakers tab,
where "Use this voice" applies it. What the casting learns is kept for next time (the voice profiles heard, the
measurements, the speaker checks), and every paid call is logged against the project as usual.

    .venv\\Scripts\\python scripts\\casting_live_check.py --project "Subandi Video 5(engine)" --max-usd 0.9

--max-usd stops paid calls once this run has spent that much (estimate from our own price rates).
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
    ap.add_argument("--max-usd", type=float, default=0.9)
    ap.add_argument("--json", help="write the result here")
    args = ap.parse_args()
    from app.core import runtime

    runtime.load()  # the limits saved in the admin page, as the server uses

    from app.connectors import base as cbase
    from app.db.base import session_scope
    from app.models import Project, Speaker
    from app.pipeline.steps_media import _load_transcript, check_speakers
    from app.services import voice_match as vm

    start: dict = {}
    real_guard = cbase.guard_budget

    def guard(estimate, project_id):  # the usual limits, plus this run's own cap
        real_guard(estimate, project_id)
        if project_id and cbase.spend(project_id) - start.get(project_id, 0.0) + max(estimate, 0) > args.max_usd:
            raise cbase.BudgetExceeded(f"this check's own limit of ${args.max_usd:.2f} is reached")

    cbase.guard_budget = guard
    with session_scope() as db:
        p = db.query(Project).filter_by(name=args.project).first()
        if not p:
            print(f"No project called {args.project!r}")
            return 1
        start[p.id] = cbase.spend(p.id)
        spks = db.query(Speaker).filter_by(project_id=p.id).order_by(Speaker.label).all()
        locked = {s.id: s.voice_locked for s in spks}
        for s in spks:
            s.voice_locked = False  # only for this run, put back below: every speaker is cast again
        tr = _load_transcript(db, p.id)
        check_speakers(p, tr, spks)
        print(f"## {p.name}  ({vm.content_kind(vm.project_content(p)) or 'unknown kind'})")
        for s in spks:
            prof = (s.settings or {}).get("profile") or {}
            vc = prof.get("voice_check") or {}
            print(f"- {s.name}: {s.gender} {s.age}; speech {vc.get('speech_s')} s; measured {vc.get('measured')}")
            for c in prof.get("checks") or []:
                print(f"    CHECK: {c}")
        if vm.wants_library(p):
            vm.search_library(db, p, spks)
        res = vm.auto_assign(db, p, spks, include_library=vm.wants_library(p), dry_run=True, deep=True, fresh_listen=True)
        by_id = {s.id: s for s in spks}
        for s in spks:
            s.voice_locked = locked[s.id]
        for r in res:  # the same suggestion the Speakers tab makes: "Use this voice" applies it there
            s = by_id.get(r["id"])
            if s is not None and r.get("voice") and r.get("changed"):
                s.settings = {**(s.settings or {}), "voice_proposal": {"voice_id": r["voice"]["id"], "score": r.get("score"),
                                                                        "reasons": r.get("reasons") or []}}
        for r in res:
            print(f"\n{r['name']}: now {r.get('changed') and 'CHANGE to' or 'keep'} {(r['voice'] or {}).get('name')}")
            for w in r["reasons"]:
                print(f"    {w}")
        cost = cbase.spend(p.id) - start[p.id]
        print(f"\nThis check cost about ${cost:.2f} (our own price estimate).")
        if args.json:
            Path(args.json).write_text(json.dumps({"cast": res, "cost_usd": round(cost, 3)}, indent=1, ensure_ascii=False, default=str),
                                       encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
