"""One-time move of existing project folders to name-based folders (opt-in).

    data/media/p/bc2f7148d0e1436d   ->   data/media/p/Subandi Video 4

Nothing in the database changes: files are still found by project id (see app/storage/project_folders.py). Each
folder is renamed in place on the same disk, so nothing is copied and it takes a second.

Usage (from the backend folder, with the backend server STOPPED):
    .venv\\Scripts\\python scripts\\name_project_folders.py                 # dry run: shows the plan, changes nothing
    .venv\\Scripts\\python scripts\\name_project_folders.py --apply         # do it (writes a log)
    .venv\\Scripts\\python scripts\\name_project_folders.py --rollback data\\folder_migration\\<time>.jsonl           # dry run of the undo
    .venv\\Scripts\\python scripts\\name_project_folders.py --rollback data\\folder_migration\\<time>.jsonl --apply   # undo
"""
from __future__ import annotations

import argparse
import json
import os
import socket
import sqlite3
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.core.config import get_settings  # noqa: E402
from app.storage.project_folders import (  # noqa: E402
    MARKER,
    FolderIndex,
    _strip_suffix,
    looks_like_id,
    read_marker,
    sanitize,
    write_marker,
)


def server_running(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


def db_path() -> Path | None:
    url = get_settings().database_url
    return Path(url[len("sqlite:///"):]) if url.startswith("sqlite:///") else None


def load_projects() -> tuple[dict[str, str], int]:
    """{project id: name} and the number of queued/running jobs, read-only."""
    p = db_path()
    if not p or not p.exists():
        raise SystemExit("Could not find the database file.")
    con = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    try:
        projects = {pid: name for pid, name in con.execute("select id, name from projects")}
        busy = con.execute("select count(*) from jobs where status in ('queued', 'running')").fetchone()[0]
    finally:
        con.close()
    return projects, busy


def plan(base: Path, projects: dict[str, str]) -> tuple[list[dict], list[str]]:
    idx = FolderIndex(base)
    idx.refresh()
    moves, notes = [], []
    claimed: set[str] = set()
    for pid, name in sorted(projects.items(), key=lambda kv: kv[1].casefold()):
        cur = idx.folder_of(pid)
        if not (base / cur).is_dir():
            notes.append(f"  {name!r} ({pid}): no folder on disk yet - nothing to move (a folder is made when needed)")
            continue
        if cur != pid:
            if sanitize(name) == _strip_suffix(cur, pid):
                notes.append(f"  {name!r}: already in {cur!r}")
                continue
        b = sanitize(name)
        cands = [c for c in (b, f"{b} ({pid[:6]})", f"{b} ({pid})") if c.casefold() not in claimed and not idx._taken(c, pid)]
        if not cands:
            notes.append(f"  {name!r} ({pid}): no free folder name - left in {cur!r}")
            continue
        new = cands[0]
        claimed.add(new.casefold())  # two projects with one name in the same run get different folders
        moves.append({"id": pid, "name": name, "from": cur, "to": new})
    known = set(projects)
    for d in sorted(base.iterdir()) if base.is_dir() else []:
        if d.is_dir():
            pid = d.name if looks_like_id(d.name) else read_marker(d)
            if pid not in known:
                notes.append(f"  {d.name!r}: no project in the database uses it - left alone")
    return moves, notes


def backup_db(out_dir: Path, stamp: str) -> Path | None:
    p = db_path()
    if not p or not p.exists():
        return None
    dst = out_dir / f"{stamp}_dubbing.db.bak"
    src = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    try:
        with sqlite3.connect(dst) as d:
            src.backup(d)
    finally:
        src.close()
    return dst


def apply_moves(base: Path, moves: list[dict], log_file: Path) -> int:
    done = 0
    with open(log_file, "a", encoding="utf-8") as log:
        for m in moves:
            src, dst = base / m["from"], base / m["to"]
            if dst.exists():
                print(f"STOP: {dst} appeared meanwhile. Nothing else was moved.")
                return done
            os.rename(src, dst)
            write_marker(dst, m["id"], m["name"])
            log.write(json.dumps({**m, "at": time.strftime("%Y-%m-%d %H:%M:%S")}) + "\n")
            log.flush()
            done += 1
            print(f"  moved  {m['from']}  ->  {m['to']}")
    return done


def rollback(base: Path, log_file: Path, do_it: bool) -> int:
    rows = [json.loads(x) for x in log_file.read_text(encoding="utf-8").splitlines() if x.strip()]
    bad = 0
    for m in reversed(rows):
        src, dst = base / m["to"], base / m["from"]
        ok = src.is_dir() and not dst.exists()
        print(f"  {'undo' if ok else 'SKIP'}  {m['to']}  ->  {m['from']}" + ("" if ok else "  (folder missing or target exists)"))
        if not ok:
            bad += 1
            continue
        if do_it:
            os.rename(src, dst)
            if looks_like_id(m["from"]):
                (dst / MARKER).unlink(missing_ok=True)
            else:
                write_marker(dst, m["id"], m["name"])
    return bad


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--apply", action="store_true", help="really move folders (default: dry run)")
    ap.add_argument("--rollback", metavar="LOG", help="undo the moves listed in a log file from an earlier --apply")
    ap.add_argument("--port", type=int, default=8000, help="backend port to check is stopped (default 8000)")
    a = ap.parse_args(argv)

    s = get_settings()
    base = s.media_dir / "p"
    out_dir = s.data_dir / "folder_migration"
    if a.apply and server_running(a.port):
        print(f"The backend is still running on port {a.port}. Stop it (Ctrl+C in its window), then run this again.")
        return 2

    if a.rollback:
        log_file = Path(a.rollback)
        if not log_file.is_file():
            print(f"No log file at {log_file}")
            return 2
        print(("Undoing" if a.apply else "DRY RUN - would undo") + f" the moves in {log_file}:")
        bad = rollback(base, log_file, a.apply)
        print("Done." if a.apply else "Nothing was changed. Add --apply to undo.")
        return 1 if bad else 0

    projects, busy = load_projects()
    moves, notes = plan(base, projects)
    print(f"Project folders in {base}")
    print(f"{len(moves)} folder(s) to rename:")
    for m in moves:
        print(f"  {m['from']}  ->  {m['to']}")
    if notes:
        print("Other notes:")
        print("\n".join(notes))
    if not a.apply:
        print("\nDRY RUN: nothing was changed. Add --apply to rename these folders.")
        return 0
    if busy:
        print(f"\n{busy} job(s) are queued or running. Wait for them or cancel them, then run this again.")
        return 2
    if not moves:
        print("Nothing to do.")
        return 0
    out_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime("%Y%m%d_%H%M%S")
    bak = backup_db(out_dir, stamp)
    log_file = out_dir / f"{stamp}.jsonl"
    print(f"\nDatabase copy (not changed by this, kept just in case): {bak}")
    print(f"Log (needed for undo): {log_file}")
    done = apply_moves(base, moves, log_file)
    print(f"\n{done} of {len(moves)} folder(s) renamed.")
    print(f"To undo: .venv\\Scripts\\python scripts\\name_project_folders.py --rollback \"{log_file}\" --apply")
    return 0 if done == len(moves) else 1


if __name__ == "__main__":
    raise SystemExit(main())
