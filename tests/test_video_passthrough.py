"""
Test suite for the VIDEO_PASSTHROUGH_ASR feature.

Tests configuration and the interaction with VIDEO_RETENTION across the entry
points (processing pipeline, upload decision, incognito). The transcription
task and the incognito transcription run on a small video made with ffmpeg
(tests/video_pipeline_support.py); the documentation checks and one check of
the incognito path read the files.

Run with: python tests/test_video_passthrough.py
"""

import os
import sys
import unittest
from pathlib import Path

import pytest

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(TEST_DIR)
sys.path.insert(0, PROJECT_ROOT)

from tests.video_pipeline_support import (  # noqa: E402
    make_audio, make_video, needs_ffmpeg, run_incognito_video, run_video_transcription)


def read_file(rel_path):
    with open(os.path.join(PROJECT_ROOT, rel_path), 'r') as f:
        return f.read()


# Cache file contents once — they don't change during the run
PROCESSING = read_file('src/tasks/processing.py')
ENV_EXAMPLE = read_file('config/env.transcription.example')


# The incognito transcription and everything after it in processing.py.
PROCESSING_INCOGNITO = PROCESSING[PROCESSING.index('def transcribe_incognito('):]


# ===========================================================================
# 1. Configuration
# ===========================================================================

class TestPassthroughConfig(unittest.TestCase):
    """VIDEO_PASSTHROUGH_ASR env var is defined and defaults to false."""

    def test_canonical_definition_in_the_owner(self):
        from src.utils import system_settings
        s = system_settings.setting('video_passthrough_asr')
        self.assertEqual((s.env, s.type, s.default), ('VIDEO_PASSTHROUGH_ASR', 'boolean', False))



# ===========================================================================
# 4. Incognito path
# ===========================================================================

class TestIncognitoPassthrough(unittest.TestCase):
    """The incognito transcription path; its runs on a video are below."""

    def test_incognito_does_not_reference_video_retention(self):
        """Incognito stores nothing, so it never reads VIDEO_RETENTION. Kept as
        a source check: no run can show that a setting is read nowhere."""
        self.assertNotIn('_self.VIDEO_RETENTION', PROCESSING_INCOGNITO)



def test_passthrough_keeps_a_video_upload_and_converts_an_audio_upload(ctx):
    """The upload decision (web upload, API and file monitor) keeps only a
    file with a video stream unconverted."""
    from unittest.mock import patch
    from src.services.recording_ingestion import decide_conversion
    audio = dict(codec_info={'audio_codec': 'aac', 'has_video': False}, has_video=False,
                 keep_audio_only_flag=False, join=None, original_filename='talk.m4a',
                 should_enforce_size_limit=True, enforce_upload_limits=True, effective_audio_only=True,
                 is_likely_video_by_ext=False, regular_limit_mb=10, original_file_size=1024)
    video = dict(audio, codec_info={'audio_codec': 'aac', 'has_video': True}, has_video=True,
                 original_filename='talk.mp4', is_likely_video_by_ext=True)
    with patch('src.services.recording_ingestion.VIDEO_PASSTHROUGH_ASR', True), \
            patch('src.services.recording_ingestion.VIDEO_RETENTION', False), \
            patch('src.services.recording_ingestion.CONVERT_WORKERS', 0), \
            patch('src.api.recordings.chunking_service', None):
        for_audio = decide_conversion(**audio)
        for_video = decide_conversion(**video)
    assert (for_audio.keep_video_for_this_upload, for_audio.convert_in_request) == (False, True)
    assert (for_video.keep_video_for_this_upload, for_video.convert_in_request) == (True, False)


@needs_ffmpeg
def test_a_saved_passthrough_setting_applies_to_the_next_transcription(tmp_path):
    """The setting is read at each transcription: once saved, the original
    video goes to the service without extraction or conversion."""
    from src.app import app, db
    from src.models import SystemSetting
    from src.utils import system_settings
    from unittest.mock import patch
    video = make_video(tmp_path / 'talk.webm')
    with patch.dict(os.environ):
        os.environ.pop('VIDEO_PASSTHROUGH_ASR', None)
        with app.app_context():
            assert system_settings.get('video_passthrough_asr') is False
            SystemSetting.set_setting('video_passthrough_asr', 'true', setting_type='boolean')
        try:
            run = run_video_transcription(video, retention=False, passthrough=None)
        finally:
            with app.app_context():
                SystemSetting.query.filter_by(key='video_passthrough_asr').delete()
                db.session.commit()
    assert (run.extracted, run.converted) == ([], [])
    assert run.sent_filename == 'talk.webm'
    assert os.path.exists(video)


