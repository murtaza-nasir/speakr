/**
 * Resetting a recording clears its stored transcript whether the open
 * recording is a full record (carries the text) or metadata (only flags).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useModals } from './modals.js';

const ref = (value) => ({ value });

function setup({ row, selected, response = { ok: true, body: { success: true } } }) {
    const base = {
        showResetModal: ref(true),
        recordingToReset: ref(row),
        recordings: ref([row]),
        selectedRecording: ref(selected),
    };
    const state = new Proxy(base, { get: (t, k) => (k in t ? t[k] : (t[k] = ref(null))) });
    const utils = { showToast: vi.fn(), setGlobalError: vi.fn() };
    globalThis.fetch = vi.fn(async () => ({
        ok: response.ok,
        json: async () => response.body,
    }));
    return { state, utils, api: useModals(state, utils) };
}

describe('resetting a recording with lazy transcripts', () => {
    let globals;
    beforeEach(() => {
        globals = { Vue: globalThis.Vue, window: globalThis.window, document: globalThis.document, fetch: globalThis.fetch };
        globalThis.Vue = { computed: (fn) => ({ get value() { return fn(); } }), ref };
        globalThis.window = {};
        globalThis.document = { querySelector: () => null };
    });
    afterEach(() => {
        for (const [name, value] of Object.entries(globals)) {
            if (value === undefined) delete globalThis[name];
            else globalThis[name] = value;
        }
    });

    it('clears the availability flags of metadata without adding transcript fields', async () => {
        const row = {
            id: 7, status: 'COMPLETED', summary: 'Old summary', title: 'Keep me',
            has_transcription: true, has_transcription_translation: true, has_translation: true,
        };
        const selected = {
            id: 7, status: 'COMPLETED', summary: 'Old summary', title: 'Keep me',
            has_transcription: true, has_transcription_translation: true, has_translation: true,
        };
        const { state, utils, api } = setup({ row, selected });

        await api.resetRecording();

        for (const record of [row, selected]) {
            expect(record.status).toBe('PENDING');
            expect(record.summary).toBe('');
            expect(record.title).toBe('Keep me');
            expect(record.has_transcription).toBe(false);
            expect(record.has_transcription_translation).toBe(false);
            expect(record.has_translation).toBe(false);
            expect('transcription' in record).toBe(false);
            expect('transcription_translation' in record).toBe(false);
        }
        expect(state.recordingToReset.value).toBe(null);
        expect(state.showResetModal.value).toBe(false);
        expect(utils.showToast).toHaveBeenCalledTimes(1);
        expect(utils.setGlobalError).not.toHaveBeenCalled();
    });

    it('clears the text of a full record', async () => {
        const row = { id: 7, status: 'COMPLETED', summary: 'Old summary', transcription: 'text', transcription_translation: 'translation' };
        const selected = { id: 7, status: 'COMPLETED', summary: 'Old summary', transcription: 'text', transcription_translation: 'translation' };
        setup({ row, selected }).api.resetRecording();

        await Promise.resolve();
        await Promise.resolve();

        for (const record of [row, selected]) {
            expect(record.status).toBe('PENDING');
            expect(record.summary).toBe('');
            expect(record.transcription).toBe('');
            expect(record.transcription_translation).toBe('');
        }
    });

    it('leaves the recording untouched when the reset request fails', async () => {
        const row = {
            id: 7, status: 'COMPLETED', summary: 'Old summary',
            has_transcription: true, has_transcription_translation: true, has_translation: true,
        };
        const selected = { ...row };
        const { utils, api } = setup({ row, selected, response: { ok: false, body: { error: 'No access' } } });

        await api.resetRecording();

        expect(row).toMatchObject({
            status: 'COMPLETED', summary: 'Old summary',
            has_transcription: true, has_transcription_translation: true, has_translation: true,
        });
        expect('transcription' in row).toBe(false);
        expect(selected.status).toBe('COMPLETED');
        expect(utils.setGlobalError).toHaveBeenCalledTimes(1);
    });
});
