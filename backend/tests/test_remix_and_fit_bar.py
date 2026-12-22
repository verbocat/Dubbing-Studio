"""Faster "updating mix" after a line is regenerated, and a fit bar that is set once (on "Use this") and does not jump
while Regenerate, the fit step and the mix run. Fake services only."""
import numpy as np
import soundfile as sf

from tests.helpers import make_user
from tests.test_api import client, drain, login, new_project  # noqa: F401

API = "/api/dub/v2/projects"


def _ready(client, tmp_path):  # noqa: F811
    make_user("coord@example.com", "coordinator")
    login(client, "coord@example.com")
    pid = new_project(client, tmp_path, "ai_only")
    client.post(f"{API}/{pid}/jobs", json={})
    drain()
    return pid


def _seg(client, pid, sid):  # noqa: F811
    return client.get(f"{API}/{pid}/segments/{sid}").json()


def _fit(sid, **kw):
    from app.db.base import session_scope
    from app.models import Segment

    with session_scope() as s:
        row = s.get(Segment, sid)
        row.fit = {**(row.fit or {}), **kw}


def _speaker_voice(sid):
    from app.db.base import session_scope
    from app.models import Segment, Speaker

    with session_scope() as s:
        seg = s.get(Segment, sid)
        return s.get(Speaker, seg.speaker_id).voice_id


def _set_cps(voice_id, cps):
    from app.db.base import session_scope
    from app.models import Voice

    with session_scope() as s:
        v = s.get(Voice, voice_id)
        v.caps = {**(v.caps or {}), "cps_by_lang": {"hi": cps}}


# ----------------------------------------------------------------------------- the bar
def test_use_this_sets_the_bar_once_and_nothing_moves_it_while_regenerating(client, tmp_path):  # noqa: F811
    pid = _ready(client, tmp_path)
    seg = client.get(f"{API}/{pid}/segments").json()["items"][0]
    out = client.post(f"{API}/{pid}/segments/{seg['id']}/script/apply",
                      json={"text": seg["translation"] + " और थोड़ा सा", "revision": seg["revision"], "regenerate": False}).json()
    shown = out["fit"]["shown_ms"]
    assert shown == out["fit"]["est_ms"] and shown > 0  # "Use this": the bar shows the new text's length
    # another line's new audio re-measures the voice's speed: estimates change, this bar must not
    _set_cps(_speaker_voice(seg["id"]), 3.0)
    again = _seg(client, pid, seg["id"])
    assert again["fit"]["est_ms"] != shown and again["fit"]["shown_ms"] == shown
    # pressing Regenerate does not move it either, nor does the queued / running job
    client.post(f"{API}/{pid}/segments/{seg['id']}/regenerate")
    busy = _seg(client, pid, seg["id"])
    assert busy["activity"] == "voicing" and busy["fit"]["shown_ms"] == shown


