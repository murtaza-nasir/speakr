"""
Test suite for the VIDEO_RETENTION feature.

Tests configuration, template correctness and the transcription task for video
retention. The transcription tests run the task on a small video made with
ffmpeg (tests/video_pipeline_support.py).

Run with: python tests/test_video_retention.py
"""

import os
import sys
import json
import unittest
from unittest.mock import patch, MagicMock
from pathlib import Path

import pytest

# Find project root
TEST_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(TEST_DIR)
sys.path.insert(0, PROJECT_ROOT)

from tests.video_pipeline_support import make_video, needs_ffmpeg, run_video_transcription  # noqa: E402


class TestVideoRetentionConfig(unittest.TestCase):
    """VIDEO_RETENTION as its readers see it."""

    def test_retention_is_off_by_default(self):
        """Without a saved setting or an environment value, retention is off
        for the transcription task, the upload path and the browser
        configuration (the exposed values of GET /api/config)."""
        from src.app import app
        from src.services import recording_ingestion
        from src.tasks import processing
        from src.utils import system_settings
        with patch.dict(os.environ), app.app_context():
            os.environ.pop('VIDEO_RETENTION', None)
            self.assertEqual(system_settings.source('video_retention'), 'default')
            self.assertIs(processing.VIDEO_RETENTION, False)
            self.assertIs(recording_ingestion.VIDEO_RETENTION, False)
            self.assertIs(system_settings.exposed_values()['video_retention'], False)


class TestFileMonitorVideoRetention(unittest.TestCase):
    """The file monitor delegates video retention to the shared ingestion path."""

    def test_no_double_extraction(self):
        """The monitor never calls convert_if_needed, so it cannot extract
        video audio twice; the shared path owns the single decision."""
        with open(os.path.join(PROJECT_ROOT, 'src/file_monitor.py'), 'r') as f:
            self.assertNotIn('convert_if_needed', f.read())


class TestFrontendTemplates(unittest.TestCase):
    """Test that frontend templates correctly switch between video and audio."""

    TEMPLATE_FILES = [
        # The recording-detail desktop audio player now lives in
        # desktop-bottom-player.html (persistent bottom bar), pulled
        # out of desktop-right-panel.html during the UX redesign so it
        # spans the full content width below the columns.
        'templates/components/detail/desktop-bottom-player.html',
        'templates/components/detail/audio-player.html',
        'templates/modals/speaker-modal.html',
        'templates/share.html',
    ]

    def _read_template(self, rel_path):
        with open(os.path.join(PROJECT_ROOT, rel_path), 'r') as f:
            return f.read()

    def test_all_templates_use_dynamic_component(self):
        """All player templates use <component :is> for video/audio switching."""
        for tmpl in self.TEMPLATE_FILES:
            content = self._read_template(tmpl)
            self.assertIn("<component :is=", content, f"Missing dynamic component in {tmpl}")
            self.assertIn("isVideoRecording(", content, f"Missing video/ check in {tmpl}")
            self.assertIn("</component>", content, f"Missing </component> in {tmpl}")

    def test_the_video_rule_has_one_owner(self):
        """The templates ask isVideoRecording (static/js/modules/utils/recording-rules.js)."""
        rules = self._read_template('static/js/modules/utils/recording-rules.js')
        self.assertIn("export const isVideoRecording", rules)
        self.assertIn("startsWith('video/')", rules)
        share_app = self._read_template('static/js/share-page.js')
        self.assertRegex(share_app, r"return \{[^}]*\bisVideoRecording\b")

    def test_no_bare_audio_elements_in_main_players(self):
        """Main player templates should not have bare <audio elements (replaced by component)."""
        for tmpl in self.TEMPLATE_FILES:
            content = self._read_template(tmpl)
            # Count <audio and <component :is occurrences
            audio_count = content.count('<audio ')
            component_count = content.count('<component :is=')

            # Each template should have component :is but no bare <audio for the main player
            self.assertGreater(component_count, 0, f"No <component :is> in {tmpl}")
            # Desktop bottom player and the mobile audio-player both
            # should have 0 bare audio tags (the dynamic component
            # carries video/audio switching).
            if 'desktop-bottom-player' in tmpl or 'audio-player' in tmpl:
                self.assertEqual(audio_count, 0, f"Unexpected bare <audio> in {tmpl}")

    def test_video_element_gets_visible_styling(self):
        """When mime_type is video/, the element should be visible (not hidden).

        desktop-bottom-player.html is a single-row controls bar with no
        room for inline video; video playback there is fullscreen-only,
        so the inline-styling assertion doesn't apply to it.
        """
        for tmpl in self.TEMPLATE_FILES:
            content = self._read_template(tmpl)
            # Should always have a hidden fallback for the audio case
            self.assertIn("'hidden'", content, f"Missing hidden fallback for audio in {tmpl}")
            # Inline video styling only applies to templates that render
            # video inline (not the bottom-bar player).
            if 'desktop-bottom-player' not in tmpl:
                self.assertIn("'w-full rounded-lg", content, f"Missing video styling in {tmpl}")

    def test_the_phone_video_height_is_capped(self):
        """A portrait video at its natural height filled the phone screen."""
        content = self._read_template('templates/components/detail/audio-player.html')
        self.assertIn("'w-full rounded-lg mb-2 cursor-pointer mobile-player-video'", content)
        css = self._read_template('static/css/styles.css')
        rule = css[css.index('.mobile-player-video {'):]
        rule = rule[:rule.index('}')]
        self.assertIn('max-height: max(40vh, 75vw);', rule)
        self.assertIn('object-fit: contain;', rule)

    def test_template_div_balance(self):
        """Verify player-specific templates have balanced div tags."""
        # Only check templates we fully control (not share.html which has pre-existing imbalance)
        balanced_templates = [
            'templates/components/detail/desktop-right-panel.html',
            'templates/components/detail/desktop-bottom-player.html',
            'templates/components/detail/audio-player.html',
            'templates/modals/speaker-modal.html',
        ]
        for tmpl in balanced_templates:
            content = self._read_template(tmpl)
            opens = content.count('<div')
            closes = content.count('</div>')
            self.assertEqual(opens, closes, f"Unbalanced divs in {tmpl}: {opens} opens, {closes} closes")


