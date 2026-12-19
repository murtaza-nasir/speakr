import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import { useTranscription } from './transcription.js';

const ref = (value) => ({ value });

function setup({ transcription, saveOk = true, metadata = false, flags = {}, translation = false } = {}) {
    const opened = [];
    const errors = [];
    const requests = [];
    globalThis.window = {};
    globalThis.document = { querySelector: () => null };
    globalThis.fetch = async (url, options) => {
        requests.push({ url, body: JSON.parse(options.body) });
        return { ok: saveOk, json: async () => (saveOk ? { success: true } : { error: 'No access' }) };
    };
    const recording = metadata
        ? { id: 5, status: 'COMPLETED', ...flags }
        : { id: 5, transcription };
    const state = {
        showTextEditorModal: ref(false),
        selectedRecording: ref(recording),
        viewingTranslation: ref(translation),
        editingTranscriptionContent: ref(''),
        recordings: ref([recording]),
    };
    const utils = { showToast() {}, setGlobalError: (m) => errors.push(m), openAsrEditorModal: () => opened.push('segments') };
    return { state, utils, api: useTranscription(state, utils), opened, errors, requests, recording };
}

describe('opening the transcript editor', () => {
    let saved;
    beforeEach(() => { saved = { window: globalThis.window, document: globalThis.document, fetch: globalThis.fetch }; });
    afterEach(() => { Object.assign(globalThis, saved); });

    it('opens the segment editor for a transcript with segments', () => {
        const { state, api, opened } = setup({ transcription: JSON.stringify([{ speaker: 'A', sentence: 'hi' }]) });
        api.openTranscriptionEditor();
        expect(opened).toEqual(['segments']);
        expect(state.showTextEditorModal.value).toBe(false);
    });

    it('opens the text editor for plain text and for other JSON', () => {
        for (const transcription of ['Speaker 1: hello', '{"text": "hello"}']) {
            const { state, api, opened } = setup({ transcription });
            api.openTranscriptionEditor();
            expect(opened).toEqual([]);
            expect(state.showTextEditorModal.value).toBe(true);
            expect(state.editingTranscriptionContent.value).toBe(transcription);
        }
    });

    it('saves the text and closes', async () => {
        const { state, api, requests } = setup({ transcription: 'old' });
        api.openTranscriptionEditor();
        state.editingTranscriptionContent.value = 'new';
        await api.saveTranscription();
        expect(requests).toEqual([{ url: '/recording/5/update_transcription', body: { transcription: 'new' } }]);
        expect(state.selectedRecording.value.transcription).toBe('new');
        expect(state.showTextEditorModal.value).toBe(false);
    });

    it('stays open with the text when the save fails', async () => {
        const { state, api, errors } = setup({ transcription: 'old', saveOk: false });
        api.openTranscriptionEditor();
        state.editingTranscriptionContent.value = 'new';
        await api.saveTranscription();
        expect(errors.length).toBe(1);
        expect(state.showTextEditorModal.value).toBe(true);
        expect(state.editingTranscriptionContent.value).toBe('new');
        expect(await api.saveTranscriptionContent('x')).toBe(false);
    });

    it('loads the full record before opening the editor from metadata', async () => {
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        const full = { id: 5, status: 'COMPLETED', transcription: JSON.stringify([{ speaker: 'A', sentence: 'hi' }]) };
        const { state, utils, api, opened } = setup({ metadata: true, flags: { has_transcription: true } });
        utils.ensureFullTranscript = async () => {
            await gate;
            state.selectedRecording.value = full;
            return full;
        };

        const pending = api.openTranscriptionEditor();
        await Promise.resolve();
        expect(opened).toEqual([]);
        expect(state.showTextEditorModal.value).toBe(false);
        expect(state.editingTranscriptionContent.value).toBe('');
        finish();
        await pending;
        expect(opened).toEqual(['segments']);
    });

    it('opens a translation loaded from metadata', async () => {
        const full = { id: 5, status: 'COMPLETED', transcription: 'text', transcription_translation: 'Salut' };
        const { state, utils, api, opened } = setup({
            metadata: true, flags: { has_transcription_translation: true }, translation: true,
        });
        utils.ensureFullTranscript = async () => {
            state.selectedRecording.value = full;
            return full;
        };

        await api.openTranscriptionEditor();
        expect(opened).toEqual([]);
        expect(state.showTextEditorModal.value).toBe(true);
        expect(state.editingTranscriptionContent.value).toBe('Salut');
    });

    it('does not open the editor when another recording was selected while metadata loaded', async () => {
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        const { state, utils, api, opened } = setup({ metadata: true, flags: { has_transcription: true } });
        utils.ensureFullTranscript = async () => {
            await gate;
            return { id: 5, transcription: 'full' };
        };

        const pending = api.openTranscriptionEditor();
        await Promise.resolve();
        state.selectedRecording.value = { id: 6, status: 'COMPLETED', transcription: 'other' };
        finish();
        await pending;
        expect(opened).toEqual([]);
        expect(state.showTextEditorModal.value).toBe(false);
        expect(state.editingTranscriptionContent.value).toBe('');
    });

    it('does not open the editor when the language changed while metadata loaded', async () => {
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        const { state, utils, api, opened } = setup({
            metadata: true, flags: { has_transcription_translation: true },
        });
        utils.ensureFullTranscript = async () => {
            await gate;
            return { id: 5, transcription: 'full', transcription_translation: 'Salut' };
        };

        const pending = api.openTranscriptionEditor();
        await Promise.resolve();
        state.viewingTranslation.value = true;
        finish();
        await pending;
        expect(opened).toEqual([]);
        expect(state.showTextEditorModal.value).toBe(false);
        expect(state.editingTranscriptionContent.value).toBe('');
    });

    it('does not open the editor when the full record could not be loaded', async () => {
        const { state, utils, api, opened } = setup({ metadata: true, flags: { has_transcription: true } });
        utils.ensureFullTranscript = async () => null;

        await api.openTranscriptionEditor();
        expect(opened).toEqual([]);
        expect(state.showTextEditorModal.value).toBe(false);
        expect(state.editingTranscriptionContent.value).toBe('');
    });

    it('keeps a metadata record as metadata when saving its text or translation', async () => {
        const { state, api, requests, recording } = setup({
            metadata: true,
            flags: { has_transcription: true, has_transcription_translation: false, has_translation: false },
        });

        expect(await api.saveTranscriptionContent('new')).toBe(true);
        expect(requests[0]).toEqual({ url: '/recording/5/update_transcription', body: { transcription: 'new' } });
        expect('transcription' in state.selectedRecording.value).toBe(false);
        expect('transcription' in recording).toBe(false);
        expect(state.selectedRecording.value.has_transcription).toBe(true);

        state.viewingTranslation.value = true;
        expect(await api.saveTranscriptionContent('nouveau')).toBe(true);
        expect(requests[1]).toEqual({ url: '/recording/5/update_transcription', body: { transcription_translation: 'nouveau' } });
        expect('transcription_translation' in state.selectedRecording.value).toBe(false);
        expect('transcription' in state.recordings.value[0]).toBe(false);
        expect(state.selectedRecording.value.has_transcription_translation).toBe(true);
        expect(state.selectedRecording.value.has_translation).toBe(true);

        expect(await api.saveTranscriptionContent('')).toBe(true);
        expect(state.selectedRecording.value.has_transcription_translation).toBe(false);
        expect(state.selectedRecording.value.has_translation).toBe(false);
        expect('transcription_translation' in state.selectedRecording.value).toBe(false);
    });

    it('keeps a light row without metadata flags from gaining transcript fields on save', async () => {
        const { state, api } = setup({ metadata: true, flags: {} });

        expect(await api.saveTranscriptionContent('new')).toBe(true);
        expect('transcription' in state.selectedRecording.value).toBe(false);
        expect(state.selectedRecording.value.has_transcription).toBe(true);
    });

    it('waits for the full record before saving and updates all copies', async () => {
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        const full = { id: 5, status: 'COMPLETED', transcription: 'old', transcription_translation: 'old translation' };
        const { state, utils, api, requests } = setup({ metadata: true, flags: { has_transcription: true } });
        utils.ensureFullTranscript = async () => {
            await gate;
            state.selectedRecording.value = full;
            state.recordings.value[0] = full;
            return full;
        };

        const pending = api.saveTranscriptionContent('new');
        await Promise.resolve();
        expect(requests).toEqual([]);
        finish();
        expect(await pending).toBe(true);
        expect(requests).toEqual([{ url: '/recording/5/update_transcription', body: { transcription: 'new' } }]);
        expect(full.transcription).toBe('new');
        expect(state.recordings.value[0].transcription).toBe('new');
    });

    it('does not save when the recording was changed while the full record loaded', async () => {
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        const { state, utils, api, requests } = setup({ metadata: true, flags: { has_transcription: true } });
        utils.ensureFullTranscript = async () => {
            await gate;
            return { id: 5, transcription: 'full' };
        };

        const pending = api.saveTranscriptionContent('new');
        await Promise.resolve();
        state.selectedRecording.value = { id: 6, status: 'COMPLETED', transcription: 'other' };
        finish();
        expect(await pending).toBe(false);
        expect(requests).toEqual([]);
    });

    it('does not save when the language changed while the full record loaded', async () => {
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        const { state, utils, api, requests } = setup({ metadata: true, flags: { has_transcription: true } });
        utils.ensureFullTranscript = async () => {
            await gate;
            return { id: 5, transcription: 'full', transcription_translation: 'Salut' };
        };

        const pending = api.saveTranscriptionContent('new');
        await Promise.resolve();
        state.viewingTranslation.value = true;
        finish();
        expect(await pending).toBe(false);
        expect(requests).toEqual([]);
    });
});
