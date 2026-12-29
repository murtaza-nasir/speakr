"""replay_duplicate_uploads: an upload of a file the user already has.

Off (the default), every route does what it did before the setting existed:
the file is stored again and the answer has ``duplicate_warning``. Only the
voice-recorder endpoint replays, by its own rule, and ``allow_duplicate`` is
accepted and changes nothing.

On, the upload is answered with the earlier recording (``duplicate_replay``,
``duplicate_of``) when that recording is usable and was made with the
options the upload names. The file monitor, a meeting bot, a join part and an
upload with ``allow_duplicate=true`` still store the file.

Every case uploads real media through the route itself, with the real
ffprobe/ffmpeg binaries and the real local storage.

SHARED-DB: every case uses its own owner and removes what it created.
"""

import io
import json
import uuid
from datetime import datetime

import pytest

from src.database import db
from src.models import ProcessingJob, Recording, RecordingSession, SystemSetting
from src.services.storage import get_storage_service
from src.utils.system_settings import ENV_BACKED_SETTINGS
from tests.duplicate_replay_support import ENV, KEY, replay_setting
from tests.ingestion_char_support import knobs, media, world  # noqa: F401
from tests.support import needs_ffmpeg_ffprobe
from src.services.job_queue import job_queue
from tests.ingestion_char_support import _api, _asr, _no_route_rate_limits, _sliced, watch  # noqa: F401  (watch is a fixture; _no_route_rate_limits is autouse)

pytestmark = needs_ffmpeg_ffprobe


def _recordings(world):
    db.session.expire_all()
    return Recording.query.filter_by(user_id=world.uid).order_by(Recording.id).all()


def _jobs(world, *job_types):
    db.session.expire_all()
    query = ProcessingJob.query.filter_by(user_id=world.uid)
    if job_types:
        query = query.filter(ProcessingJob.job_type.in_(job_types))
    return query.order_by(ProcessingJob.id).all()


def _run_ingest(world, recording_id):
    """Claim the ingest job the finalize queued and run it, as a worker would.

    A replay removes the placeholder and its job with it, so the job is not
    read again afterwards.
    """
    db.session.expire_all()
    job = (ProcessingJob.query
           .filter_by(recording_id=recording_id, job_type="ingest_upload", user_id=world.uid)
           .order_by(ProcessingJob.id.desc()).first())
    assert job is not None, "finalize-upload did not queue an ingest job"
    job.status = "processing"
    job.started_at = datetime.utcnow()
    db.session.commit()
    job_queue._process_job(job)
    db.session.expire_all()


def _upload(world, media, name="memo.mp3", form=None, key="mp3"):
    resp = world.post_upload(media[key], name, form)
    assert resp.status_code == 202, resp.get_json()
    return resp.get_json()


def _is_replay_of(body, first):
    return (body["id"] == first["id"] and body.get("duplicate_replay") is True
            and body.get("duplicate_of") == first["id"] and "idempotent_replay" not in body
            and "duplicate_warning" not in body)


def _is_new_copy_of(body, first):
    return (body["id"] != first["id"] and "duplicate_replay" not in body and "duplicate_of" not in body
            and body["duplicate_warning"]["existing_recording_id"] == first["id"])


# --- the setting itself ----------------------------------------------------------

def test_the_setting_is_off_by_default():
    assert ENV_BACKED_SETTINGS[KEY][:3] == (ENV, False, "boolean")


@pytest.fixture
def unset(monkeypatch):
    """Neither saved nor in the environment; the saved value is put back."""
    monkeypatch.delenv(ENV, raising=False)
    row = SystemSetting.query.filter_by(key=KEY).first()
    saved = (row.value, row.setting_type) if row else None
    SystemSetting.set_setting(KEY, None, ENV_BACKED_SETTINGS[KEY][3], "boolean")
    yield monkeypatch
    if saved is None:
        row = SystemSetting.query.filter_by(key=KEY).first()
        if row:
            db.session.delete(row)
            db.session.commit()
    else:
        SystemSetting.set_setting(KEY, saved[0], None, saved[1])


def test_without_a_saved_value_the_file_is_stored_again(world, media, unset):
    with knobs():
        first = _upload(world, media)
        second = _upload(world, media, "again.mp3")
    assert _is_new_copy_of(second, first)


