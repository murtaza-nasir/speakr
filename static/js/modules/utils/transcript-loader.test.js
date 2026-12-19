import { describe, expect, it, vi } from 'vitest';

import {
    TRANSCRIPT_WINDOW_SIZE, applyTranscriptResponse, canonicalSegment, createTranscriptFeed,
    emptySlot, fullDetailUrl, fullTranscriptUrl, mergeCanonicalSegments, metadataDetailUrl,
    normalizeSegments, resetSlot, transcriptWindowUrl,
} from './transcript-loader.js';

const segment = (index, start = index * 2, speaker = 'A') => ({
    index,
    speaker,
    speaker_label: speaker,
    speaker_id: null,
    text: `segment ${index}`,
    sentence: `segment ${index}`,
    start_time: start,
    end_time: start + 1.5,
});

const jsonResponse = (body, { status = 200 } = {}) => ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
});

const metadata = (id, flags = {}) => ({
    id,
    title: `Recording ${id}`,
    has_transcription: true,
    has_transcription_translation: false,
    ...flags,
});

function fakeFetch(handler) {
    const calls = [];
    const fn = vi.fn(async (url, options) => {
        calls.push({ url, options });
        return handler(url, options, calls.length);
    });
    return { fetch: fn, calls };
}

describe('transcript URLs', () => {
    it('builds metadata and full detail URLs', () => {
        expect(metadataDetailUrl(7)).toBe('/api/recordings/7?include=metadata');
        expect(fullDetailUrl(7)).toBe('/api/recordings/7');
    });

    it('builds window and full transcript URLs', () => {
        expect(transcriptWindowUrl(7)).toBe('/api/v1/recordings/7/transcript?format=json');
        expect(transcriptWindowUrl(7, { translation: true, start: 10.5, end: 20, maxSegments: 500 }))
            .toBe('/api/v1/recordings/7/transcript?format=json&translation=true&start=10.5&end=20&max_segments=500');
        expect(transcriptWindowUrl(7, { start: 0, maxSegments: 500 }))
            .toContain('start=0');
        expect(fullTranscriptUrl(7)).toBe('/api/v1/recordings/7/transcript?format=json');
        expect(fullTranscriptUrl(7, { translation: true }))
            .toBe('/api/v1/recordings/7/transcript?format=json&translation=true');
    });
});

describe('canonical segments', () => {
    it('normalizes the documented shape and older keys', () => {
        expect(canonicalSegment({ index: 3, speaker: 'Ana', speaker_id: 4, sentence: 'Hi', start_time: 0, end_time: 2 })).toEqual({
            index: 3, speaker: 'Ana', speaker_label: 'Ana', speaker_id: 4,
            text: 'Hi', sentence: 'Hi', start_time: 0, end_time: 2,
        });
        expect(canonicalSegment({ speaker: 'B', text: 'Older', start: '4.5', end: 6 }, 2)).toEqual({
            index: 2, speaker: 'B', speaker_label: 'B', speaker_id: null,
            text: 'Older', sentence: 'Older', start_time: 4.5, end_time: 6,
        });
        expect(canonicalSegment(null)).toBeNull();
    });

    it('merges pages by segment index and keeps them ordered', () => {
        const merged = mergeCanonicalSegments([segment(0), segment(1), segment(2)], [segment(2), segment(3), segment(4)]);
        expect(merged.map((s) => s.index)).toEqual([0, 1, 2, 3, 4]);
        expect(normalizeSegments([segment(0), null, segment(1)]).map((s) => s.index)).toEqual([0, 1]);
    });
});

describe('slot application', () => {
    it('stores a plain transcript whole', () => {
        const slot = resetSlot(emptySlot(), true);
        applyTranscriptResponse(slot, { format: 'json', kind: 'plain', segments: [], raw: 'hello' });
        expect(slot).toMatchObject({ kind: 'plain', raw: 'hello', complete: true, nextStart: null });
    });

    it('stores pages and the next cursor', () => {
        const slot = resetSlot(emptySlot(), true);
        const result = applyTranscriptResponse(slot, { kind: 'segments', segments: [segment(0), segment(1)], next_start: 2, duration: 90 });
        expect(result.added).toBe(2);
        expect(slot).toMatchObject({ kind: 'segments', complete: false, nextStart: 2, duration: 90 });
        applyTranscriptResponse(slot, { kind: 'segments', segments: [segment(1), segment(2)] });
        expect(slot.segments.map((s) => s.index)).toEqual([0, 1, 2]);
        expect(slot).toMatchObject({ complete: true, nextStart: null });
    });
});

