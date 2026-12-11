"""
Test suite for the VIDEO_PASSTHROUGH_ASR feature.

Tests configuration, code path correctness, and interaction with VIDEO_RETENTION
across all entry points (processing pipeline, upload handler, file monitor, incognito).
Most checks read the source; the upload decision and the hot-applied setting
are tested by running them.

Run with: python tests/test_video_passthrough.py
"""

import os
import re
import sys
import unittest
from pathlib import Path

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
PROJECT_ROOT = os.path.dirname(TEST_DIR)
sys.path.insert(0, PROJECT_ROOT)

from tests.video_pipeline_support import make_video, needs_ffmpeg, run_video_transcription  # noqa: E402


def read_file(rel_path):
    with open(os.path.join(PROJECT_ROOT, rel_path), 'r') as f:
        return f.read()


# Cache file contents once — they don't change during the run
PROCESSING = read_file('src/tasks/processing.py')
APP_CONFIG = read_file('src/config/app_config.py')
ENV_EXAMPLE = read_file('config/env.transcription.example')


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def get_function_body(source, func_name):
    """Extract the body of a top-level function from source code."""
    pattern = rf'^def {func_name}\('
    lines = source.split('\n')
    start = None
    for i, line in enumerate(lines):
        if re.match(pattern, line):
            start = i
            break
    if start is None:
        return ''
    # Collect until next top-level def or class or EOF
    body_lines = [lines[start]]
    for line in lines[start + 1:]:
        if line and not line[0].isspace() and (line.startswith('def ') or line.startswith('class ')):
            break
        body_lines.append(line)
    return '\n'.join(body_lines)


def split_at_incognito(source):
    """Split processing.py into main and incognito sections."""
    marker = 'def transcribe_incognito('
    idx = source.find(marker)
    if idx == -1:
        return source, ''
    return source[:idx], source[idx:]


PROCESSING_MAIN, PROCESSING_INCOGNITO = split_at_incognito(PROCESSING)


# ===========================================================================
# 1. Configuration
# ===========================================================================

class TestPassthroughConfig(unittest.TestCase):
    """VIDEO_PASSTHROUGH_ASR env var is defined and defaults to false."""

    FILES_THAT_NEED_IT = [
        ('src/config/app_config.py', APP_CONFIG),
        ('src/tasks/processing.py', PROCESSING),
        ('src/services/recording_ingestion.py', read_file('src/services/recording_ingestion.py')),
    ]

    def test_defined_in_all_files(self):
        for rel_path, content in self.FILES_THAT_NEED_IT:
            with self.subTest(file=rel_path):
                self.assertIn('VIDEO_PASSTHROUGH_ASR', content,
                              f"VIDEO_PASSTHROUGH_ASR missing from {rel_path}")

    def test_canonical_definition_in_the_owner(self):
        from src.utils import system_settings
        s = system_settings.setting('video_passthrough_asr')
        self.assertEqual((s.env, s.type, s.default), ('VIDEO_PASSTHROUGH_ASR', 'boolean', False))



# ===========================================================================
# 2. Processing pipeline — main transcription path
# ===========================================================================

