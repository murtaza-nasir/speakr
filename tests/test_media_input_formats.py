"""ffmpeg and ffprobe read a file's own media, never files that it names.

A playlist or concat script is a list of other files, and ffmpeg opens each
of them. An uploaded playlist that named the stored audio of another user was
accepted, and a merge copied that audio into a recording of the uploader.
"""

import ast
import json
import os
import subprocess
from pathlib import Path

import pytest

from src.app import app, db
from src.models import Recording
from src.utils.media_input import CONCAT_LIST_INPUT, MEDIA_INPUT, SELF_CONTAINED_FORMATS
from tests.ingestion_char_support import knobs, world  # noqa: F401

ROOT = Path(__file__).resolve().parent.parent
READS_OTHER_FILES = {'concat', 'concatf', 'dash', 'hls', 'image2', 'imf', 'rtp', 'rtsp', 'sap', 'sdp',
                     'webm_dash_manifest', 'avisynth', 'vapoursynth', 'vobsub', 'lavfi'}


def _run(*args):
    return subprocess.run(["ffmpeg", "-y", "-v", "error", *args], capture_output=True, timeout=60)


def _tone(path, *options, seconds=4):
    return _run("-f", "lavfi", "-i", f"sine=frequency=880:duration={seconds}", *options, str(path)).returncode == 0


def _lists(victim, folder):
    """Every kind of list, by file name, that names the file victim."""
    near = Path(folder) / "near.mp3"
    near.write_bytes(Path(victim).read_bytes())
    return {
        "a.m3u8": f"#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:4,\n{victim}\n#EXT-X-ENDLIST\n",
        "a.ffconcat": "ffconcat version 1.0\nfile near.mp3\n",
        "a.mp3": "ffconcat version 1.0\nfile near.mp3\n",
        "a.mpd": ('<?xml version="1.0"?><MPD xmlns="urn:mpeg:dash:schema:mpd:2011" type="static" '
                  'mediaPresentationDuration="PT4S" profiles="urn:mpeg:dash:profile:isoff-main:2011"><Period>'
                  '<AdaptationSet mimeType="audio/mpeg"><Representation id="0" bandwidth="64000">'
                  f'<BaseURL>{victim}</BaseURL></Representation></AdaptationSet></Period></MPD>'),
        "a.sdp": "v=0\no=- 0 0 IN IP4 127.0.0.1\ns=x\nc=IN IP4 127.0.0.1\nt=0 0\nm=audio 5004 RTP/AVP 0\n",
    }


@pytest.fixture
def victim_file(tmp_path):
    path = tmp_path / "victim.mp3"
    assert _tone(path)
    return path


def test_no_listed_format_reads_other_files():
    assert not READS_OTHER_FILES & set(SELF_CONTAINED_FORMATS)
    assert "hls" not in CONCAT_LIST_INPUT[-1].split(",")


@pytest.mark.parametrize("name", ["a.m3u8", "a.ffconcat", "a.mp3", "a.mpd", "a.sdp"])
def test_a_list_of_other_files_is_refused(tmp_path, victim_file, name):
    from src.utils.ffprobe import FFProbeError, probe
    folder = tmp_path / "in"
    folder.mkdir()
    path = folder / name
    path.write_text(_lists(victim_file, folder)[name])
    with pytest.raises(FFProbeError):
        probe(str(path))
    out = tmp_path / "out.mp3"
    assert _run(*MEDIA_INPUT, "-i", str(path), str(out)).returncode != 0
    assert not out.exists() or out.stat().st_size == 0


@pytest.mark.parametrize("name", ["a.m3u8", "a.ffconcat"])
def test_the_refusal_comes_from_the_list_of_formats(tmp_path, victim_file, name):
    """Without MEDIA_INPUT the same files are followed, so the test above
    does not pass for another reason."""
    path = tmp_path / name
    path.write_text(_lists(victim_file, tmp_path)[name])
    out = tmp_path / "out.mp3"
    assert _run("-i", str(path), str(out)).returncode == 0 and out.stat().st_size > 1000


@pytest.mark.parametrize("ext", ["mp3", "wav", "flac", "ogg", "opus", "m4a", "aac", "webm", "mka", "mp4", "mov", "3gp",
                                 "wma", "avi", "ts", "aiff", "caf", "au", "w64", "wv", "tta", "ac3"])
def test_ordinary_files_are_still_read(tmp_path, ext):
    from src.utils.ffprobe import get_codec_info
    path = tmp_path / f"a.{ext}"
    options = {"webm": ("-c:a", "libopus"), "3gp": ("-c:a", "aac")}.get(ext, ())
    assert _tone(path, *options), ext
    assert get_codec_info(str(path))["audio_codec"]
    assert _run(*MEDIA_INPUT, "-i", str(path), str(tmp_path / "out.wav")).returncode == 0