def test_when_the_audio_is_done_the_bar_moves_only_if_the_real_length_truly_differs(client, tmp_path):  # noqa: F811
    from app.api.segments import PIN_TOLERANCE_MS

    pid = _ready(client, tmp_path)
    a, b = client.get(f"{API}/{pid}/segments").json()["items"][:2]
    for s in (a, b):
        client.post(f"{API}/{pid}/segments/{s['id']}/regenerate")
    drain()
    real_a = _seg(client, pid, a["id"])["fit"]["measured_ms"]
    real_b = _seg(client, pid, b["id"])["fit"]["measured_ms"]
    assert real_a > 0 and real_b > 0
    from app.api.segments import _text_key

    # a: what was shown was almost right -> it stays put (no visible jump for a few ms)
    _fit(a["id"], shown_ms=real_a + PIN_TOLERANCE_MS // 3, shown_text=_text_key(a["translation"]))
    # b: what was shown was far off -> the real length replaces it
    _fit(b["id"], shown_ms=real_b * 3, shown_text=_text_key(b["translation"]))
    assert _seg(client, pid, a["id"])["fit"]["shown_ms"] == real_a + PIN_TOLERANCE_MS // 3
    fb = _seg(client, pid, b["id"])["fit"]
    assert fb["shown_ms"] == real_b and fb["band"] in ("green", "amber", "red")


def test_a_pin_for_older_text_is_ignored(client, tmp_path):  # noqa: F811
    pid = _ready(client, tmp_path)
    seg = client.get(f"{API}/{pid}/segments").json()["items"][0]
    _fit(seg["id"], shown_ms=99_000, shown_text="not-this-text")  # e.g. the pipeline re-translated the line
    f = _seg(client, pid, seg["id"])["fit"]
    assert f["shown_ms"] == f["measured_ms"]


def test_plain_regenerate_keeps_what_the_bar_showed(client, tmp_path):  # noqa: F811
    pid = _ready(client, tmp_path)
    seg = client.get(f"{API}/{pid}/segments").json()["items"][0]
    before = seg["fit"]["shown_ms"]
    assert before == seg["fit"]["measured_ms"] > 0
    client.post(f"{API}/{pid}/segments/{seg['id']}/regenerate")  # audio goes stale, the old length stays on the bar
    busy = _seg(client, pid, seg["id"])
    assert busy["audio_stale"] is True and busy["fit"]["shown_ms"] == before


def test_use_and_regenerate_in_one_go_pins_the_new_text(client, tmp_path):  # noqa: F811
    pid = _ready(client, tmp_path)
    seg = client.get(f"{API}/{pid}/segments").json()["items"][0]
    out = client.post(f"{API}/{pid}/segments/{seg['id']}/script/apply",
                      json={"text": seg["translation"] + " भी", "revision": seg["revision"], "regenerate": True}).json()
    assert out["activity"] == "voicing" and out["fit"]["shown_ms"] == out["fit"]["est_ms"]


def test_picking_a_take_shows_its_real_length_at_once(client, tmp_path):  # noqa: F811
    pid = _ready(client, tmp_path)
    seg = client.get(f"{API}/{pid}/segments").json()["items"][0]
    old = seg["active_audio_id"]
    client.post(f"{API}/{pid}/segments/{seg['id']}/regenerate")
    drain()
    client.patch(f"{API}/{pid}/segments/{seg['id']}", json={"translation": seg["translation"] + " जी"})
    back = client.post(f"{API}/{pid}/segments/{seg['id']}/takes/{old}/activate", json={}).json()
    assert back["fit"]["shown_ms"] == back["fit"]["measured_ms"]


def test_timing_change_keeps_the_pinned_length_against_the_new_slot(client, tmp_path):  # noqa: F811
    pid = _ready(client, tmp_path)
    seg = client.get(f"{API}/{pid}/segments").json()["items"][0]
    out = client.patch(f"{API}/{pid}/segments/{seg['id']}", json={"translation": seg["translation"] + " जी"}).json()
    pinned = out["fit"]["shown_ms"]
    moved = client.patch(f"{API}/{pid}/segments/{seg['id']}", json={"end": seg["end"] + 0.4}).json()
    assert moved["fit"]["shown_ms"] == pinned and moved["fit"]["slot_ms"] == out["fit"]["slot_ms"] + 400


def test_shown_ms_rules():
    from types import SimpleNamespace

    from app.api.segments import _text_key, shown_ms

    def seg(fit, stale=False, text="abc", dur=4000):
        return SimpleNamespace(fit=fit, audio_stale=stale, translation=text, dur_ms=dur)

    k = _text_key("abc")
    assert shown_ms(seg({}), 3000, 0, False) == 3000  # no audio: estimate
    assert shown_ms(seg({}), 3000, 3500, False) == 3500  # fresh audio: real length
    assert shown_ms(seg({}, stale=True), 3000, 3500, False) == 3000
    pinned = {"shown_ms": 3200, "shown_text": k}
    assert shown_ms(seg(pinned, stale=True), 3000, 3500, False) == 3200
    assert shown_ms(seg(pinned), 3000, 3900, True) == 3200  # job still working on the line
    assert shown_ms(seg(pinned), 3000, 3250, False) == 3200  # close and same colour: no jump
    assert shown_ms(seg(pinned), 3000, 3900, False) == 3900  # truly different: one correction
    # close in ms but crossing into another colour band counts as different
    edge = {"shown_ms": 4190, "shown_text": k}
    assert shown_ms(seg(edge), 0, 4300, False) == 4300
    # a pin for other text is only trusted while the job runs (the fit step may shorten the text)
    other = {"shown_ms": 3200, "shown_text": "zzz"}
    assert shown_ms(seg(other), 3000, 3900, True) == 3200
    assert shown_ms(seg(other), 3000, 3900, False) == 3900


# ----------------------------------------------------------------------------- the line tag and the export
def test_the_line_tag_ends_when_the_mix_is_done_not_after_the_export(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.models import Job, JobStep

    pid = _ready(client, tmp_path)
    seg = client.get(f"{API}/{pid}/segments").json()["items"][0]
    jid = client.post(f"{API}/{pid}/segments/{seg['id']}/regenerate").json()["job_id"]
    with session_scope() as s:
        j = s.get(Job, jid)
        j.status, j.current_step = "running", "mix"
        s.add(JobStep(job_id=jid, project_id=pid, step="mix", status="running"))
    assert _seg(client, pid, seg["id"])["activity"] == "mixing"
    with session_scope() as s:
        s.query(JobStep).filter_by(job_id=jid, step="mix").one().status = "done"
        s.get(Job, jid).current_step = "qc_export"
    assert _seg(client, pid, seg["id"])["activity"] == ""  # in the final mix: only the export files are being refreshed


def test_a_regen_skips_the_export_when_a_newer_line_edit_is_waiting(client, tmp_path, monkeypatch):  # noqa: F811
    from app.db.base import session_scope
    from app.models import JobStep
    from app.pipeline import runner, steps_export

    pid = _ready(client, tmp_path)
    assert client.get(f"{API}/{pid}").json()["state"] == "exported"
    calls = []
    real = steps_export.export_files
    monkeypatch.setattr(steps_export, "export_files", lambda db, p, c=None: calls.append(c.job_id) or real(db, p, c))
    a, b = client.get(f"{API}/{pid}/segments").json()["items"][:2]
    j1 = client.post(f"{API}/{pid}/segments/{a['id']}/regenerate").json()["job_id"]
    j2 = client.post(f"{API}/{pid}/segments/{b['id']}/regenerate").json()["job_id"]
    assert runner.run_job(j1) == "done"
    with session_scope() as s:
        st1 = {x.step: x.status for x in s.query(JobStep).filter_by(job_id=j1)}
    assert st1["mix"] == "done" and calls == []  # j1's audio is mixed, its export is left to j2
    from app.jobs.queue import get_queue

    get_queue().finish(j1, "done")
    drain()
    assert calls == [j2]  # one export for both edits
    assert client.get(f"{API}/{pid}").json()["state"] == "exported"


def test_superseded_only_counts_later_queued_line_jobs_that_export(client, tmp_path):  # noqa: F811
    from app.db.base import session_scope
    from app.jobs.queue import get_queue
    from app.models import Job
    from app.pipeline.context import Ctx
    from app.pipeline.steps_export import superseded

    pid = _ready(client, tmp_path)
    a, b = client.get(f"{API}/{pid}/segments").json()["items"][:2]
    j1 = client.post(f"{API}/{pid}/segments/{a['id']}/regenerate").json()["job_id"]
    with session_scope() as s:
        assert not superseded(s, Ctx(project_id=pid, job_id=j1))
    with session_scope() as s:
        s.get(Job, j1).status = "running"  # a click while a job WAITS joins it; a running job gets a new one after it
    j2 = client.post(f"{API}/{pid}/segments/{b['id']}/regenerate").json()["job_id"]
    assert j2 != j1
    with session_scope() as s:
        assert superseded(s, Ctx(project_id=pid, job_id=j1))
        assert not superseded(s, Ctx(project_id=pid, job_id=j2))  # the newest one always exports
        s.get(Job, j2).cancel_requested = True
    with session_scope() as s:
        assert not superseded(s, Ctx(project_id=pid, job_id=j1))  # a cancelled later job will not export: this one must
        full = get_queue().enqueue(s, pid, {"from_step": "mix", "force": True}, None)
        assert not superseded(s, Ctx(project_id=pid, job_id=full.id))  # never for a pipeline run


# ----------------------------------------------------------------------------- the mixer: faster, same output
def _reference_mix(length_ms, tracks, clips, bg_path, opt):
    """The old single-pass mixer, in memory: every output must match the new two-pass mixer sample for sample."""
    from app.audio import loudness, mixer
    from app.core.timebase import SR, ms_to_samples

    total = ms_to_samples(length_ms)
    any_solo = any(t.solo for t in tracks)
    audible = {t.id: (not t.mute) and (t.solo or not any_solo) for t in tracks}
    tmap = {t.id: t for t in tracks}
    regions, out = [], {}
    stems = {t.id: np.zeros((total, 2), np.float32) for t in tracks}
    for c in clips:
        x = mixer._load_clip(c)
        st = ms_to_samples(c.start_ms)
        if tmap[c.track_id].ducks_background and audible[c.track_id]:
            regions.append((st, st + len(x)))
        if audible[c.track_id]:
            e = min(total, st + len(x))
            stems[c.track_id][st:e] += x[: e - st]
    regions.sort()
    for t in tracks:
        l, r = mixer._pan_gains(t.pan)
        stems[t.id][:, 0] *= l * mixer._db(t.gain_db)
        stems[t.id][:, 1] *= r * mixer._db(t.gain_db)
    dial = np.zeros((total, 2), np.float32)
    for t in tracks:
        dial += stems[t.id]
    bg, _ = sf.read(bg_path, dtype="float32", always_2d=True)
    bg = bg[:total] * np.float32(mixer._db(opt.bed_gain_db))
    env = mixer.duck_envelope(regions, 0, total, opt)
    bed = bg * env[:, None]
    mix = dial + bed
    peak = float(np.abs(mix).max())
    import tempfile

    with tempfile.TemporaryDirectory() as d:
        sf.write(f"{d}/m.wav", dial if loudness.get_profile(opt.profile).dialogue_gated else mix, SR, subtype="FLOAT")
        meas = loudness.measure(f"{d}/m.wav")
    prof = loudness.get_profile(opt.profile)
    gain_db = prof.target_lufs - meas["lufs"]
    gain_db = min(gain_db, prof.true_peak_max - 0.5 - 20 * np.log10(peak))
    g = np.float32(mixer._db(gain_db))
    for n, x in [*((f"stem_{k}", v) for k, v in stems.items()), ("dialogue", dial), ("bed", bed), ("me_bed", bg), ("mix", mix)]:
        out[n] = np.clip(x * g, -1.0, 1.0)
    return out, gain_db


def test_two_pass_mixer_writes_the_same_audio_as_before(tmp_path):
    from app.audio import mixer
    from app.core.timebase import SR

    rng = np.random.default_rng(7)
    length_ms = 9_000
    bg = (rng.standard_normal((SR * 9, 2)) * 0.05).astype(np.float32)
    sf.write(tmp_path / "bg.wav", bg, SR, subtype="FLOAT")
    tracks = [mixer.TrackSpec("a"), mixer.TrackSpec("b", pan=-0.4, gain_db=-3), mixer.TrackSpec("c", ducks_background=False)]
    clips = []
    for i in range(7):
        x = (np.sin(np.arange(int(SR * 1.3)) * (0.02 + 0.01 * i)) * 0.4).astype(np.float32)
        sf.write(tmp_path / f"c{i}.wav", x, SR, subtype="PCM_16")
        clips.append(mixer.ClipSpec(track_id="abc"[i % 3], start_ms=i * 1200 + 17 * i, path=str(tmp_path / f"c{i}.wav"),
                                    gain_db=i % 2, fade_in_ms=20 * (i % 3), fade_out_ms=90 * (i % 2)))
    for profile in ("web", "netflix"):
        opt = mixer.MixOptions(profile=profile)
        ref, ref_gain = _reference_mix(length_ms, tracks, clips, str(tmp_path / "bg.wav"), opt)
        steps = []
        res = mixer.render(length_ms, tracks, clips, str(tmp_path / "bg.wav"), str(tmp_path / profile), opt, steps.append)
        assert abs(res.gain_db - ref_gain) < 1e-9
        got = {"dialogue": res.dialogue, "bed": res.bed, "me_bed": res.me_bed, "mix": res.mix, **{f"stem_{k}": v for k, v in res.stems.items()}}
        assert set(got) == set(ref)
        for name, path in got.items():
            a, sr = sf.read(path, dtype="int32", always_2d=True)
            assert sr == SR and len(a) == len(ref[name])
            want = np.empty_like(a)
            sf.write(tmp_path / "w.wav", ref[name], SR, subtype="PCM_24")  # same quantisation as the mixer's files
            want, _ = sf.read(tmp_path / "w.wav", dtype="int32", always_2d=True)
            assert np.array_equal(a, want), name
        assert not list((tmp_path / profile).glob("_*"))  # no temporary float copies left behind
        assert res.final["lufs"] > -70 and steps and steps == sorted(steps)


def test_mixer_handles_silence_and_no_background(tmp_path):
    from app.audio import mixer

    res = mixer.render(2_000, [mixer.TrackSpec("a")], [], None, str(tmp_path / "m"))
    a, _ = sf.read(res.mix, always_2d=True)
    assert len(a) == 96_000 and not a.any() and res.gain_db == 0.0
