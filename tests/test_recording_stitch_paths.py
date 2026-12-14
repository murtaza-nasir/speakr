"""Outcomes of the stitch of a recording session that the happy-path tests
leave open (src/services/recording_stitch.py).

Covered here, with real FFmpeg on files in a temporary upload folder and on
rows: audio FFmpeg cannot copy into the named container and a server without
FFmpeg (the joined bytes are kept as the recording), a resumed recording that cannot be joined or has
no FFmpeg (a readable error, the chunks kept, nothing left behind), a
stitched file too short or empty (refused and removed), the meeting date,
finalize metadata that cannot be read, the options a session passes to the
transcription job, and the notes a merge chosen before the upload keeps.

Other files cover the assembly of real recordings, names, titles and tags
(test_recording_stitch.py), the conversion after the stitch
(test_stitch_conversion.py) and the merge itself (test_merge_export_features.py).

SHARED-DB: the user, recordings and sessions made here are removed afterwards.
"""

import json
import os
import shutil
import subprocess
import tempfile
import uuid
from datetime import datetime
from unittest.mock import patch

import pytest

from src.app import app, db
from src.models import Recording, RecordingSession, User
from src.services.recording_stitch import (StitchError, _try_kickoff_merge, kickoff_transcription_for_stitched,
                                           stitch_recording_session)

EBML = b"\x1a\x45\xdf\xa3"


def _media_bytes(seconds, kind="webm"):
    """A tone of the given length as a WebM/Opus or a WAV file."""
    codec = ["-c:a", "libopus", "-f", "webm"] if kind == "webm" else ["-c:a", "pcm_s16le", "-f", "wav"]
    path = os.path.join(tempfile.gettempdir(), f"stp_{uuid.uuid4().hex}.{kind}")
    try:
        subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
                        f"sine=frequency=440:duration={seconds}", "-ac", "1", "-ar", "48000", *codec, path],
                       check=True)
        with open(path, "rb") as f:
            return f.read()
    finally:
        if os.path.exists(path):
            os.remove(path)


@pytest.fixture
def planted():
    """plant(chunks, **session fields): a session in 'finalizing' with its
    placeholder recording and the given chunk bodies on disk."""
    upload_folder = tempfile.mkdtemp(prefix="speakr-stitch-paths-")
    before = app.config.get("UPLOAD_FOLDER")
    app.config["UPLOAD_FOLDER"] = upload_folder
    with app.app_context():
        s = uuid.uuid4().hex[:8]
        user = User(username=f"stp_{s}", email=f"stp_{s}@local.test", password="x")
        db.session.add(user)
        db.session.commit()
        user_id = user.id

        def plant(chunks, recording_fields=None, **session_fields):
            recording = Recording(user_id=user_id, title="Stitch paths", status="STITCHING", mime_type="audio/webm",
                                  processing_source="recording_session", **(recording_fields or {}))
            db.session.add(recording)
            db.session.flush()
            session_fields.setdefault("mime_type", "audio/webm")
            session = RecordingSession(user_id=user_id, status="finalizing", chunk_count=len(chunks),
                                       bytes_received=sum(len(c) for c in chunks.values()),
                                       finalized_recording_id=recording.id, **session_fields)
            db.session.add(session)
            db.session.commit()
            sess_dir = os.path.join(upload_folder, "_sessions", session.id)
            os.makedirs(sess_dir)
            for index, body in chunks.items():
                with open(os.path.join(sess_dir, f"chunk-{index:06d}.bin"), "wb") as f:
                    f.write(body)
            return dict(recording=recording.id, session=session.id, dir=sess_dir, folder=upload_folder, user=user_id)

        yield plant

        db.session.rollback()
        RecordingSession.query.filter_by(user_id=user_id).delete()
        Recording.query.filter_by(user_id=user_id).delete()
        User.query.filter_by(id=user_id).delete()
        db.session.commit()
    app.config["UPLOAD_FOLDER"] = before
    shutil.rmtree(upload_folder, ignore_errors=True)


def _rows(ids):
    db.session.rollback()
    db.session.expire_all()
    return db.session.get(Recording, ids["recording"]), db.session.get(RecordingSession, ids["session"])


def _left_as_planted(ids, chunk_count):
    """The failed stitch changed no row, kept every chunk and left no file behind."""
    recording, session = _rows(ids)
    assert (recording.status, recording.audio_path, recording.file_size) == ("STITCHING", None, None)
    assert (session.status, session.finalized_at) == ("finalizing", None)
    assert len(os.listdir(ids["dir"])) == chunk_count
    assert os.listdir(ids["folder"]) == ["_sessions"]


@pytest.fixture
def no_ffmpeg(monkeypatch, tmp_path):
    monkeypatch.setenv("PATH", str(tmp_path))


# --------------------------------------------------------------------------- #
# One run of the recorder
# --------------------------------------------------------------------------- #

