"""StorageBackend interface and a local-disk implementation.

Keys are relative, validated names. Nothing user-controlled is ever used as a path component.
Noun integration: map the root to Noun's uploads folder, or add an S3 backend with the same interface.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import BinaryIO, Protocol

from app.core.config import get_settings
from app.core.errors import ApiError

_PART = r"[A-Za-z0-9_\-]+(?:\.[A-Za-z0-9_\-]+)*"
_KEY = re.compile(rf"^{_PART}(?:/{_PART})*$")


class StorageBackend(Protocol):
    def path(self, key: str) -> Path: ...
    def write_bytes(self, key: str, data: bytes) -> None: ...
    def exists(self, key: str) -> bool: ...
    def delete_prefix(self, prefix: str) -> None: ...
    def size(self, key: str) -> int: ...


class LocalStorage:
    def __init__(self, root: Path | None = None):
        self.root = (root or get_settings().media_dir).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def path(self, key: str) -> Path:
        if not _KEY.match(key) or ".." in key:
            raise ApiError(400, "That file location is not valid.", "bad_key")
        p = (self.root / key).resolve()
        if self.root not in p.parents and p != self.root:
            raise ApiError(400, "That file location is not valid.", "bad_key")
        return p

    def ensure_parent(self, key: str) -> Path:
        p = self.path(key)
        p.parent.mkdir(parents=True, exist_ok=True)
        return p

    def write_bytes(self, key: str, data: bytes) -> None:
        p = self.ensure_parent(key)
        fd, tmp = tempfile.mkstemp(dir=p.parent, suffix=".part")
        try:
            with os.fdopen(fd, "wb") as f:
                f.write(data)
            os.replace(tmp, p)
        finally:
            if os.path.exists(tmp):
                os.remove(tmp)

    def commit_file(self, src: Path, key: str) -> None:
        """Atomic: move a finished temp file into place."""
        p = self.ensure_parent(key)
        os.replace(src, p) if src.drive == p.drive or os.name != "nt" else shutil.move(str(src), str(p))

    def exists(self, key: str) -> bool:
        return self.path(key).exists()

    def size(self, key: str) -> int:
        return self.path(key).stat().st_size

    def open(self, key: str) -> BinaryIO:
        return open(self.path(key), "rb")

    def delete_prefix(self, prefix: str) -> None:
        p = self.path(prefix)
        if p.is_dir():
            shutil.rmtree(p, ignore_errors=True)
        elif p.exists():
            p.unlink()


_storage: LocalStorage | None = None


def get_storage() -> LocalStorage:
    global _storage
    if _storage is None or _storage.root != get_settings().media_dir.resolve():
        _storage = LocalStorage()
    return _storage


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def free_disk_ok(need: int = 0) -> bool:
    s = get_settings()
    return shutil.disk_usage(s.data_dir).free > need + s.min_free_disk_bytes


# --- signed, expiring URLs -------------------------------------------------
def _sig(key: str, exp: int, uid: str) -> str:
    msg = f"{key}|{exp}|{uid}".encode()
    return hmac.new(get_settings().secret_key.encode(), msg, hashlib.sha256).hexdigest()


def sign_url(key: str, user_id: str, ttl: int | None = None) -> str:
    exp = int(time.time()) + (ttl or get_settings().signed_url_ttl_s)
    return f"/api/dub/v2/files/{key}?exp={exp}&uid={user_id}&sig={_sig(key, exp, user_id)}"


def verify_signed(key: str, exp: int, uid: str, sig: str) -> bool:
    return exp >= time.time() and hmac.compare_digest(sig, _sig(key, exp, uid))
