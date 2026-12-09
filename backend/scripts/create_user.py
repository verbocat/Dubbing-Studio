"""Create or reset a user.

Usage: python scripts/create_user.py EMAIL NAME ROLE PASSWORD
"""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from app.auth.provider import check_password_strength, hash_password  # noqa: E402
from app.db.base import init_db, session_scope  # noqa: E402
from app.models import User  # noqa: E402

if __name__ == "__main__":
    if len(sys.argv) != 5:
        sys.exit(__doc__)
    email, name, role, pw = sys.argv[1:5]
    check_password_strength(pw)
    init_db()
    with session_scope() as s:
        u = s.query(User).filter_by(email=email.lower()).one_or_none()
        if not u:
            u = User(email=email.lower())
            s.add(u)
        u.name, u.role, u.password_hash, u.active = name, role, hash_password(pw), True
    print(f"user {email} ready ({role})")