def test_audio_that_does_not_fit_the_named_container_is_kept_as_recorded_in_chunk_order(planted):
    """The session says WebM, the bytes are a WAV file: FFmpeg cannot copy PCM
    into WebM, so the joined bytes are the recording."""
    wav = _media_bytes(1, "wav")
    third = len(wav) // 3
    ids = planted({10: wav[2 * third:], 1: wav[:third], 2: wav[third:2 * third]})

    recording_id, path, metadata = stitch_recording_session(ids["session"])

    recording, session = _rows(ids)
    with open(path, "rb") as f:
        assert f.read() == wav
    assert (recording_id, metadata) == (ids["recording"], {})
    assert (recording.status, recording.audio_path, recording.file_size) == ("PENDING", path, len(wav))
    assert "wav" in recording.mime_type
    assert os.path.dirname(path) == ids["folder"] and path.endswith(f"_recording-{ids['session']}.webm")
    assert session.status == "finalized" and session.finalized_at is not None
    assert sorted(os.listdir(ids["folder"])) == sorted(["_sessions", os.path.basename(path)])
    assert not os.path.exists(ids["dir"])


def test_without_ffmpeg_the_bytes_of_one_run_are_kept_as_the_recording(planted, no_ffmpeg):
    body = EBML + b"\x07" * 2000
    ids = planted({1: body[:1000], 2: body[1000:]})

    _, path, _ = stitch_recording_session(ids["session"])

    recording, session = _rows(ids)
    with open(path, "rb") as f:
        assert f.read() == body
    assert (recording.status, recording.file_size, recording.mime_type) == ("PENDING", 2004, "audio/webm")
    assert session.status == "finalized"
    assert sorted(os.listdir(ids["folder"])) == sorted(["_sessions", os.path.basename(path)])


@pytest.mark.parametrize("seconds", [0.2, None])
def test_a_stitched_file_that_is_empty_or_too_short_is_refused_and_removed(planted, seconds):
    ids = planted({1: _media_bytes(seconds) if seconds else b""})

    with pytest.raises(StitchError, match=r"is invalid \(size="):
        stitch_recording_session(ids["session"])

    _left_as_planted(ids, chunk_count=1)


def test_a_recording_of_one_second_is_long_enough(planted):
    ids = planted({1: _media_bytes(1)})
    _, path, _ = stitch_recording_session(ids["session"])
    recording, _ = _rows(ids)
    assert (recording.status, recording.audio_path) == ("PENDING", path)
    assert recording.file_size == os.path.getsize(path) > 0


# --------------------------------------------------------------------------- #
# A resumed recording (more than one run)
# --------------------------------------------------------------------------- #

def test_a_resumed_recording_that_cannot_be_joined_fails_and_keeps_its_chunks(planted):
    ids = planted({1: EBML + b"\x01" * 500, 2: EBML + b"\x02" * 500})

    with pytest.raises(StitchError, match=r"ffmpeg segment concat failed \(exit \d+\): \S"):
        stitch_recording_session(ids["session"])

    _left_as_planted(ids, chunk_count=2)


def test_without_ffmpeg_a_resumed_recording_fails_with_the_reason(planted, no_ffmpeg):
    ids = planted({1: EBML + b"\x01" * 500, 2: EBML + b"\x02" * 500})

    with pytest.raises(StitchError, match="ffmpeg binary not found on server PATH"):
        stitch_recording_session(ids["session"])

    _left_as_planted(ids, chunk_count=2)


@pytest.mark.parametrize("chunks", [
    {1: EBML + b"\x01" * 500},
    {1: EBML + b"\x01" * 500, 2: EBML + b"\x02" * 500},
], ids=["one run", "resumed"])
def test_an_ffmpeg_that_times_out_leaves_no_partial_file_behind(planted, chunks):
    ids = planted(chunks)
    real_run = subprocess.run
    written = []

    def slow_ffmpeg(cmd, *args, **kwargs):
        if cmd[0] != "ffmpeg":
            return real_run(cmd, *args, **kwargs)
        with open(cmd[-1], "wb") as f:
            f.write(b"half a file")
        written.append(cmd[-1])
        raise subprocess.TimeoutExpired(cmd, kwargs.get("timeout"))

    with patch("src.services.recording_stitch.subprocess.run", slow_ffmpeg):
        with pytest.raises(StitchError, match="timed out after 10 minutes"):
            stitch_recording_session(ids["session"])

    assert written and os.path.dirname(written[-1]) == ids["folder"]
    _left_as_planted(ids, chunk_count=len(chunks))


# --------------------------------------------------------------------------- #
# What the recording takes from the session
# --------------------------------------------------------------------------- #

SESSION_START = datetime(2026, 2, 3, 9, 30)
EARLIER = datetime(2025, 12, 24, 18, 0)


