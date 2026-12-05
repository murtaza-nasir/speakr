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

The "pending" count of the admin and API v1 statistics and the API v1
``status=pending`` filter. The upload retry of an ASR delivery queues the
transcription again for a recording in one of these statuses that has no
job."""

RUNNING_STATUSES = ('STITCHING', 'PROCESSING', 'SUMMARIZING')
"""A step of the processing is under way: the joining of a live recording's
chunks, the transcription, or the summary (whose job may still wait for a
worker).

The "processing" count of the admin and API v1 statistics and the API v1
``status=processing`` filter. With WAITING_STATUSES it makes up
IN_PROGRESS_STATUSES."""

PIPELINE_STATUSES = ('PENDING', 'QUEUED', 'PROCESSING', 'SUMMARIZING')
"""Waiting for or running the transcription and summary pipeline.

STITCHING is not in it: the joining of a live recording's chunks comes
before the pipeline, and its stitch job shows in the job list. The page's
processing queue lists these recordings."""

IN_PROGRESS_STATUSES = ('STITCHING',) + PIPELINE_STATUSES
"""Work on the recording runs or waits: is it still processing?

A reprocess is refused for these (reprocessing.is_processing). The "needs
transcription / summary / speakers" filters leave them out (they are not
idle). The inbox list, the processing count of the account page and the
busy colour of the reprocess button count them, and opening one starts the
page's status poll."""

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
reprocess restores one of these, and the page offers the reprocess actions
and the audio removal."""

TRANSCRIPT_NOT_READY_STATUSES = ('STITCHING',) + TRANSCRIPTION_PENDING_STATUSES
"""This run's transcription has not stored its transcript, and will replace
whatever transcript the recording holds when it does.

An edit of the transcript or of the speaker names is refused for these
(reprocessing.transcript_edit_error), so that no edit is overwritten without
notice; the page disables its edit controls. SUMMARIZING is not in it: the
transcript is stored, an edit is kept, and the summary the edit asks for
waits for the end of the processing."""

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

RESETTABLE_STATUSES = IN_PROGRESS_STATUSES + ('FAILED',)
"""The user may reset the recording to FAILED (stuck or failed).

The reset retires the recording's waiting jobs and leaves a running job to
finish, which then sets its own status. For a STITCHING recording this
means: a waiting stitch job is retired, a running one completes the stitch
and queues the transcription, and the live session and its chunks are kept,
so the stale-session sweep can still stitch them later."""

INITIAL_STATUSES = ('STITCHING',) + WAITING_STATUSES
"""The status a recording is created with (src/services/recording_create.py).

An upload waits as PENDING until its first job is queued, a joined upload
and a merge are QUEUED with their merge job, and a live session is
STITCHING until its stitch job has assembled the audio."""


# --- Processing jobs ------------------------------------------------------------
#
# ``ProcessingJob.status`` is one of JOB_STATES, in lower case. These are not
# recording statuses, and the name ends in _STATES so that the recording sets
# above stay the only *_STATUSES. static/js/modules/utils/recording-status.js
# mirrors them as well.

JOB_STATES = ('queued', 'processing', 'completed', 'failed')

ACTIVE_JOB_STATES = ('queued', 'processing')
"""A job waits for a worker or runs: it may be canceled, and only one job of
a type may be in one of these per recording (ux_processing_job_active_type)."""

ENDED_JOB_STATES = ('completed', 'failed')
"""A job has ended. Its row is kept for the job lists until it is cleared or
removed by the daily cleanup (completed after 24 hours, failed after
job_failed_retention_hours)."""
