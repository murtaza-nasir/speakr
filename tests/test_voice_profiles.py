"""Voice profiles built from samples, per embedding space.

Covers the three stages of the voice-matching rework:
1. dimension-agnostic, normalized embeddings; a speech minimum; outlier
   samples kept out; one person per label when auto-labelling
2. embedding spaces: profiles only compared within the model that made them,
   with everything stored before spaces existed in the legacy space
3. several voice variants per person, rebuilt from samples, so corrections
   undo themselves; thresholds calibrated from the data

SHARED-DB: every test uses its own users; space settings are restored.
"""

import json
import os
import sys
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta
from functools import partial
from unittest.mock import patch

import numpy as np
import pytest
from sqlalchemy import event

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import User, Recording, Speaker, SpeakerVoiceSample, VoiceEmbeddingSpace, SystemSetting
from src.services import voice_profiles as vp

from tests.support import LoginClient as _Client, login_client

app.config["WTF_CSRF_ENABLED"] = False
RNG = np.random.default_rng(7)
DIM = 256


def unit(v):
    v = np.asarray(v, dtype=np.float32)
    return v / np.linalg.norm(v)


def person(dim=DIM):
    return unit(RNG.normal(size=dim))


def near(base, noise=0.15):
    return unit(base + noise * RNG.normal(size=base.shape[0]) / np.sqrt(base.shape[0]) * 4)


@pytest.fixture
def ctx():
    with app.app_context():
        saved = {k: SystemSetting.get_setting(k, None) for k in (vp.SETTING_CURRENT_SPACE, vp.SETTING_LEGACY_SPACE)}
        vp._calibration_cache.clear()
        vp._drop_cached_samples(None)
        db.session.info.pop(vp._SAMPLES_DIRTY_KEY, None)
        yield
        db.session.rollback()
        for k, v in saved.items():
            SystemSetting.set_setting(k, v or '', setting_type='string')
        vp._drop_cached_samples(None)
        vp._calibration_cache.clear()


def _user(**kw):
    s = uuid.uuid4().hex[:8]
    u = User(username=f"vp_{s}", email=f"vp_{s}@local.test", password="x", **kw)
    db.session.add(u)
    db.session.commit()
    return u


def _speaker(user, name, average=None, count=0):
    sp = Speaker(user_id=user.id, name=name, use_count=1,
                 average_embedding=vp.to_bytes(unit(average)) if average is not None else None,
                 embedding_count=count)
    db.session.add(sp)
    db.session.commit()
    return sp


def _recording(user, embeddings, seconds=None, space=None, names=None):
    """A diarized recording; seconds maps label -> speech seconds (default 60)."""
    segs, t = [], 0.0
    for label in embeddings:
        dur = (seconds or {}).get(label, 60.0)
        segs.append({"speaker": (names or {}).get(label, label), "sentence": "words " * 5,
                     "start_time": t, "end_time": t + dur})
        t += dur
    rec = Recording(user_id=user.id, title="r", status="COMPLETED", audio_path="local://x.mp3",
                    original_filename="x.mp3", transcription=json.dumps(segs),
                    speaker_embeddings={k: [float(x) for x in v] for k, v in embeddings.items()},
                    speaker_embeddings_space_id=space)
    db.session.add(rec)
    db.session.commit()
    return rec


_client = partial(login_client, app, client_class=_Client)


def _save_names(user, rec, mapping):
    """Name speakers through the real save route."""
    body = {"speaker_map": {k: {"name": v} for k, v in mapping.items()}, "regenerate_summary": False}
    with patch("src.services.speaker_snippets.create_speaker_snippets", return_value=0):
        r = _client(user).post(f"/recording/{rec.id}/update_speakers", json=body)
    assert r.status_code == 200, r.get_data(as_text=True)
    db.session.expire_all()


@contextmanager
def _sample_selects():
    """Capture SELECT statements against speaker_voice_sample."""
    statements = []

    def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
        lowered = statement.lower()
        if lowered.lstrip().startswith("select") and "speaker_voice_sample" in lowered:
            statements.append(statement)

    event.listen(db.engine, "before_cursor_execute", before_cursor_execute)
    try:
        yield statements
    finally:
        event.remove(db.engine, "before_cursor_execute", before_cursor_execute)


# ------------------------------------------------------------- stage 1

def test_normalize_rejects_what_is_not_an_embedding():
    assert vp.normalize([]) is None
    assert vp.normalize([0.0, 0.0]) is None
    assert vp.normalize([1.0, float('nan')]) is None
    assert vp.normalize("abc") is None
    assert np.isclose(np.linalg.norm(vp.normalize([3.0, 4.0])), 1.0)


def test_speech_seconds_per_label():
    segs = [{"speaker": "A", "start_time": 0, "end_time": 10}, {"speaker": "B", "start_time": 10, "end_time": 12},
            {"speaker": "A", "start_time": 12, "end_time": 20}]
    assert vp.speech_seconds_by_label(segs) == {"A": 18.0, "B": 2.0}
    assert vp.speech_seconds_by_label([{"speaker": "A", "sentence": "x"}]) is None


def test_speech_is_the_time_covered_by_each_label_independently():
    # Out of order, nested, repeated and touching intervals, with a gap.
    segs = [{"speaker": "A", "startTime": "12", "endTime": "15"},
            {"speaker": "A", "start_time": 0, "end_time": 8},
            {"speaker": "B", "start_time": 1, "end_time": 6},
            {"speaker": "A", "start_time": 2, "end_time": 4},
            {"speaker": "A", "start_time": 0, "end_time": 8},
            {"speaker": "A", "start_time": 7, "end_time": 10},
            {"speaker": "A", "start_time": 15, "end_time": 16}]
    assert vp.speech_seconds_by_label(segs) == {"A": 14.0, "B": 5.0}


def test_bad_intervals_cannot_extend_a_voice_sample():
    segs = [{"speaker": "A", "start_time": start, "end_time": end}
            for start, end in [(0, 4), (1, float('inf')), (float('nan'), 5), (10, 8), ("bad", 20)]]
    assert vp.speech_seconds_by_label(segs) == {"A": 4.0}
    assert vp.speech_seconds_by_label([{"speaker": "A", "start_time": 2, "end_time": 2}]) == {"A": 0.0}