def _stored(user_id, source, name):
    from src.services.storage import get_storage_service
    storage = get_storage_service()
    rec = Recording(user_id=user_id, title=name, status="COMPLETED", transcription=json.dumps(
        [{"speaker": "A", "sentence": "x", "start_time": float(i), "end_time": i + 1.0} for i in range(4)]))
    db.session.add(rec)
    db.session.commit()
    rec.audio_path = storage.upload_local_file(str(source), storage.build_recording_key(name, rec.id)).locator
    db.session.commit()
    return rec, storage.resolve_local_filesystem_path(rec.audio_path)


@pytest.mark.parametrize("workers", [0, 2])
def test_an_uploaded_playlist_is_refused(world, tmp_path, victim_file, workers):  # noqa: F811
    _, path = _stored(world.stranger().id, victim_file, "meeting.mp3")
    playlist = f"#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:4,\n{path}\n#EXT-X-ENDLIST\n"
    for name in ("note.m3u8", "note.mp3", "note.mp4"):
        with knobs(convert_workers=workers):
            answer = world.post_upload(playlist.encode(), name)
        assert answer.status_code == 400 and answer.get_json()["code"] == "audio_decode_failed", name
    assert Recording.query.filter_by(user_id=world.uid).count() == 0


def test_a_playlist_stored_before_the_fix_is_not_followed(world, tmp_path, victim_file):  # noqa: F811
    from src.services import recording_trim, waveform_peaks
    from src.services.recording_merge import _concat_audio
    from src.utils.ffmpeg_utils import FFmpegError
    _, path = _stored(world.stranger().id, victim_file, "meeting.mp3")
    playlist = tmp_path / "old.m3u8"
    playlist.write_text(f"#EXTM3U\n#EXT-X-TARGETDURATION:10\n#EXTINF:4,\n{path}\n#EXT-X-ENDLIST\n")
    rec, stored = _stored(world.uid, playlist, "old.m3u8")
    merged = tmp_path / "merged.m4a"
    with pytest.raises(FFmpegError):
        _concat_audio([stored, stored], str(merged))
    assert not merged.exists() or merged.stat().st_size == 0
    with pytest.raises((FFmpegError, recording_trim.TrimError)):
        recording_trim.run_trim_job(rec, {"start": 1, "end": 3, "source_audio_path": rec.audio_path})
    with pytest.raises(waveform_peaks.PeaksError):
        waveform_peaks.compute_peaks(stored)


def test_browser_recording_chunks_cannot_name_other_files(tmp_path, victim_file):
    """The recorder's parts are joined with a concat list written by Speakr."""
    from src.services.recording_stitch import StitchError, _assemble_session_audio
    part = tmp_path / "part.webm"
    assert _tone(part, "-c:a", "libopus", seconds=1)
    with app.app_context():
        good = tmp_path / "good.webm"
        _assemble_session_audio([str(part), str(part)], str(good), "audio/webm")
        assert good.stat().st_size > part.stat().st_size
        bad = tmp_path / "bad.part"
        bad.write_text(_lists(victim_file, tmp_path)["a.m3u8"])
        with pytest.raises(StitchError):
            _assemble_session_audio([str(bad), str(part)], str(tmp_path / "x.webm"), "audio/webm")
        single = tmp_path / "single.webm"
        _assemble_session_audio([str(bad)], str(single), "audio/webm")
        assert single.read_bytes() == bad.read_bytes()  # kept as it was sent, not followed


def _guarded(node):
    return isinstance(node, ast.Starred) and isinstance(node.value, ast.Name) \
        and node.value.id in ("MEDIA_INPUT", "CONCAT_LIST_INPUT")


def test_every_command_in_the_source_names_the_formats():
    probe_words = {"ffprobe", "-show_format", "-show_entries", "-show_streams"}
    missing, seen = [], 0
    for path in sorted((ROOT / "src").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, (ast.List, ast.Tuple)):
                continue
            words = [e.value if isinstance(e, ast.Constant) else None for e in node.elts]
            reads = "-i" in words or probe_words & set(words)
            if not reads:
                continue
            seen += 1
            if not any(_guarded(e) for e in node.elts):
                missing.append(f"{path.relative_to(ROOT)}:{node.lineno}")
    assert seen >= 24
    assert missing == []
    users = {str(p.relative_to(ROOT)) for p in (ROOT / "src").rglob("*.py") if "CONCAT_LIST_INPUT" in p.read_text(encoding="utf-8")}
    assert users == {"src/utils/media_input.py", "src/services/recording_stitch.py"}
