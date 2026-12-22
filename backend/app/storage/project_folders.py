"""Project folders on disk are named after the project ("Subandi Video 4"), not its id.

Only the place on disk changes. Every storage key stays `p/<project id>/...` (database rows, signed URLs, step
hashes, caches), so nothing that looks a file up by id breaks. `LocalStorage.path()` swaps the id for the folder name.

How a folder is found from an id: each named folder holds a small marker file (MARKER) with the project id. The
markers are scanned once and kept in memory; a cached entry is re-checked on every use, so a folder renamed by
another process (or by the migration command) is found again. A project with no marker keeps its old folder
`p/<project id>`, exactly as before, so projects that were never migrated keep working untouched.
"""
from __future__ import annotations

import json
import logging
import os
import re
import tempfile
import threading
import unicodedata
from pathlib import Path

log = logging.getLogger(__name__)

MARKER = "_project_id.json"  # inside each named folder: {"id": ..., "name": ...}. Do not delete it.
MAX_LEN = 50  # keeps deep paths (seg takes, fx caches) well under Windows' 260-character limit
_ID = re.compile(r"^[0-9a-f]{16}$")
_BAD = re.compile(r'[<>:"/\\|?*\x00-\x1f\x7f]')
_RESERVED = {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}


def looks_like_id(name: str) -> bool:
    return bool(_ID.match(name))


def sanitize(name: str) -> str:
    """A safe Windows/Linux folder name from a project name. Letters with accents become plain letters; other
    non-English characters are dropped (some audio tools on Windows fail on them). Never empty."""
    s = unicodedata.normalize("NFKD", name or "").encode("ascii", "ignore").decode("ascii")
    s = _BAD.sub(" ", s)
    s = re.sub(r"\s+", " ", s).strip(" .")
    s = s[:MAX_LEN].rstrip(" .")
    if not s:
        s = "Project"
    if s.split(".")[0].rstrip().upper() in _RESERVED:
        s = f"{s} project"
    if s.startswith(("_", "-")):  # keep our own files (and odd command-line names) apart
        s = "Project " + s.lstrip("_-").strip() if s.lstrip("_-").strip() else "Project"
    return s


def read_marker(folder: Path) -> str | None:
    try:
        data = json.loads((folder / MARKER).read_text(encoding="utf-8"))
        pid = str(data.get("id", ""))
        return pid if looks_like_id(pid) else None
    except (OSError, ValueError, AttributeError):
        return None


def write_marker(folder: Path, pid: str, name: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"id": pid, "name": name, "note": "Noun Dubbing project folder. Do not delete this file."}, f)
        os.replace(tmp, folder / MARKER)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)


class FolderIndex:
    """id -> folder name under <media>/p. Thread-safe."""

    def __init__(self, base: Path):
        self.base = base  # <media>/p
        self._map: dict[str, str] = {}
        self._lock = threading.RLock()
        self._scanned = False

    # ---- lookups ------------------------------------------------------------------------------
    def _scan(self) -> None:
        found: dict[str, str] = {}
        if self.base.is_dir():
            for d in self.base.iterdir():
                if d.is_dir() and not looks_like_id(d.name):
                    pid = read_marker(d)
                    if pid:
                        found[pid] = d.name
        self._map = found
        self._scanned = True

    def folder_of(self, pid: str) -> str:
        """The folder name for a project id: its named folder, or the old id folder when it has none."""
        if not looks_like_id(pid):
            return pid
        with self._lock:
            name = self._map.get(pid)
            if name and (self.base / name / MARKER).is_file():
                return name
            if not self._scanned or name or not (self.base / pid).is_dir():
                self._scan()
            return self._map.get(pid, pid)

    def id_of(self, folder: str) -> str:
        if looks_like_id(folder):
            return folder
        with self._lock:
            for pid, name in self._map.items():
                if name == folder:
                    return pid
        return read_marker(self.base / folder) or folder

    def refresh(self) -> None:
        with self._lock:
            self._scan()

    # ---- choosing a name ----------------------------------------------------------------------
    def _taken(self, cand: str, pid: str) -> bool:
        """True when `cand` is used by something else (case-insensitive, as on Windows)."""
        if looks_like_id(cand) and cand != pid:
            return True
        if not self.base.is_dir():
            return False
        low = cand.casefold()
        for d in self.base.iterdir():
            if d.name.casefold() == low:
                return read_marker(d) != pid
        return False

    def pick_name(self, pid: str, project_name: str) -> str:
        base = sanitize(project_name)
        for cand in (base, f"{base} ({pid[:6]})", f"{base} ({pid})"):
            if not self._taken(cand, pid):
                return cand
        raise OSError(f"no free folder name for project {pid}")

    # ---- changes ------------------------------------------------------------------------------
    def place(self, pid: str, project_name: str) -> str:
        """Give the project its name-based folder. New project: create it. Existing folder (old id folder or a
        folder under an older name): rename it. Never raises for a busy/locked folder: the old one is kept and
        still works. Returns the folder name in use afterwards."""
        if not looks_like_id(pid):
            return pid
        with self._lock:
            cur = self.folder_of(pid)
            cur_dir = self.base / cur
            if cur != pid and sanitize(project_name) == _strip_suffix(cur, pid):
                return cur  # already right (maybe with the id suffix)
            new = self.pick_name(pid, project_name)
            self.base.mkdir(parents=True, exist_ok=True)
            new_dir = self.base / new
            try:
                if cur_dir.is_dir():
                    os.rename(cur_dir, new_dir)  # same disk: instant, nothing copied
                else:
                    new_dir.mkdir()
                write_marker(new_dir, pid, project_name)
            except OSError as e:
                log.warning("project %s: kept folder %r (could not use %r: %s)", pid, cur, new, e)
                if not cur_dir.is_dir() and new_dir.is_dir() and not any(new_dir.iterdir()):
                    new_dir.rmdir()
                return self.folder_of(pid)
            self._map[pid] = new
            return new

    def forget(self, pid: str) -> None:
        with self._lock:
            self._map.pop(pid, None)


def _strip_suffix(folder: str, pid: str) -> str:
    for suf in (f" ({pid[:6]})", f" ({pid})"):
        if folder.endswith(suf):
            return folder[: -len(suf)]
    return folder
