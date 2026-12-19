/**
 * The recording rules for the templates (utils/recording-rules.js), bound to
 * the page's settings: the themes and the phone layout call
 * canReprocessSummary(recording), isProcessing(recording) and the others by
 * name and keep no condition of their own. template-rules.test.js fails on a
 * template that spells a rule out again.
 */

import * as rules from '../utils/recording-rules.js';

const { computed } = Vue;

export function useRecordingRules({ foldersEnabled, canDeleteRecordings, filterFolder, currentView, selectedRecording }) {
    const folders = () => ({ foldersEnabled: foldersEnabled.value });
    const listContext = () => ({ foldersEnabled: foldersEnabled.value, filterFolder: filterFolder.value });
    const deletion = () => ({ canDeleteRecordings: canDeleteRecordings.value });

    // The header's recording actions: an open, saved recording (an incognito
    // recording has only its discard action).
    const recordingActionsShown = computed(() =>
        currentView.value === 'detail' && !!selectedRecording.value && !selectedRecording.value.incognito);

    return {
        recordingActionsShown,
        isCompleted: rules.isCompleted,
        isFailed: rules.isFailed,
        isTranscribing: rules.isTranscribing,
        isSummarizing: rules.isSummarizing,
        isProcessing: rules.isProcessing,
        isTranscriptNotReady: rules.isTranscriptNotReady,
        canEditRecording: rules.canEditRecording,
        canDeleteRecording: (recording) => rules.canDeleteRecording(recording, deletion()),
        canDeleteAudio: (recording) => rules.canDeleteAudio(recording, deletion()),
        canShareRecording: rules.canShareRecording,
        canAssignFolder: (recording) => rules.canAssignFolder(recording, folders()),
        canReprocessTranscription: rules.canReprocessTranscription,
        canReprocessSummary: rules.canReprocessSummary,
        canTranslate: rules.canTranslate,
        hasTranscription: rules.hasTranscription,
        hasTranslation: rules.hasTranslation,
        canResetRecording: rules.canResetRecording,
        hasReprocessActions: rules.hasReprocessActions,
        canRegenerateTitle: rules.canRegenerateTitle,
        isVideoRecording: rules.isVideoRecording,
        showsVideoMark: rules.showsVideoMark,
        hasForeignFolder: rules.hasForeignFolder,
        showsFolderChip: (recording) => rules.showsFolderChip(recording, folders()),
        showsListFolderChip: (recording) => rules.showsListFolderChip(recording, listContext()),
        showsListForeignFolder: rules.showsListForeignFolder,
        hasListChips: (recording) => rules.hasListChips(recording, listContext()),
        listChipCount: (recording) => rules.listChipCount(recording, listContext()),
        hasDetailChips: (recording) => rules.hasDetailChips(recording, folders()),
        hasSharingBadge: rules.hasSharingBadge,
        isSharedOut: rules.isSharedOut,
        hasPublicLinks: rules.hasPublicLinks,
    };
}
