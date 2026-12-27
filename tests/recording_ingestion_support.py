"""Mocked-ingest harness shared by the recording ingestion tests.

Moved verbatim out of tests/test_recording_ingestion.py so importing tests
no longer depend on that test module.
"""
import hashlib
from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import patch

from src.app import app
from src.services import recording_ingestion
from src.services.recording_ingestion import (ConversionDecision, ConvertedUpload, DuplicateLookup,
                                              IngestionOutcome,
                                              SizePolicy, SizeRecheck, StoredRecording,
                                              TagFolderSelection, UploadProbe, ingest)
PAYLOAD = b"duplicate-detection-bytes"


PAYLOAD_HASH = hashlib.sha256(PAYLOAD).hexdigest()


MB = 1024 * 1024


def _codec(**overrides):
    info = {
        "audio_codec": "mp3",
        "bit_rate": 64000,
        "channels": 1,
        "duration": 2.0,
        "format_name": "mp3",
        "has_audio": True,
        "has_video": False,
        "sample_rate": "44100",
        "video_codec": None,
    }
    info.update(overrides)
    return info


PARAMS = {"language": "de", "min_speakers": 2, "transcription_model": "whisper-1"}


class _SourceWithHash:
    def __init__(self, payload):
        self.filename = "memo.mp3"
        self.payload = payload
        self.digest = hashlib.sha256(payload).hexdigest()
        self.hashed = []
        self.saved = []

    def seek(self, offset, whence=0):
        return 0

    def tell(self):
        return len(self.payload)

    def save(self, destination):
        self.saved.append(destination)
        with open(destination, "wb") as f:
            f.write(self.payload)

    def save_and_hash(self, destination):
        self.hashed.append(destination)
        with open(destination, "wb") as f:
            f.write(self.payload)
        return self.digest


def _run_mocked_ingest(tmp_path, *, source, conversion=None, trim_params=None,
                       codec_info=None, duration=2.0, has_video=False,
                       mp3_estimated=False, convert_workers=1):
    codec_info = _codec() if codec_info is None else codec_info
    if conversion is None:
        conversion = ConversionDecision(
            keep_video_for_this_upload=False, skip_conversion_for_join=False,
            chunking_will_handle_large_audio=False, extracted_audio_limit_mb=None,
            can_defer_conversion=True, conversion_deferred=True, convert_in_request=False)
    seen = {"lookup": None, "duration": [], "store": None, "enqueue": None}
    owner = SimpleNamespace(id=1, parse_filename_dates=False)
    policy = SizePolicy(
        keep_audio_only_flag=False, effective_audio_only=False, is_likely_video_by_ext=False,
        original_file_size=len(source.payload), regular_limit_mb=250, audio_only_limit_mb=1000,
        effective_limit_mb=250, effective_limit_bytes=250 * MB, max_content_length=None,
        connector_specs=None, should_enforce_size_limit=False)

    def fake_lookup(**kwargs):
        seen["lookup"] = kwargs
        return DuplicateLookup(kwargs.get("file_hash"), None, None)

    def fake_duration(path, **kwargs):
        seen["duration"].append((path, kwargs))
        return duration

    def fake_store(**kwargs):
        seen["store"] = kwargs
        return StoredRecording(SimpleNamespace(id=42), None)

    def fake_enqueue(recording, **kwargs):
        seen["enqueue"] = kwargs

    def fake_convert(filepath, **kwargs):
        new_path = tmp_path / "converted.mp3"
        new_path.write_bytes(b"converted-bytes")
        return ConvertedUpload(str(new_path), None)

    storage = SimpleNamespace(get_staging_dir=lambda: str(tmp_path))
    with ExitStack() as stack:
        stack.enter_context(app.app_context())
        stack.enter_context(app.test_request_context())
        stack.enter_context(patch("src.services.recording_ingestion.get_storage_service", return_value=storage))
        stack.enter_context(patch("src.services.recording_ingestion.chunking_service", None))
        stack.enter_context(patch("src.services.recording_source.coerce_source", return_value=source))
        stack.enter_context(patch.object(recording_ingestion, "resolve_size_policy", return_value=policy))
        stack.enter_context(patch.object(recording_ingestion, "enforce_size_policy"))
        stack.enter_context(patch.object(
            recording_ingestion, "probe_upload",
            return_value=UploadProbe(codec_info=codec_info, probe_error=None, has_video=has_video)))
        stack.enter_context(patch.object(
            recording_ingestion, "recheck_size_after_probe",
            return_value=SizeRecheck(is_likely_video_by_ext=False,
                                     effective_limit_mb=250, too_large=False)))
        stack.enter_context(patch.object(
            recording_ingestion, "has_video_after_failed_probe", return_value=has_video))
        stack.enter_context(patch.object(
            recording_ingestion, "resolve_upload_trim", return_value=trim_params))
        stack.enter_context(patch.object(
            recording_ingestion, "lookup_duplicate", side_effect=fake_lookup))
        stack.enter_context(patch.object(
            recording_ingestion, "decide_conversion", return_value=conversion))
        stack.enter_context(patch.object(
            recording_ingestion, "convert_upload_in_request", side_effect=fake_convert))
        stack.enter_context(patch.object(
            recording_ingestion, "stored_media_mime", return_value="audio/mpeg"))
        stack.enter_context(patch.object(
            recording_ingestion, "get_duration", side_effect=fake_duration))
        stack.enter_context(patch.object(
            recording_ingestion, "get_creation_date", return_value=None))
        stack.enter_context(patch.object(
            recording_ingestion, "select_tags_and_folder",
            return_value=TagFolderSelection([], None)))
        stack.enter_context(patch.object(
            recording_ingestion, "resolve_transcription_params", return_value=PARAMS))
        stack.enter_context(patch.object(
            recording_ingestion, "store_recording", side_effect=fake_store))
        stack.enter_context(patch.object(
            recording_ingestion, "enqueue_ingestion_jobs", side_effect=fake_enqueue))
        stack.enter_context(patch.object(
            recording_ingestion, "build_ingestion_response",
            return_value=IngestionOutcome(status=202, body={"id": 42}, kind="created")))
        stack.enter_context(patch.object(
            recording_ingestion, "CONVERT_WORKERS", convert_workers))
        stack.enter_context(patch(
            "src.services.transcription.registry.asr_endpoint_in_use", return_value=False))
        stack.enter_context(patch(
            "src.utils.ffprobe.mp3_duration_is_estimated", return_value=mp3_estimated))
        result = ingest(owner=owner, form={}, source=source, original_filename="memo.mp3",
                        recorded_in_app=True, enforce_upload_limits=False)
    return result, seen