class TestProcessingMainPath(unittest.TestCase):
    """Test transcribe_with_connector() video passthrough code paths."""

    def test_passthrough_branch_exists_before_retention(self):
        """VIDEO_PASSTHROUGH_ASR is checked before VIDEO_RETENTION in the is_video block."""
        # Inside the `if is_video:` block, passthrough should be the first check
        video_block_start = PROCESSING_MAIN.find('if is_video:')
        self.assertNotEqual(video_block_start, -1)

        after_video = PROCESSING_MAIN[video_block_start:]
        passthrough_pos = after_video.find('if _self.VIDEO_PASSTHROUGH_ASR:')
        retention_pos = after_video.find('elif effective_video_retention:')

        self.assertNotEqual(passthrough_pos, -1, "Missing VIDEO_PASSTHROUGH_ASR check in is_video block")
        self.assertNotEqual(retention_pos, -1, "Missing elif effective_video_retention check")
        self.assertLess(passthrough_pos, retention_pos,
                        "VIDEO_PASSTHROUGH_ASR should be checked before VIDEO_RETENTION")

    def test_passthrough_does_not_call_extract_audio(self):
        """The passthrough branch must not call extract_audio_from_video."""
        video_block = PROCESSING_MAIN[PROCESSING_MAIN.find('if is_video:'):]
        # Find the passthrough branch (from `if _self.VIDEO_PASSTHROUGH_ASR:` to `elif VIDEO_RETENTION:`)
        pt_start = video_block.find('if _self.VIDEO_PASSTHROUGH_ASR:')
        pt_end = video_block.find('elif effective_video_retention:')
        passthrough_block = video_block[pt_start:pt_end]
        self.assertNotIn('extract_audio_from_video', passthrough_block,
                          "Passthrough branch should NOT extract audio")

    def test_passthrough_keeps_original_filepath(self):
        """Passthrough sets actual_filepath = filepath (the original video)."""
        video_block = PROCESSING_MAIN[PROCESSING_MAIN.find('if is_video:'):]
        pt_start = video_block.find('if _self.VIDEO_PASSTHROUGH_ASR:')
        pt_end = video_block.find('elif effective_video_retention:')
        passthrough_block = video_block[pt_start:pt_end]
        self.assertIn('actual_filepath = filepath', passthrough_block)

    def test_passthrough_with_retention_preserves_locator(self):
        """When both passthrough and retention are on, persistent media locator is preserved."""
        video_block = PROCESSING_MAIN[PROCESSING_MAIN.find('if is_video:'):]
        pt_start = video_block.find('if _self.VIDEO_PASSTHROUGH_ASR:')
        pt_end = video_block.find('elif effective_video_retention:')
        passthrough_block = video_block[pt_start:pt_end]
        self.assertIn('if effective_video_retention:', passthrough_block,
                       "Passthrough branch should conditionally handle retention")
        # Storage model: the persistent locator set at upload time is preserved,
        # so the passthrough branch must NOT overwrite recording.audio_path.
        self.assertNotIn('recording.audio_path = filepath', passthrough_block)
        # mime_type is derived from the actual container via the shared
        # probe-driven resolver (corrects audio/webm-style mislabels).
        self.assertIn('recording.mime_type = resolve_media_mime(filepath, has_video=True)', passthrough_block)

    def test_video_passthrough_active_flag_set(self):
        """video_passthrough_active flag is computed from is_video and VIDEO_PASSTHROUGH_ASR."""
        self.assertIn('video_passthrough_active = is_video and _self.VIDEO_PASSTHROUGH_ASR',
                       PROCESSING_MAIN)

    def test_conversion_skipped_when_passthrough(self):
        """convert_if_needed is inside an else block gated by video_passthrough_active."""
        self.assertIn('if video_passthrough_active:', PROCESSING_MAIN)
        # The conversion call should be in the else branch
        flag_pos = PROCESSING_MAIN.find('video_passthrough_active = is_video and _self.VIDEO_PASSTHROUGH_ASR')
        after_flag = PROCESSING_MAIN[flag_pos:]
        passthrough_if = after_flag.find('if video_passthrough_active:')
        else_pos = after_flag.find('else:', passthrough_if)
        convert_pos = after_flag.find('convert_if_needed(', else_pos)
        self.assertGreater(convert_pos, else_pos,
                           "convert_if_needed should be in else branch after passthrough check")

    def test_chunking_skipped_when_passthrough(self):
        """Chunking evaluates to False when video_passthrough_active."""
        # Find the chunking decision area after the flag
        flag_pos = PROCESSING_MAIN.find('video_passthrough_active = is_video and _self.VIDEO_PASSTHROUGH_ASR')
        after_flag = PROCESSING_MAIN[flag_pos:]
        self.assertIn('if video_passthrough_active:\n                should_chunk = False', after_flag)

    def test_conversion_still_runs_for_non_passthrough(self):
        """convert_if_needed still runs when passthrough is off or file is audio."""
        # The else branch of the passthrough check should contain convert_if_needed
        self.assertIn('conversion_result = convert_if_needed(', PROCESSING_MAIN)

    def test_chunking_still_evaluated_for_non_passthrough(self):
        """Chunking is still evaluated normally when passthrough is not active."""
        self.assertIn('chunking_service.needs_chunking(actual_filepath, False, connector_specs)',
                       PROCESSING_MAIN)


# ===========================================================================
# 3. Processing pipeline — VIDEO_RETENTION paths still intact
# ===========================================================================

class TestRetentionNotBroken(unittest.TestCase):
    """Existing VIDEO_RETENTION behavior must be preserved."""

    def test_retention_branch_still_extracts_audio(self):
        """elif VIDEO_RETENTION branch still calls extract_audio_from_video."""
        video_block = PROCESSING_MAIN[PROCESSING_MAIN.find('if is_video:'):]
        ret_start = video_block.find('elif effective_video_retention:')
        # Find next else: at the same indent level
        after_ret = video_block[ret_start:]
        else_pos = after_ret.find('\n                else:')
        retention_block = after_ret[:else_pos] if else_pos != -1 else after_ret[:500]
        self.assertIn('extract_audio_from_video(filepath, cleanup_original=False)',
                       retention_block)

    def test_default_branch_still_extracts_and_deletes(self):
        """The final else branch extracts audio with default cleanup (deletes video)."""
        video_block = PROCESSING_MAIN[PROCESSING_MAIN.find('if is_video:'):]
        # The last else in the is_video block
        self.assertIn('extract_audio_from_video(filepath)', video_block)

    def test_temp_audio_cleanup_still_present(self):
        """Temp audio extracted from a video container is still cleaned up
        after transcription. The condition was broadened to also cover the
        legacy non-retention extract branch (which previously leaked), so it
        no longer gates on effective_video_retention."""
        self.assertIn('is_video and audio_filepath and audio_filepath != filepath', PROCESSING_MAIN)
        self.assertIn('Cleaned up temp audio extracted from video', PROCESSING_MAIN)


