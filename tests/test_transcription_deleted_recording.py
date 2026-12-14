"""A recording deleted during its ASR call (#531).

The post-ASR steps used to flush the deleted recording, which raised
StaleDataError and then PendingRollbackError in the error handler, with two
tracebacks before the runner dropped the job. The worker now stops with
RecordingDeletedDuringJob and logs no error; the runner drops the job.

SHARED-DB: each test uses its own user and removes it.
"""
import json
import logging
import os
import sys
import time
import uuid
from unittest.mock import MagicMock, patch

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from src.app import app, db
from src.models import Recording, User
import src.tasks.processing as proc


@pytest.fixture
def rec_id():
    with app.app_context():
        s = uuid.uuid4().hex[:8]
        user = User(username=f"del_{s}", email=f"del_{s}@local.test", password="x")
        db.session.add(user)
        db.session.commit()
        rec = Recording(user_id=user.id, original_filename="d.mp3", audio_path="local://d.mp3",
                        status="PENDING", title="del")
        db.session.add(rec)
        db.session.commit()
        rid, uid = rec.id, user.id
    yield rid
    with app.app_context():
        db.session.rollback()
        Recording.query.filter_by(id=rid).delete()
        User.query.filter_by(id=uid).delete()
        db.session.commit()


def _connector(transcribe):
    connector = MagicMock()
    connector.PROVIDER_NAME = "test-connector"
    connector.supports_diarization = False
    connector.default_diarize = False
    specs = MagicMock()
    specs.max_duration_seconds = 1800
    specs.handles_chunking_internally = False
    specs.recommended_chunk_seconds = 600
    specs.unsupported_codecs = []
    specs.preserve_original_audio = False
    connector.specifications = specs
    connector.transcribe.side_effect = transcribe
    return connector


def _response():
    response = MagicMock()
    response.text = "Some words were said."
    response.segments = None
    response.speakers = None
    response.speaker_embeddings = None
    response.language = "en"
    response.has_diarization.return_value = False
    return response


def _run(rid, connector, chunked=False):
    path = os.path.join(app.config["UPLOAD_FOLDER"], f"del_{rid}.mp3")
    with open(path, "wb") as f:
        f.write(b"\x00" * 1024)
    conv = MagicMock()
    conv.was_converted = False
    try:
        with patch("src.services.transcription.get_connector", return_value=connector), \
             patch.object(proc, "is_video_file", return_value=False), \
             patch.object(proc, "convert_if_needed", return_value=conv), \
             patch.object(proc.llm_config, "is_configured", return_value=True), \
             patch.object(proc, "ENABLE_INQUIRE_MODE", False), \
             patch.object(proc, "generate_title_task"), \
             patch.object(proc, "generate_summary_only_task"), \
             patch.object(proc, "transcribe_chunks_with_connector",
                          side_effect=lambda *a, **k: connector.transcribe(None)), \
             patch.object(proc, "chunking_service") as chunking:
            chunking.needs_chunking.return_value = chunked
            chunking.get_audio_duration.return_value = 60.0
            with app.app_context():
                proc.transcribe_with_connector(app.app_context(), rid, path, "d.mp3", time.time(),
                                               mime_type="audio/mpeg")
    finally:
        if os.path.exists(path):
            os.remove(path)


def _delete_elsewhere(rid):
    """Delete the row on another connection, as a concurrent DELETE would."""
    with db.engine.begin() as conn:
        conn.execute(Recording.__table__.delete().where(Recording.__table__.c.id == rid))


def test_a_recording_deleted_during_the_asr_call_stops_without_an_error(rec_id, caplog):
    def transcribe(request):
        _delete_elsewhere(rec_id)
        return _response()

    caplog.set_level(logging.INFO)
    with patch("src.services.voice_profiles.forget_recording_samples") as forget:
        with pytest.raises(proc.RecordingDeletedDuringJob):
            _run(rec_id, _connector(transcribe))
    forget.assert_not_called()
    errors = [r for r in caplog.records if r.levelno >= logging.WARNING]
    assert errors == [], [r.getMessage() for r in errors]
    assert any("was deleted during transcription" in r.getMessage() for r in caplog.records)
    with app.app_context():
        assert db.session.get(Recording, rec_id) is None


