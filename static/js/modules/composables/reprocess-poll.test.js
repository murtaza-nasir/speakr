/**
 * Status polling fetches the full recording only where the page needs it (#728).
 *
 * The poll reads the small /recording/<id>/status object every 3 seconds. The
 * full recording is fetched when processing ends (COMPLETED or FAILED), and
 * once at SUMMARIZING when the run made a new transcript, so the transcript
 * panel shows it while the summary is written. A run that only writes the
 * summary fetches the full recording once, at the end.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useReprocess } from './reprocess.js';

const ref = (value) => ({ value });

function setup(recording) {
    const base = { recordings: ref([{ ...recording }]), selectedRecording: ref({ ...recording }) };
    const state = new Proxy(base, { get: (t, k) => (k in t ? t[k] : (t[k] = ref(null))) });
    const utils = { setGlobalError: vi.fn(), showToast: vi.fn(), onChatComplete: vi.fn() };
    return { state, utils, composable: useReprocess(state, utils) };
}

// The statuses the server reports, one per poll; the last one repeats.
function serve(statuses, full = {}) {
    let poll = 0;
    globalThis.fetch = vi.fn(async (url) => {
        if (url.endsWith('/status')) {
            const status = statuses[Math.min(poll++, statuses.length - 1)];
            const body = JSON.stringify({ status, audio_ready: true, audio_revision: 0 });
            return { ok: true, text: async () => body };
        }
        return { ok: true, json: async () => ({ id: 5, transcription: 'new text', ...full }) };
    });
}

const detailFetches = () => globalThis.fetch.mock.calls.filter(([url]) => url === '/api/recordings/5');

async function polls(n) {
    for (let i = 0; i < n; i++) await vi.advanceTimersByTimeAsync(3000);
}

beforeEach(() => {
    vi.useFakeTimers();
    globalThis.Vue = { nextTick: async () => {} };
});

afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    for (const name of ['Vue', 'fetch']) delete globalThis[name];
});

describe('reprocess status poll', () => {
    it('fetches nothing while the recording is processing', async () => {
        const { composable } = setup({ id: 5, status: 'PROCESSING' });
        serve(['QUEUED', 'PROCESSING', 'PROCESSING']);

        composable.startReprocessingPoll(5);
        await polls(3);
        composable.stopReprocessingPoll(5);

        expect(detailFetches()).toHaveLength(0);
        expect(globalThis.fetch.mock.calls.every(([url]) => url === '/recording/5/status')).toBe(true);
    });

    it('a new transcript is fetched once at SUMMARIZING and the result at COMPLETED', async () => {
        const { state, composable } = setup({ id: 5, status: 'PROCESSING', transcription: 'old text' });
        serve(['PROCESSING', 'SUMMARIZING', 'SUMMARIZING', 'SUMMARIZING', 'COMPLETED'],
              { status: 'SUMMARIZING' });

        composable.startReprocessingPoll(5);
        await polls(4);
        expect(detailFetches()).toHaveLength(1);
        expect(state.selectedRecording.value.transcription).toBe('new text');

        await polls(2);
        expect(detailFetches()).toHaveLength(2);
    });

    it('a summary-only run fetches the full recording only at the end', async () => {
        const { composable } = setup({ id: 5, status: 'SUMMARIZING', transcription: 'text' });
        serve(['SUMMARIZING', 'SUMMARIZING', 'COMPLETED']);

        composable.startReprocessingPoll(5);
        await polls(2);
        expect(detailFetches()).toHaveLength(0);

        await polls(2);
        expect(detailFetches()).toHaveLength(1);
    });

    it('a failure fetches the full recording once for the error details', async () => {
        const { utils, composable } = setup({ id: 5, status: 'SUMMARIZING' });
        serve(['SUMMARIZING', 'FAILED'], { summary: '[Summary generation failed: budget]' });

        composable.startReprocessingPoll(5);
        await polls(4);

        expect(detailFetches()).toHaveLength(1);
        expect(utils.showToast.mock.calls.at(-1)[0]).toContain('budget');
    });
});