@needs_ffmpeg
def test_passthrough_with_retention_sends_the_video_and_keeps_it_as_the_stored_media(tmp_path):
    """Passthrough is decided before retention: nothing is extracted, and the
    video stays the stored media under its locator, with its video type."""
    video = make_video(tmp_path / 'talk.webm')
    run = run_video_transcription(video, retention=True, passthrough=True)
    assert (run.extracted, run.converted, run.sent_paths) == ([], [], [video])
    assert (run.audio_path, run.mime_type) == ('local://recordings/original-video', 'video/webm')
    assert (run.stored, run.deleted) == ([], [])
    assert os.path.exists(video)


@needs_ffmpeg
def test_incognito_passthrough_sends_the_original_video(tmp_path):
    """With passthrough on, an incognito video is neither extracted nor
    converted: the service receives the uploaded file."""
    video = make_video(tmp_path / 'talk.webm')
    run = run_incognito_video(video, passthrough=True)
    assert (run.extracted, run.converted) == ([], [])
    assert (run.sent_path, run.sent_filename) == (video, 'incognito.webm')


@needs_ffmpeg
def test_incognito_without_passthrough_sends_the_converted_extracted_audio(tmp_path):
    """Without passthrough, the audio is extracted, goes through the
    conversion step and is the file the service receives."""
    video = make_video(tmp_path / 'talk.webm')
    run = run_incognito_video(video, passthrough=False)
    assert len(run.extracted) == 1 and run.extracted[0] != video
    assert run.converted == run.extracted
    assert (run.sent_path, run.sent_filename) == (run.extracted[0], os.path.basename(run.extracted[0]))
    assert os.path.exists(video)  # the route owns the upload and removes it


# A 30 second video under a connector limit of 20 seconds needs two chunks (a
# chunk under 10 seconds is dropped, so the video cannot be shorter).
LONG_VIDEO_SECONDS, CHUNK_LIMIT_SECONDS = 30, 20
both_paths = pytest.mark.parametrize('run_video', [run_video_transcription, run_incognito_video],
                                     ids=['task', 'incognito'])


@needs_ffmpeg
@both_paths
def test_a_video_over_the_connector_limit_is_sent_as_chunks_of_its_audio(tmp_path, run_video):
    """Without passthrough a video is chunked like an audio file: the
    service receives the chunks of the extracted audio, never the video."""
    video = make_video(tmp_path / 'talk.webm', seconds=LONG_VIDEO_SECONDS)
    run = run_video(video, passthrough=False, max_chunk_seconds=CHUNK_LIMIT_SECONDS)
    assert len(run.extracted) == 1
    audio = os.path.splitext(os.path.basename(run.extracted[0]))[0]
    assert [os.path.basename(path) for path in run.sent_paths] == \
        [f'{audio}_chunk_000.mp3', f'{audio}_chunk_001.mp3']
    assert run.sent_mime == 'audio/mpeg'


@needs_ffmpeg
@both_paths
def test_passthrough_sends_a_video_over_the_connector_limit_whole(tmp_path, run_video):
    """With passthrough the service does its own chunking: it receives the
    original video in one request."""
    video = make_video(tmp_path / 'talk.webm', seconds=LONG_VIDEO_SECONDS)
    run = run_video(video, passthrough=True, max_chunk_seconds=CHUNK_LIMIT_SECONDS)
    assert run.sent_paths == [video]


@needs_ffmpeg
@both_paths
def test_passthrough_leaves_an_audio_file_to_the_conversion_step(tmp_path, run_video):
    """Passthrough applies to a video only: an audio file still goes through
    the conversion step."""
    audio = make_audio(tmp_path / 'talk.mp3')
    run = run_video(audio, passthrough=True)
    assert (run.extracted, run.converted, run.sent_paths) == ([], [audio], [audio])


# ===========================================================================
# 8. Documentation
# ===========================================================================

class TestDocumentation(unittest.TestCase):
    """VIDEO_PASSTHROUGH_ASR is documented in all relevant places."""

    DOC_FILES = [
        'config/env.transcription.example',
        'docs/admin-guide/system-settings.md',
        'docs/features.md',
        'docs/getting-started/installation.md',
    ]

    def test_documented_in_all_relevant_files(self):
        for rel_path in self.DOC_FILES:
            content = read_file(rel_path)
            with self.subTest(file=rel_path):
                self.assertIn('VIDEO_PASSTHROUGH_ASR', content,
                              f"VIDEO_PASSTHROUGH_ASR missing from {rel_path}")

    def test_env_example_commented_out_by_default(self):
        """The env example has the option commented out (opt-in)."""
        self.assertIn('# VIDEO_PASSTHROUGH_ASR=false', ENV_EXAMPLE)


if __name__ == '__main__':
    unittest.main(verbosity=2)