def test_a_live_recording_still_resets_its_voice_samples(rec_id):
    with patch("src.services.voice_profiles.forget_recording_samples") as forget:
        _run(rec_id, _connector(lambda request: _response()))
    forget.assert_called_once()
    with app.app_context():
        assert db.session.get(Recording, rec_id).transcription == "Some words were said."


# --- a deleted recording whose id a new upload received (#597) ----------------

def _delete_and_reuse_elsewhere(rid, user_id=None):
    """Delete the row and insert a later upload under the same id, as SQLite
    does when the deleted row held the highest id."""
    from datetime import datetime, timedelta
    with db.engine.begin() as conn:
        if user_id is None:
            user_id = conn.execute(db.text("SELECT user_id FROM recording WHERE id = :r"), {"r": rid}).scalar()
        conn.execute(Recording.__table__.delete().where(Recording.__table__.c.id == rid))
        conn.execute(Recording.__table__.insert().values(
            id=rid, user_id=user_id, title="New upload", status="QUEUED",
            transcription="new upload", original_filename="new.mp3",
            created_at=datetime.utcnow() + timedelta(seconds=5)))


def _empty_response():
    response = _response()
    response.text = ""
    return response


def test_a_reused_id_keeps_the_new_upload(rec_id):
    def transcribe(request):
        _delete_and_reuse_elsewhere(rec_id)
        return _response()

    with pytest.raises(proc.RecordingDeletedDuringJob):
        _run(rec_id, _connector(transcribe))
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        assert (rec.title, rec.status, rec.transcription) == ("New upload", "QUEUED", "new upload")
        assert rec.error_message is None


def test_an_empty_result_does_not_fail_the_reused_upload(rec_id):
    def transcribe(request):
        _delete_and_reuse_elsewhere(rec_id)
        return _empty_response()

    with pytest.raises(proc.RecordingDeletedDuringJob):
        _run(rec_id, _connector(transcribe))
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        assert rec.status == "QUEUED"
        assert rec.transcription == "new upload"
        assert rec.error_message != proc.EMPTY_TRANSCRIPT_MESSAGE


def test_an_empty_result_still_fails_the_recording_it_belongs_to(rec_id):
    with patch("src.services.voice_profiles.forget_recording_samples") as forget:
        _run(rec_id, _connector(lambda request: _empty_response()))
    forget.assert_not_called()
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        assert rec.status == "FAILED"
        assert rec.error_message == proc.EMPTY_TRANSCRIPT_MESSAGE


def test_a_summary_for_a_reused_id_is_not_stored_on_the_new_upload(rec_id):
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        rec.transcription = "A transcript long enough to summarise."
        db.session.commit()

    def llm(**kwargs):
        _delete_and_reuse_elsewhere(rec_id)
        return MagicMock(choices=[MagicMock(message=MagicMock(content="Old summary", reasoning=None))])

    with patch.object(proc.llm_config, "is_configured", return_value=True), \
         patch.object(proc, "call_llm_completion", side_effect=llm), \
         patch("src.services.webhook_dispatch.emit_webhook_event") as emit:
        with app.app_context():
            with pytest.raises(proc.RecordingDeletedDuringJob):
                proc.generate_summary_only_task(app.app_context(), rec_id)
    emit.assert_not_called()
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        assert (rec.status, rec.summary, rec.error_message) == ("QUEUED", None, None)


