import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useRecordingRefresh } from './recording-refresh.js';

const ref = (value) => ({ value });
const texts = (summary) => ({ transcription: 't', transcription_translation: '', summary, notes: 'n' });

describe('coming back to the page', () => {
    let server, state, toasts, api, now;
    beforeEach(() => {
        now = 1e6;
        vi.spyOn(Date, 'now').mockImplementation(() => now);
        vi.stubGlobal('document', { visibilityState: 'visible' });
        server = { id: 5, status: 'COMPLETED', updated_at: 'u1', summary: 'one', text_versions: texts('s1') };
        vi.stubGlobal('fetch', vi.fn(async (url) => ({ ok: true, json: async () => (url.endsWith('/status') ? { updated_at: server.updated_at } : { ...server }) })));
        const recording = { ...server };
        state = {
            selectedRecording: ref(recording), recordings: ref([recording]), currentView: ref('detail'), editingSummary: ref(false),
            editingNotes: ref(false), asrEditorSession: ref(null), showTextEditorModal: ref(false), showSpeakerModal: ref(false),
            viewingTranslation: ref(false),
        };
        toasts = [];
        api = useRecordingRefresh(state, { t: (key) => key, showToast: (message) => toasts.push(message) });
    });
    afterEach(() => { vi.unstubAllGlobals(); vi.restoreAllMocks(); });
    const change = (updated, summary, version) => Object.assign(server, { updated_at: updated, summary, text_versions: texts(version) });
    const back = async () => { now += 10000; await api.checkForChanges(); };

    it('asks for the time of the last change only, while nothing changed', async () => {
        await back();
        expect(fetch.mock.calls.map((c) => c[0])).toEqual(['/recording/5/status']);
        expect(toasts).toEqual([]);
    });

    it('shows a newer text and says so', async () => {
        change('u2', 'two', 's2');
        await back();
        expect(state.selectedRecording.value.summary).toBe('two');
        expect(state.recordings.value[0].summary).toBe('two');
        expect(toasts).toEqual(['textChanged.updated']);
    });

    it('says nothing when no text changed', async () => {
        change('u2', 'one', 's1');
        await back();
        expect(state.selectedRecording.value.updated_at).toBe('u2');
        expect(toasts).toEqual([]);
    });

    it('changes nothing under an open editor and tells once', async () => {
        state.editingSummary.value = true;
        const open = state.selectedRecording.value;
        change('u2', 'two', 's2');
        await back();
        await back();
        expect(state.selectedRecording.value).toBe(open);
        expect(open.summary).toBe('one');
        expect(toasts).toEqual(['textChanged.whileEditing']);
    });

    it('does not mention a text that is not being edited', async () => {
        state.editingNotes.value = true;
        change('u2', 'two', 's2');
        await back();
        expect(toasts).toEqual([]);
    });

    it('is quiet in the background, right after a check, while processing and for incognito', async () => {
        document.visibilityState = 'hidden';
        await back();
        document.visibilityState = 'visible';
        state.selectedRecording.value.status = 'PROCESSING';
        await back();
        state.selectedRecording.value.status = 'COMPLETED';
        state.selectedRecording.value.incognito = true;
        await back();
        expect(fetch).not.toHaveBeenCalled();
        state.selectedRecording.value.incognito = false;
        await back();
        await api.checkForChanges();
        expect(fetch).toHaveBeenCalledTimes(1);
    });
});
