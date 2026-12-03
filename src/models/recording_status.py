"""The recording statuses, and every set of them the code asks about.

``Recording.status`` holds one of RECORDING_STATUSES. The routes, services,
tasks and pages used to spell out their own lists of these names, and the
lists drifted apart: QUEUED (Nov 2025) and STITCHING (Jun 2026) were added
to some and not to others. Each set below is named by the question it
answers, and code that asks the question uses the set.
tests/test_recording_status_sets.py fails on a literal list, tuple or set of
two or more status names anywhere else under src/, and on a page script or
template that spells one out. The page scripts read the sets from
static/js/modules/utils/recording-status.js, and the same test fails when
that module and this one differ.

Each set is a tuple in lifecycle order, so it works with ``in`` and with
SQLAlchemy's ``in_()``. A NULL status (rows written before the column
existed) belongs to no set.

The life of a recording:

- STITCHING: a live recording whose chunks are being joined into one file.
- PENDING: the file is stored and no job is queued yet.
- QUEUED: a transcription (or conversion) job waits in the queue.
- PROCESSING: the transcription runs.
- SUMMARIZING: the transcript is stored and the summary job waits or runs.
- COMPLETED: done, with a transcript.
- FAILED: stopped with an error (or reset by the user).
"""

RECORDING_STATUSES = ('STITCHING', 'PENDING', 'QUEUED', 'PROCESSING', 'SUMMARIZING',
                      'COMPLETED', 'FAILED')

WAITING_STATUSES = ('PENDING', 'QUEUED')
"""No work has started: the file is stored, and a job may wait in the queue.

The upload retry of an ASR delivery queues the transcription again for a
recording in one of these statuses that has no job."""

RUNNING_STATUSES = ('PROCESSING', 'SUMMARIZING')
"""A transcription or a summary runs (or the summary waits for a worker).

The "processing" count of the admin and API v1 statistics, the API v1
``status=processing`` filter, and the page's automatic status poll when a
recording is opened. STITCHING is not in it, and the statistics count QUEUED
in no bucket: an open question for the owner."""

PIPELINE_STATUSES = ('PENDING', 'QUEUED', 'PROCESSING', 'SUMMARIZING')
"""Waiting for or running the transcription and summary pipeline.

STITCHING is not in it: the joining of a live recording's chunks comes
before the pipeline. The "needs transcription / summary / speakers" filters
leave these recordings out (they are not idle), and the page's processing
queue lists them."""

IN_PROGRESS_STATUSES = ('STITCHING',) + PIPELINE_STATUSES
"""Work on the recording runs or waits: is it still processing?

A reprocess is refused for these (reprocessing.is_processing)."""

TRANSCRIPTION_PENDING_STATUSES = ('PENDING', 'QUEUED', 'PROCESSING')
"""The pipeline has not stored this run's transcript yet.

The page's status poll after a reprocess fetches the new transcript once the
recording leaves these statuses."""

JOB_HELD_STATUSES = ('QUEUED', 'PROCESSING', 'SUMMARIZING')
"""The statuses a cancelable job gives a recording.

After a cancel whose settling failed, a recording still in one of these is
set COMPLETED or FAILED. A stitch job cannot be canceled, so STITCHING is
not in it, and PENDING has no job yet."""

SETTLED_STATUSES = ('COMPLETED', 'FAILED')
"""Finished: no work runs or waits, and none starts on its own.

The audio may be removed, retention may delete the recording, a canceled
reprocess restores one of these, and the page offers the reprocess, trim and
download actions."""

TRANSCRIPT_STORED_STATUSES = ('SUMMARIZING', 'COMPLETED')
"""The transcription step has finished and stored its transcript.

The pipeline leaves a recording in one of these alone when a step after the
transcript fails, and the page's status poll after a reprocess fetches the
new transcript."""

TRANSCRIPTION_ENDED_STATUSES = ('SUMMARIZING', 'COMPLETED', 'FAILED')
"""The transcription step has ended, with or without a transcript.

The audio file no longer changes (a transcription may swap a video for its
extracted audio), so a merge accepts these sources, and the transcription
job records its processing time."""

RESETTABLE_STATUSES = PIPELINE_STATUSES + ('FAILED',)
"""The user may reset the recording to FAILED (stuck or failed).

STITCHING is not in it: whether a recording stuck in STITCHING may be reset
is an open question for the owner."""

BUSY_DISPLAY_STATUSES = ('PENDING', 'PROCESSING', 'SUMMARIZING')
"""The older "processing" set of the inbox list, the account page count and
the busy colour of the reprocess button.

It is PIPELINE_STATUSES without QUEUED, which it predates. Whether these
should become IN_PROGRESS_STATUSES is an open question for the owner."""