def test_the_saved_setting_turns_the_replay_on_and_off(world, media, unset):
    with knobs():
        first = _upload(world, media)
        SystemSetting.set_setting(KEY, "true", None, "boolean")
        assert _is_replay_of(_upload(world, media, "again.mp3"), first)
        SystemSetting.set_setting(KEY, "false", None, "boolean")
        assert _is_new_copy_of(_upload(world, media, "third.mp3"), first)


def test_the_environment_variable_turns_the_replay_on(world, media, unset):
    with knobs():
        first = _upload(world, media)
        unset.setenv(ENV, "true")
        assert _is_replay_of(_upload(world, media, "again.mp3"), first)


# --- off: every route as before ---------------------------------------------------

@pytest.mark.parametrize("form", [{}, {"allow_duplicate": "true"}, {"allow_duplicate": "false"}])
def test_off_the_browser_upload_stores_a_copy_with_a_warning(world, media, form):
    with knobs(), replay_setting(False):
        first = _upload(world, media)
        second = _upload(world, media, "again.mp3", form)
    assert _is_new_copy_of(second, first)
    assert len(_recordings(world)) == 2 and len(_jobs(world, "transcribe")) == 2


def test_off_the_api_upload_stores_a_copy_with_a_warning(world, media):
    token = world.token()
    with knobs(), replay_setting(False):
        first = _api(world, token, media["mp3"], "memo.mp3").get_json()
        resp = _api(world, token, media["mp3"], "again.mp3", {"title": "Second"})
    second = resp.get_json()
    assert resp.status_code == 202 and _is_new_copy_of(second, first)
    assert second["ignored"] == {"tag_ids": [], "tag_names": [], "folder_id": None, "folder_name": None}
    assert second["title"] == "Second"


def test_off_the_share_target_stores_a_copy(world, media):
    with knobs(), replay_setting(False):
        first = _upload(world, media)
        resp = world.post_upload(media["mp3"], "shared.mp3", url="/share-target", field="shared_audio")
    assert resp.status_code in (302, 303)
    recordings = _recordings(world)
    assert len(recordings) == 2
    assert f"recording_id={recordings[1].id}" in resp.headers["Location"] and recordings[1].id != first["id"]


def test_off_a_sliced_upload_fills_its_placeholder(world, media):
    with knobs(), replay_setting(False):
        first = _upload(world, media, "talk.mp4", key="mp4_av")
        sid, resp = _sliced(world, media["mp4_av"], "talk.mp4", "video/mp4")
        placeholder = resp.get_json()["id"]
        _run_ingest(world, placeholder)
    db.session.expire_all()
    session = db.session.get(RecordingSession, sid)
    assert (session.status, session.finalized_recording_id) == ("finalized", placeholder)
    filled = db.session.get(Recording, placeholder)
    assert filled.status != "STITCHING" and filled.audio_path and placeholder != first["id"]
    assert len(_recordings(world)) == 2


def test_off_the_voice_recorder_keeps_its_own_replay(world, media):
    secret = world.token()
    with knobs(), replay_setting(False):
        first = _asr(world, secret, media["mp3"], "x.mp3", file_name="Voice 001.mp3", note="hello")
        retry = _asr(world, secret, media["mp3"], "x.mp3", file_name="Voice 001.mp3", note="hello")
        other_note = _asr(world, secret, media["mp3"], "x.mp3", file_name="Voice 001.mp3", note="changed")
    assert first.get_json()["idempotent_replay"] is False
    assert retry.get_json()["id"] == first.get_json()["id"] and retry.get_json()["idempotent_replay"] is True
    assert "duplicate_replay" not in retry.get_json()
    assert other_note.get_json()["id"] != first.get_json()["id"]
    assert len(_recordings(world)) == 2


@pytest.mark.parametrize("on", [False, True])
def test_the_file_monitor_imports_the_file_whatever_the_setting(world, watch, media, on):
    folder, scan = watch
    with knobs(), replay_setting(on):
        first = _upload(world, media, "memo.wav", key="wav")
        (folder / "memo.wav").write_bytes(media["wav"])
        scan()
        (folder / "again.wav").write_bytes(media["wav"])
        scan()
    recordings = _recordings(world)
    assert [r.processing_source for r in recordings] == ["upload", "auto_process", "auto_process"]
    assert all(r.file_hash == recordings[0].file_hash and r.audio_path for r in recordings)
    assert recordings[0].id == first["id"]
    assert len(_jobs(world, "transcribe")) == 3
    assert sorted(p.name for p in folder.iterdir()) == []