def test_a_title_for_a_reused_id_is_not_stored_on_the_new_upload(rec_id):
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        rec.transcription = "A transcript long enough to title."
        rec.title_source = "auto"
        db.session.commit()

    def compute(recording):
        _delete_and_reuse_elsewhere(rec_id)
        return "Old title"

    with patch("src.services.titling.compute_title", side_effect=compute), \
         patch.object(proc, "finish_processing") as finish:
        with app.app_context():
            with pytest.raises(proc.RecordingDeletedDuringJob):
                proc.generate_title_task(app.app_context(), rec_id)
    finish.assert_not_called()
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        assert (rec.title, rec.status) == ("New upload", "QUEUED")


# --- the result is checked against the row before it is written (#746, #748) -

@pytest.fixture
def other_user():
    with app.app_context():
        s = uuid.uuid4().hex[:8]
        user = User(username=f"oth_{s}", email=f"oth_{s}@local.test", password="x", extract_events=True)
        db.session.add(user)
        db.session.commit()
        uid = user.id
    yield uid
    with app.app_context():
        db.session.rollback()
        Recording.query.filter_by(user_id=uid).delete()
        User.query.filter_by(id=uid).delete()
        db.session.commit()


@pytest.mark.parametrize("chunked", [False, True])
def test_an_asr_result_for_a_reused_id_is_not_stored_on_another_users_upload(rec_id, other_user, chunked):
    def transcribe(request):
        _delete_and_reuse_elsewhere(rec_id, user_id=other_user)
        response = _response()
        response.text = "STALE_TRANSCRIPT"
        return response

    with patch.object(proc.transcription_tracker, "record_usage") as usage, \
         patch("src.services.voice_profiles.forget_recording_samples") as forget:
        with pytest.raises(proc.RecordingDeletedDuringJob):
            _run(rec_id, _connector(transcribe), chunked=chunked)
    usage.assert_not_called()
    forget.assert_not_called()
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        assert (rec.user_id, rec.title, rec.status, rec.transcription) == (
            other_user, "New upload", "QUEUED", "new upload")
        assert rec.transcription_duration_seconds is None
        assert rec.transcription_language is None


@pytest.mark.parametrize("chunked", [False, True])
def test_an_asr_result_for_a_deleted_recording_records_no_usage(rec_id, chunked):
    def transcribe(request):
        _delete_elsewhere(rec_id)
        return _response()

    with patch.object(proc.transcription_tracker, "record_usage") as usage:
        with pytest.raises(proc.RecordingDeletedDuringJob):
            _run(rec_id, _connector(transcribe), chunked=chunked)
    usage.assert_not_called()
    with app.app_context():
        assert db.session.get(Recording, rec_id) is None


def test_a_chunked_result_is_stored_on_a_live_recording(rec_id):
    response = _response()
    response.speaker_embeddings = {"SPEAKER_00": [0.2, 0.8]}
    with patch.object(proc.transcription_tracker, "record_usage") as usage:
        _run(rec_id, _connector(lambda request: response), chunked=True)
    usage.assert_called_once()
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        assert rec.transcription == "Some words were said."
        assert rec.speaker_embeddings == response.speaker_embeddings


