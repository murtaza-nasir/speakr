/**
 * No transcript or speaker edit while the transcript is not ready.
 *
 * While this run's transcription will replace the transcript (STITCHING,
 * PENDING, QUEUED, PROCESSING), the transcript editor and the speaker dialog
 * do not open, and an info toast says why. SUMMARIZING, COMPLETED and FAILED
 * recordings open as before.
 */

import { beforeAll, describe, expect, it, vi } from 'vitest';
import { TRANSCRIPT_NOT_READY_STATUSES, isTranscriptNotReadyStatus } from '../utils/recording-status.js';

const ref = (value) => ({ value });
let useTranscription;

beforeAll(async () => {
    globalThis.Vue = { ref, computed: (fn) => ({ get value() { return fn(); } }), watch: () => {}, nextTick: async () => {} };
    globalThis.window = globalThis.window || {};
    ({ useTranscription } = await import('./transcription.js'));
});

function setup(status) {
    const state = {
        showTextEditorModal: ref(false),
        selectedRecording: ref({ id: 1, status, transcription: 'Plain text transcript' }),
        viewingTranslation: ref(false),
        editingTranscriptionContent: ref(''),
        recordings: ref([]),
    };
    const utils = { showToast: vi.fn(), setGlobalError: vi.fn(), openAsrEditorModal: vi.fn() };
    return { state, utils, api: useTranscription(state, utils) };
}

describe('the transcript edit lock', () => {
    it('covers the statuses whose transcription replaces the transcript', () => {
        expect([...TRANSCRIPT_NOT_READY_STATUSES]).toEqual(['STITCHING', 'PENDING', 'QUEUED', 'PROCESSING']);
        expect(isTranscriptNotReadyStatus('SUMMARIZING')).toBe(false);
        expect(isTranscriptNotReadyStatus('COMPLETED')).toBe(false);
    });

    for (const status of ['STITCHING', 'PENDING', 'QUEUED', 'PROCESSING']) {
        it(`keeps the editor closed while ${status}`, () => {
            const { state, utils, api } = setup(status);
            api.openTranscriptionEditor();
            expect(state.showTextEditorModal.value).toBe(false);
            expect(utils.showToast).toHaveBeenCalledTimes(1);
            expect(utils.showToast.mock.calls[0][0]).toBe('messages.transcriptNotReadyForEdit');
            expect(utils.showToast.mock.calls[0][3]).toBe('info');
        });
    }

    for (const status of ['SUMMARIZING', 'COMPLETED', 'FAILED']) {
        it(`opens the editor while ${status}`, () => {
            const { state, utils, api } = setup(status);
            api.openTranscriptionEditor();
            expect(state.showTextEditorModal.value).toBe(true);
            expect(utils.showToast).not.toHaveBeenCalled();
        });
    }
});
