/**
 * The list and detail fetches revalidate with the ETag the server sent and
 * reuse the last body when the answer is 304.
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

const jsonResponse = (data, etag) => ({
    ok: true,
    status: 200,
    headers: { get: (name) => (name === 'ETag' ? etag : null) },
    json: async () => data
});

beforeEach(() => {
    globalThis.window = { confirmDialog: vi.fn(), i18n: { t: (key) => key } };
    globalThis.sessionStorage = memoryStorage();
    globalThis.localStorage = memoryStorage();
});

afterEach(() => {
    vi.restoreAllMocks();
    for (const name of ['window', 'sessionStorage', 'localStorage', 'fetch']) delete globalThis[name];
});

describe('conditional requests for the recording list', () => {
    it('sends If-None-Match and reuses the cached page on 304', async () => {
        const page = { recordings: [{ id: 1, title: 'One' }], pagination: { total: 1 } };
        globalThis.fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse(page, 'W/"page-1"'))
            .mockResolvedValueOnce({ ok: false, status: 304, headers: { get: () => null }, json: vi.fn() });
        const { composable } = setup();

        expect(await composable.fetchRecordingsPage({ page: 1 })).toBe(page);
        expect(globalThis.fetch.mock.calls[0]).toHaveLength(1);

        expect(await composable.fetchRecordingsPage({ page: 1 })).toBe(page);
        expect(globalThis.fetch.mock.calls[1][1].headers['If-None-Match']).toBe('W/"page-1"');
    });

    it('bounds the number of cached pages', async () => {
        let calls = 0;
        globalThis.fetch = vi.fn(async () => {
            calls += 1;
            return jsonResponse({ recordings: [{ id: calls }] }, `W/"page-${calls}"`);
        });
        const { composable } = setup();
        for (let page = 1; page <= 51; page += 1) {
            await composable.fetchRecordingsPage({ page });
        }
        await composable.fetchRecordingsPage({ page: 1 });
        expect(globalThis.fetch.mock.calls.at(-1)).toHaveLength(1);
    });

    it('replaces the cached page and tag after a new 200', async () => {
        const first = { recordings: [{ id: 1, title: 'One' }] };
        const second = { recordings: [{ id: 1, title: 'Renamed' }] };
        globalThis.fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse(first, 'W/"page-1"'))
            .mockResolvedValueOnce(jsonResponse(second, 'W/"page-2"'))
            .mockResolvedValueOnce({ ok: false, status: 304, headers: { get: () => null }, json: vi.fn() });
        const { composable } = setup();

        await composable.fetchRecordingsPage({ page: 1 });
        expect(await composable.fetchRecordingsPage({ page: 1 })).toBe(second);
        expect(await composable.fetchRecordingsPage({ page: 1 })).toBe(second);
        expect(globalThis.fetch.mock.calls[2][1].headers['If-None-Match']).toBe('W/"page-2"');
    });
});

describe('conditional requests for the recording detail', () => {
    it('revalidates the detail and reuses it on 304', async () => {
        const full = { id: 5, title: 'Full', status: 'COMPLETED', transcription: 'text' };
        globalThis.fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse(full, 'W/"detail-1"'))
            .mockResolvedValueOnce({ ok: false, status: 304, headers: { get: () => null }, json: vi.fn() });
        const { state, composable } = setup();

        await composable.selectRecording({ id: 5, title: 'Row' });
        expect(state.selectedRecording.value).toEqual(full);

        await composable.selectRecording({ id: 5, title: 'Row' });
        expect(globalThis.fetch.mock.calls[1][1].headers['If-None-Match']).toBe('W/"detail-1"');
        expect(state.selectedRecording.value).toEqual(full);
    });

    it('drops a cached detail after the recording is no longer accessible', async () => {
        const full = { id: 5, title: 'Full', status: 'COMPLETED', transcription: 'text' };
        globalThis.fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse(full, 'W/"detail-1"'))
            .mockResolvedValueOnce({ ok: false, status: 404, headers: { get: () => null }, json: vi.fn() })
            .mockResolvedValueOnce(jsonResponse(full, 'W/"detail-1"'));
        const { composable } = setup();

        await composable.selectRecording({ id: 5, title: 'Row' });
        await composable.selectRecording({ id: 5, title: 'Row' });
        await composable.selectRecording({ id: 5, title: 'Row' });
        expect(globalThis.fetch.mock.calls[2]).toHaveLength(1);
    });
});