@pytest.mark.parametrize("diarized", [False, True])
def test_chunked_retranscription_drops_the_previous_voice_data(rec_id, diarized):
    from src.models import Speaker, SpeakerVoiceSample, VoiceEmbeddingSpace
    from src.services.transcription.base import TranscriptionResponse, TranscriptionSegment
    from src.services.voice_profiles import record_sample

    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        speaker = Speaker(user_id=rec.user_id, name="Maha Raj")
        space = VoiceEmbeddingSpace(dimension=2)
        db.session.add_all([speaker, space])
        db.session.flush()
        rec.speaker_embeddings = {"SPEAKER_00": [1., 0.]}
        rec.speaker_embeddings_space_id = space.id
        rec.speaker_label_map = {"SPEAKER_00": speaker.name}
        assert record_sample(speaker, rec, "SPEAKER_00", [1., 0.]) == "stored"
        db.session.commit()
        speaker_id, space_id = speaker.id, space.id

    # A plain merge returns a string. A diarized merge can reuse a label
    # for a different voice even when the connector has no new embeddings.
    merged = "Fresh transcript."
    if diarized:
        merged = TranscriptionResponse(
            text="[SPEAKER_00]: Fresh transcript.", speakers=["SPEAKER_00"],
            segments=[TranscriptionSegment("Fresh transcript.", "SPEAKER_00", 0, 2)])
    try:
        with patch.object(proc.transcription_tracker, "record_usage"):
            _run(rec_id, _connector(lambda request: merged), chunked=True)
        with app.app_context():
            rec = db.session.get(Recording, rec_id)
            assert "Fresh transcript." in rec.transcription
            assert rec.speaker_embeddings is None
            assert rec.speaker_embeddings_space_id is None
            assert rec.speaker_label_map is None
            assert not SpeakerVoiceSample.query.filter_by(speaker_id=speaker_id).count()
    finally:
        with app.app_context():
            SpeakerVoiceSample.query.filter_by(speaker_id=speaker_id).delete()
            Speaker.query.filter_by(id=speaker_id).delete()
            VoiceEmbeddingSpace.query.filter_by(id=space_id).delete()
            db.session.commit()


_EVENTS_REPLY = json.dumps({"events": [{"title": "STALE_EVENT", "start_datetime": "2026-12-01T10:00:00"}]})


def _extract_events(rid, on_call=None):
    from src.models import Event

    def llm(**kwargs):
        if on_call:
            on_call()
        return MagicMock(choices=[MagicMock(message=MagicMock(content=_EVENTS_REPLY, reasoning=None))])

    with patch.object(proc.llm_config, "is_configured", return_value=True), \
         patch.object(proc, "call_llm_completion", side_effect=llm), \
         patch("src.services.webhook_dispatch.emit_webhook_event") as emit:
        with app.app_context():
            proc.extract_events_from_transcript(rid, "STALE_TRANSCRIPT", "")
    with app.app_context():
        titles = sorted(e.title for e in Event.query.filter_by(recording_id=rid))
    return titles, emit


def _owner_extracts_events(rid):
    with app.app_context():
        rec = db.session.get(Recording, rid)
        rec.owner.extract_events = True
        db.session.commit()


def _add_event_elsewhere(rid, title):
    from datetime import datetime
    from src.models import Event
    with db.engine.begin() as conn:
        conn.execute(Event.__table__.insert().values(recording_id=rid, title=title,
                                                       start_datetime=datetime(2026, 12, 2, 9, 0)))


@pytest.mark.parametrize("same_owner", [False, True])
def test_events_for_a_reused_id_are_not_stored_on_the_new_upload(rec_id, other_user, same_owner):
    _owner_extracts_events(rec_id)

    def reuse():
        _delete_and_reuse_elsewhere(rec_id, user_id=None if same_owner else other_user)
        _add_event_elsewhere(rec_id, "KEEP_NEW_UPLOAD_EVENT")

    try:
        titles, emit = _extract_events(rec_id, on_call=reuse)
        assert titles == ["KEEP_NEW_UPLOAD_EVENT"]
        emit.assert_not_called()
    finally:
        from src.models import Event
        with app.app_context():
            Event.query.filter_by(recording_id=rec_id).delete()
            db.session.commit()


def test_events_for_a_deleted_recording_are_not_stored(rec_id):
    _owner_extracts_events(rec_id)
    titles, emit = _extract_events(rec_id, on_call=lambda: _delete_elsewhere(rec_id))
    assert titles == []
    emit.assert_not_called()


def test_events_of_a_live_recording_are_stored_and_sent(rec_id):
    _owner_extracts_events(rec_id)
    try:
        titles, emit = _extract_events(rec_id)
        assert titles == ["STALE_EVENT"]
        emit.assert_called_once()
        with app.app_context():
            owner_id = db.session.get(Recording, rec_id).user_id
        assert emit.call_args.kwargs["user_id"] == owner_id
        assert emit.call_args.kwargs["event_type"] == "recording.events.extracted"
        assert emit.call_args.kwargs["data"]["recording_id"] == rec_id
    finally:
        from src.models import Event
        with app.app_context():
            Event.query.filter_by(recording_id=rec_id).delete()
            db.session.commit()



