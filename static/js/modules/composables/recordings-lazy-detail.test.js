/**
 * The recording page opens metadata (no transcript) and loads the full record
 * only on demand. These tests cover the failure states, stale answers and the
 * shared full-record request that actions needing the whole transcript await.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useRecordings } from './recordings.js';

const ref = (value) => ({ value });

function setup(overrides = {}) {
    const base = {
        recordings: ref([]), selectedRecording: ref(null), currentView: ref('list'),
        isRecording: ref(false), audioBlobURL: ref(null), speakerColorMap: ref({}),
        incognitoRecording: ref(null), availableSpeakers: ref([]), uploadQueue: ref([]),
        currentPage: ref(1), perPage: ref(25), totalRecordings: ref(0), totalPages: ref(1),
        hasNextPage: ref(false), hasPrevPage: ref(false),
        isMobileScreen: ref(false), showUploadModal: ref(false),
        recordingDetailError: ref(null),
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
        removeItem: (k) => data.delete(k),
    };
}

const reply = (body, status = 200) => ({ ok: status >= 200 && status < 300, status, json: async () => body });
const metadata = (id, flags = {}) => ({
    id, title: 'Metadata', status: 'COMPLETED',
    has_transcription: true, has_transcription_translation: false, ...flags,
});
const fullRecord = (id, transcription = 'text') => ({
    id, title: 'Full', status: 'COMPLETED', transcription,
});

beforeEach(() => {
    globalThis.window = { confirmDialog: vm => vm, i18n: { t: (key) => key } };
    globalThis.sessionStorage = memoryStorage();
    globalThis.localStorage = memoryStorage();
});

afterEach(() => {
    vi.restoreAllMocks();
    for (const name of ['window', 'sessionStorage', 'localStorage', 'fetch']) delete globalThis[name];
});

describe('selecting a recording by its metadata', () => {
    it('records a failed metadata fetch and clears the error on a later selection', async () => {
        globalThis.fetch = vi.fn()
            .mockResolvedValueOnce(reply({ error: 'No access' }, 403))
            .mockResolvedValueOnce(reply(metadata(7)));
        const { state, composable } = setup();

        await composable.selectRecording({ id: 5, title: 'Row' });
        expect(state.recordingDetailError.value).toBe('errors.loadRecordingsFailed');
        expect('transcription' in state.selectedRecording.value).toBe(false);

        await composable.selectRecording({ id: 7, title: 'Row' });
        expect(state.recordingDetailError.value).toBe(null);
        expect(state.selectedRecording.value.id).toBe(7);
    });

    it('keeps the error message of a refused metadata fetch', async () => {
        globalThis.fetch = vi.fn().mockRejectedValueOnce(new Error('network down'));
        const { state, composable } = setup();

        await composable.selectRecording({ id: 5, title: 'Row' });
        expect(state.recordingDetailError.value).toBe('network down');
    });

    it('ignores a metadata answer that arrives after another recording was selected', async () => {
        let finishFirst;
        const firstGate = new Promise((resolve) => { finishFirst = resolve; });
        globalThis.fetch = vi.fn(async (url) => {
            if (url.includes('/recordings/1?')) {
                await firstGate;
                return reply(metadata(1));
            }
            return reply(metadata(2));
        });
        const { state, composable } = setup();

        const first = composable.selectRecording({ id: 1, title: 'One' });
        await composable.selectRecording({ id: 2, title: 'Two' });
        expect(state.selectedRecording.value.id).toBe(2);
        finishFirst();
        await first;
        expect(state.selectedRecording.value.id).toBe(2);
        expect(state.recordingDetailError.value).toBe(null);
    });

    it('ignores a failed metadata fetch for a recording no longer selected', async () => {
        let failFirst;
        const first = new Promise((resolve, reject) => { failFirst = () => reject(new Error('late failure')); });
        globalThis.fetch = vi.fn((url) => {
            if (url.includes('/recordings/1?')) return first;
            return Promise.resolve(reply(metadata(2)));
        });
        const { state, composable } = setup();

        const opening = composable.selectRecording({ id: 1, title: 'One' });
        await composable.selectRecording({ id: 2, title: 'Two' });
        failFirst();
        await opening;
        expect(state.selectedRecording.value.id).toBe(2);
        expect(state.recordingDetailError.value).toBe(null);
    });

    it('does not replace an already full record with a late metadata answer', async () => {
        let resolveMeta;
        const metaGate = new Promise((resolve) => { resolveMeta = resolve; });
        globalThis.fetch = vi.fn(async () => metaGate.then(() => reply(metadata(5))));
        const { state, composable } = setup({ recordings: ref([{ id: 5, title: 'Row' }]) });

        const opening = composable.selectRecording({ id: 5, title: 'Row' });
        await Promise.resolve();
        const full = fullRecord(5);
        state.selectedRecording.value = full;
        resolveMeta();
        await opening;
        expect(state.selectedRecording.value).toBe(full);
    });
});

describe('loading the full record for the transcript', () => {
    it('shares one request between concurrent callers and updates the selected recording and list row', async () => {
        const calls = [];
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        const meta = metadata(7);
        const full = fullRecord(7);
        globalThis.fetch = vi.fn(async (url) => {
            calls.push(url);
            if (url.includes('include=metadata')) return reply(meta);
            await gate;
            return reply(full);
        });
        const { state, composable } = setup({ recordings: ref([{ id: 7, title: 'Row' }]) });
        await composable.selectRecording({ id: 7, title: 'Row' });

        const first = composable.ensureFullTranscript();
        const second = composable.ensureFullTranscript();
        finish();
        const [a, b] = await Promise.all([first, second]);
        expect(a).toBe(full);
        expect(b).toBe(full);
        expect(calls.filter((url) => url === '/api/recordings/7')).toHaveLength(1);
        expect(state.selectedRecording.value).toBe(full);
        expect(state.recordings.value[0]).toBe(full);
    });

    it('does not apply a late full record to a recording that is no longer selected', async () => {
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        globalThis.fetch = vi.fn(async (url) => {
            if (url.includes('/recordings/7') && !url.includes('include=metadata')) {
                await gate;
                return reply(fullRecord(7));
            }
            if (url.includes('/recordings/7?')) return reply(metadata(7));
            return reply(metadata(8));
        });
        const { state, composable } = setup();
        await composable.selectRecording({ id: 7, title: 'Row' });

        const pending = composable.ensureFullTranscript();
        await composable.selectRecording({ id: 8, title: 'Other' });
        finish();
        expect(await pending).toBe(null);
        expect(state.selectedRecording.value.id).toBe(8);
        expect('transcription' in state.selectedRecording.value).toBe(false);
    });

    it('returns null when the full record fails and leaves the metadata in place', async () => {
        globalThis.fetch = vi.fn(async (url) => {
            if (url.includes('include=metadata')) return reply(metadata(7));
            return reply({ error: 'No access' }, 403);
        });
        const { state, composable } = setup();
        await composable.selectRecording({ id: 7, title: 'Row' });
        const before = state.selectedRecording.value;

        expect(await composable.ensureFullTranscript()).toBe(null);
        expect(state.selectedRecording.value).toBe(before);
        expect('transcription' in state.selectedRecording.value).toBe(false);
    });

    it('returns immediately for full, incognito and missing recordings', async () => {
        globalThis.fetch = vi.fn();
        const { state, composable } = setup();
        expect(await composable.ensureFullTranscript()).toBe(null);

        const full = fullRecord(9);
        state.selectedRecording.value = full;
        expect(await composable.ensureFullTranscript()).toBe(full);

        const incognito = { id: 'incognito', incognito: true, transcription: 'stay local' };
        state.selectedRecording.value = incognito;
        expect(await composable.ensureFullTranscript()).toBe(incognito);
        expect(globalThis.fetch).not.toHaveBeenCalled();
    });

    it('keeps a full record that arrived while the metadata request was in flight', async () => {
        globalThis.fetch = vi.fn(async (url) => {
            if (url.includes('include=metadata')) return reply(metadata(7));
            return reply(fullRecord(7));
        });
        const { state, composable } = setup();
        await composable.selectRecording({ id: 7, title: 'Row' });
        const metadataRecord = state.selectedRecording.value;
        const full = fullRecord(7);
        state.selectedRecording.value = full;
        expect(await composable.ensureFullTranscript()).toBe(full);
        expect(state.selectedRecording.value).toBe(full);
        expect(metadataRecord).not.toBe(full);
    });
});
