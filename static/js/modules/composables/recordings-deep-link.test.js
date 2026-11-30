/**
 * A link to a recording outside the loaded list fetches its detail once (#724).
 *
 * selectRecordingById fetches the record that is not in the list and passes
 * it to selectRecording as hydrated, so the detail is not requested again.
 * A recording from the list is still fetched in full on selection.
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

const detailCalls = (id) => globalThis.fetch.mock.calls.filter(([url]) => url === `/api/recordings/${id}`);

beforeEach(() => {
    globalThis.window = { confirmDialog: vi.fn() };
    globalThis.sessionStorage = memoryStorage();
    globalThis.localStorage = memoryStorage();
    globalThis.fetch = vi.fn(async (url) => ({
        ok: true, json: async () => ({ id: Number(String(url).split('/').pop()), title: 'Full', status: 'COMPLETED', transcription: 'text' })
    }));
});

afterEach(() => {
    vi.restoreAllMocks();
    for (const name of ['window', 'sessionStorage', 'localStorage', 'fetch']) delete globalThis[name];
});

describe('deep link to a recording', () => {
    it('fetches a recording outside the loaded list once', async () => {
        const { state, utils, composable } = setup();

        expect(await composable.selectRecordingById(42)).toBe(true);

        expect(detailCalls(42)).toHaveLength(1);
        expect(state.selectedRecording.value).toMatchObject({ id: 42, title: 'Full', transcription: 'text' });
        expect(state.currentView.value).toBe('detail');
        expect(utils._hydratingSelectedRecording).toBe(false);
    });

    it('still fetches the full record of a recording from the list', async () => {
        const { state, composable } = setup({ recordings: ref([{ id: 7, title: 'Row' }]) });

        expect(await composable.selectRecordingById(7)).toBe(true);

        expect(detailCalls(7)).toHaveLength(1);
        expect(state.selectedRecording.value.title).toBe('Full');
        expect(state.recordings.value[0].title).toBe('Full');
    });

    it('fetches the full record on a plain selection', async () => {
        const { state, composable } = setup();

        await composable.selectRecording({ id: 9, title: 'Row' });

        expect(detailCalls(9)).toHaveLength(1);
        expect(state.selectedRecording.value.title).toBe('Full');
    });
});
