"""Encryption at rest for voice samples and consent documents (Fernet, key derived from SECRET_KEY)."""
from __future__ import annotations

import base64
import hashlib

from cryptography.fernet import Fernet

from app.core.config import get_settings


def _f() -> Fernet:
    return Fernet(base64.urlsafe_b64encode(hashlib.sha256(("nd-samples|" + get_settings().secret_key).encode()).digest()))


def encrypt(b: bytes) -> bytes:
    return _f().encrypt(b)


def decrypt(b: bytes) -> bytes:
    return _f().decrypt(b)