@pytest.mark.parametrize("on", [False, True])
def test_join_parts_are_stored_whatever_the_setting(world, media, on):
    group = uuid.uuid4().hex
    with knobs(), replay_setting(on):
        first = _upload(world, media)
        parts = [world.post_upload(media["mp3"], f"part{index}.mp3",
                                   {"join_group": group, "join_index": str(index), "join_count": "2"})
                 for index in (0, 1)]
    assert parts[0].get_json()["join_pending"] is True
    joined = parts[1].get_json()
    assert joined["id"] != first["id"] and "duplicate_replay" not in joined
    assert joined["duplicate_warning"]["existing_recording_id"] == first["id"]
    assert len(_recordings(world)) == 2


# --- on: the replay ---------------------------------------------------------------

@pytest.mark.parametrize("form", [{}, {"allow_duplicate": ""}, {"allow_duplicate": "false"}])
def test_on_the_browser_upload_is_answered_with_the_earlier_recording(world, media, form):
    with knobs(), replay_setting(True):
        first = _upload(world, media)
        before = set(get_storage_files(world))
        second = _upload(world, media, "another-name.mp3", form)
    assert _is_replay_of(second, first)
    assert len(_recordings(world)) == 1 and len(_jobs(world)) == 1
    assert world.webhooks == [(first["id"], first["title"])]
    # Nothing of the second upload is left: no stored copy, no staging file.
    assert set(get_storage_files(world)) == before


def get_storage_files(world):
    from tests.ingestion_char_support import _files_under
    return set().union(*(_files_under(root) for root in world.roots))


def test_on_allow_duplicate_stores_a_copy_with_a_warning(world, media):
    with knobs(), replay_setting(True):
        first = _upload(world, media)
        second = _upload(world, media, "copy.mp3", {"allow_duplicate": "true"})
    assert _is_new_copy_of(second, first)
    assert len(_recordings(world)) == 2 and len(_jobs(world, "transcribe")) == 2


def test_on_another_kept_span_is_a_new_recording(world, media):
    with knobs(convert_workers=1), replay_setting(True):
        first = _upload(world, media, "long.wav", {"trim_start": "2", "trim_end": "6"}, key="big_wav")
        other = _upload(world, media, "long.wav", {"trim_start": "3", "trim_end": "6"}, key="big_wav")
        same = _upload(world, media, "long.wav", {"trim_start": "2", "trim_end": "6"}, key="big_wav")
    assert other["id"] != first["id"] and "duplicate_replay" not in other
    assert _is_replay_of(same, first)


def test_on_another_users_identical_file_never_matches(world, media):
    from flask import g
    from tests.ingestion_char_support import _Client
    from src.app import app
    stranger = world.stranger()
    theirs = _Client(app, app.response_class)
    with theirs.session_transaction() as sess:
        sess["_user_id"] = str(stranger.id)
        sess["_fresh"] = True

    def their_upload(**form):
        resp = theirs.post("/upload", data={"file": (io.BytesIO(media["mp3"]), "memo.mp3"), **form},
                           content_type="multipart/form-data")
        assert resp.status_code == 202, resp.get_json()
        g.pop("_login_user", None)
        return resp.get_json()

    with knobs(), replay_setting(True):
        their_first = their_upload()
        # The other user's recording is no duplicate of mine: stored, no warning.
        mine = _upload(world, media)
        assert mine["id"] != their_first["id"]
        assert "duplicate_replay" not in mine and "duplicate_warning" not in mine
        # Their newer copy is the newest recording of these bytes on the instance.
        their_second = their_upload(allow_duplicate="true")
        assert their_second["id"] > mine["id"]
        again = _upload(world, media, "again.mp3")
        their_again = their_upload()
    assert _is_replay_of(again, mine)
    assert their_again["duplicate_of"] == their_second["id"]
    assert [r.id for r in _recordings(world)] == [mine["id"]]
    owners = {r.id: r.user_id for r in Recording.query.filter(
        Recording.id.in_([their_first["id"], their_second["id"]])).all()}
    assert set(owners.values()) == {stranger.id}