@pytest.mark.parametrize("set_before,expected", [(None, SESSION_START), (EARLIER, EARLIER)])
def test_the_meeting_date_is_the_start_of_the_session_unless_one_is_set(planted, set_before, expected):
    ids = planted({1: _media_bytes(1)}, recording_fields={"meeting_date": set_before}, created_at=SESSION_START)
    stitch_recording_session(ids["session"])
    recording, _ = _rows(ids)
    assert recording.meeting_date == expected


@pytest.mark.parametrize("stored", ["{not json", "null"])
def test_finalize_metadata_that_cannot_be_read_does_not_stop_the_stitch(planted, stored):
    ids = planted({1: _media_bytes(1)}, finalize_metadata=stored)

    _, path, metadata = stitch_recording_session(ids["session"])

    recording, session = _rows(ids)
    assert metadata == {}
    assert (recording.status, recording.audio_path) == ("PENDING", path)
    assert (session.status, session.finalize_metadata) == ("finalized", None)


def test_the_options_of_the_session_reach_the_job_and_the_metadata_is_not_kept(planted):
    ids = planted({1: _media_bytes(1)}, finalize_metadata=json.dumps({
        "language": "de", "min_speakers": 2, "max_speakers": 4, "hotwords": "Speakr, Kubernetes",
        "initial_prompt": "A stand-up.", "notes": "private"}))
    _, _, metadata = stitch_recording_session(ids["session"])
    _, session = _rows(ids)
    assert session.finalize_metadata is None

    with patch("src.services.job_queue.CONVERT_WORKERS", 1), \
            patch("src.services.job_queue.job_queue.enqueue") as enqueue:
        kickoff_transcription_for_stitched(ids["recording"], ids["user"], metadata)

    [call] = enqueue.call_args_list
    assert (call.kwargs["job_type"], call.kwargs["recording_id"], call.kwargs["user_id"]) == (
        "convert", ids["recording"], ids["user"])
    params = call.kwargs["params"]["transcribe"]
    assert {k: params[k] for k in ("language", "min_speakers", "max_speakers", "hotwords", "initial_prompt")} == {
        "language": "de", "min_speakers": 2, "max_speakers": 4, "hotwords": "Speakr, Kubernetes",
        "initial_prompt": "A stand-up."}


def test_the_language_of_an_older_client_is_read_from_asr_language(planted):
    ids = planted({1: _media_bytes(1)}, finalize_metadata=json.dumps({"asr_language": "fr"}))
    _, _, metadata = stitch_recording_session(ids["session"])

    with patch("src.services.job_queue.CONVERT_WORKERS", 1), \
            patch("src.services.job_queue.job_queue.enqueue") as enqueue:
        kickoff_transcription_for_stitched(ids["recording"], ids["user"], metadata)

    assert enqueue.call_args.kwargs["params"]["transcribe"]["language"] == "fr"


# --------------------------------------------------------------------------- #
# A merge chosen before the upload
# --------------------------------------------------------------------------- #

class _Storage:
    def exists(self, locator):
        return True


CLIP_NOTES, EXISTING_NOTES = "notes of the new clip", "notes of the existing recording"


@pytest.mark.parametrize("clip_first,notes_source,expected_notes", [
    (False, "absent", EXISTING_NOTES),          # the first in the order
    (True, "absent", CLIP_NOTES),
    (False, "__self__", CLIP_NOTES),
    (True, "existing", EXISTING_NOTES),
    (False, None, None),
    (True, "not a number", CLIP_NOTES),         # as if absent
])
def test_a_merge_chosen_before_the_upload_keeps_the_notes_the_user_picked(planted, clip_first, notes_source,
                                                                          expected_notes):
    ids = planted({1: b"x"}, recording_fields={"notes": CLIP_NOTES, "audio_path": "local://clip.webm"})
    existing = Recording(user_id=ids["user"], title="Existing", status="COMPLETED", notes=EXISTING_NOTES,
                         audio_path="local://existing.mp3", original_filename="existing.mp3")
    db.session.add(existing)
    db.session.commit()
    intent = {"order": ["__self__", str(existing.id)] if clip_first else [str(existing.id), "__self__"],
              "title": "Both halves"}
    if notes_source != "absent":
        intent["notes_source"] = str(existing.id) if notes_source == "existing" else notes_source
    clip = db.session.get(Recording, ids["recording"])

    with patch("src.services.recording_merge.get_storage_service", return_value=_Storage()), \
            patch("src.services.recording_merge.job_queue.enqueue", return_value=1) as enqueue:
        handled = _try_kickoff_merge(clip, ids["user"], {"merge_intent": intent})

    assert handled is True
    db.session.rollback()
    db.session.expire_all()
    [merged] = Recording.query.filter_by(user_id=ids["user"], processing_source="merge").all()
    assert (merged.title, merged.notes) == ("Both halves", expected_notes)
    expected_order = [ids["recording"], existing.id] if clip_first else [existing.id, ids["recording"]]
    assert enqueue.call_args.kwargs["params"]["source_ids"] == expected_order
