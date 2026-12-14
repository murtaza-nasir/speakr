"""Chunked transcription when chunks fail on every attempt (#805).

A chunk that fails three times leaves a note in the merged transcript, so
the rest of a long recording is kept. With no chunk transcribed there is
nothing to keep: the call fails with the reason, and the notes are not
returned as a transcript. A chunk that was transcribed and holds only
silence counts as transcribed.

The connector and the chunker are stand-ins; no audio is read and nothing
is stored.
"""

from unittest.mock import MagicMock, patch

import pytest

from src.app import app
from src.audio_chunking import ChunkProcessingError
from src.services.transcription.base import TranscriptionResponse
from src.services.transcription.exceptions import TranscriptionError
import src.tasks.processing as proc


class _Connector:
    PROVIDER_NAME = "fake"
    supports_diarization = False
    specifications = MagicMock()

    def __init__(self, texts):
        """texts[name of the chunk file]: the text of the chunk, or None for a chunk that fails."""
        self.texts = texts
        self.attempts = []

    def transcribe(self, request):
        self.attempts.append(request.filename)
        text = self.texts[request.filename]
        if text is None:
            raise TranscriptionError("upload to the provider timed out")
        return TranscriptionResponse(text=text, provider="fake", model="fake")


def _run(tmp_path, texts):
    """Run the chunked transcription over one chunk per entry of ``texts``."""
    chunks = []
    for i in range(len(texts)):
        path = tmp_path / f"chunk_{i}.mp3"
        path.write_bytes(b"chunk %d" % i)
        chunks.append({"index": i, "path": str(path), "filename": path.name, "size_mb": 0.1,
                       "start_time": i * 10.0, "end_time": (i + 1) * 10.0, "duration": 10.0})
    connector = _Connector({c["filename"]: text for c, text in zip(chunks, texts)})
    audio = tmp_path / "long.mp3"
    audio.write_bytes(b"long audio")
    with app.app_context(), patch.object(proc, "chunking_service") as chunker, patch.object(proc.time, "sleep"):
        chunker.create_chunks.return_value = chunks
        chunker.merge_transcriptions.side_effect = lambda results: " ".join(r["transcription"] for r in results)
        try:
            return proc.transcribe_chunks_with_connector(connector, str(audio), "long.mp3", "audio/mpeg", "en")
        finally:
            _run.connector, _run.merged = connector, chunker.merge_transcriptions.call_count


@pytest.mark.parametrize("count", [1, 3])
def test_no_transcript_is_returned_when_every_chunk_failed(tmp_path, count):
    with pytest.raises(ChunkProcessingError) as raised:
        _run(tmp_path, [None] * count)

    message = str(raised.value)
    assert f"none of the {count} chunks could be transcribed" in message
    assert "upload to the provider timed out" in message
    assert len(_run.connector.attempts) == 3 * count
    assert _run.merged == 0


def test_a_recording_with_one_failed_chunk_keeps_the_others_and_a_note_in_its_place(tmp_path):
    merged = _run(tmp_path, ["first part", None, "third part"])

    assert merged.startswith("first part [Chunk 2 transcription failed:")
    assert merged.endswith("] third part")
    assert _run.connector.attempts == ["chunk_0.mp3"] + ["chunk_1.mp3"] * 3 + ["chunk_2.mp3"]


def test_a_silent_chunk_that_was_transcribed_counts_as_transcribed(tmp_path):
    merged = _run(tmp_path, ["", None])

    assert merged.strip().startswith("[Chunk 2 transcription failed:")