def test_on_the_share_target_opens_the_earlier_recording(world, media):
    with knobs(), replay_setting(True):
        first = _upload(world, media)
        resp = world.post_upload(media["mp3"], "shared.mp3", {"title": "From the phone"},
                                 url="/share-target", field="shared_audio")
    assert resp.status_code in (302, 303)
    assert f"share_target=ok&recording_id={first['id']}" in resp.headers["Location"]
    assert len(_recordings(world)) == 1


def test_on_a_sliced_upload_settles_on_the_earlier_recording(world, media):
    with knobs(), replay_setting(True):
        first = _upload(world, media, "talk.mp4", key="mp4_av")
        sid, resp = _sliced(world, media["mp4_av"], "talk.mp4", "video/mp4")
        placeholder = resp.get_json()["id"]
        assert placeholder != first["id"] and resp.get_json()["status"] == "STITCHING"
        _run_ingest(world, placeholder)
        # What the page reads to follow the upload to the earlier recording.
        state = world.client.get(f"/upload/session/{sid}").get_json()
        gone = world.client.get(f"/api/recordings/{placeholder}")
    assert (state["status"], state["finalized_recording_id"]) == ("finalized", first["id"])
    assert gone.status_code == 404
    assert [r.id for r in _recordings(world)] == [first["id"]]
    assert [j.recording_id for j in _jobs(world, "transcribe", "convert")] == [first["id"]]


def test_on_the_voice_recorder_still_uses_its_own_rule(world, media):
    secret = world.token()
    with knobs(), replay_setting(True):
        first = _asr(world, secret, media["mp3"], "x.mp3", file_name="Voice 001.mp3", note="hello")
        retry = _asr(world, secret, media["mp3"], "x.mp3", file_name="Voice 001.mp3", note="hello")
        other_note = _asr(world, secret, media["mp3"], "x.mp3", file_name="Voice 001.mp3", note="changed")
    assert retry.get_json()["id"] == first.get_json()["id"]
    assert retry.get_json()["idempotent_replay"] is True and "duplicate_replay" not in retry.get_json()
    # Another note is another memo for this endpoint, with or without the setting.
    assert other_note.get_json()["id"] != first.get_json()["id"]
    assert other_note.get_json()["idempotent_replay"] is False
    assert len(_recordings(world)) == 2


# --- on: only a usable recording is replayed --------------------------------------

def _make_unusable(recording, state):
    if state == "failed":
        recording.status = "FAILED"
    elif state == "archived":
        recording.is_archived = True
    elif state == "audio-removed":
        recording.audio_deleted_at = datetime.utcnow()
    elif state == "file-missing":
        get_storage_service().delete(recording.audio_path)
    elif state == "no-file":
        recording.audio_path = None
    db.session.commit()


@pytest.mark.parametrize("state", ["failed", "archived", "audio-removed", "file-missing", "no-file"])
def test_on_an_unusable_recording_is_not_replayed(world, media, state):
    with knobs(), replay_setting(True):
        first = _upload(world, media)
        _make_unusable(db.session.get(Recording, first["id"]), state)
        second = _upload(world, media, "again.mp3")
    assert second["id"] != first["id"] and "duplicate_replay" not in second
    assert second["duplicate_warning"]["existing_recording_id"] == first["id"]
    assert len(_recordings(world)) == 2
    stored = db.session.get(Recording, second["id"])
    assert stored.audio_path and get_storage_service().exists(stored.audio_path)


@pytest.mark.parametrize("status", ["QUEUED", "PROCESSING", "SUMMARIZING", "COMPLETED"])
def test_on_a_recording_still_in_work_or_completed_is_replayed(world, media, status):
    with knobs(), replay_setting(True):
        first = _upload(world, media)
        recording = db.session.get(Recording, first["id"])
        recording.status = status
        db.session.commit()
        second = _upload(world, media, "again.mp3")
    assert second["id"] == first["id"] and second["duplicate_replay"] is True and second["status"] == status
    assert len(_recordings(world)) == 1


@pytest.mark.parametrize("status", ["PENDING", "QUEUED"])
def test_on_a_waiting_recording_without_a_job_gets_its_job_back(world, media, status):
    with knobs(), replay_setting(True):
        first = _upload(world, media)
        ProcessingJob.query.filter_by(recording_id=first["id"]).delete(synchronize_session=False)
        recording = db.session.get(Recording, first["id"])
        recording.status = status
        db.session.commit()
        second = _upload(world, media, "again.mp3")
    assert second["id"] == first["id"] and second["duplicate_replay"] is True
    assert [(j.job_type, j.recording_id) for j in _jobs(world)] == [("transcribe", first["id"])]