# --- the other workers that write after an outside call ------------------------

def test_a_failed_summary_for_a_reused_id_is_not_stored_on_the_new_upload(rec_id):
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        rec.transcription = "A transcript long enough to summarise."
        db.session.commit()

    def llm(**kwargs):
        _delete_and_reuse_elsewhere(rec_id)
        raise RuntimeError("provider unavailable")

    with patch.object(proc.llm_config, "is_configured", return_value=True), \
         patch.object(proc, "call_llm_completion", side_effect=llm):
        with app.app_context():
            with pytest.raises(proc.RecordingDeletedDuringJob):
                proc.generate_summary_only_task(app.app_context(), rec_id)
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        assert (rec.status, rec.summary, rec.error_message) == ("QUEUED", None, None)


def test_a_translation_for_a_reused_id_is_not_stored_on_the_new_upload(rec_id):
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        rec.transcription = "Some words were said."
        db.session.commit()

    def translate(*args, **kwargs):
        _delete_and_reuse_elsewhere(rec_id)
        return "STALE_TRANSLATION"

    with patch("src.services.transcription_translation.translate_transcription_text", side_effect=translate):
        with app.app_context():
            with pytest.raises(proc.RecordingDeletedDuringJob):
                proc.translate_transcription_task(app.app_context(), rec_id, target_language="French")
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        assert (rec.title, rec.transcription_translation) == ("New upload", None)


def test_inquire_chunks_for_a_reused_id_are_not_stored(rec_id):
    from src.models import TranscriptChunk
    import src.services.embeddings as embeddings
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        rec.transcription = "STALE words of the deleted recording."
        db.session.commit()

    def embed(texts, user_id=None):
        _delete_and_reuse_elsewhere(rec_id)
        import numpy as np
        return [np.array([0.1, 0.2], dtype=np.float32) for _ in texts]

    try:
        with patch.object(embeddings, "EMBEDDINGS_AVAILABLE", True), \
             patch.object(embeddings, "generate_embeddings", side_effect=embed):
            with app.app_context():
                assert embeddings.process_recording_chunks(rec_id) is False
        with app.app_context():
            assert TranscriptChunk.query.filter_by(recording_id=rec_id).count() == 0
    finally:
        with app.app_context():
            TranscriptChunk.query.filter_by(recording_id=rec_id).delete()
            db.session.commit()


def test_contextual_speaker_names_for_a_reused_id_are_not_stored(rec_id):
    from src.models import Speaker
    from src.services import speaker_identification
    with app.app_context():
        rec = db.session.get(Recording, rec_id)
        rec.transcription = json.dumps([{"speaker": "SPEAKER_00", "sentence": "Hello there, everyone."}])
        rec.owner.auto_speaker_labelling = True
        db.session.add(Speaker(name="Alice", user_id=rec.user_id))
        db.session.commit()
        owner_id = rec.user_id

    def identify(*args, **kwargs):
        _delete_and_reuse_elsewhere(rec_id)
        return {"SPEAKER_00": "Alice"}

    try:
        with patch.object(speaker_identification, "identify_speakers_from_transcript", side_effect=identify):
            with app.app_context():
                rec = db.session.get(Recording, rec_id)
                assert speaker_identification.apply_contextual_auto_labels(rec, rec.owner) == {}
                db.session.commit()
        with app.app_context():
            assert db.session.get(Recording, rec_id).transcription == "new upload"
    finally:
        from src.models import SpeakerSnippet
        with app.app_context():
            SpeakerSnippet.query.filter_by(recording_id=rec_id).delete()
            Speaker.query.filter_by(user_id=owner_id).delete()
            db.session.commit()
