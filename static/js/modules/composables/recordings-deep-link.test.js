/**
 * A link to a recording outside the loaded list fetches its metadata once
 * (#724). selectRecordingById fetches the metadata record that is not in the
 * list and passes it to selectRecording as hydrated, so the detail is not
 * requested again. The full transcript is fetched only when it is needed.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useRecordings } from './recordings.js';

const ref = (value) => ({ value });

function setup(overrides = {}) {
    const base = {
        recordings: ref([]), selectedRecording: ref(null), currentView: ref('list'),
        isRecording: ref(false), audioBlobURL: ref(null), speakerColorMap: ref({}),
        incognitoRecording: ref(null), availableSpeakers: ref([]), uploadQueue: ref([]),
        isMobileScreen: ref(false), showUploadModal: ref(false),
        ...overrides
    };
    const state = new Proxy(base, { get: (t, k) => (k in t ? t[k] : (t[k] = ref(null))) });
    const utils = { setGlobalError: vi.fn(), showToast: vi.fn() };
    return { state, utils, composable: useRecordings(state, utils, {}) };
}

function memoryStorage() {
    const data = new Map();
    return {
        getItem: (k) => (data.has(k) ? data.get(k) : null),
        setItem: (k, v) => data.set(k, String(v)),
        removeItem: (k) => data.delete(k)
    };
}

const metadataUrl = (id) => `/api/recordings/${id}?include=metadata`;
const metadataCalls = (id) => globalThis.fetch.mock.calls.filter(([url]) => url === metadataUrl(id));

beforeEach(() => {
    globalThis.window = { confirmDialog: vi.fn() };
    globalThis.sessionStorage = memoryStorage();
    globalThis.localStorage = memoryStorage();
    globalThis.fetch = vi.fn(async (url) => {
        const id = Number(url.replace(/^\/api\/recordings\//, '').split('?')[0]);
        const body = url.includes('include=metadata')
            ? { id, title: 'Metadata', status: 'COMPLETED', has_transcription: true, has_transcription_translation: false }
            : { id, title: 'Full', status: 'COMPLETED', transcription: 'text' };
        return { ok: true, json: async () => body };
    });
});

afterEach(() => {
    vi.restoreAllMocks();
    for (const name of ['window', 'sessionStorage', 'localStorage', 'fetch']) delete globalThis[name];
});

describe('deep link to a recording', () => {
    it('fetches a recording outside the loaded list once', async () => {
        const { state, utils, composable } = setup();

        expect(await composable.selectRecordingById(42)).toBe(true);

        expect(metadataCalls(42)).toHaveLength(1);
        expect(state.selectedRecording.value).toMatchObject({
            id: 42, title: 'Metadata', has_transcription: true, has_transcription_translation: false,
        });
        expect('transcription' in state.selectedRecording.value).toBe(false);
        expect(state.currentView.value).toBe('detail');
        expect(utils._hydratingSelectedRecording).toBe(false);
    });

    it('still fetches the metadata record of a recording from the list', async () => {
        const { state, composable } = setup({ recordings: ref([{ id: 7, title: 'Row' }]) });

        expect(await composable.selectRecordingById(7)).toBe(true);

        expect(metadataCalls(7)).toHaveLength(1);
        expect(state.selectedRecording.value.title).toBe('Metadata');
        expect(state.recordings.value[0].title).toBe('Metadata');
        expect('transcription' in state.selectedRecording.value).toBe(false);
    });

    it('fetches the metadata record on a plain selection', async () => {
        const { state, composable } = setup();

        await composable.selectRecording({ id: 9, title: 'Row' });

        expect(metadataCalls(9)).toHaveLength(1);
        expect(state.selectedRecording.value.title).toBe('Metadata');
        expect('transcription' in state.selectedRecording.value).toBe(false);
    });

    it('fetches the full record only when the transcript is needed', async () => {
        const { state, composable } = setup({ recordings: ref([{ id: 7, title: 'Row' }]) });

        await composable.selectRecording({ id: 7, title: 'Row' });
        expect(state.selectedRecording.value.transcription).toBeUndefined();
        expect(globalThis.fetch.mock.calls.filter(([url]) => url === '/api/recordings/7')).toHaveLength(0);

        const full = await composable.ensureFullTranscript();

        expect(full.transcription).toBe('text');
        expect(state.selectedRecording.value.transcription).toBe('text');
        expect(state.recordings.value[0].transcription).toBe('text');
        expect(globalThis.fetch.mock.calls.filter(([url]) => url === '/api/recordings/7')).toHaveLength(1);
    });
});
