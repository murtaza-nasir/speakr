// The recording status sets the pages ask about. Each set is a copy of the
// set of the same name in src/models/recording_status.py, which documents the
// question it answers; tests/test_recording_status_sets.py fails when the two
// differ, and on a page script or template that spells out its own list.

export const IN_PROGRESS_STATUSES = Object.freeze(['STITCHING', 'PENDING', 'QUEUED', 'PROCESSING', 'SUMMARIZING']);
export const PIPELINE_STATUSES = Object.freeze(['PENDING', 'QUEUED', 'PROCESSING', 'SUMMARIZING']);
export const TRANSCRIPTION_PENDING_STATUSES = Object.freeze(['PENDING', 'QUEUED', 'PROCESSING']);
export const TRANSCRIPT_NOT_READY_STATUSES = Object.freeze(['STITCHING', 'PENDING', 'QUEUED', 'PROCESSING']);
export const TRANSCRIPT_STORED_STATUSES = Object.freeze(['SUMMARIZING', 'COMPLETED']);
export const SETTLED_STATUSES = Object.freeze(['COMPLETED', 'FAILED']);
export const RESETTABLE_STATUSES = Object.freeze(['STITCHING', 'PENDING', 'QUEUED', 'PROCESSING', 'SUMMARIZING', 'FAILED']);

// Work runs or waits: opening the recording starts the status poll, and the
// reprocess button shows its busy colour.
export const isInProgressStatus = (status) => IN_PROGRESS_STATUSES.includes(status);

// Waiting for or running the pipeline: the processing queue lists the recording.
export const isPipelineStatus = (status) => PIPELINE_STATUSES.includes(status);

// This run's transcript is not stored yet.
export const isTranscriptionPendingStatus = (status) => TRANSCRIPTION_PENDING_STATUSES.includes(status);

// This run's transcription will replace the transcript: the transcript and
// speaker edit controls are disabled.
export const isTranscriptNotReadyStatus = (status) => TRANSCRIPT_NOT_READY_STATUSES.includes(status);

// The transcript of this run is stored: the status poll fetches it.
export const isTranscriptStoredStatus = (status) => TRANSCRIPT_STORED_STATUSES.includes(status);

// Finished: the reprocess actions and the audio removal are offered.
export const isSettledStatus = (status) => SETTLED_STATUSES.includes(status);

// Stuck or failed: the reset action is offered.
export const isResettableStatus = (status) => RESETTABLE_STATUSES.includes(status);

// The states of a processing job (ProcessingJob.status), lower case. Copies of
// the *_JOB_STATES of src/models/recording_status.py, checked by the same test.
export const JOB_STATES = Object.freeze(['queued', 'processing', 'completed', 'failed']);
export const ACTIVE_JOB_STATES = Object.freeze(['queued', 'processing']);
export const ENDED_JOB_STATES = Object.freeze(['completed', 'failed']);

// A job waits for a worker or runs: it may be canceled.
export const isActiveJobState = (state) => ACTIVE_JOB_STATES.includes(state);

// A job has ended (completed or failed).
export const isEndedJobState = (state) => ENDED_JOB_STATES.includes(state);