# ===========================================================================
# 4. Incognito path
# ===========================================================================

class TestIncognitoPassthrough(unittest.TestCase):
    """Test passthrough in the incognito transcription path."""

    def test_passthrough_flag_set_in_incognito(self):
        """video_passthrough_active is computed in incognito path."""
        self.assertIn('video_passthrough_active = is_video and _self.VIDEO_PASSTHROUGH_ASR',
                       PROCESSING_INCOGNITO)

    def test_passthrough_skips_extraction_in_incognito(self):
        """When passthrough is on, incognito skips extract_audio_from_video."""
        # The passthrough branch logs and does NOT extract
        self.assertIn('[Incognito] Video passthrough: sending original video to ASR',
                       PROCESSING_INCOGNITO)

    def test_passthrough_skips_conversion_in_incognito(self):
        """When passthrough is on, incognito skips convert_if_needed."""
        self.assertIn('[Incognito] Video passthrough: skipping codec conversion',
                       PROCESSING_INCOGNITO)

    def test_passthrough_skips_chunking_in_incognito(self):
        """When passthrough is on, incognito chunking is False."""
        body = PROCESSING_INCOGNITO
        self.assertIn('if video_passthrough_active:\n            should_chunk = False', body)

    def test_incognito_does_not_reference_video_retention(self):
        """Incognito path should NOT reference VIDEO_RETENTION (no retention in incognito)."""
        self.assertNotIn('_self.VIDEO_RETENTION', PROCESSING_INCOGNITO)

    def test_incognito_still_extracts_without_passthrough(self):
        """Without passthrough, incognito still extracts audio from video.
        allow_debug_copy=False keeps the PRESERVE_TEMP_AUDIO debug copy out
        of the zero-retention incognito path."""
        self.assertIn('extract_audio_from_video(', PROCESSING_INCOGNITO)
        self.assertIn('filepath, cleanup_original=False, allow_debug_copy=False)',
                       PROCESSING_INCOGNITO)

    def test_incognito_still_converts_without_passthrough(self):
        """Without passthrough, incognito still runs convert_if_needed."""
        self.assertIn('convert_if_needed(', PROCESSING_INCOGNITO)


# ===========================================================================
# 7. Audio files unaffected by passthrough
# ===========================================================================

class TestAudioUnaffected(unittest.TestCase):
    """VIDEO_PASSTHROUGH_ASR must only affect video files, never audio."""

    def test_passthrough_flag_gated_on_is_video(self):
        """video_passthrough_active is always `is_video and VIDEO_PASSTHROUGH_ASR`."""
        # Main path
        self.assertIn('video_passthrough_active = is_video and _self.VIDEO_PASSTHROUGH_ASR',
                       PROCESSING_MAIN)
        # Incognito path
        self.assertIn('video_passthrough_active = is_video and _self.VIDEO_PASSTHROUGH_ASR',
                       PROCESSING_INCOGNITO)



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

    def test_docs_warn_about_asr_compatibility(self):
        """Docs warn that standard APIs will reject video input."""
        system_settings = read_file('docs/admin-guide/system-settings.md')
        installation = read_file('docs/getting-started/installation.md')
        self.assertIn('reject', system_settings.lower())
        self.assertIn('reject', installation.lower())


# ===========================================================================
# 9. Interaction matrix — structural verification
# ===========================================================================

class TestInteractionMatrix(unittest.TestCase):
    """
    Verify the 3-way branch structure in processing.py:
      if VIDEO_PASSTHROUGH_ASR → passthrough
      elif VIDEO_RETENTION      → retention
      else                      → default extraction
    """

    def test_three_way_branch_in_main_path(self):
        """Main path has if/elif/else for passthrough/retention/default."""
        video_block = PROCESSING_MAIN[PROCESSING_MAIN.find('if is_video:'):]
        # All three branches present in order
        pt_pos = video_block.find('if _self.VIDEO_PASSTHROUGH_ASR:')
        ret_pos = video_block.find('elif effective_video_retention:')
        else_pos = video_block.find('\n                else:', ret_pos)
        self.assertNotEqual(pt_pos, -1)
        self.assertNotEqual(ret_pos, -1)
        self.assertNotEqual(else_pos, -1)
        self.assertLess(pt_pos, ret_pos)
        self.assertLess(ret_pos, else_pos)

    def test_incognito_two_way_branch(self):
        """Incognito has if/else for passthrough/extract (no retention)."""
        video_block = PROCESSING_INCOGNITO[PROCESSING_INCOGNITO.find('if is_video:'):]
        pt_pos = video_block.find('if _self.VIDEO_PASSTHROUGH_ASR:')
        else_pos = video_block.find('\n            else:', pt_pos)
        self.assertNotEqual(pt_pos, -1)
        self.assertNotEqual(else_pos, -1)
        # No VIDEO_RETENTION in incognito
        incognito_video_block = video_block[:500]
        self.assertNotIn('VIDEO_RETENTION', incognito_video_block)


if __name__ == '__main__':
    unittest.main(verbosity=2)
