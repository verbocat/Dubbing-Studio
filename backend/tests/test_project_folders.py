"""Project folders named after the project; lookups by id keep working; rename, delete, collisions, migration."""
import json
import socket

import pytest
from fastapi.testclient import TestClient

from app.api.deps import reset_limits
from app.db.base import session_scope
from app.main import app
from app.models import Artifact, Job, Project
from app.storage.local import get_storage
from app.storage.project_folders import MARKER, read_marker, sanitize
from tests.helpers import make_project, make_user, sample_video
from tests.test_api import drain, login, upload

API = "/api/dub/v2"


@pytest.fixture(autouse=True)
def empty_media():
    """The test data folder is shared by all tests: start each test here with no project folders."""
    import shutil

    shutil.rmtree(get_storage().root / "p", ignore_errors=True)
    shutil.rmtree(get_storage().root.parent / "folder_migration", ignore_errors=True)
    get_storage().folders.refresh()
    yield


@pytest.fixture()
def client():
    reset_limits()
    with TestClient(app) as c:
        make_user("coord@example.com", "coordinator")
        login(c, "coord@example.com")
        yield c


def base():
    return get_storage().root / "p"


def create(c, name):
    r = c.post(f"{API}/projects", json={"name": name, "mode": "ai_only", "source_lang": "en", "dub_lang": "hi", "subtitle_langs": ["en"]})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_sanitize():
    assert sanitize("Subandi Video 4") == "Subandi Video 4"
    assert sanitize('a<b>c:d"e/f\\g|h?i*j') == "a b c d e f g h i j"
    assert sanitize("  trailing dots... ") == "trailing dots"
    assert sanitize("CON") == "CON project" and sanitize("lpt1.mp4") == "lpt1.mp4 project"
    assert sanitize("Café Ñandú") == "Cafe Nandu"
    assert sanitize("हिंदी") == "Project" and sanitize("") == "Project" and sanitize("...") == "Project"
    assert sanitize("_hidden") == "Project hidden"
    assert len(sanitize("x" * 300)) == 50


def test_new_project_gets_named_folder_and_collisions(client, tmp_path):
    pid = create(client, "Subandi Video 4")
    assert (base() / "Subandi Video 4").is_dir()
    assert read_marker(base() / "Subandi Video 4") == pid
    assert not (base() / pid).exists()
    # same name (any case) -> short id suffix; never shares a folder
    pid2 = create(client, "subandi video 4")
    assert (base() / f"subandi video 4 ({pid2[:6]})").is_dir()
    # upload goes into the named folder, key still says the id
    assert upload(client, pid, sample_video(tmp_path)).status_code == 200
    media = list((base() / "Subandi Video 4" / "media").iterdir())
    assert len(media) == 1
    st = get_storage()
    k = f"p/{pid}/media/{media[0].name}"
    assert st.path(k) == media[0].resolve() and st.key_of(media[0]) == k


def test_full_pipeline_rename_export_and_delete(client, tmp_path):
    pid = create(client, "Subandi Video 4")
    assert upload(client, pid, sample_video(tmp_path)).status_code == 200
    assert client.post(f"{API}/projects/{pid}/jobs", json={}).status_code == 200
    drain()
    d = base() / "Subandi Video 4"
    assert (d / "seg").is_dir() and (d / "mix" / "mix.wav").is_file() and (d / "export").is_dir()
    assert not (base() / pid).exists()
    ex = client.get(f"{API}/projects/{pid}/exports").json()["items"]
    assert ex and client.get(ex[0]["url"]).status_code == 200

    # rename: folder follows, saved full paths (mix record) still resolve, export rebuild works
    r = client.patch(f"{API}/projects/{pid}", json={"name": "Subandi: Final?"})
    assert r.status_code == 200, r.text
    assert not d.exists() and (base() / "Subandi Final" / "mix" / "mix.wav").is_file()
    with session_scope() as s:
        meta = s.query(Artifact).filter_by(project_id=pid, name="mix").one().meta
    assert "Subandi Video 4" in meta["mix"]  # stale on purpose
    st = get_storage()
    fixed = st.relocate_all(meta, pid)
    assert "Subandi Final" in fixed["mix"]
    from app.db.base import SessionLocal
    from app.pipeline.steps_export import export_files

    db = SessionLocal()
    try:
        files = export_files(db, db.get(Project, pid))
        db.commit()
    finally:
        db.close()
    assert files is not None
    ex = client.get(f"{API}/projects/{pid}/exports").json()["items"]
    assert ex and all(client.get(e["url"]).status_code == 200 for e in ex[:3])
    segs = client.get(f"{API}/projects/{pid}/segments").json()["items"]
    assert all(s["has_audio"] for s in segs)

    # rename while a job is queued: folder kept (and still works)
    with session_scope() as s:
        s.add(Job(project_id=pid, status="queued", kind="pipeline", payload={}))
    assert client.patch(f"{API}/projects/{pid}", json={"name": "Other"}).status_code == 200
    assert (base() / "Subandi Final").is_dir() and not (base() / "Other").exists()
    with session_scope() as s:
        s.query(Job).filter_by(project_id=pid, status="queued").delete()

    # delete removes the named folder
    assert client.delete(f"{API}/projects/{pid}").status_code == 200
    assert not (base() / "Subandi Final").exists()