def test_on_the_newest_usable_recording_is_chosen(world, media):
    with knobs():
        with replay_setting(False):
            oldest = _upload(world, media)
            middle = _upload(world, media, "second.mp3")
            newest = _upload(world, media, "third.mp3")
        with replay_setting(True):
            assert _upload(world, media, "fourth.mp3")["duplicate_of"] == newest["id"]
            _make_unusable(db.session.get(Recording, newest["id"]), "failed")
            assert _upload(world, media, "fifth.mp3")["duplicate_of"] == middle["id"]
            _make_unusable(db.session.get(Recording, middle["id"]), "archived")
            assert _upload(world, media, "sixth.mp3")["duplicate_of"] == oldest["id"]
    assert len(_recordings(world)) == 3


# --- on: options ---------------------------------------------------------------------

FIRST_OPTIONS = {"language": "fr", "min_speakers": "2", "max_speakers": "3",
                 "hotwords": "Speakr, Murtaza", "initial_prompt": "A planning meeting."}


@pytest.mark.parametrize("changed", [
    {"language": "de"}, {"min_speakers": "1"}, {"max_speakers": "5"},
    {"hotwords": "Other words"}, {"initial_prompt": "Another prompt."},
    {"prompt_variables": '{"client": "Other"}'},
])
def test_on_a_result_option_that_differs_stores_a_new_recording(world, media, changed):
    with knobs(), replay_setting(True):
        first = _upload(world, media, form={**FIRST_OPTIONS, "prompt_variables": '{"client": "Acme"}'})
        second = _upload(world, media, "again.mp3", changed)
    assert _is_new_copy_of(second, first)
    job = _jobs(world, "transcribe")[-1]
    assert job.recording_id == second["id"]
    for name, value in changed.items():
        if name != "prompt_variables":
            assert str(json.loads(job.params)[name]) == value


def test_on_the_same_options_or_none_are_a_replay(world, media):
    with knobs(), replay_setting(True):
        first = _upload(world, media, form={**FIRST_OPTIONS, "prompt_variables": '{"client": "Acme"}'})
        same = _upload(world, media, "again.mp3", {**FIRST_OPTIONS, "language": "FR",
                                                   "prompt_variables": '{"client": "Acme"}'})
        none = _upload(world, media, "third.mp3", {"language": "", "hotwords": " "})
    assert _is_replay_of(same, first) and _is_replay_of(none, first)
    assert len(_recordings(world)) == 1


def test_on_an_option_the_earlier_upload_left_to_the_default_differs_from_a_named_one(world, media):
    with knobs(), replay_setting(True):
        first = _upload(world, media)
        second = _upload(world, media, "again.mp3", {"language": "fr"})
    assert _is_new_copy_of(second, first)


def test_on_a_named_option_is_read_from_the_recording_once_its_job_is_gone(world, media):
    with knobs(), replay_setting(True):
        first = _upload(world, media, form={"language": "fr"})
        ProcessingJob.query.filter_by(recording_id=first["id"]).delete(synchronize_session=False)
        recording = db.session.get(Recording, first["id"])
        recording.status = "COMPLETED"
        recording.transcription_requested_language = "fr"
        db.session.commit()
        same_language = _upload(world, media, "again.mp3", {"language": "fr"})
        # The speaker count of the first run can no longer be read: not a replay.
        with_speakers = _upload(world, media, "third.mp3", {"language": "fr", "min_speakers": "2"})
    assert _is_replay_of(same_language, first)
    assert _is_new_copy_of(with_speakers, first)


def test_on_keep_audio_only_that_differs_stores_a_new_recording(world, media):
    with knobs(retention=True), replay_setting(True):
        first = _upload(world, media, "clip.mp4", key="mp4_av")
        assert db.session.get(Recording, first["id"]).keep_audio_only is False
        audio_only = _upload(world, media, "clip.mp4", {"keep_audio_only": "true"}, key="mp4_av")
        video_again = _upload(world, media, "clip.mp4", {"keep_audio_only": "false"}, key="mp4_av")
    assert audio_only["id"] != first["id"] and "duplicate_replay" not in audio_only
    assert _is_replay_of(video_again, first)


