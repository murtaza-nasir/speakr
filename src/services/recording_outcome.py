"""The end of a recording's processing: the one place that sets COMPLETED or FAILED.

The transcription and summary steps, the job queue, a cancel, a stitch, a
merge, a joined upload, a reprocess that could not be queued and the
manual reset each set the final status themselves, and the fields that go
with it drifted: some failures stored the raw exception text (deployment
paths, a whole traceback), some stored no error message at all, and some
completions set no completed_at. Every path now calls one of these:

- mark_failed(recording, error): status FAILED and the error message,
  always set and always cleaned by sanitize_error_message (paths under the
  storage roots redacted, whitespace collapsed, at most 500 characters).
  completed_at is left as it is: it says when the processing last
  completed, which the "Processed" time of the recording view, the
  completed_at of the API and the last_transcription of the API v1
  statistics read. A failed reprocess of a completed recording keeps the
  time its transcript was made.
- mark_completed(recording): status COMPLETED and completed_at, now unless
  the caller gives the time. The error message of an earlier failure is
  cleared. One completion keeps its message (keep_error=True): a summary
  that failed after the transcript was stored leaves the recording
  COMPLETED with that error (#583).
- restore_status(recording, status): a settled status put back as it was,
  with nothing else set. A canceled reprocess restores the status it
  cleared, and the error message and completed_at come back with the rest
  of its snapshot or were never cleared; a cancel that keeps an earlier
  transcript keeps the completed_at of that transcript
  (src/services/job_cancel.py).

tests/test_recording_outcome_owner.py fails on a write of COMPLETED or
FAILED to a recording's status outside this module, and
tests/test_recording_outcome_paths.py drives the main failure and
completion paths through these functions. The functions do not commit.
"""

from datetime import datetime

from src.models.recording_status import SETTLED_STATUSES
from src.utils.error_formatting import sanitize_error_message

# The message of a failure whose caller had no text for it.
GENERIC_FAILURE_MESSAGE = "Processing failed."


def mark_failed(recording, error):
    """Set the recording FAILED with ``error`` (text or an exception) as its
    cleaned error message, and return the message stored."""
    message = sanitize_error_message(str(error)) if error is not None else None
    recording.status = 'FAILED'
    recording.error_message = message or GENERIC_FAILURE_MESSAGE
    return recording.error_message


def mark_completed(recording, completed_at=None, keep_error=False):
    """Set the recording COMPLETED, finished at ``completed_at`` (default now, UTC).

    The error message of an earlier failure is cleared unless keep_error is
    set, which only the summary that failed after the transcript (#583) does.
    """
    recording.status = 'COMPLETED'
    recording.completed_at = completed_at or datetime.utcnow()
    if not keep_error:
        recording.error_message = None


def restore_status(recording, status):
    """Put back a settled status a canceled reprocess cleared."""
    if status not in SETTLED_STATUSES:
        raise ValueError(f"not a settled status: {status!r}")
    recording.status = status