class TestLocalization(unittest.TestCase):
    """Test that video retention localization keys exist in all locale files."""

    LOCALE_DIR = os.path.join(PROJECT_ROOT, 'static', 'locales')

    def test_video_retained_key_in_all_locales(self):
        """upload.videoRetained key exists in all locale files."""
        locale_files = [f for f in os.listdir(self.LOCALE_DIR) if f.endswith('.json')]
        self.assertGreater(len(locale_files), 0, "No locale files found")

        for locale_file in locale_files:
            filepath = os.path.join(self.LOCALE_DIR, locale_file)
            with open(filepath, 'r', encoding='utf-8') as f:
                data = json.load(f)

            self.assertIn('upload', data, f"No 'upload' section in {locale_file}")
            self.assertIn('videoRetained', data['upload'],
                         f"Missing 'videoRetained' key in upload section of {locale_file}")
            self.assertIsInstance(data['upload']['videoRetained'], str,
                               f"'videoRetained' should be a string in {locale_file}")
            self.assertGreater(len(data['upload']['videoRetained']), 0,
                             f"'videoRetained' is empty in {locale_file}")



class TestVideoMimeHelper(unittest.TestCase):
    """Behavioural tests for the shared video_mime_for_path helper.

    Pins the actual bug: a .webm with video must resolve to video/webm even
    though src/app.py registers .webm as audio/webm for in-app audio
    recordings (which makes mimetypes.guess_type return audio/webm).
    """

    @classmethod
    def setUpClass(cls):
        # Import app first so its mimetypes.add_type('audio/webm', '.webm')
        # registration is in effect — the exact condition that caused the bug.
        import src.app  # noqa: F401
        from src.utils.mime import video_mime_for_path
        cls.video_mime_for_path = staticmethod(video_mime_for_path)

    def test_webm_with_video_resolves_to_video_webm(self):
        # This is the regression: guess_type would say audio/webm here.
        import mimetypes
        self.assertEqual(mimetypes.guess_type('x.webm')[0], 'audio/webm')
        self.assertEqual(self.video_mime_for_path('/data/uploads/x.webm'), 'video/webm')

    def test_mp4_resolves_to_video_mp4(self):
        self.assertEqual(self.video_mime_for_path('/data/uploads/clip.mp4'), 'video/mp4')

    def test_known_video_containers(self):
        cases = {
            '/a/b.mkv': 'video/x-matroska',
            '/a/b.mov': 'video/quicktime',
            '/a/b.m4v': 'video/x-m4v',
            '/a/b.ts': 'video/mp2t',
        }
        for path, expected in cases.items():
            self.assertEqual(self.video_mime_for_path(path), expected, path)

    def test_unknown_extension_defaults_to_video_mp4(self):
        self.assertEqual(self.video_mime_for_path('/a/b.weirdext'), 'video/mp4')


