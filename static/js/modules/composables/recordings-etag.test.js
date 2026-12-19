/**
 * The list and detail fetches revalidate with the ETag the server sent and
 * reuse the last body when the answer is 304. Every answer, 200 or 304, is a
 * new object: what the app does to one result never reaches a later one.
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

// A response as the browser gives it: the body can be read as text or as JSON.
const jsonResponse = (data, etag) => ({
    ok: true,
    status: 200,
    headers: { get: (name) => (name === 'ETag' ? etag : null) },
    text: async () => JSON.stringify(data),
    json: async () => JSON.parse(JSON.stringify(data))
});

const notModified = () => ({ ok: false, status: 304, headers: { get: () => null }, json: vi.fn(), text: vi.fn() });

const sentHeaders = (call) => (call[1] && call[1].headers) || {};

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
            .mockResolvedValueOnce(notModified());
        const { composable } = setup();

        expect(await composable.fetchRecordingsPage({ page: 1 })).toEqual(page);
        expect(sentHeaders(globalThis.fetch.mock.calls[0])['If-None-Match']).toBeUndefined();

        expect(await composable.fetchRecordingsPage({ page: 1 })).toEqual(page);
        expect(sentHeaders(globalThis.fetch.mock.calls[1])['If-None-Match']).toBe('W/"page-1"');
    });

    it('keeps both requests out of the HTTP cache of the browser', async () => {
        const page = { recordings: [], pagination: { total: 0 } };
        globalThis.fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse(page, 'W/"page-1"'))
            .mockResolvedValueOnce(notModified());
        const { composable } = setup();
        await composable.fetchRecordingsPage({ page: 1 });
        await composable.fetchRecordingsPage({ page: 1 });
        expect(globalThis.fetch.mock.calls.map((call) => call[1].cache)).toEqual(['no-store', 'no-store']);
    });

    it('hands out a new object each time, so a change to one result does not reach the next 304', async () => {
        const page = { recordings: [{ id: 1, title: 'One' }], pagination: { total: 1 } };
        globalThis.fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse(page, 'W/"page-1"'))
            .mockResolvedValue(notModified());
        const { composable } = setup();

        // The app puts a finished upload at the top of the list it was given
        // and edits a row in place.
        const first = await composable.fetchRecordingsPage({ q: 'tag:work' });
        first.recordings.unshift({ id: 99, title: 'Uploaded, does not match the filter' });
        first.recordings[1].title = 'Edited in place';
        first.pagination.total = 2;

        const second = await composable.fetchRecordingsPage({ q: 'tag:work' });
        expect(second).not.toBe(first);
        expect(second).toEqual(page);

        // The same holds for an object handed out on a 304.
        second.recordings.length = 0;
        expect(await composable.fetchRecordingsPage({ q: 'tag:work' })).toEqual(page);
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
        expect(sentHeaders(globalThis.fetch.mock.calls.at(-1))['If-None-Match']).toBeUndefined();
        await composable.fetchRecordingsPage({ page: 51 });
        expect(sentHeaders(globalThis.fetch.mock.calls.at(-1))['If-None-Match']).toBe('W/"page-51"');
    });

    it('replaces the cached page and tag after a new 200', async () => {
        const first = { recordings: [{ id: 1, title: 'One' }] };
        const second = { recordings: [{ id: 1, title: 'Renamed' }] };
        globalThis.fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse(first, 'W/"page-1"'))
            .mockResolvedValueOnce(jsonResponse(second, 'W/"page-2"'))
            .mockResolvedValueOnce(notModified());
        const { composable } = setup();

        await composable.fetchRecordingsPage({ page: 1 });
        expect(await composable.fetchRecordingsPage({ page: 1 })).toEqual(second);
        expect(await composable.fetchRecordingsPage({ page: 1 })).toEqual(second);
        expect(sentHeaders(globalThis.fetch.mock.calls[2])['If-None-Match']).toBe('W/"page-2"');
    });

    it('reads an answer without an ETag as before and sends no tag afterwards', async () => {
        const page = { recordings: [{ id: 1 }] };
        const plain = { ok: true, status: 200, headers: { get: () => null }, json: async () => page };
        globalThis.fetch = vi.fn().mockResolvedValue(plain);
        const { composable } = setup();
        expect(await composable.fetchRecordingsPage({ page: 1 })).toEqual(page);
        await composable.fetchRecordingsPage({ page: 1 });
        expect(sentHeaders(globalThis.fetch.mock.calls[1])['If-None-Match']).toBeUndefined();
    });

    it('reports the error of a refused request', async () => {
        globalThis.fetch = vi.fn().mockResolvedValue({
            ok: false, status: 500, headers: { get: () => null }, json: async () => ({ error: 'Server said no' })
        });
        const { composable } = setup();
        await expect(composable.fetchRecordingsPage({ page: 1 })).rejects.toThrow('Server said no');
    });
});

describe('conditional requests for the recording detail', () => {
    const detailId = (url) => Number(String(url).replace(/^\/api\/recordings\//, '').split('?')[0]);
    const metadataUrl = (id) => `/api/recordings/${id}?include=metadata`;

    it('revalidates the metadata detail and reuses it on 304', async () => {
        const meta = { id: 5, title: 'Metadata', status: 'COMPLETED', has_transcription: true };
        globalThis.fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse(meta, 'W/"meta-1"'))
            .mockResolvedValueOnce(notModified());
        const { state, composable } = setup();

        await composable.selectRecording({ id: 5, title: 'Row' });
        expect(globalThis.fetch.mock.calls[0][0]).toBe(metadataUrl(5));
        expect(state.selectedRecording.value).toEqual(meta);

        await composable.selectRecording({ id: 5, title: 'Row' });
        expect(sentHeaders(globalThis.fetch.mock.calls[1])['If-None-Match']).toBe('W/"meta-1"');
        expect(globalThis.fetch.mock.calls.map((call) => call[1].cache)).toEqual(['no-store', 'no-store']);
        expect(state.selectedRecording.value).toEqual(meta);
    });

    it('does not bring back an unsaved edit of the open recording on the next 304', async () => {
        const meta = { id: 5, title: 'Metadata', status: 'COMPLETED', has_transcription: true,
                       notes: 'Saved notes', summary: 'Saved summary', tags: [{ id: 1 }] };
        globalThis.fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse(meta, 'W/"meta-1"'))
            .mockResolvedValue(notModified());
        const { state, composable } = setup({ recordings: ref([{ id: 5, title: 'Row' }]) });

        await composable.selectRecording({ id: 5, title: 'Row' });
        const opened = state.selectedRecording.value;
        // v-model writes into the selected recording, and the list row is the same object.
        opened.title = 'Typed, not saved';
        opened.notes = 'Typed, not saved';
        opened.summary = 'Typed, not saved';
        opened.tags.push({ id: 2 });
        expect(state.recordings.value[0]).toBe(opened);

        await composable.selectRecording({ id: 5, title: 'Row' });
        expect(state.selectedRecording.value).not.toBe(opened);
        expect(state.selectedRecording.value).toEqual(meta);

        state.selectedRecording.value.title = 'changed again';
        await composable.selectRecording({ id: 5, title: 'Row' });
        expect(state.selectedRecording.value).toEqual(meta);
    });

    it('drops a cached detail after the recording is no longer accessible', async () => {
        const meta = { id: 5, title: 'Metadata', status: 'COMPLETED', has_transcription: true };
        globalThis.fetch = vi.fn()
            .mockResolvedValueOnce(jsonResponse(meta, 'W/"meta-1"'))
            .mockResolvedValueOnce({ ok: false, status: 404, headers: { get: () => null }, json: vi.fn() })
            .mockResolvedValueOnce(jsonResponse(meta, 'W/"meta-1"'));
        const { composable } = setup();

        await composable.selectRecording({ id: 5, title: 'Row' });
        await composable.selectRecording({ id: 5, title: 'Row' });
        await composable.selectRecording({ id: 5, title: 'Row' });
        expect(sentHeaders(globalThis.fetch.mock.calls[2])['If-None-Match']).toBeUndefined();
    });

    it('keeps metadata and full transcript answers in separate cache entries', async () => {
        const meta = { id: 5, status: 'COMPLETED', has_transcription: true };
        const full = { id: 5, status: 'COMPLETED', transcription: 'text' };
        globalThis.fetch = vi.fn(async (url) => (
            url.includes('include=metadata')
                ? jsonResponse(meta, 'W/"meta-5"')
                : jsonResponse(full, 'W/"full-5"')
        ));
        const { state, composable } = setup();

        await composable.selectRecording({ id: 5, title: 'Row' });
        expect(state.selectedRecording.value).toEqual(meta);
        // The full URL has no cached tag from the metadata answer.
        expect(await composable.ensureFullTranscript()).toEqual(full);
        expect(state.selectedRecording.value).toEqual(full);
        expect(globalThis.fetch.mock.calls[1][0]).toBe('/api/recordings/5');
        expect(sentHeaders(globalThis.fetch.mock.calls[1])['If-None-Match']).toBeUndefined();

        await composable.fetchRecordingDetail(5);
        expect(sentHeaders(globalThis.fetch.mock.calls[2])['If-None-Match']).toBe('W/"full-5"');
        await composable.fetchRecordingMetadata(5);
        expect(sentHeaders(globalThis.fetch.mock.calls[3])['If-None-Match']).toBe('W/"meta-5"');
    });

    it('keeps at most twenty details', async () => {
        globalThis.fetch = vi.fn(async (url) => {
            const id = detailId(url);
            return jsonResponse({ id, status: 'COMPLETED', has_transcription: true }, `W/"detail-${id}"`);
        });
        const { composable } = setup();
        for (let id = 1; id <= 21; id += 1) await composable.selectRecording({ id });
        await composable.selectRecording({ id: 1 });
        expect(sentHeaders(globalThis.fetch.mock.calls.at(-1))['If-None-Match']).toBeUndefined();
        await composable.selectRecording({ id: 21 });
        expect(sentHeaders(globalThis.fetch.mock.calls.at(-1))['If-None-Match']).toBe('W/"detail-21"');
    });

    it('limits the text the full details hold together', async () => {
        const long = 'x'.repeat(3 * 1024 * 1024);
        globalThis.fetch = vi.fn(async (url) => {
            const id = detailId(url);
            // Recording 9 alone is over the limit; 1 to 3 are 3 MB each.
            const transcription = id === 9 ? long.repeat(3) : long;
            return jsonResponse({ id, status: 'COMPLETED', transcription }, `W/"detail-${id}"`);
        });
        const { composable } = setup();
        const tagSentFor = async (id) => {
            await composable.fetchRecordingDetail(id);
            return sentHeaders(globalThis.fetch.mock.calls.at(-1))['If-None-Match'];
        };
        // The one over the limit was never kept.
        expect(await tagSentFor(9)).toBeUndefined();
        expect(await tagSentFor(9)).toBeUndefined();
        // The third detail pushed the first out; the second and third stay.
        expect(await tagSentFor(1)).toBeUndefined();
        expect(await tagSentFor(2)).toBeUndefined();
        expect(await tagSentFor(3)).toBeUndefined();
        expect(await tagSentFor(3)).toBe('W/"detail-3"');
        expect(await tagSentFor(2)).toBe('W/"detail-2"');
        expect(await tagSentFor(1)).toBeUndefined();
    });
});
