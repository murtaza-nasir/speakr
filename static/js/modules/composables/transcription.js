/**
 * Transcription editing composable
 * Handles the plain text editor and saving of transcript, summary and notes.
 * The segment editor lives in asr-editor.js (opened from here through
 * utils.openAsrEditorModal).
 */

// Guarded: the module can run before i18n.js has loaded.
import { isTranscriptNotReadyStatus } from '../utils/recording-status.js';
import { adoptVersions, reloadRecording } from '../utils/metadata-save.js';
import { saveError, saveOnVersion, versionOf } from '../utils/text-conflict.js';

const t = (key, params) => (window.i18n ? window.i18n.t(key, params) : key);

export function useTranscription(state, utils) {
    const {
        showTextEditorModal, selectedRecording,
        viewingTranslation,
        editingTranscriptionContent,
        recordings
    } = state;

    const { showToast, setGlobalError } = utils;

    // =========================================
    // Text Editor Modal
    // =========================================

    const displayedTranscription = () => viewingTranslation.value
        ? selectedRecording.value?.transcription_translation
        : selectedRecording.value?.transcription;

    const openTranscriptionEditor = () => {
        if (!selectedRecording.value) return;
        // This run's transcription will replace the transcript: no edit now.
        if (isTranscriptNotReadyStatus(selectedRecording.value?.status)) {
            showToast(t('messages.transcriptNotReadyForEdit'), 'fa-info-circle', 5000, 'info');
            return;
        }
        const source = displayedTranscription();
        if (!source) return;

        // Check if transcription is JSON (ASR format)
        try {
            const parsed = JSON.parse(source);
            if (Array.isArray(parsed)) {
                utils.openAsrEditorModal();
            } else {
                openTextEditorModal();
            }
        } catch (e) {
            // Not JSON, use text editor
            openTextEditorModal();
        }
    };

    const displayedField = () => (viewingTranslation.value ? 'transcription_translation' : 'transcription');

    // The version of the text in the plain text editor (utils/text-conflict.js)
    let openEdit = { version: undefined };

    const openTextEditorModal = () => {
        if (!selectedRecording.value) return;
        const source = displayedTranscription();
        editingTranscriptionContent.value = source || '';
        openEdit = { version: versionOf(selectedRecording.value, displayedField()) };
        showTextEditorModal.value = true;
    };

    const closeTextEditorModal = () => {
        showTextEditorModal.value = false;
        editingTranscriptionContent.value = '';
    };

    const saveTranscription = async () => {
        if (!selectedRecording.value) return;
        // A failed save keeps the editor open, so the text is not lost.
        const recordingId = selectedRecording.value.id;
        const outcome = await saveTranscriptionContent(editingTranscriptionContent.value, openEdit);
        if (outcome) closeTextEditorModal();
        if (outcome === 'load') await reloadRecording(recordingId, state);
    };

    // =========================================
    // Save Transcription Content
    // =========================================

    // Resolves to true when the transcript was saved, to false when it was not
    // (the error is shown here), and to 'load' when the user chose the newer
    // text. `edit.version` is the version the edit started from; a save moves
    // it on.
    const saveTranscriptionContent = async (content, edit = {}) => {
        if (!selectedRecording.value) return false;

        try {
            const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
            const field = displayedField();
            const recordingId = selectedRecording.value.id;
            const { outcome, data } = await saveOnVersion(field, edit.version, async (base) => {
                const response = await fetch(`/recording/${recordingId}/update_transcription`, {
                    method: 'POST',
                    headers: {
                        'Content-Type': 'application/json',
                        'X-CSRFToken': csrfToken
                    },
                    body: JSON.stringify({ [field]: content, ...(base ? { base_versions: { [field]: base } } : {}) })
                });
                const reply = await response.json();
                if (!response.ok) throw saveError(reply, t('errors.updateTranscriptionFailed'));
                return reply;
            });
            if (outcome === 'load') return 'load';
            if (outcome === 'keep') return false;
            edit.version = versionOf(data.recording, field);
            adoptVersions(selectedRecording.value, data.recording, [field]);

            // Update recording
            if (viewingTranslation.value) {
                selectedRecording.value.transcription_translation = content;
                const index = recordings.value.findIndex(r => r.id === selectedRecording.value.id);
                if (index !== -1) {
                    recordings.value[index].transcription_translation = content;
                }
            } else {
                selectedRecording.value.transcription = content;
                const index = recordings.value.findIndex(r => r.id === selectedRecording.value.id);
                if (index !== -1) {
                    recordings.value[index].transcription = content;
                }
            }

            showToast(t('messages.transcriptionUpdated'), 'fa-check-circle');
            // Saved chats about this recording are stale after a transcript edit.
            if (field === 'transcription' && utils.onChatContextChanged) utils.onChatContextChanged('edit');
            return true;
        } catch (error) {
            setGlobalError(t('errors.saveTranscriptionFailedDetail', { error: error.message }));
            return false;
        }
    };

    return {
        // Text editor
        openTranscriptionEditor,
        openTextEditorModal,
        closeTextEditorModal,
        saveTranscription,

        // Save
        saveTranscriptionContent
    };
}
