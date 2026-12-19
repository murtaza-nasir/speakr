/**
 * The speaker dialog needs the whole transcript. On the recording page a
 * metadata record has no text, so opening the dialog waits for the full
 * record (and never opens on a stale selection).
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useSpeakers } from './speakers.js';

const ref = (value) => ({ value });

function setup(recording, ensureFullTranscript = null) {
    const base = {
        selectedRecording: ref(recording),
        recordings: ref([recording]),
        showSpeakerModal: ref(false),
        speakerModalTab: ref('speakers'),
        showAddSpeakerModal: ref(false),
        showEditTextModal: ref(false),
        speakerMap: ref({}),
        speakerColorMap: ref({}),
        modalSpeakers: ref([]),
        regenerateSummaryAfterSpeakerUpdate: ref(true),
        newSpeakerName: ref(''),
        newSpeakerIsMe: ref(false),
        newSpeakerSuggestions: ref([]),
        loadingNewSpeakerSuggestions: ref(false),
        showNewSpeakerSuggestions: ref(false),
        editingSegmentIndex: ref(null),
        editingSpeakerIndex: ref(null),
        editedText: ref(''),
        editedTranscriptData: ref(null),
        isAutoIdentifying: ref(false),
        currentUserName: ref('Me'),
        voiceSuggestions: ref({}),
        loadingVoiceSuggestions: ref(false),
    };
    const state = new Proxy(base, { get: (t, k) => (k in t ? t[k] : (t[k] = ref(null))) });
    const utils = { showToast: vi.fn(), setGlobalError: vi.fn() };
    if (ensureFullTranscript) utils.ensureFullTranscript = ensureFullTranscript;
    return { state, utils, api: useSpeakers(state, utils, {}) };
}

const fullFor = (id) => ({
    id,
    status: 'COMPLETED',
    transcription: JSON.stringify([
        { speaker: 'SPEAKER_00', sentence: 'Hi' },
        { speaker: 'SPEAKER_01', sentence: 'Yo' },
    ]),
});

describe('opening the speaker dialog from metadata', () => {
    let globals;
    beforeEach(() => {
        globals = {
            Vue: globalThis.Vue, window: globalThis.window,
            document: globalThis.document, fetch: globalThis.fetch,
        };
        globalThis.Vue = {
            nextTick: async () => {},
            ref,
            computed: (fn) => ({ get value() { return fn(); } }),
            watch: () => {},
        };
        globalThis.window = {};
        globalThis.document = { querySelector: () => null };
        globalThis.fetch = vi.fn(async () => ({ ok: true, json: async () => ({ success: true, suggestions: {} }) }));
    });
    afterEach(() => {
        for (const [name, value] of Object.entries(globals)) {
            if (value === undefined) delete globalThis[name];
            else globalThis[name] = value;
        }
    });

    it('loads the full transcript before opening on a metadata record', async () => {
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        const metadata = { id: 7, status: 'COMPLETED', has_transcription: true, has_transcription_translation: false };
        const { state, utils, api } = setup(metadata);
        utils.ensureFullTranscript = vi.fn(async () => {
            await gate;
            const full = fullFor(7);
            state.selectedRecording.value = full;
            state.recordings.value[0] = full;
            return full;
        });

        const pending = api.openSpeakerModal();
        await Promise.resolve();
        expect(state.showSpeakerModal.value).toBe(false);
        // A second click while loading does not start another load
        expect(api.openSpeakerModal()).toBeUndefined();
        expect(utils.ensureFullTranscript).toHaveBeenCalledTimes(1);
        finish();
        await pending;
        expect(state.showSpeakerModal.value).toBe(true);
        expect(state.modalSpeakers.value).toEqual(['SPEAKER_00', 'SPEAKER_01']);
        expect(state.speakerMap.value.SPEAKER_00.color).toBe('speaker-color-1');
        expect(state.speakerMap.value.SPEAKER_01.color).toBe('speaker-color-2');
    });

    it('does not open when the recording changed while the full transcript loaded', async () => {
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        const metadata = { id: 7, status: 'COMPLETED', has_transcription: true };
        const { state, utils, api } = setup(metadata);
        utils.ensureFullTranscript = vi.fn(async () => {
            await gate;
            return fullFor(7);
        });

        const pending = api.openSpeakerModal();
        await Promise.resolve();
        state.selectedRecording.value = { id: 8, status: 'COMPLETED', has_transcription: true };
        finish();
        await pending;
        expect(state.showSpeakerModal.value).toBe(false);
        expect(state.modalSpeakers.value).toEqual([]);
    });

    it('does not open when the full transcript did not arrive', async () => {
        const metadata = { id: 7, status: 'COMPLETED', has_transcription: true };
        const { state, utils, api } = setup(metadata);
        utils.ensureFullTranscript = vi.fn(async () => null);

        await api.openSpeakerModal();
        expect(state.showSpeakerModal.value).toBe(false);
        expect(state.modalSpeakers.value).toEqual([]);
    });

    it('refuses to open while the run replacing the transcript is in progress', () => {
        const metadata = { id: 7, status: 'PROCESSING', has_transcription: true };
        const { state, utils, api } = setup(metadata, vi.fn());
        const result = api.openSpeakerModal();
        expect(result).toBeUndefined();
        expect(utils.ensureFullTranscript).not.toHaveBeenCalled();
        expect(state.showSpeakerModal.value).toBe(false);
        expect(utils.showToast.mock.calls[0][3]).toBe('info');
    });

    it('opens a full record straight away', () => {
        const full = fullFor(7);
        const { state, api } = setup(full, vi.fn());

        expect(api.openSpeakerModal()).toBeUndefined();
        expect(state.showSpeakerModal.value).toBe(true);
        expect(state.modalSpeakers.value).toEqual(['SPEAKER_00', 'SPEAKER_01']);
    });
});
