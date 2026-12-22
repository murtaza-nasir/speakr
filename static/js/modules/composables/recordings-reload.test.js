/**
 * Loading the recording list again: the reload does not select a recording,
 * and only the latest of several overlapping loads changes the list.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useRecordings } from './recordings.js';

const ref = (value) => ({ value });

function setup(overrides = {}) {
    const base = {
        recordings: ref([]), selectedRecording: ref(null), currentView: ref('detail'), searchQuery: ref(''),
        isRecording: ref(false), audioBlobURL: ref(null), speakerColorMap: ref({}), perPage: ref(25),
        currentPage: ref(1), hasNextPage: ref(false), isLoadingRecordings: ref(false), isLoadingMore: ref(false),
        ...overrides
    };
    const state = new Proxy(base, { get: (t, k) => (k in t ? t[k] : (t[k] = ref(null))) });
    const utils = { setGlobalError: vi.fn(), showToast: vi.fn(), discardActiveRecording: vi.fn() };
    return { state, utils, composable: useRecordings(state, utils, {}) };
}

const answer = (...ids) => ({
    ok: true,
    json: async () => ({
        recordings: ids.map((id) => ({ id, title: `Row ${id}` })),
        pagination: { page: 1, per_page: 25, total: ids.length, total_pages: 1, has_next: false, has_prev: false }
    })
});

const detailCalls = () => globalThis.fetch.mock.calls.filter(([url]) => /^\/api\/recordings\/\d+$/.test(url));
const ids = (state) => state.recordings.value.map((r) => r.id);

beforeEach(() => {
    globalThis.window = { confirmDialog: vi.fn().mockResolvedValue(true) };
    globalThis.localStorage = { getItem: (key) => (key === 'lastSelectedRecordingId' ? '7' : null), setItem: vi.fn() };
    globalThis.fetch = vi.fn(async (url) => (url.includes('?') ? answer(7, 8)
        : { ok: true, json: async () => ({ id: 7, title: 'Full', status: 'COMPLETED', transcription: 'text' }) }));
});

afterEach(() => {
    vi.restoreAllMocks();
    for (const name of ['window', 'localStorage', 'fetch']) delete globalThis[name];
});

describe('a reload of the list', () => {
    it('opens the last viewed recording with the first list only', async () => {
        const { state, composable } = setup();
        await composable.loadRecordings();
        await vi.waitFor(() => expect(state.selectedRecording.value?.title).toBe('Full'));

        await composable.loadRecordings(1, false, 'budget');
        state.selectedRecording.value = null;
        await composable.loadRecordings();

        expect(state.selectedRecording.value).toBeNull();
        expect(detailCalls()).toHaveLength(1);
    });

    it.each([['first', 0], ['later', 1]])('leaves a recording in progress alone (%s load)', async (_, loadsBefore) => {
        const { state, utils, composable } = setup();
        for (let i = 0; i < loadsBefore; i++) await composable.loadRecordings();
        await vi.waitFor(() => expect(detailCalls()).toHaveLength(loadsBefore));
        state.isRecording.value = true;

        await composable.loadRecordings();

        expect(globalThis.window.confirmDialog).not.toHaveBeenCalled();
        expect(utils.discardActiveRecording).not.toHaveBeenCalled();
    });

    it.each([['first', 0], ['later', 1]])('leaves the upload dialog open (%s load)', async (_, loadsBefore) => {
        const { state, composable } = setup();
        for (let i = 0; i < loadsBefore; i++) await composable.loadRecordings();
        await vi.waitFor(() => expect(detailCalls()).toHaveLength(loadsBefore));
        await new Promise((resolve) => setTimeout(resolve));
        state.showUploadModal.value = true;

        await composable.loadRecordings();
        await new Promise((resolve) => setTimeout(resolve));

        expect(state.showUploadModal.value).toBe(true);
    });

    it('keeps the open recording and its row the same object', async () => {
        const open = { id: 8, title: 'Open', transcription: 'text' };
        const { state, composable } = setup({ selectedRecording: ref(open) });

        await composable.loadRecordings();

        expect(state.recordings.value[1]).toBe(open);
    });
});

describe('overlapping loads', () => {
    /** Answers are released by hand, in any order. */
    function heldFetch() {
        const release = [];
        globalThis.fetch = vi.fn(() => new Promise((resolve) => release.push(resolve)));
        return release;
    }

    it('ignores the answer to an older search', async () => {
        const release = heldFetch();
        const { state, composable } = setup();
        const older = composable.loadRecordings(1, false, 'budget');
        const newer = composable.loadRecordings(1, false, '');
        release[1](answer(1, 2, 3));
        await newer;
        release[0](answer(9));
        await older;

        expect(ids(state)).toEqual([1, 2, 3]);
        expect(state.totalRecordings.value).toBe(3);
    });

    it('ignores the failure of an older search and keeps the loading state', async () => {
        const release = heldFetch();
        const { state, utils, composable } = setup();
        const older = composable.loadRecordings(1, false, 'budget');
        const newer = composable.loadRecordings(1, false, '');
        release[0]({ ok: false, json: async () => ({ error: 'timeout' }) });
        await older;
        expect(utils.setGlobalError).not.toHaveBeenCalled();
        expect(state.isLoadingRecordings.value).toBe(true);
        release[1](answer(1));
        await newer;

        expect(state.isLoadingRecordings.value).toBe(false);
    });

    it('does not append a page of the old filter to the new list', async () => {
        const release = heldFetch();
        const { state, composable } = setup({ hasNextPage: ref(true), recordings: ref([{ id: 1 }]) });
        const more = composable.loadMoreRecordings();
        const filtered = composable.loadRecordings(1, false, 'tag:a');
        await composable.loadMoreRecordings();
        expect(globalThis.fetch).toHaveBeenCalledTimes(2);
        release[1](answer(5));
        await filtered;
        release[0](answer(2));
        await more;

        expect(ids(state)).toEqual([5]);
        expect(state.isLoadingMore.value).toBe(false);
    });
});
