import secrets
import uuid


def new_id() -> str:
    return uuid.uuid4().hex[:16]


def random_name(ext: str = "") -> str:
    return secrets.token_hex(16) + ext