def test_old_projects_keep_id_folder(tmp_path):
    pid = make_project(tmp_path)  # made without a name-based folder, like every project before this change
    st = get_storage()
    assert st.path(f"p/{pid}/x.wav") == (base() / pid / "x.wav").resolve()
    assert st.key_of(base() / pid / "x.wav") == f"p/{pid}/x.wav"


def test_relocate_windows_style_path(tmp_path):
    pid = make_project(tmp_path)
    st = get_storage()
    st.place_project(pid, "Moved")
    (base() / "Moved" / "mix").mkdir()
    (base() / "Moved" / "mix" / "mix.wav").write_bytes(b"x")
    old = f"C:\\Users\\someone\\noun-dubbing\\backend\\data\\media\\p\\{pid}\\mix\\mix.wav"
    assert st.relocate(old, pid) == str((base() / "Moved" / "mix" / "mix.wav").resolve())
    assert st.relocate("/elsewhere/file.wav", pid) == "/elsewhere/file.wav"


def test_other_process_rename_is_seen(tmp_path):
    pid = make_project(tmp_path)
    st = get_storage()
    st.place_project(pid, "First")
    assert st.path(f"p/{pid}/a").parent.name == "First"
    (base() / "First").rename(base() / "Second")  # e.g. the migration command or a second worker process
    assert st.path(f"p/{pid}/a").parent.name == "Second"


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_migration_dry_run_apply_rollback(tmp_path, capsys):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import name_project_folders as mig

    a, b, c = make_project(tmp_path), make_project(tmp_path), make_project(tmp_path)
    with session_scope() as s:
        s.get(Project, a).name = "Subandi Video 4"
        s.get(Project, b).name = "Subandi Video 4"  # same name: must not collide
        s.get(Project, c).name = "Real/Demo: video"
    (base() / "deadbeefdeadbeef").mkdir()  # folder with no project: left alone
    before = sorted(p.name for p in base().iterdir())
    port = str(_free_port())

    assert mig.main(["--port", port]) == 0
    assert sorted(p.name for p in base().iterdir()) == before  # dry run changed nothing
    out = capsys.readouterr().out
    assert "DRY RUN" in out and "deadbeefdeadbeef" in out

    # refuses while a job is queued
    with session_scope() as s:
        s.add(Job(project_id=a, status="queued", kind="pipeline", payload={}))
    assert mig.main(["--apply", "--port", port]) == 2
    assert sorted(p.name for p in base().iterdir()) == before
    with session_scope() as s:
        s.query(Job).filter_by(project_id=a, status="queued").delete()

    st = get_storage()
    media_a = st.path(next(iter([f"p/{a}/media/{x.name}" for x in (base() / a / "media").iterdir()])))
    assert mig.main(["--apply", "--port", port]) == 0
    names = {p.name for p in base().iterdir()}
    assert "Real Demo video" in names and "deadbeefdeadbeef" in names
    subs = [n for n in names if n.startswith("Subandi Video 4")]
    assert len(subs) == 2 and "Subandi Video 4" in subs
    assert not (base() / a).exists() and not (base() / b).exists()
    st.folders.refresh()
    key = f"p/{a}/media/{media_a.name}"
    assert st.path(key).is_file() and st.path(key).parent.parent.name.startswith("Subandi Video 4")
    logs = list((st.root.parent / "folder_migration").glob("*.jsonl"))
    assert len(logs) == 1 and len(logs[0].read_text().splitlines()) == 3
    assert list((st.root.parent / "folder_migration").glob("*_dubbing.db.bak"))
    # running again: nothing to do
    assert mig.main(["--apply", "--port", port]) == 0

    # rollback: dry run, then for real
    assert mig.main(["--rollback", str(logs[0]), "--port", port]) == 0
    assert not (base() / a).exists()
    assert mig.main(["--rollback", str(logs[0]), "--apply", "--port", port]) == 0
    assert sorted(p.name for p in base().iterdir()) == before
    assert not (base() / a / MARKER).exists()
    st.folders.refresh()
    assert st.path(key).is_file() and st.path(key).parent.parent.name == a


def test_migration_refuses_when_server_runs(tmp_path):
    import sys
    from pathlib import Path

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    import name_project_folders as mig

    make_project(tmp_path)
    with socket.socket() as srv:
        srv.bind(("127.0.0.1", 0))
        srv.listen()
        assert mig.main(["--apply", "--port", str(srv.getsockname()[1])]) == 2


def test_marker_content(client):
    pid = create(client, "Marker Check")
    data = json.loads((base() / "Marker Check" / MARKER).read_text())
    assert data["id"] == pid and data["name"] == "Marker Check"
