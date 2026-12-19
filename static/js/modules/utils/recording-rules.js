// The rules the pages apply to one recording: what the viewer may do with it
// and which of its marks are shown. Every theme (templates/themes/) and the
// phone layout (templates/components/phone/) ask these questions; each rule
// is written here once, and composables/recording-rules.js gives the
// templates the bound versions. composables/template-rules.test.js scans the templates
// and fails on a copy of a rule, or on a status compared with a literal.
//
// The permissions come from the server: `can_edit` and `can_delete` are sent
// with each recording, and the routes check the same rights again. A missing
// flag means the right is granted (older rows, the owner's own list).

import { isInProgressStatus, isResettableStatus, isSettledStatus, isTranscriptNotReadyStatus } from './recording-status.js';

// ---- status -----------------------------------------------------------------

// Done, with a transcript. The lists show the status of every other recording.
export const isCompleted = (recording) => !!recording && recording.status === 'COMPLETED';

// Stopped with an error (or reset by the user).
export const isFailed = (recording) => !!recording && recording.status === 'FAILED';

// The transcription runs: the transcript panels show its progress.
export const isTranscribing = (recording) => !!recording && recording.status === 'PROCESSING';

// The transcript is stored and the summary job waits or runs: the summary
// panels show its progress.
export const isSummarizing = (recording) => !!recording && recording.status === 'SUMMARIZING';

// Work runs or waits (IN_PROGRESS_STATUSES): the reprocess button shows its busy colour.
export const isProcessing = (recording) => !!recording && isInProgressStatus(recording.status);

// This run's transcription will replace the transcript: the speaker and
// transcript edit controls are disabled.
export const isTranscriptNotReady = (recording) => !!recording && isTranscriptNotReadyStatus(recording.status);

// ---- permissions ------------------------------------------------------------

// The viewer may change the recording (owner, or a share with edit rights).
export const canEditRecording = (recording) => !!recording && recording.can_edit !== false;

// The viewer may delete the recording: deletion is allowed on this server
// (canDeleteRecordings, the admin setting) and the recording grants it.
export const canDeleteRecording = (recording, { canDeleteRecordings = true } = {}) =>
    !!recording && !!canDeleteRecordings && recording.can_delete !== false;

// The viewer may share it: their own recording, or a share that allows resharing.
export const canShareRecording = (recording) =>
    !!recording && (!recording.is_shared || !!(recording.share_info && recording.share_info.can_reshare));

// The folder picker: folders are on and the viewer may change the recording.
// An incognito recording has no folder.
export const canAssignFolder = (recording, { foldersEnabled = false } = {}) =>
    !!foldersEnabled && canEditRecording(recording) && !recording.incognito;

// ---- reprocessing (the server refuses each while work runs, and without edit rights) ----

// Transcribe again: needs the audio.
export const canReprocessTranscription = (recording) =>
    canEditRecording(recording) && isSettledStatus(recording.status) && !recording.audio_deleted_at;

// Summarize again.
export const canReprocessSummary = (recording) =>
    canEditRecording(recording) && isSettledStatus(recording.status);

// The recording has a stored transcript: the full record carries its text,
// a metadata record only the flag. A missing value reads as no transcript.
export const hasTranscription = (recording) => {
    if (!recording) return false;
    if ('transcription' in recording) return !!recording.transcription;
    return !!recording.has_transcription;
};

// The recording has a stored translation, from the full record or its
// metadata flags.
export const hasTranslation = (recording) => {
    if (!recording) return false;
    if ('transcription_translation' in recording) return !!recording.transcription_translation;
    return !!(recording.has_transcription_translation || recording.has_translation);
};

// Translate the transcript, or change the translation's preferences. An
// incognito recording is never sent to the translation model.
export const canTranslate = (recording) =>
    canEditRecording(recording) && isSettledStatus(recording.status)
    && hasTranscription(recording) && !recording.incognito;

// Reset a stuck or failed recording (RESETTABLE_STATUSES).
export const canResetRecording = (recording) =>
    canEditRecording(recording) && isResettableStatus(recording.status);

// The reprocess menu: shown when it has an item.
export const hasReprocessActions = (recording) =>
    canReprocessTranscription(recording) || canReprocessSummary(recording)
    || canTranslate(recording) || canResetRecording(recording);

// A new AI title: from the transcript of a completed recording.
export const canRegenerateTitle = (recording) => canEditRecording(recording) && isCompleted(recording);

// Remove the audio and keep the transcript: finished work, audio still there.
export const canDeleteAudio = (recording, context) =>
    canDeleteRecording(recording, context) && !recording.audio_deleted_at && isSettledStatus(recording.status);

// ---- marks ------------------------------------------------------------------

export const isVideoRecording = (recording) =>
    !!recording && typeof recording.mime_type === 'string' && recording.mime_type.startsWith('video/');

// The video mark of a list row: a video whose media is still kept.
export const showsVideoMark = (recording) =>
    isVideoRecording(recording) && !recording.audio_deleted_at && !recording.incognito;

// The recording reached the viewer through a folder shared with them.
export const hasForeignFolder = (recording) => !!(recording && recording.folder && recording.folder.is_foreign);

// The folder chip of the open recording.
export const showsFolderChip = (recording, { foldersEnabled = false } = {}) =>
    !!foldersEnabled && !!recording && !!recording.folder_id && !recording.incognito;

// The folder chip of a list row. It filters the list by the folder, so it is
// left out while the list is already filtered by a folder, and for a shared
// folder, which has its own, inert chip (showsListForeignFolder).
export const showsListFolderChip = (recording, { foldersEnabled = false, filterFolder = '' } = {}) =>
    showsFolderChip(recording, { foldersEnabled }) && !filterFolder && !hasForeignFolder(recording);

export const showsListForeignFolder = (recording) => hasForeignFolder(recording) && !recording.incognito;

const tagCount = (recording) => (recording && Array.isArray(recording.tags) ? recording.tags.length : 0);

// The chip line of a list row: a folder chip or a tag.
export const hasListChips = (recording, context) =>
    showsListFolderChip(recording, context) || showsListForeignFolder(recording) || tagCount(recording) > 0;

// The chips of a list row: its folder chip (own or shared) and its tags.
export const listChipCount = (recording, context) => tagCount(recording)
    + (showsListFolderChip(recording, context) || showsListForeignFolder(recording) ? 1 : 0);

// The chip group of the open recording: its folder or a tag.
export const hasDetailChips = (recording, context) =>
    showsFolderChip(recording, context) || tagCount(recording) > 0;

// Shared by its owner with the viewer, through a group tag, with users, or by public link.
export const hasSharingBadge = (recording) => !!recording && (!!recording.is_shared || !!recording.has_group_tags
    || recording.shared_with_count > 0 || recording.public_share_count > 0);

// The viewer's own recording, shared with other users.
export const isSharedOut = (recording) => !!recording && !recording.is_shared && recording.shared_with_count > 0;

// The viewer's own recording, with public links.
export const hasPublicLinks = (recording) => !!recording && !recording.is_shared && recording.public_share_count > 0;