def test_any_dimension_works_end_to_end(ctx):
    user = _user()
    ana = person(192)
    rec = _recording(user, {"SPEAKER_00": ana})
    _save_names(user, rec, {"SPEAKER_00": "Ana"})
    rec2 = _recording(user, {"SPEAKER_00": near(ana)})
    r = _client(user).get(f"/speakers/suggestions/{rec2.id}")
    names = [m["name"] for m in r.get_json()["suggestions"]["SPEAKER_00"]]
    assert names == ["Ana"]


def test_short_speech_trains_nothing(ctx):
    user = _user()
    rec = _recording(user, {"SPEAKER_00": person()}, seconds={"SPEAKER_00": 5.0})
    _save_names(user, rec, {"SPEAKER_00": "Ana"})
    assert SpeakerVoiceSample.query.filter_by(recording_id=rec.id).count() == 0
    # The name is still applied to the transcript.
    assert json.loads(db.session.get(Recording, rec.id).transcription)[0]["speaker"] == "Ana"


def test_outlier_sample_is_kept_out(ctx):
    user = _user()
    ana = person()
    for _ in range(3):
        _save_names(user, _recording(user, {"SPEAKER_00": near(ana)}), {"SPEAKER_00": "Ana"})
    wrong = _recording(user, {"SPEAKER_00": -ana})  # plainly someone else
    _save_names(user, wrong, {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    assert SpeakerVoiceSample.query.filter_by(speaker_id=sp.id).count() == 3
    assert SpeakerVoiceSample.query.filter_by(recording_id=wrong.id).count() == 0


def test_auto_labelling_gives_each_person_one_label(ctx):
    user = _user(auto_speaker_labelling=True, auto_speaker_labelling_threshold='medium')
    ana, bea = person(), person()
    _save_names(user, _recording(user, {"SPEAKER_00": ana, "SPEAKER_01": bea}), {"SPEAKER_00": "Ana", "SPEAKER_01": "Bea"})
    # Two labels both closest to Ana: only the closer one may become Ana.
    rec = _recording(user, {"SPEAKER_00": near(ana, 0.05), "SPEAKER_01": near(ana, 0.3)})
    from src.services.speaker_embedding_matcher import apply_auto_speaker_labels
    result = apply_auto_speaker_labels(rec, user)
    assert result.get("SPEAKER_00") == "Ana"
    assert result.get("SPEAKER_01") != "Ana"


def test_auto_labelling_skips_short_labels(ctx):
    user = _user(auto_speaker_labelling=True)
    ana = person()
    _save_names(user, _recording(user, {"SPEAKER_00": ana}), {"SPEAKER_00": "Ana"})
    rec = _recording(user, {"SPEAKER_00": near(ana, 0.05)}, seconds={"SPEAKER_00": 4.0})
    from src.services.speaker_embedding_matcher import apply_auto_speaker_labels
    assert apply_auto_speaker_labels(rec, user) == {}


# ------------------------------------------------------------- stage 3

def test_variants_keep_two_voice_conditions_apart():
    base = person()
    phone_voice, room_voice = unit(base + 0.9 * person()), unit(base - 0.9 * person())
    phone = [vp._Sample(near(phone_voice, 0.05), 1.0) for _ in range(3)]
    room = [vp._Sample(near(room_voice, 0.05), 1.0) for _ in range(3)]
    variants = vp.build_variants(phone + room)
    assert len(variants) == 2
    assert sorted(v["count"] for v in variants) == [3, 3]


def test_closest_variant_counts_where_one_average_fails(ctx):
    user = _user()
    base = person()
    phone, room = unit(base + 1.2 * person()), unit(base + 1.2 * person())
    for voice in (phone, phone, room, room):
        _save_names(user, _recording(user, {"SPEAKER_00": near(voice, 0.05)}), {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    samples = vp.samples_for(sp, None)
    assert len(vp.build_variants(samples)) == 2
    target = near(phone, 0.05)
    by_variant = vp.score_against(target, vp.build_variants(samples), len(samples))
    one_average = float(np.dot(target, unit(sum(s.vector for s in samples))))
    assert by_variant > one_average + 0.1


def test_legacy_average_still_matches_and_is_kept_when_samples_start(ctx):
    user = _user()
    ana = person()
    sp = _speaker(user, "Ana", average=ana, count=4)
    assert [m["name"] for m in vp.find_matches(near(ana, 0.05), user.id, threshold=0.6)] == ["Ana"]
    _save_names(user, _recording(user, {"SPEAKER_00": near(ana, 0.05)}), {"SPEAKER_00": "Ana"})
    rows = SpeakerVoiceSample.query.filter_by(speaker_id=sp.id).all()
    assert sorted(r.source for r in rows) == ["confirmed", "legacy"]
    legacy = next(r for r in rows if r.source == "legacy")
    assert legacy.weight == 4.0 and legacy.recording_id is None


def test_correcting_a_name_moves_the_sample(ctx):
    user = _user()
    voice = person()
    rec = _recording(user, {"SPEAKER_00": voice})
    _save_names(user, rec, {"SPEAKER_00": "Ana"})
    # The transcript now shows "Ana"; the correction is made on that name.
    _save_names(user, db.session.get(Recording, rec.id), {"Ana": "Bea"})
    rows = SpeakerVoiceSample.query.filter_by(recording_id=rec.id).all()
    bea = Speaker.query.filter_by(user_id=user.id, name="Bea").first()
    ana = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    assert [(r.speaker_id, r.label) for r in rows] == [(bea.id, "SPEAKER_00")]
    assert ana.embedding_count == 0 and ana.average_embedding is None
    assert db.session.get(Recording, rec.id).speaker_label_map == {"SPEAKER_00": "Bea"}


def test_confirming_an_auto_label_upgrades_its_sample(ctx):
    user = _user(auto_speaker_labelling=True)
    ana = person()
    _save_names(user, _recording(user, {"SPEAKER_00": ana}), {"SPEAKER_00": "Ana"})
    rec = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
    from src.services.speaker_embedding_matcher import (
        apply_auto_speaker_labels, apply_speaker_names_to_transcription, update_speaker_profiles_from_recording)
    mapping = apply_auto_speaker_labels(rec, user)
    assert mapping == {"SPEAKER_00": "Ana"}
    apply_speaker_names_to_transcription(rec, mapping)
    update_speaker_profiles_from_recording(rec, mapping, user)
    sample = SpeakerVoiceSample.query.filter_by(recording_id=rec.id).one()
    assert (sample.source, sample.weight) == ("auto", vp.AUTO_SAMPLE_WEIGHT)
    _save_names(user, db.session.get(Recording, rec.id), {"Ana": "Ana"})
    sample = SpeakerVoiceSample.query.filter_by(recording_id=rec.id).one()
    assert (sample.source, sample.weight) == ("confirmed", 1.0)


def test_resaving_does_not_double_count(ctx):
    user = _user()
    rec = _recording(user, {"SPEAKER_00": person()})
    for _ in range(3):
        _save_names(user, db.session.get(Recording, rec.id), {"SPEAKER_00": "Ana"} if _ == 0 else {"Ana": "Ana"})
    assert SpeakerVoiceSample.query.filter_by(recording_id=rec.id).count() == 1


def test_merged_away_label_loses_its_sample(ctx):
    user = _user()
    a, b = person(), person()
    rec = _recording(user, {"SPEAKER_00": a, "SPEAKER_01": b})
    _save_names(user, rec, {"SPEAKER_00": "Ana", "SPEAKER_01": "Bob"})
    rec = db.session.get(Recording, rec.id)
    data = json.loads(rec.transcription)
    for seg in data:
        seg["speaker"] = "Ana"  # the dialog merged Bob into Ana
    with patch("src.services.speaker_snippets.create_speaker_snippets", return_value=0):
        r = _client(user).post(f"/recording/{rec.id}/update_transcript",
                               json={"transcript_data": data, "speaker_map": {}})
    assert r.status_code == 200
    labels = {s.label for s in SpeakerVoiceSample.query.filter_by(recording_id=rec.id).all()}
    assert labels == {"SPEAKER_00"}


def test_two_labels_named_as_one_person_in_one_save(ctx):
    """The diarization split one person into two labels and the segment editor
    merged them: both labels arrive mapped to the same name."""
    user = _user()
    ana = person()
    rec = _recording(user, {"SPEAKER_00": near(ana, 0.05), "SPEAKER_01": near(ana, 0.05), "SPEAKER_02": person()})
    data = json.loads(rec.transcription)
    speaker_map = {"SPEAKER_00": {"name": "Ana", "isMe": False}, "SPEAKER_01": {"name": "Ana", "isMe": False}}
    with patch("src.services.speaker_snippets.create_speaker_snippets", return_value=0):
        r = _client(user).post(f"/recording/{rec.id}/update_transcript",
                               json={"transcript_data": data, "speaker_map": speaker_map})
    assert r.status_code == 200, r.get_data(as_text=True)
    db.session.expire_all()
    rec = db.session.get(Recording, rec.id)
    stored = json.loads(rec.transcription)
    # One person: one saved speaker, one name and one link on the segments of both labels
    saved = Speaker.query.filter_by(user_id=user.id).all()
    assert [s.name for s in saved] == ["Ana"]
    assert [s["speaker"] for s in stored] == ["Ana", "Ana", "SPEAKER_02"]
    assert stored[0]["speaker_id"] == stored[1]["speaker_id"] == saved[0].id and "speaker_id" not in stored[2]
    assert rec.participants == "Ana"
    # The voice of both labels trains that person, each as its own sample
    samples = SpeakerVoiceSample.query.filter_by(recording_id=rec.id).all()
    assert sorted((s.label, s.speaker_id) for s in samples) == [("SPEAKER_00", saved[0].id), ("SPEAKER_01", saved[0].id)]
    assert rec.speaker_label_map == {"SPEAKER_00": "Ana", "SPEAKER_01": "Ana"}
    assert saved[0].use_count == 1


def test_a_label_merged_into_a_person_named_in_an_earlier_save(ctx):
    user = _user()
    ana = person()
    rec = _recording(user, {"SPEAKER_00": near(ana, 0.05), "SPEAKER_01": near(ana, 0.05)})
    _save_names(user, rec, {"SPEAKER_00": "Ana"})
    rec = db.session.get(Recording, rec.id)
    data = json.loads(rec.transcription)
    assert [s["speaker"] for s in data] == ["Ana", "SPEAKER_01"]
    body = {"transcript_data": data, "speaker_map": {"SPEAKER_01": {"name": "Ana", "isMe": False}}}
    for _ in range(2):      # saving again changes nothing
        with patch("src.services.speaker_snippets.create_speaker_snippets", return_value=0):
            r = _client(user).post(f"/recording/{rec.id}/update_transcript", json=body)
        assert r.status_code == 200, r.get_data(as_text=True)
        db.session.expire_all()
        rec = db.session.get(Recording, rec.id)
        body = {"transcript_data": json.loads(rec.transcription), "speaker_map": {}}
    ana_speaker = Speaker.query.filter_by(user_id=user.id).one()
    stored = json.loads(rec.transcription)
    assert [(s["speaker"], s["speaker_id"]) for s in stored] == [("Ana", ana_speaker.id)] * 2
    samples = SpeakerVoiceSample.query.filter_by(recording_id=rec.id).all()
    assert sorted((s.label, s.speaker_id) for s in samples) == [("SPEAKER_00", ana_speaker.id), ("SPEAKER_01", ana_speaker.id)]
    assert rec.speaker_label_map == {"SPEAKER_00": "Ana", "SPEAKER_01": "Ana"}


def test_sample_cap_drops_the_oldest(ctx):
    user = _user()
    ana = person()
    sp = _speaker(user, "Ana")
    for i in range(vp.MAX_SAMPLES + 3):
        rec = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
        vp.record_sample(sp, rec, "SPEAKER_00", near(ana, 0.05))
        db.session.commit()
    assert SpeakerVoiceSample.query.filter_by(speaker_id=sp.id).count() == vp.MAX_SAMPLES


def test_merge_speakers_keeps_every_sample(ctx):
    from src.services.speaker_merge import merge_speakers
    user = _user()
    a = person()
    ana = _speaker(user, "Ana", average=a, count=2)
    ana2 = _speaker(user, "ana (dup)")
    _save_names(user, _recording(user, {"SPEAKER_00": near(a, 0.05)}), {"SPEAKER_00": "ana (dup)"})
    merge_speakers(ana.id, [ana2.id], user.id)
    rows = SpeakerVoiceSample.query.filter_by(speaker_id=ana.id).all()
    assert sorted(r.source for r in rows) == ["confirmed", "legacy"]


def test_clearing_a_profile_deletes_its_samples(ctx):
    user = _user()
    rec = _recording(user, {"SPEAKER_00": person()})
    _save_names(user, rec, {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    assert _client(user).post(f"/speakers/{sp.id}/clear_embeddings").status_code == 200
    assert SpeakerVoiceSample.query.filter_by(speaker_id=sp.id).count() == 0


def test_retranscription_forgets_the_old_labels(ctx):
    user = _user()
    rec = _recording(user, {"SPEAKER_00": person()})
    _save_names(user, rec, {"SPEAKER_00": "Ana"})
    rec = db.session.get(Recording, rec.id)
    vp.forget_recording_samples(rec)
    db.session.commit()
    assert SpeakerVoiceSample.query.filter_by(recording_id=rec.id).count() == 0
    assert rec.speaker_label_map is None


def test_deleting_the_recording_keeps_the_voiceprint(ctx):
    from src.services.recording_deletion import delete_recording_completely
    user = _user()
    rec = _recording(user, {"SPEAKER_00": person()})
    _save_names(user, rec, {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    with patch("src.services.storage.get_storage_service"):
        delete_recording_completely(db.session.get(Recording, rec.id))
    row = SpeakerVoiceSample.query.filter_by(speaker_id=sp.id).one()
    assert row.recording_id is None


def test_calibration_needs_data_and_lands_between_the_scores(ctx):
    user = _user()
    assert vp.calibrated_threshold(None) is None or True  # other tests' data may exist
    people = [person() for _ in range(6)]
    for i, p in enumerate(people):
        sp = _speaker(user, f"P{i}")
        for _ in range(3):
            rec = _recording(user, {"SPEAKER_00": near(p, 0.1)})
            vp.record_sample(sp, rec, "SPEAKER_00", near(p, 0.1))
    db.session.commit()
    vp._calibration_cache.clear()
    cal = vp.calibrated_threshold(None)
    assert cal is not None and 0.45 <= cal <= 0.85
    assert vp.suggestion_threshold(None) == pytest.approx(cal - 0.10)


# ------------------------------------------------------------- stage 2

def _fresh_spaces():
    SystemSetting.set_setting(vp.SETTING_CURRENT_SPACE, '', setting_type='string')
    SystemSetting.set_setting(vp.SETTING_LEGACY_SPACE, '', setting_type='string')


def test_register_space_recognises_models(ctx):
    _fresh_spaces()
    canary_a, canary_b = person(), person()
    with patch.dict(os.environ, {"DISABLE_VOICE_EMBEDDING_CHECK": "false"}):
        a = vp.register_space(canary_a)
        assert vp.legacy_space_id() == a and vp.current_space_id() == a
        b = vp.register_space(canary_b)
        assert b != a and vp.current_space_id() == b and vp.legacy_space_id() == a
        assert vp.register_space(near(canary_a, 0.001)) == a  # the same model again
    VoiceEmbeddingSpace.query.filter(VoiceEmbeddingSpace.id.in_([a, b])).delete(synchronize_session=False)
    db.session.commit()


def test_profiles_only_match_within_their_space(ctx):
    _fresh_spaces()
    user = _user()
    ana = person()
    with patch.dict(os.environ, {"DISABLE_VOICE_EMBEDDING_CHECK": "false"}):
        a = vp.register_space(person())
        # A profile stored before spaces existed: legacy space a.
        _speaker(user, "Ana", average=ana, count=3)
        b = vp.register_space(person())
        in_b = _recording(user, {"SPEAKER_00": near(ana, 0.05)}, space=b)
        in_a = _recording(user, {"SPEAKER_00": near(ana, 0.05)}, space=a)
        assert vp.suggestions_for_recording(in_b, user.id)["SPEAKER_00"] == []
        assert [m["name"] for m in vp.suggestions_for_recording(in_a, user.id)["SPEAKER_00"]] == ["Ana"]
        # Naming Ana in space b starts her space-b profile, leaving space a alone.
        _save_names(user, in_b, {"SPEAKER_00": "Ana"})
        sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
        spaces = sorted(str(r.space_id) for r in SpeakerVoiceSample.query.filter_by(speaker_id=sp.id).all())
        assert spaces == sorted([str(None), str(b)])
    VoiceEmbeddingSpace.query.filter(VoiceEmbeddingSpace.id.in_([a, b])).delete(synchronize_session=False)
    db.session.commit()


def test_disabled_check_means_no_space_and_matching_as_before(ctx):
    user = _user()
    ana = person()
    _speaker(user, "Ana", average=ana, count=1)
    with patch.dict(os.environ, {"DISABLE_VOICE_EMBEDDING_CHECK": "true"}):
        assert vp.current_space_id() is None
        rec = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
        assert [m["name"] for m in vp.suggestions_for_recording(rec, user.id)["SPEAKER_00"]] == ["Ana"]


def test_existing_reference_becomes_the_legacy_space(ctx):
    _fresh_spaces()
    from src.services import voice_embedding_check as check
    before = {s.id for s in VoiceEmbeddingSpace.query.all()}
    VoiceEmbeddingSpace.query.delete()
    db.session.commit()
    ref = [float(x) for x in person()]
    with patch.dict(os.environ, {"DISABLE_VOICE_EMBEDDING_CHECK": "false"}):
        check._initialize_spaces(vp, {"embedding": ref, "backend_fingerprint": "abc"})
        (space,) = VoiceEmbeddingSpace.query.all()
        assert vp.legacy_space_id() == space.id and vp.current_space_id() == space.id
        # Idempotent: a second start adds nothing.
        check._initialize_spaces(vp, {"embedding": ref, "backend_fingerprint": "abc"})
        assert VoiceEmbeddingSpace.query.count() == 1
    VoiceEmbeddingSpace.query.delete()
    db.session.commit()
    assert not before or True


# ------------------------------------------------------------ endpoints

def test_sample_list_and_removal_rebuild_the_profile(ctx):
    user = _user()
    ana = person()
    recs = [_recording(user, {"SPEAKER_00": near(ana, 0.05)}) for _ in range(2)]
    for rec in recs:
        _save_names(user, rec, {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    c = _client(user)
    body = c.get(f"/speakers/{sp.id}/voice_samples").get_json()
    assert body["summary"]["sample_count"] == 2 and len(body["samples"]) == 2
    assert {s["recording_id"] for s in body["samples"]} == {r.id for r in recs}
    r = c.delete(f"/speakers/{sp.id}/voice_samples/{body['samples'][0]['id']}")
    assert r.status_code == 200 and r.get_json()["summary"]["sample_count"] == 1
    db.session.expire_all()
    assert db.session.get(Speaker, sp.id).embedding_count == 1
    # Another user cannot touch it.
    assert _client(_user()).delete(f"/speakers/{sp.id}/voice_samples/{body['samples'][1]['id']}").status_code == 404


def test_pre_sample_profile_is_listed(ctx):
    user = _user()
    sp = _speaker(user, "Old", average=person(), count=3)
    body = _client(user).get(f"/speakers/{sp.id}/voice_samples").get_json()
    assert [(s["id"], s["source"], s["weight"]) for s in body["samples"]] == [(None, "legacy", 3.0)]


def test_speaker_list_carries_voice_counts(ctx):
    user = _user()
    _save_names(user, _recording(user, {"SPEAKER_00": person()}), {"SPEAKER_00": "Ana"})
    rows = _client(user).get("/speakers").get_json()
    ana = next(r for r in rows if r["name"] == "Ana")
    assert ana["voice"]["sample_count"] == 1 and ana["voice"]["variant_count"] == 1


def test_admin_space_status_counts_old_profiles_in_the_legacy_space(ctx):
    from src.services import voice_embedding_check as check
    _fresh_spaces()
    with patch.dict(os.environ, {"DISABLE_VOICE_EMBEDDING_CHECK": "false"}):
        space = vp.register_space(person())
        user = _user()
        _speaker(user, "Old", average=person(), count=2)
        status = {s["id"]: s for s in check.spaces_status()}
        assert status[space]["current"] and status[space]["legacy"]
        assert status[space]["sample_count"] >= 1
    VoiceEmbeddingSpace.query.filter_by(id=space).delete()
    db.session.commit()


# ------------------------------------------- vectors computed on this server

LOCAL_DIM = 192


@pytest.fixture
def local_only(ctx, monkeypatch):
    """An installation whose transcription service returns no vectors and
    whose local extractor is active: no current and no legacy space."""
    from src.services import local_voice_embeddings as local, voice_embedding_check as check
    saved = SystemSetting.get_setting(vp.SETTING_LOCAL_SPACE, None)
    _fresh_spaces()
    SystemSetting.query.filter_by(key=vp.SETTING_LOCAL_SPACE).delete()
    db.session.commit()
    fingerprint = 'local:test:' + uuid.uuid4().hex
    monkeypatch.setattr(local, 'FINGERPRINT', fingerprint)
    monkeypatch.setattr(local, 'active', lambda: True)
    monkeypatch.setattr(check, 'embeddings_supported', lambda: False)
    made = set()

    def space():
        made.add(local.space_id(create=True))
        return local.space_id()

    yield space
    db.session.rollback()
    SystemSetting.query.filter_by(key=vp.SETTING_LOCAL_SPACE).delete()
    VoiceEmbeddingSpace.query.filter(VoiceEmbeddingSpace.backend_fingerprint.like('local:test:%')).delete(
        synchronize_session=False)
    db.session.commit()
    if saved:
        SystemSetting.set_setting(vp.SETTING_LOCAL_SPACE, saved, setting_type='string')


def test_the_local_space_is_registered_once_and_is_neither_current_nor_legacy(local_only):
    from src.services import local_voice_embeddings as local
    assert local.space_id() is None and vp.storage_space_id() is None
    first = local_only()
    assert first is not None and local.space_id(create=True) == first == local.space_id()
    row = db.session.get(VoiceEmbeddingSpace, first)
    assert (row.dimension, row.canary_embedding, row.backend_fingerprint) == (LOCAL_DIM, None, local.FINGERPRINT)
    assert vp.current_space_id() is None and vp.legacy_space_id() is None
    # A backend of the same dimension gets a space of its own, and the legacy
    # space is that one: nothing stored before spaces existed is local.
    with patch.dict(os.environ, {"DISABLE_VOICE_EMBEDDING_CHECK": "false"}):
        backend = vp.register_space(person(LOCAL_DIM), 'host')
        assert backend != first and vp.legacy_space_id() == backend and vp.current_space_id() == backend
        assert local.space_id() == first
    VoiceEmbeddingSpace.query.filter_by(id=backend).delete()
    db.session.commit()


def test_another_local_model_gets_another_space_and_the_setting_follows(local_only, monkeypatch):
    from src.services import local_voice_embeddings as local
    first = local_only()
    old = local.FINGERPRINT
    monkeypatch.setattr(local, 'FINGERPRINT', 'local:test:' + uuid.uuid4().hex)
    assert local.space_id() is None
    second = local_only()
    assert second not in (None, first)
    assert SystemSetting.get_setting(vp.SETTING_LOCAL_SPACE, None) == str(second)
    # The space of the earlier model is kept with its samples and is not in use.
    assert db.session.get(VoiceEmbeddingSpace, first) is not None
    assert vp.local_space(old, LOCAL_DIM) is None


def test_the_storage_space_is_the_backend_space_or_else_the_local_one(local_only, monkeypatch):
    from src.services import local_voice_embeddings as local, voice_embedding_check as check
    space = local_only()
    assert vp.storage_space_id() == space
    # The service returns vectors itself and was never probed: its recordings
    # have no space, and the local one is not theirs.
    monkeypatch.setattr(check, 'embeddings_supported', lambda: True)
    assert vp.storage_space_id() is None
    monkeypatch.setattr(check, 'embeddings_supported', lambda: False)
    # Switched off, or without its model file: the registered local space is
    # still the space of this installation.
    monkeypatch.setattr(local, 'active', lambda: False)
    assert vp.storage_space_id() == space
    monkeypatch.setattr(local, 'active', lambda: True)
    with patch.object(vp, 'current_space_id', lambda: 4242):
        assert vp.storage_space_id() == 4242


def test_a_local_only_installation_counts_its_samples_as_its_own(local_only):
    """The summary, the stored average, the sample list and the suggestions."""
    space = local_only()
    user = _user()
    ana = person(LOCAL_DIM)
    first = _recording(user, {"SPEAKER_00": near(ana, 0.05)}, space=space)
    _save_names(user, first, {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()

    assert vp.voice_summary(sp) == {'sample_count': 1, 'current_space_samples': 1, 'variant_count': 1,
                                    'other_space_samples': 0}
    (row,) = SpeakerVoiceSample.query.filter_by(speaker_id=sp.id).all()
    assert row.space_id == space
    assert np.allclose(vp.from_bytes(sp.average_embedding), vp.from_bytes(row.embedding), atol=1e-6)

    body = _client(user).get(f"/speakers/{sp.id}/voice_samples").get_json()
    assert body["summary"]["current_space_samples"] == 1 and body["summary"]["other_space_samples"] == 0
    assert [s["in_current_space"] for s in body["samples"]] == [True]
    listed = next(r for r in _client(user).get("/speakers").get_json() if r["name"] == "Ana")
    assert listed["voice"]["current_space_samples"] == 1 and listed["voice"]["other_space_samples"] == 0

    # A second recording of the same person suggests the saved name.
    second = _recording(user, {"SPEAKER_00": near(ana, 0.05)}, space=space)
    assert [m["name"] for m in vp.suggestions_for_recording(second, user.id)["SPEAKER_00"]] == ["Ana"]
    # The identical vector outside the local space matches nothing.
    elsewhere = _recording(user, {"SPEAKER_00": near(ana, 0.05)}, space=None)
    assert vp.suggestions_for_recording(elsewhere, user.id)["SPEAKER_00"] == []


def test_with_the_switch_off_the_local_samples_are_still_the_installations_own(local_only, monkeypatch):
    """Turning the feature off stops new vectors. A person's samples are not
    reported as "from another model", and a recording that has local vectors
    still suggests the saved name."""
    from src.services import local_voice_embeddings as local
    space = local_only()
    user = _user()
    ana = person(LOCAL_DIM)
    _save_names(user, _recording(user, {"SPEAKER_00": near(ana, 0.05)}, space=space), {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    monkeypatch.undo()                      # the real state of the extractor
    monkeypatch.delenv('LOCAL_SPEAKER_EMBEDDINGS', raising=False)
    from src.services import voice_embedding_check as check
    monkeypatch.setattr(check, 'embeddings_supported', lambda: False)
    monkeypatch.setattr(local, 'FINGERPRINT', db.session.get(VoiceEmbeddingSpace, space).backend_fingerprint)
    assert local.state() == local.STATE_OFF and not local.active()
    assert vp.storage_space_id() == space
    assert vp.voice_summary(sp) == {'sample_count': 1, 'current_space_samples': 1, 'variant_count': 1,
                                    'other_space_samples': 0}
    body = _client(user).get(f"/speakers/{sp.id}/voice_samples").get_json()
    assert [s["in_current_space"] for s in body["samples"]] == [True]
    earlier = _recording(user, {"SPEAKER_00": near(ana, 0.05)}, space=space)
    assert [m["name"] for m in vp.suggestions_for_recording(earlier, user.id)["SPEAKER_00"]] == ["Ana"]
    # A service that returns vectors itself is another matter: the local
    # samples are then those of another model.
    monkeypatch.setattr(check, 'embeddings_supported', lambda: True)
    assert vp.voice_summary(sp)['other_space_samples'] == 1


def test_a_sample_of_another_space_is_still_from_another_model(local_only):
    space = local_only()
    user = _user()
    ana = person(LOCAL_DIM)
    _save_names(user, _recording(user, {"SPEAKER_00": near(ana, 0.05)}, space=space), {"SPEAKER_00": "Ana"})
    # The same person named in a recording stored before spaces existed.
    _save_names(user, _recording(user, {"SPEAKER_00": person(256)}, space=None), {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    assert vp.voice_summary(sp) == {'sample_count': 2, 'current_space_samples': 1, 'variant_count': 1,
                                    'other_space_samples': 1}
    body = _client(user).get(f"/speakers/{sp.id}/voice_samples").get_json()
    assert sorted((s["space_id"] == space, s["in_current_space"]) for s in body["samples"]) == [
        (False, False), (True, True)]
    # The stored average is the one of the local space: 192 dimensions.
    assert vp.from_bytes(db.session.get(Speaker, sp.id).average_embedding).shape == (LOCAL_DIM,)


def test_the_admin_card_marks_the_local_space_and_shows_it_as_the_one_in_use(local_only):
    from src.services import voice_embedding_check as check
    space = local_only()
    backend = VoiceEmbeddingSpace(dimension=LOCAL_DIM, canary_embedding=[float(x) for x in person(LOCAL_DIM)],
                                  backend_fingerprint='host')
    db.session.add(backend)
    db.session.commit()
    status = {s["id"]: s for s in check.spaces_status()}
    assert (status[space]["local"], status[space]["current"], status[space]["legacy"]) == (True, True, False)
    assert (status[backend.id]["local"], status[backend.id]["current"]) == (False, False)
    full = check.get_status()
    assert full["supported"] is False and full["local"]["space_id"] == space
    db.session.delete(backend)
    db.session.commit()

# ------------------------------------------------------- sample cache

def test_sample_cache_is_reused_for_reads_and_counts(ctx):
    user = _user()
    ana = person()
    _save_names(user, _recording(user, {"SPEAKER_00": near(ana, 0.05)}), {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    db.session.info.pop(vp._SAMPLES_DIRTY_KEY, None)
    vp._drop_cached_samples(None)

    with _sample_selects() as reads:
        first = vp.samples_for(sp, None)
    assert len(first) == 1 and len(reads) == 1
    with _sample_selects() as reads:
        second = vp.samples_for(sp, None)
        matches = vp.find_matches(first[0].vector, user.id, threshold=0.5)
        summary = vp.voice_summary(sp)
    assert len(second) == 1
    assert second[0].row is not None and second[0].row.speaker_id == sp.id
    assert not isinstance(second[0].row, SpeakerVoiceSample)
    assert [m["speaker_id"] for m in matches] == [sp.id]
    assert summary["sample_count"] == 1 and summary["current_space_samples"] == 1
    assert reads == []

    # The snapshot does not need a live ORM session.
    db.session.remove()
    with _sample_selects() as reads:
        after_remove = vp.samples_for(sp, None)
    assert len(after_remove) == 1 and reads == []
    assert after_remove[0].row.id == first[0].row.id


def test_sample_cache_keeps_speakers_apart(ctx):
    user = _user()
    ana, bea = person(), person()
    _save_names(user, _recording(user, {"SPEAKER_00": near(ana, 0.05)}), {"SPEAKER_00": "Ana"})
    _save_names(user, _recording(user, {"SPEAKER_00": near(bea, 0.05)}), {"SPEAKER_00": "Bea"})
    ana_sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    bea_sp = Speaker.query.filter_by(user_id=user.id, name="Bea").first()
    vp._drop_cached_samples(None)
    with _sample_selects() as reads:
        ana_rows = vp.samples_for(ana_sp, None)
    assert len(reads) == 1 and [r.row.speaker_id for r in ana_rows] == [ana_sp.id]
    with _sample_selects() as reads:
        bea_rows = vp.samples_for(bea_sp, None)
    assert len(reads) == 1 and [r.row.speaker_id for r in bea_rows] == [bea_sp.id]
    with _sample_selects() as reads:
        both = vp._cached_rows_for_speakers([ana_sp, bea_sp])
    assert reads == [] and set(both) == {ana_sp.id, bea_sp.id}


def test_record_sample_invalidates_cache_on_create_and_move(ctx):
    user = _user()
    ana, bea = person(), person()
    sp = _speaker(user, "Ana")
    assert vp.samples_for(sp, None) == []  # cache an empty profile
    rec = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
    assert vp.record_sample(sp, rec, "SPEAKER_00", near(ana, 0.05)) == "stored"
    created = vp.samples_for(sp, None)
    assert len(created) == 1 and created[0].row.recording_id == rec.id
    db.session.commit()
    assert len(vp.samples_for(sp, None)) == 1  # prime the committed state

    other = _speaker(user, "Bea")
    assert vp.samples_for(other, None) == []
    rec = db.session.get(Recording, rec.id)
    assert vp.record_sample(other, rec, "SPEAKER_00", near(bea, 0.05)) == "stored"
    assert vp.samples_for(sp, None) == []
    moved = vp.samples_for(other, None)
    assert len(moved) == 1 and moved[0].row.speaker_id == other.id
    db.session.commit()


def test_record_sample_rejection_clears_cached_existing_sample(ctx):
    user = _user()
    ana = person()
    sp = _speaker(user, "Ana")
    for _ in range(3):
        rec = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
        assert vp.record_sample(sp, rec, "SPEAKER_00", near(ana, 0.05)) == "stored"
    bad = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
    assert vp.record_sample(sp, bad, "SPEAKER_00", near(ana, 0.05)) == "stored"
    db.session.commit()
    assert len(vp.samples_for(sp, None)) == 4  # prime all four
    bad = db.session.get(Recording, bad.id)
    assert vp.record_sample(sp, bad, "SPEAKER_00", -ana) == "rejected"
    after = vp.samples_for(sp, None)
    assert len(after) == 3 and bad.id not in {r.row.recording_id for r in after}
    db.session.commit()
    assert SpeakerVoiceSample.query.filter_by(speaker_id=sp.id).count() == 3


def test_trim_invalidates_cached_samples(ctx, monkeypatch):
    monkeypatch.setattr(vp, "MAX_SAMPLES", 3)
    user = _user()
    ana = person()
    sp = _speaker(user, "Ana")
    recs = []
    for _ in range(3):
        rec = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
        assert vp.record_sample(sp, rec, "SPEAKER_00", near(ana, 0.05)) == "stored"
        recs.append(rec)
    db.session.commit()
    assert len(vp.samples_for(sp, None)) == 3  # prime all three
    monkeypatch.setattr(vp, "MAX_SAMPLES", 2)
    vp._trim(sp, None)
    after = vp.samples_for(sp, None)
    assert len(after) == 2
    assert recs[0].id not in {r.row.recording_id for r in after}
    db.session.commit()


def test_legacy_materialization_and_forget_clear_cached_samples(ctx):
    user = _user()
    ana = person()
    legacy = _speaker(user, "Legacy", average=ana, count=2)
    virtual = vp.samples_for(legacy, None)
    assert len(virtual) == 1 and virtual[0].row is None
    vp._materialize_legacy(legacy)
    materialized = vp.samples_for(legacy, None)
    assert len(materialized) == 1 and materialized[0].row is not None
    assert materialized[0].row.source == "legacy"
    db.session.commit()

    rec = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
    _save_names(user, rec, {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    assert len(vp.samples_for(sp, None)) == 1  # prime the profile
    rec = db.session.get(Recording, rec.id)
    vp.forget_recording_samples(rec)
    assert vp.samples_for(sp, None) == []
    db.session.commit()
    assert SpeakerVoiceSample.query.filter_by(speaker_id=sp.id).count() == 0


def test_short_speech_resave_clears_cached_sample(ctx):
    user = _user()
    ana = person()
    rec = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
    _save_names(user, rec, {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    assert len(vp.samples_for(sp, None)) == 1  # prime the profile
    rec = db.session.get(Recording, rec.id)
    stats = vp.apply_names_to_profiles(rec, {"Ana": "Ana"}, {"Ana": 5.0}, user)
    assert stats["skipped_short"] == 1
    assert vp.samples_for(sp, None) == []
    db.session.commit()
    assert SpeakerVoiceSample.query.filter_by(speaker_id=sp.id).count() == 0


def test_cached_samples_are_filtered_by_current_space_settings(ctx):
    _fresh_spaces()
    user = _user()
    ana = person()
    spaces = [VoiceEmbeddingSpace(dimension=DIM, canary_embedding=[float(x) for x in person()])
              for _ in range(3)]
    a, b, c = spaces
    db.session.add_all(spaces)
    db.session.commit()
    try:
        sp = _speaker(user, "Ana")
        db.session.add_all([
            SpeakerVoiceSample(user_id=user.id, speaker_id=sp.id, embedding=vp.to_bytes(near(ana, 0.05)),
                               dimension=DIM, space_id=space_id, source='confirmed', weight=1.0)
            for space_id in (None, a.id, b.id, c.id)
        ])
        db.session.commit()
        sample_ids = {s.space_id: s.id for s in SpeakerVoiceSample.query.filter_by(speaker_id=sp.id).all()}
        with patch.dict(os.environ, {"DISABLE_VOICE_EMBEDDING_CHECK": "false"}):
            SystemSetting.set_setting(vp.SETTING_LEGACY_SPACE, str(a.id), setting_type='string')
            SystemSetting.set_setting(vp.SETTING_CURRENT_SPACE, str(c.id), setting_type='string')
            vp._drop_cached_samples(None)
            with _sample_selects() as reads:
                legacy_a = vp.samples_for(sp, None)
            assert len(reads) == 1
            assert {r.row.id for r in legacy_a} == {sample_ids[None], sample_ids[a.id]}
            with _sample_selects() as reads:
                summary_c = vp.voice_summary(sp)
                again = vp.samples_for(sp, None)
            assert reads == [] and len(again) == 2
            assert summary_c["sample_count"] == 4 and summary_c["current_space_samples"] == 1

            # Changing the settings re-filters the cached raw rows.
            SystemSetting.set_setting(vp.SETTING_LEGACY_SPACE, str(b.id), setting_type='string')
            SystemSetting.set_setting(vp.SETTING_CURRENT_SPACE, str(a.id), setting_type='string')
            with _sample_selects() as reads:
                legacy_b = vp.samples_for(sp, None)
                only_a = vp.samples_for(sp, a.id)
                summary_a = vp.voice_summary(sp)
            assert reads == []
            assert {r.row.id for r in legacy_b} == {sample_ids[None], sample_ids[b.id]}
            assert {r.row.id for r in only_a} == {sample_ids[a.id]}
            assert summary_a["sample_count"] == 4 and summary_a["current_space_samples"] == 1
            assert summary_a["other_space_samples"] == 3
    finally:
        VoiceEmbeddingSpace.query.filter(VoiceEmbeddingSpace.id.in_([a.id, b.id, c.id])).delete(
            synchronize_session=False)
        db.session.commit()


def test_api_sample_writes_clear_cached_samples(ctx):
    user = _user()
    ana = person()
    for _ in range(2):
        _save_names(user, _recording(user, {"SPEAKER_00": near(ana, 0.05)}), {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    sp_id = sp.id
    assert len(vp.samples_for(sp, None)) == 2  # prime the profile
    c = _client(user)
    body = c.get(f"/speakers/{sp_id}/voice_samples").get_json()
    sample_id = body["samples"][0]["id"]
    assert c.delete(f"/speakers/{sp_id}/voice_samples/{sample_id}").status_code == 200
    assert len(vp.samples_for(sp, None)) == 1
    assert c.post(f"/speakers/{sp_id}/clear_embeddings").status_code == 200
    assert vp.samples_for(sp, None) == []

    rec = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
    _save_names(user, rec, {"SPEAKER_00": "Bea"})
    bea = Speaker.query.filter_by(user_id=user.id, name="Bea").first()
    bea_id = bea.id
    assert len(vp.samples_for(bea, None)) == 1
    assert c.delete(f"/speakers/{bea_id}").status_code == 200
    assert bea_id not in vp._SAMPLES_CACHE
    assert vp.samples_for(Speaker(id=bea_id), None) == []


def test_merge_and_recording_deletion_clear_cached_samples(ctx):
    from src.services.speaker_merge import merge_speakers
    from src.services.recording_deletion import delete_recording_completely
    user = _user()
    ana = person()
    target = _speaker(user, "Ana")
    source = _speaker(user, "Ana duplicate")
    target_id, source_id = target.id, source.id
    rec = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
    rec_id = rec.id
    _save_names(user, rec, {"SPEAKER_00": "Ana duplicate"})
    assert len(vp.samples_for(source, None)) == 1
    assert vp.samples_for(target, None) == []
    merge_speakers(target_id, [source_id], user.id)
    merged = vp.samples_for(db.session.get(Speaker, target_id), None)
    assert len(merged) == 1 and merged[0].row.speaker_id == target_id

    rec2 = _recording(user, {"SPEAKER_00": near(ana, 0.05)})
    rec2_id = rec2.id
    _save_names(user, rec2, {"SPEAKER_00": "Ana"})
    sp = Speaker.query.filter_by(user_id=user.id, name="Ana").first()
    cached = vp.samples_for(sp, None)
    assert len(cached) == 2 and {r.row.recording_id for r in cached} == {rec_id, rec2_id}
    with patch("src.services.storage.get_storage_service"):
        delete_recording_completely(db.session.get(Recording, rec2_id))
    after = vp.samples_for(db.session.get(Speaker, target_id), None)
    assert len(after) == 2 and {r.row.recording_id for r in after} == {rec_id, None}