describe('createTranscriptFeed', () => {
    it('loads the first window on open from metadata flags', async () => {
        const firstPage = Array.from({ length: 500 }, (_, i) => segment(i));
        const { fetch, calls } = fakeFetch(() => jsonResponse({
            format: 'json', kind: 'segments', duration: 90,
            segments: firstPage, next_start: firstPage[499].start_time,
        }));
        const slots = { transcription: emptySlot(), translation: emptySlot() };
        const feed = createTranscriptFeed({ slots, fetch });
        await feed.open(metadata(7));
        expect(calls.map((c) => c.url)).toEqual([
            `/api/v1/recordings/7/transcript?format=json&max_segments=${TRANSCRIPT_WINDOW_SIZE}`,
        ]);
        expect(slots.transcription.status).toBe('ready');
        expect(slots.transcription.segments).toHaveLength(500);
        expect(slots.transcription.nextStart).toBe(998);
        expect(slots.transcription.complete).toBe(false);
        expect(slots.translation.available).toBe(false);
        expect(slots.translation.status).toBe('ready');
    });

    it('loads plain transcripts whole', async () => {
        const { fetch } = fakeFetch(() => jsonResponse({ format: 'json', kind: 'plain', segments: [], raw: 'plain text' }));
        const feed = createTranscriptFeed({ fetch });
        await feed.open(metadata(3));
        const slot = feed.activeSlot();
        expect(slot).toMatchObject({ kind: 'plain', raw: 'plain text', complete: true, status: 'ready' });
    });

    it('does not fetch a transcript the metadata says is absent', async () => {
        const { fetch, calls } = fakeFetch(() => jsonResponse({}));
        const feed = createTranscriptFeed({ fetch });
        await feed.open(metadata(3, { has_transcription: false }));
        expect(calls).toHaveLength(0);
        expect(feed.activeSlot()).toMatchObject({ available: false, status: 'ready', complete: true });
    });

    it('merges pages and finishes on the last one', async () => {
        const pages = [
            { segments: [segment(0), segment(1)], next_start: 2 },
            { segments: [segment(1), segment(2), segment(3)] },
        ];
        const { fetch, calls } = fakeFetch((url) => {
            const start = new URL(url, 'http://x').searchParams.get('start');
            return jsonResponse({ kind: 'segments', ...pages[start ? 1 : 0] });
        });
        const feed = createTranscriptFeed({ fetch, windowSize: 2 });
        await feed.open(metadata(1));
        await feed.loadMore();
        const slot = feed.activeSlot();
        expect(slot.segments.map((s) => s.index)).toEqual([0, 1, 2, 3]);
        expect(slot).toMatchObject({ complete: true, nextStart: null, loadingMore: false });
        expect(calls[1].url).toContain('start=2');
    });

    it('loads the translation slot separately when its mode is selected', async () => {
        const { fetch, calls } = fakeFetch((url) => {
            if (url.includes('translation=true')) {
                return jsonResponse({ kind: 'segments', segments: [segment(0)], translation: true, translation_language: 'French' });
            }
            return jsonResponse({ kind: 'segments', segments: [segment(0), segment(1)] });
        });
        const slots = { transcription: emptySlot(), translation: emptySlot() };
        const feed = createTranscriptFeed({ fetch, slots });
        await feed.open(metadata(5, { has_transcription_translation: true }));
        expect(slots.transcription.segments).toHaveLength(2);
        expect(slots.translation.status).toBe('idle');
        await feed.setMode(true);
        expect(slots.translation).toMatchObject({ complete: true, translationLanguage: 'French' });
        expect(slots.translation.segments).toHaveLength(1);
        await feed.setMode(false);
        expect(calls).toHaveLength(2);
    });

    it('falls back to the full transcript when a capped page does not advance', async () => {
        const { fetch, calls } = fakeFetch((url) => {
            if (url.includes('max_segments')) {
                return jsonResponse({
                    kind: 'segments',
                    segments: [segment(0), segment(1)],
                    next_start: 2,
                });
            }
            return jsonResponse({ kind: 'segments', segments: [segment(0), segment(1), segment(2), segment(3)] });
        });
        const feed = createTranscriptFeed({ fetch, windowSize: 2 });
        await feed.open(metadata(1));
        // Second page repeats the same segment and cursor: no progress.
        await feed.loadMore();
        expect(calls.map((c) => c.url)).toEqual([
            '/api/v1/recordings/1/transcript?format=json&max_segments=2',
            '/api/v1/recordings/1/transcript?format=json&start=2&max_segments=2',
            '/api/v1/recordings/1/transcript?format=json',
        ]);
        expect(feed.activeSlot().segments.map((s) => s.index)).toEqual([0, 1, 2, 3]);
        expect(feed.activeSlot()).toMatchObject({ complete: true, status: 'ready' });
    });

    it('falls back to the full transcript when a page adds no segments', async () => {
        const { fetch, calls } = fakeFetch((url) => {
            if (url.includes('max_segments')) {
                return jsonResponse({ kind: 'segments', segments: [segment(0)], next_start: 2 });
            }
            return jsonResponse({ kind: 'segments', segments: [segment(0), segment(1), segment(2)] });
        });
        const feed = createTranscriptFeed({ fetch, windowSize: 1 });
        await feed.open(metadata(1));
        await feed.loadMore();
        expect(calls).toHaveLength(3);
        expect(feed.activeSlot().segments).toHaveLength(3);
        expect(feed.activeSlot().complete).toBe(true);
    });

    it('shares one request when loadMore is called twice at once', async () => {
        let release;
        const gate = new Promise((resolve) => { release = resolve; });
        const { fetch, calls } = fakeFetch(async () => {
            await gate;
            return jsonResponse({ kind: 'segments', segments: [segment(0), segment(1)] });
        });
        const feed = createTranscriptFeed({ fetch, windowSize: 1 });
        const opening = feed.open(metadata(1));
        await Promise.resolve();
        const more = feed.loadMore();
        release();
        await Promise.all([opening, more]);
        expect(calls).toHaveLength(1);
    });

    it('reports an error and retries the page', async () => {
        let fail = true;
        const { fetch, calls } = fakeFetch(() => {
            if (fail) return jsonResponse({ error: 'server down' }, { status: 500 });
            return jsonResponse({ kind: 'segments', segments: [segment(0)] });
        });
        const feed = createTranscriptFeed({ fetch });
        await feed.open(metadata(2));
        expect(feed.activeSlot()).toMatchObject({ status: 'error', error: 'server down' });
        // Near-end scrolling does not hammer a failed slot
        await feed.loadMore();
        expect(calls).toHaveLength(1);
        fail = false;
        await feed.retry();
        expect(feed.activeSlot()).toMatchObject({ status: 'ready', complete: true, error: null });
        expect(feed.activeSlot().segments).toHaveLength(1);
        expect(calls).toHaveLength(2);
    });

    it('keeps a partial transcript and an error when a later page fails', async () => {
        let page = 0;
        const { fetch } = fakeFetch(() => {
            page += 1;
            if (page === 1) return jsonResponse({ kind: 'segments', segments: [segment(0)], next_start: 2 });
            return jsonResponse({ error: 'timeout' }, { status: 504 });
        });
        const feed = createTranscriptFeed({ fetch, windowSize: 1 });
        await feed.open(metadata(2));
        await feed.loadMore();
        expect(feed.activeSlot()).toMatchObject({ status: 'ready', error: 'timeout', complete: false });
        expect(feed.activeSlot().segments).toHaveLength(1);
    });

    it('ignores a stale response after another recording was opened', async () => {
        let resolveFirst;
        const firstGate = new Promise((resolve) => { resolveFirst = resolve; });
        const { fetch } = fakeFetch(async (url) => {
            if (url.includes('/recordings/1/')) {
                await firstGate;
                return jsonResponse({ kind: 'segments', segments: [segment(0)] });
            }
            return jsonResponse({ kind: 'segments', segments: [segment(10), segment(11)] });
        });
        const feed = createTranscriptFeed({ fetch });
        const opening = feed.open(metadata(1));
        await Promise.resolve();
        await feed.open(metadata(2));
        resolveFirst();
        await opening;
        expect(feed.recordingId()).toBe(2);
        expect(feed.activeSlot().segments.map((s) => s.index)).toEqual([10, 11]);
    });

    it('aborts in-flight requests on close and open', async () => {
        const aborted = [];
        class FakeAbortController {
            constructor() { this.signal = { aborted: false }; }
            abort() { this.signal.aborted = true; aborted.push(this); }
        }
        const { fetch } = fakeFetch((url, options) => new Promise((resolve, reject) => {
            options.signal.addEventListener?.('abort', () => {
                const error = new Error('aborted');
                error.name = 'AbortError';
                reject(error);
            });
            if (options.signal.aborted) {
                const error = new Error('aborted');
                error.name = 'AbortError';
                reject(error);
            }
            if (!options.signal.addEventListener) {
                setTimeout(() => resolve(jsonResponse({ kind: 'segments', segments: [segment(0)] })), 0);
            }
        }));
        const feed = createTranscriptFeed({ fetch, AbortControllerImpl: FakeAbortController });
        const opening = feed.open(metadata(1));
        await Promise.resolve();
        feed.close();
        await opening;
        expect(aborted.length).toBeGreaterThanOrEqual(1);
        expect(feed.activeSlot().status).toBe('loading');
    });

    it('loads pages until the requested index is present', async () => {
        const { fetch, calls } = fakeFetch((url) => {
            const start = Number(new URL(url, 'http://x').searchParams.get('start') || 0);
            const firstIndex = Math.floor(start / 2);
            const segments = [0, 1, 2].map((i) => segment(firstIndex + i, (firstIndex + i) * 2));
            const nextIndex = firstIndex + 3;
            return jsonResponse(nextIndex > 6
                ? { kind: 'segments', segments }
                : { kind: 'segments', segments, next_start: nextIndex * 2 });
        });
        const feed = createTranscriptFeed({ fetch, windowSize: 3 });
        await feed.open(metadata(1));
        await feed.ensureIndex(7);
        expect(calls.length).toBeGreaterThanOrEqual(3);
        expect(feed.activeSlot().segments.some((s) => s.index === 7)).toBe(true);
        // Already loaded: no more requests
        const count = calls.length;
        await feed.ensureIndex(0);
        expect(calls).toHaveLength(count);
    });

    it('loads pages for ensureIndex while the first window of that mode is in flight', async () => {
        let releaseFirst;
        const firstGate = new Promise((resolve) => { releaseFirst = resolve; });
        const { fetch, calls } = fakeFetch(async (url) => {
            const translation = url.includes('translation=true');
            if (!translation) return jsonResponse({ kind: 'segments', segments: [segment(0)] });
            const start = Number(new URL(url, 'http://x').searchParams.get('start') || 0);
            const firstIndex = Math.floor(start / 2);
            const segments = [segment(firstIndex), segment(firstIndex + 1)];
            const nextIndex = firstIndex + 2;
            if (start === 0) {
                await firstGate;
                return jsonResponse({ kind: 'segments', segments, next_start: nextIndex * 2 });
            }
            return jsonResponse(nextIndex > 6
                ? { kind: 'segments', segments }
                : { kind: 'segments', segments, next_start: nextIndex * 2 });
        });
        const feed = createTranscriptFeed({ fetch, windowSize: 2 });
        await feed.open(metadata(1, { has_transcription_translation: true }));
        const switching = feed.setMode(true);
        const pending = feed.ensureIndex(5);
        await Promise.resolve();
        releaseFirst();
        await Promise.all([switching, pending]);
        const translationCalls = calls.filter((call) => call.url.includes('translation=true'));
        expect(translationCalls.length).toBeGreaterThanOrEqual(3);
        expect(feed.activeSlot().segments.map((s) => s.index)).toEqual(expect.arrayContaining([0, 1, 5]));
    });

    it('loads pages until the requested playback time is covered', async () => {
        const { fetch, calls } = fakeFetch((url) => {
            const start = Number(new URL(url, 'http://x').searchParams.get('start') || 0);
            const firstIndex = Math.floor(start / 2);
            const segments = [0, 1, 2].map((i) => segment(firstIndex + i, (firstIndex + i) * 2));
            const nextIndex = firstIndex + 3;
            return jsonResponse(nextIndex > 6
                ? { kind: 'segments', segments }
                : { kind: 'segments', segments, next_start: nextIndex * 2 });
        });
        const feed = createTranscriptFeed({ fetch, windowSize: 3 });
        await feed.open(metadata(1));
        await feed.ensureTime(12);
        expect(calls).toHaveLength(3);
        expect(feed.activeSlot().complete).toBe(true);
    });

    it('does not load further when playback is before the next segment', async () => {
        const { fetch, calls } = fakeFetch((url) => {
            const start = Number(new URL(url, 'http://x').searchParams.get('start') || 0);
            return jsonResponse({ kind: 'segments', segments: [segment(0, 10), segment(1, 12)], next_start: 30 });
        });
        const feed = createTranscriptFeed({ fetch, windowSize: 2 });
        await feed.open(metadata(1));
        await feed.ensureTime(5);
        expect(calls).toHaveLength(1);
    });

    for (const [name, call] of [['index', (feed) => feed.ensureIndex(99)], ['time', (feed) => feed.ensureTime(20)]]) {
        it(`stops loading ${name} pages of the old recording when another one is opened`, async () => {
            let releaseOldPage;
            const oldPage = new Promise((resolve) => { releaseOldPage = resolve; });
            const calls = [];
            const { fetch } = fakeFetch(async (url) => {
                calls.push(url);
                const start = Number(new URL(url, 'http://x').searchParams.get('start') || 0);
                if (url.includes('/recordings/1/')) {
                    if (start === 0) return jsonResponse({ kind: 'segments', segments: [segment(0)], next_start: 2 });
                    await oldPage;
                    return jsonResponse({ kind: 'segments', segments: [segment(1)], next_start: 4 });
                }
                const firstIndex = Math.floor(start / 2);
                return jsonResponse({
                    kind: 'segments',
                    segments: [segment(firstIndex)],
                    next_start: (firstIndex + 1) * 2,
                });
            });
            const feed = createTranscriptFeed({ fetch, windowSize: 1 });
            await feed.open(metadata(1));
            const pending = call(feed);
            await Promise.resolve();
            await feed.open(metadata(2));
            const secondCalls = () => calls.filter((url) => url.includes('/recordings/2/')).length;
            expect(secondCalls()).toBe(1);
            releaseOldPage();
            await pending;
            expect(secondCalls()).toBe(1);
            expect(feed.recordingId()).toBe(2);
        });
    }

    it('stops an in-flight window search when the transcript language changes', async () => {
        let releasePage;
        const page = new Promise((resolve) => { releasePage = resolve; });
        const { fetch, calls } = fakeFetch(async (url) => {
            const translation = url.includes('translation=true');
            const start = Number(new URL(url, 'http://x').searchParams.get('start') || 0);
            if (!translation) {
                if (start === 0) return jsonResponse({ kind: 'segments', segments: [segment(0)], next_start: 2 });
                await page;
                return jsonResponse({ kind: 'segments', segments: [segment(1)], next_start: 4 });
            }
            return jsonResponse({ kind: 'segments', segments: [segment(10)], next_start: 20 });
        });
        const feed = createTranscriptFeed({ fetch, windowSize: 1 });
        await feed.open(metadata(1, { has_transcription_translation: true }));
        const pending = feed.ensureIndex(99);
        await Promise.resolve();
        const switched = feed.setMode(true);
        await switched;
        const sourceCalls = () => calls.filter(({ url }) => !url.includes('translation=true')).length;
        const before = sourceCalls();
        expect(before).toBe(2);
        releasePage();
        await pending;
        expect(sourceCalls()).toBe(before);
        expect(feed.activeSlot().segments.map((s) => s.index)).toEqual([10]);
        expect(feed.activeSlot().complete).toBe(false);
    });

    it('clear state on a new recording', async () => {
        const { fetch } = fakeFetch((url) => jsonResponse(
            url.includes('/recordings/2/')
                ? { kind: 'plain', segments: [], raw: 'second' }
                : { kind: 'segments', segments: [segment(0)] },
        ));
        const slots = { transcription: emptySlot(), translation: emptySlot() };
        const feed = createTranscriptFeed({ fetch, slots });
        await feed.open(metadata(1));
        await feed.open(metadata(2, { has_transcription_translation: true }));
        expect(slots.transcription.kind).toBe('plain');
        expect(slots.transcription.raw).toBe('second');
        expect(slots.translation.available).toBe(true);
        expect(slots.translation.status).toBe('idle');
        expect(slots.translation.segments).toEqual([]);
    });
});
