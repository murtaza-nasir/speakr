// The recording status sets the pages ask about. Each set is a copy of the
// set of the same name in src/models/recording_status.py, which documents the
// question it answers; tests/test_recording_status_sets.py fails when the two
// differ, and on a page script or template that spells out its own list.

export const RUNNING_STATUSES = Object.freeze(['PROCESSING', 'SUMMARIZING']);
export const PIPELINE_STATUSES = Object.freeze(['PENDING', 'QUEUED', 'PROCESSING', 'SUMMARIZING']);
export const TRANSCRIPTION_PENDING_STATUSES = Object.freeze(['PENDING', 'QUEUED', 'PROCESSING']);
export const TRANSCRIPT_STORED_STATUSES = Object.freeze(['SUMMARIZING', 'COMPLETED']);
export const SETTLED_STATUSES = Object.freeze(['COMPLETED', 'FAILED']);
export const RESETTABLE_STATUSES = Object.freeze(['PENDING', 'QUEUED', 'PROCESSING', 'SUMMARIZING', 'FAILED']);
export const BUSY_DISPLAY_STATUSES = Object.freeze(['PENDING', 'PROCESSING', 'SUMMARIZING']);

// A transcription or a summary runs: opening the recording starts the status poll.
export const isRunningStatus = (status) => RUNNING_STATUSES.includes(status);

// Waiting for or running the pipeline: the processing queue lists the recording.
export const isPipelineStatus = (status) => PIPELINE_STATUSES.includes(status);

// This run's transcript is not stored yet.
export const isTranscriptionPendingStatus = (status) => TRANSCRIPTION_PENDING_STATUSES.includes(status);

// The transcript of this run is stored: the status poll fetches it.
export const isTranscriptStoredStatus = (status) => TRANSCRIPT_STORED_STATUSES.includes(status);

// Finished: the reprocess actions and the audio removal are offered.
export const isSettledStatus = (status) => SETTLED_STATUSES.includes(status);

// Stuck or failed: the reset action is offered.
export const isResettableStatus = (status) => RESETTABLE_STATUSES.includes(status);

// The reprocess button shows its busy colour.
export const isBusyDisplayStatus = (status) => BUSY_DISPLAY_STATUSES.includes(status);
