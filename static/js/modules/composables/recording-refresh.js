/**
 * Changes made elsewhere: when the user comes back to the page, the open
 * recording is loaded again if it changed on the server. Nothing is replaced
 * under an open editor: the user is told, and asked when saving
 * (utils/text-conflict.js).
 */

import { reloadRecording } from '../utils/metadata-save.js';
import { isInProgressStatus } from '../utils/recording-status.js';

const PAUSE_MS = 3000;
const TEXTS = ['transcription', 'transcription_translation', 'summary', 'notes'];

export function useRecordingRefresh(state, utils) {
    const { t, showToast } = utils;
    const {
        selectedRecording, recordings, currentView, editingSummary, editingNotes, asrEditorSession,
        showTextEditorModal, showSpeakerModal, viewingTranslation,
    } = state;
    let last = 0;
    let running = false;
    // The change the user was already told about while editing
    let told = null;

    const on = (ref) => !!(ref && ref.value);
    /** The texts in an open editor. */
    const edited = () => {
        const shown = on(viewingTranslation) ? 'transcription_translation' : 'transcription';
        return [
            on(editingSummary) && 'summary', on(editingNotes) && 'notes',
            (on(asrEditorSession) || on(showTextEditorModal)) && shown, on(showSpeakerModal) && 'transcription',
        ].filter(Boolean);
    };

    const check = async () => {
        const recording = selectedRecording.value;
        if (running || document.visibilityState !== 'visible' || Date.now() - last < PAUSE_MS) return;
        if (!recording || !recording.text_versions || recording.incognito || currentView.value !== 'detail'
            || isInProgressStatus(recording.status)) return;
        running = true;
        last = Date.now();
        try {
            const response = await fetch(`/recording/${recording.id}/status`);
            if (!response.ok) return;
            const { updated_at: updatedAt } = await response.json();
            if (!updatedAt || updatedAt === recording.updated_at || selectedRecording.value !== recording) return;
            const open = edited();
            if (open.length) {
                // Loaded only for the comparison; the page is not changed
                if (told === updatedAt) return;
                const full = await (await fetch(`/api/recordings/${recording.id}`)).json();
                told = updatedAt;
                if (full.text_versions && open.some((field) => full.text_versions[field] !== recording.text_versions[field])) {
                    showToast(t('textChanged.whileEditing'), 'fa-exclamation-circle', 8000, 'info');
                }
                return;
            }
            const before = recording.text_versions;
            const full = await reloadRecording(recording.id, {
                recordings,
                // An editor that was opened meanwhile keeps its recording
                selectedRecording: {
                    get value() { return edited().length ? null : selectedRecording.value; },
                    set value(next) { selectedRecording.value = next; },
                },
            });
            if (full && full.text_versions && selectedRecording.value?.id === full.id
                && TEXTS.some((field) => full.text_versions[field] !== before[field])) {
                if (utils.onChatContextChanged) utils.onChatContextChanged('recording');
                showToast(t('textChanged.updated'), 'fa-sync-alt', 4000, 'info');
            }
        } catch (error) {
            // Offline: the next return to the page tries again
        } finally {
            running = false;
        }
    };

    const watchForChanges = () => {
        document.addEventListener('visibilitychange', check);
        window.addEventListener('focus', check);
    };
    return { checkForChanges: check, watchForChanges };
}
