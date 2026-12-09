import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from make_sample_media import make  # noqa: E402

from app.auth.provider import hash_password  # noqa: E402
from app.core.ids import random_name  # noqa: E402
from app.db.base import session_scope  # noqa: E402
from app.models import MediaAsset, Project, ProjectMember, User  # noqa: E402
from app.storage.local import get_storage  # noqa: E402

_cache: dict = {}


def sample_video(tmp: Path) -> str:
    if "v" not in _cache or not Path(_cache["v"]).exists():
        d = Path(tmp) / "sample"
        d.mkdir(parents=True, exist_ok=True)
        _cache["v"] = make(str(d / "sample.mp4"))
    return _cache["v"]


def make_user(email="coord@example.com", role="coordinator", name="Coord") -> str:
    with session_scope() as s:
        u = s.query(User).filter_by(email=email).one_or_none()
        if not u:
            u = User(email=email, name=name, role=role, password_hash=hash_password("Password123"))
            s.add(u)
            s.flush()
        return u.id


def make_project(tmp: Path, mode="ai_only", owner=None, **kw) -> str:
    owner = owner or make_user()
    st = get_storage()
    with session_scope() as s:
        p = Project(name="Test", owner_id=owner, mode=mode, source_lang=kw.get("source_lang", "en"), dub_lang=kw.get("dub_lang", "hi"),
                    subtitle_langs=kw.get("subtitle_langs", ["en"]), settings=kw.get("settings", {}))
        s.add(p)
        s.flush()
        key = f"p/{p.id}/media/{random_name('.media')}"
        src = sample_video(tmp)
        st.ensure_parent(key)
        shutil.copy(src, st.path(key))
        a = MediaAsset(project_id=p.id, storage_key=key, original_name="sample.mp4", size=Path(src).stat().st_size,
                       received=Path(src).stat().st_size, status="ready")
        s.add(a)
        s.flush()
        p.media_asset_id = a.id
        s.add(ProjectMember(project_id=p.id, user_id=owner, role="coordinator"))
        return p.id