def test_on_organizing_fields_do_not_prevent_the_replay_and_are_not_applied(world, media):
    tag, other_tag = world.tag("first"), world.tag("second")
    folder = world.folder("projects")
    with knobs(), replay_setting(True):
        first = _upload(world, media, form={"title": "Weekly sync", "notes": "Bring the numbers"})
        second = _upload(world, media, "again.mp3", {
            "title": "Another title", "notes": "Other notes", "meeting_date": "2024-03-15T09:30:00Z",
            "tag_ids[0]": str(tag.id), "tag_ids[1]": str(other_tag.id), "folder_id": str(folder.id),
        })
    assert _is_replay_of(second, first)
    assert second["ignored"] == {"tag_ids": [tag.id, other_tag.id], "folder_id": folder.id,
                                 "fields": ["title", "notes", "meeting_date"]}
    assert (second["title"], second["notes"]) == ("Weekly sync", "Bring the numbers")
    recording = db.session.get(Recording, first["id"])
    assert (recording.title, recording.notes, recording.folder_id) == ("Weekly sync", "Bring the numbers", None)
    assert second.get("tags") in ([], None) and recording.tags == []


def test_on_a_replay_that_asked_for_nothing_ignores_nothing(world, media):
    with knobs(), replay_setting(True):
        first = _upload(world, media)
        second = _upload(world, media, "again.mp3")
    assert _is_replay_of(second, first)
    assert second["ignored"] == {"tag_ids": [], "folder_id": None, "fields": []}


# --- on: API v1 ------------------------------------------------------------------------

def test_on_the_api_upload_reports_what_the_replay_did_not_store(world, media):
    token = world.token()
    tag = world.tag("mine")
    refs = json.dumps([{"system": "crm", "kind": "deal", "ref": "deal-42"}])
    with knobs(), replay_setting(True):
        first = _api(world, token, media["mp3"], "memo.mp3", {"title": "First"}).get_json()
        resp = _api(world, token, media["mp3"], "again.mp3", {
            "title": "Second", "participants": "Ada, Grace", "external_refs": refs,
            "tag_ids[0]": str(tag.id)})
    body = resp.get_json()
    assert resp.status_code == 202, body
    assert _is_replay_of(body, first)
    assert body["ignored"] == {"tag_ids": [tag.id], "folder_id": None,
                               "fields": ["title", "participants", "external_refs"]}
    assert body["title"] == "First" and body["external_refs"] == []
    recording = db.session.get(Recording, first["id"])
    assert recording.participants is None and recording.tags == []


def test_on_the_api_upload_with_allow_duplicate_stores_a_copy(world, media):
    token = world.token()
    with knobs(), replay_setting(True):
        first = _api(world, token, media["mp3"], "memo.mp3").get_json()
        body = _api(world, token, media["mp3"], "again.mp3",
                    {"allow_duplicate": "true", "title": "Second"}).get_json()
    assert _is_new_copy_of(body, first)
    assert body["ignored"] == {"tag_ids": [], "tag_names": [], "folder_id": None, "folder_name": None}
    assert body["title"] == "Second"


def test_on_an_idempotency_key_keeps_its_own_answer(world, media):
    token = world.token()
    with knobs(), replay_setting(True):
        first = _api(world, token, media["mp3"], "memo.mp3", {"idempotency_key": "msg-1"})
        retry = _api(world, token, media["mp3"], "memo.mp3", {"idempotency_key": "msg-1"})
        other_key = _api(world, token, media["mp3"], "memo.mp3", {"idempotency_key": "msg-2"})
    assert first.status_code == 202 and "idempotent_replay" not in first.get_json()
    # The key matched: the meaning idempotent_replay always had, with 200.
    assert retry.status_code == 200 and retry.get_json()["idempotent_replay"] is True
    assert "duplicate_replay" not in retry.get_json()
    # Another key and the same bytes: a duplicate replay, and the key is not stored.
    body = other_key.get_json()
    assert other_key.status_code == 202 and _is_replay_of(body, first.get_json())
    assert db.session.get(Recording, body["id"]).upload_idempotency_key == "msg-1"
    assert len(_recordings(world)) == 1
