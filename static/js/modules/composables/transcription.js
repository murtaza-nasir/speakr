/**
 * Transcription editing composable
 * Handles the plain text editor and saving of transcript, summary and notes.
 * The segment editor lives in asr-editor.js (opened from here through
 * utils.openAsrEditorModal).
 */

// Guarded: the module can run before i18n.js has loaded.
import { isTranscriptNotReadyStatus } from '../utils/recording-status.js';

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

    const lacksTranscription = (rec) => !!rec && !rec.incognito && rec.id !== 'incognito'
        && !('transcription' in rec);
    // Any record without the transcript field (a metadata answer or a light
    // row) must stay that way when its availability changes.
    const isMetadataRecord = (rec) => lacksTranscription(rec);

    const openTranscriptionEditor = () => {
        const initial = selectedRecording.value;
        if (!initial) return;
        // This run's transcription will replace the transcript: no edit now.
        if (isTranscriptNotReadyStatus(initial.status)) {
            showToast(t('messages.transcriptNotReadyForEdit'), 'fa-info-circle', 5000, 'info');
            return;
        }
        const id = initial.id;
        const translation = !!viewingTranslation.value;
        const openNow = () => {
            const current = selectedRecording.value;
            if (!current || current.id !== id || !!viewingTranslation.value !== translation) return;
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
        if (!lacksTranscription(initial) || typeof utils.ensureFullTranscript !== 'function') {
            openNow();
            return;
        }
        return Promise.resolve()
            .then(() => utils.ensureFullTranscript())
            .catch(() => null)
            .then((full) => {
                const current = selectedRecording.value;
                if (!current || current.id !== id || !!viewingTranslation.value !== translation) return;
                if (!full && !('transcription' in current)) return;
                openNow();
            });
    };

    const openTextEditorModal = () => {
        if (!selectedRecording.value) return;
        const source = displayedTranscription();
        editingTranscriptionContent.value = source || '';
        showTextEditorModal.value = true;
    };

    const closeTextEditorModal = () => {
        showTextEditorModal.value = false;
        editingTranscriptionContent.value = '';
    };

    const saveTranscription = async () => {
        if (!selectedRecording.value) return;
        // A failed save keeps the editor open, so the text is not lost.
        if (await saveTranscriptionContent(editingTranscriptionContent.value)) closeTextEditorModal();
    };

    // =========================================
    // Save Transcription Content
    // =========================================

    // Resolves to true when the transcript was saved, false when it was not
    // (the error is shown here).
    const applySavedContent = (record, translation, content) => {
        if (!record) return;
        if (!isMetadataRecord(record)) {
            if (translation) record.transcription_translation = content;
            else record.transcription = content;
            return;
        }
        // Metadata stays metadata: only the availability flags change.
        if (translation) {
            record.has_transcription_translation = !!content;
            record.has_translation = !!content;
        } else {
            record.has_transcription = !!content;
        }
    };

    const saveTranscriptionContent = async (content) => {
        const initial = selectedRecording.value;
        if (!initial) return false;
        const id = initial.id;
        const translation = !!viewingTranslation.value;
        if (lacksTranscription(initial) && typeof utils.ensureFullTranscript === 'function') {
            try {
                await utils.ensureFullTranscript();
            } catch (_) { /* keep going with the current record */ }
            const current = selectedRecording.value;
            if (!current || current.id !== id || !!viewingTranslation.value !== translation) return false;
        }

        try {
            const csrfToken = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
            const payload = translation
                ? { transcription_translation: content }
                : { transcription: content };
            const response = await fetch(`/recording/${id}/update_transcription`, {
                method: 'POST',
                headers: {
                    'Content-Type': 'application/json',
                    'X-CSRFToken': csrfToken
                },
                body: JSON.stringify(payload)
            });

            const data = await response.json();
            if (!response.ok) throw new Error(data.error || t('errors.updateTranscriptionFailed'));

            const current = selectedRecording.value;
            if (current && current.id === id) applySavedContent(current, translation, content);
            const index = recordings.value.findIndex(r => r.id === id);
            if (index !== -1) applySavedContent(recordings.value[index], translation, content);

            showToast(t('messages.transcriptionUpdated'), 'fa-check-circle');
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
