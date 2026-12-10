from app.db.base import session_scope
from app.models import QcIssue, Segment, Speaker, Voice
from app.services import voices as vsvc
from tests.helpers import make_project
from tests.test_pipeline import run_pipeline


def test_voice_from_another_service_is_not_used_and_blocks_export(tmp_path):
    pid = make_project(tmp_path, "ai_only")
    run_pipeline(pid)
    with session_scope() as s:
        foreign = Voice(provider="elevenlabs", provider_voice_id="x", name="Elsewhere", source="library", in_account=True, languages=["hi", "en"])
        s.add(foreign)
        s.flush()
        assert not vsvc.usable(foreign)  # active voices service is the fake
        assert vsvc.suggest(s, "", "hi", set()).provider == "fake"  # never suggests the foreign one
        for sp in s.query(Speaker).filter_by(project_id=pid):
            sp.voice_id = foreign.id
        for g in s.query(Segment).filter_by(project_id=pid):
            g.audio_stale, g.active_audio_id = True, None
    run_pipeline(pid, {"from_step": "voice", "force": True})
    with session_scope() as s:
        reasons = [g.status_reason for g in s.query(Segment).filter_by(project_id=pid, kind="dialogue")]
        assert reasons and all("belongs to another service" in r for r in reasons)
        assert s.query(QcIssue).filter_by(project_id=pid, check="no_audio", severity="blocker").count() >= 1