class TestProbeDrivenMime(unittest.TestCase):
    """The probe-driven mapper: ffprobe format_name + has_video -> MIME.

    This is the real architectural fix — derive the MIME from the file's
    actual container/streams instead of guessing from the extension.
    """

    @classmethod
    def setUpClass(cls):
        from src.utils.mime import _mime_from_format
        cls.f = staticmethod(_mime_from_format)

    def test_webm_container_audio_vs_video(self):
        # Same container, decided by has_video — the exact bug case.
        self.assertEqual(self.f('matroska,webm', True, '/x.webm'), 'video/webm')
        self.assertEqual(self.f('matroska,webm', False, '/x.webm'), 'audio/webm')

    def test_matroska_vs_webm_by_extension(self):
        self.assertEqual(self.f('matroska,webm', True, '/x.mkv'), 'video/x-matroska')

    def test_mp4_family(self):
        self.assertEqual(self.f('mov,mp4,m4a,3gp,3g2,mj2', True, '/x.mp4'), 'video/mp4')
        self.assertEqual(self.f('mov,mp4,m4a,3gp,3g2,mj2', False, '/x.m4a'), 'audio/mp4')

    def test_audio_only_containers(self):
        self.assertEqual(self.f('mp3', False, '/x.mp3'), 'audio/mpeg')
        self.assertEqual(self.f('flac', False, '/x.flac'), 'audio/flac')
        self.assertEqual(self.f('wav', False, '/x.wav'), 'audio/wav')
        self.assertEqual(self.f('ogg', False, '/x.ogg'), 'audio/ogg')

    def test_video_only_containers(self):
        self.assertEqual(self.f('avi', True, '/x.avi'), 'video/x-msvideo')
        self.assertEqual(self.f('flv', True, '/x.flv'), 'video/x-flv')
        self.assertEqual(self.f('mpegts', True, '/x.ts'), 'video/mp2t')

    def test_asf_audio_vs_video(self):
        self.assertEqual(self.f('asf', True, '/x.wmv'), 'video/x-ms-wmv')
        self.assertEqual(self.f('asf', False, '/x.wma'), 'audio/x-ms-wma')

    def test_unknown_container_returns_none(self):
        self.assertIsNone(self.f('some_weird_format', False, '/x.bin'))


# ---------------------------------------------------------------------------
# The transcription task on a real video
# ---------------------------------------------------------------------------

ORIGINAL = 'local://recordings/original-video'


@pytest.fixture
def video(tmp_path):
    return make_video(tmp_path / 'talk.webm')


@needs_ffmpeg
def test_a_retained_video_stays_the_stored_media(video):
    """Only a temporary audio copy is extracted; the video file and its
    storage locator are kept."""
    run = run_video_transcription(video, retention=True)
    assert run.extract_kwargs == [{'cleanup_original': False}]
    assert os.path.exists(video)
    assert run.audio_path == ORIGINAL
    assert (run.stored, run.deleted) == ([], [])


@needs_ffmpeg
def test_a_retained_video_is_stored_with_its_video_type(video):
    """The type comes from the container, so a WebM video is not taken for
    audio/webm, which hid the video player."""
    run = run_video_transcription(video, retention=True)
    assert run.mime_type == 'video/webm'


@needs_ffmpeg
def test_the_service_receives_the_converted_extracted_audio(video):
    run = run_video_transcription(video, retention=True)
    assert run.converted == run.extracted
    assert (run.sent_filename, run.sent_mime) == ('talk_audio.mp3', 'audio/mpeg')


@needs_ffmpeg
@pytest.mark.parametrize('retention,keep_audio_only', [(False, False), (True, True)])
def test_without_retention_the_extracted_audio_replaces_the_video(video, retention, keep_audio_only):
    """With retention off, or with keep_audio_only set on the recording, the
    extracted audio is stored and the video is deleted."""
    run = run_video_transcription(video, retention=retention, keep_audio_only=keep_audio_only)
    assert run.extract_kwargs == [{}]
    assert not os.path.exists(video)
    assert run.stored == [run.audio_path.removeprefix('local://')]
    assert run.audio_path.endswith('/talk_audio.mp3')
    assert run.mime_type == 'audio/mpeg'
    assert run.deleted == [ORIGINAL]


@needs_ffmpeg
@pytest.mark.parametrize('retention', [True, False])
def test_the_extracted_audio_is_removed_after_transcription(video, retention):
    run = run_video_transcription(video, retention=retention)
    assert len(run.extracted) == 1
    assert not os.path.exists(run.extracted[0])


@needs_ffmpeg
def test_the_duration_is_read_from_the_stored_video_first(video, tmp_path):
    """The extracted audio reports 3 s and the video 7 s: the stored length is
    the video's."""
    extracted = str(tmp_path / 'talk_audio.mp3')
    run = run_video_transcription(video, retention=True, durations={video: 7.0, extracted: 3.0})
    assert run.duration == 7.0


@needs_ffmpeg
def test_the_duration_is_repaired_from_the_extracted_audio_before_it_is_removed(video, tmp_path):
    """The first probe of the extracted audio gives nothing. The repair after
    the transcription reads the file again, while it still exists (#580)."""
    extracted = str(tmp_path / 'talk_audio.mp3')
    run = run_video_transcription(video, retention=False, durations={extracted: [None, 3.0]})
    assert run.duration == 3.0
    assert not os.path.exists(extracted)


if __name__ == '__main__':
    unittest.main(verbosity=2)
