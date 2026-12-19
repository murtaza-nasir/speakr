/**
 * The player and export controls on a lazily loaded transcript: seeking and
 * following load the window at the requested time, while copy and downloads
 * wait for the full record and abort when the selection changes meanwhile.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { useUI } from './ui.js';

const ref = (value) => ({ value });
const tick = () => new Promise((resolve) => setTimeout(resolve, 0));

const segment = (sentence, startTime, endTime) => ({ sentence, startTime, endTime });
const transcript = (segments, { partial = true, complete = false } = {}) => ({
    isJson: true, hasDialogue: false, partial, complete,
    simpleSegments: segments, simpleSegmentsRuns: [], bubbleRows: [], speakers: [], content: '',
});

function setup({ record, processed, translation = false, follow = false, ensureTime = null, ensureFull = null }) {
    const base = {
        selectedRecording: ref(record),
        viewingTranslation: ref(translation),
        currentPlayingSegmentIndex: ref(null),
        followPlayerMode: ref(follow),
        audioCurrentTime: ref(0),
        audioDuration: ref(100),
        transcriptDownloadFormat: ref('txt'),
        windowWidth: ref(1024),
        isDarkMode: ref(false),
        currentColorScheme: ref('blue'),
        colorSchemes: { light: [], dark: [] },
        showDownloadMenu: ref(false),
        showSummaryDownloadMenu: ref(false),
        editingNotes: ref(false),
        editingSummary: ref(false),
        selectedTab: ref('transcript'),
    };
    const state = new Proxy(base, { get: (t, k) => (k in t ? t[k] : (t[k] = ref(null))) });
    const processedRef = ref(processed);
    const utils = {
        showToast: vi.fn(),
        nextTick: async () => {},
        t: (key, params) => (params ? `${key}:${JSON.stringify(params)}` : key),
        revealTranscriptSegment: vi.fn(),
        scrollSegmentIntoView: vi.fn(),
        ensureFullTranscript: ensureFull || vi.fn(async () => null),
        ensureTranscriptTime: ensureTime || vi.fn(async () => {}),
    };
    return { state, processed: processedRef, utils, ui: useUI(state, utils, processedRef) };
}

describe('lazy transcript controls', () => {
    let globals;
    let storage;
    let audio;
    let anchorClicks;
    beforeEach(() => {
        globals = {
            Vue: globalThis.Vue, window: globalThis.window, document: globalThis.document,
            fetch: globalThis.fetch, localStorage: globalThis.localStorage,
            navigator: globalThis.navigator,
        };
        storage = new Map();
        audio = { currentTime: 0, duration: 100, paused: false };
        anchorClicks = [];
        globalThis.Vue = {
            ref,
            computed: (fn) => ({ get value() { return fn(); } }),
            watch: () => {},
        };
        globalThis.localStorage = {
            getItem: (key) => (storage.has(key) ? storage.get(key) : null),
            setItem: (key, value) => storage.set(key, String(value)),
            removeItem: (key) => storage.delete(key),
        };
        globalThis.window = { isSecureContext: true, innerWidth: 1024 };
        globalThis.document = {
            querySelector: () => null,
            getElementById: (id) => (id === 'mainPlayerMedia' ? audio : null),
            createElement: () => ({
                style: {}, click() { anchorClicks.push(this); },
            }),
            body: { appendChild: vi.fn(), removeChild: vi.fn() },
            documentElement: { classList: { add() {}, remove() {} } },
            addEventListener: vi.fn(),
            removeEventListener: vi.fn(),
        };
        Object.defineProperty(globalThis, 'navigator', {
            value: { clipboard: { writeText: vi.fn(async () => {}) } },
            configurable: true, writable: true,
        });
        vi.spyOn(URL, 'createObjectURL').mockReturnValue('blob:transcript');
        vi.spyOn(URL, 'revokeObjectURL').mockImplementation(() => {});
    });
    afterEach(() => {
        vi.restoreAllMocks();
        for (const [name, value] of Object.entries(globals)) {
            if (value === undefined) delete globalThis[name];
            else {
                try { globalThis[name] = value; } catch (_) { /* navigator may be a getter */ }
            }
        }
    });

    it('loads the window at a seek outside the loaded part, and uses the loaded part directly', async () => {
        const initial = [segment('a', 0, 2), segment('b', 2, 4)];
        const loaded = [...initial, segment('ten', 10, 12)];
        const ctx = setup({ record: { id: 7, has_transcription: true }, processed: transcript(initial), follow: true });
        ctx.utils.ensureTranscriptTime = vi.fn(async () => {
            ctx.processed.value = transcript(loaded);
        });

        await ctx.ui.seekAudioTo(10);
        expect(audio.currentTime).toBe(10);
        expect(ctx.utils.ensureTranscriptTime).toHaveBeenCalledWith(10);
        expect(ctx.state.currentPlayingSegmentIndex.value).toBe(2);
        expect(ctx.utils.revealTranscriptSegment).toHaveBeenLastCalledWith(2);

        ctx.utils.ensureTranscriptTime.mockClear();
        await ctx.ui.seekAudioTo(3);
        expect(ctx.utils.ensureTranscriptTime).not.toHaveBeenCalled();
        expect(ctx.state.currentPlayingSegmentIndex.value).toBe(1);
        expect(ctx.utils.revealTranscriptSegment).toHaveBeenLastCalledWith(1);
    });

    it('keeps only the latest requested time while a window is loading', async () => {
        const full = [segment('a', 0, 2), segment('ten', 10, 12), segment('thirty', 30, 32)];
        const ctx = setup({ record: { id: 7, has_transcription: true }, processed: transcript([segment('a', 0, 2)]), follow: true });
        let finishFirst;
        const calls = [];
        ctx.utils.ensureTranscriptTime = vi.fn((time) => {
            calls.push(time);
            if (calls.length === 1) {
                return new Promise((resolve) => {
                    finishFirst = () => { ctx.processed.value = transcript(full); resolve(); };
                });
            }
            ctx.processed.value = transcript(full);
            return Promise.resolve();
        });

        const first = ctx.ui.seekAudioTo(10);
        await Promise.resolve();
        expect(calls).toEqual([10]);
        const second = ctx.ui.seekAudioTo(30);
        expect(second).toBe(first);
        expect(audio.currentTime).toBe(30);
        expect(ctx.utils.revealTranscriptSegment).not.toHaveBeenCalled();

        finishFirst();
        await first;
        expect(calls).toEqual([10, 30]);
        expect(ctx.state.currentPlayingSegmentIndex.value).toBe(2);
        expect(ctx.utils.revealTranscriptSegment).toHaveBeenCalledTimes(1);
        expect(ctx.utils.revealTranscriptSegment).toHaveBeenCalledWith(2);
    });

    it('starts its own sync after switching recording instead of waiting for the old load', async () => {
        const ctx = setup({ record: { id: 7, has_transcription: true }, processed: transcript([segment('old', 0, 2)]), follow: true });
        let finishOld;
        ctx.utils.ensureTranscriptTime = vi.fn((time) => {
            if (time === 30) {
                return new Promise((resolve) => { finishOld = resolve; });
            }
            ctx.processed.value = transcript([segment('new zero', 0, 2), segment('new ten', 10, 12)]);
            return Promise.resolve();
        });

        const oldSeek = ctx.ui.seekAudioTo(30);
        await Promise.resolve();
        ctx.state.selectedRecording.value = { id: 8, has_transcription: true };
        ctx.processed.value = transcript([segment('new zero', 0, 2)]);
        const newSeek = ctx.ui.seekAudioTo(10);
        expect(newSeek).not.toBe(oldSeek);
        await newSeek;
        expect(ctx.utils.ensureTranscriptTime).toHaveBeenNthCalledWith(1, 30);
        expect(ctx.utils.ensureTranscriptTime).toHaveBeenNthCalledWith(2, 10);
        expect(ctx.state.currentPlayingSegmentIndex.value).toBe(1);
        expect(ctx.utils.revealTranscriptSegment).toHaveBeenCalledTimes(1);

        finishOld();
        await oldSeek;
        expect(ctx.utils.ensureTranscriptTime).toHaveBeenCalledTimes(2);
        expect(ctx.state.currentPlayingSegmentIndex.value).toBe(1);
        expect(ctx.utils.revealTranscriptSegment).toHaveBeenCalledTimes(1);
    });

    it('follows playback into an unloaded window after the time update', async () => {
        const ctx = setup({ record: { id: 7, has_transcription: true }, processed: transcript([segment('a', 0, 2)]), follow: true });
        ctx.utils.ensureTranscriptTime = vi.fn(async () => {
            ctx.processed.value = transcript([segment('a', 0, 2), segment('ten', 10, 12)]);
        });

        ctx.ui.handleAudioTimeUpdate({ target: { currentTime: 10 } });
        await tick();
        expect(ctx.utils.ensureTranscriptTime).toHaveBeenCalledWith(10);
        expect(ctx.state.currentPlayingSegmentIndex.value).toBe(1);
        expect(ctx.utils.revealTranscriptSegment).toHaveBeenCalledWith(1);

        ctx.utils.ensureTranscriptTime.mockClear();
        ctx.ui.handleAudioTimeUpdate({ target: { currentTime: 1 } });
        expect(ctx.utils.ensureTranscriptTime).not.toHaveBeenCalled();
        expect(ctx.state.currentPlayingSegmentIndex.value).toBe(0);
    });

    it('loads and scrolls to the current time when following is turned on', async () => {
        const ctx = setup({ record: { id: 7, has_transcription: true }, processed: transcript([segment('a', 0, 2)]) });
        ctx.state.audioCurrentTime.value = 20;
        ctx.utils.ensureTranscriptTime = vi.fn(async () => {
            ctx.processed.value = transcript([segment('a', 0, 2), segment('twenty', 20, 22)]);
        });

        const pending = ctx.ui.toggleFollowPlayerMode();
        expect(ctx.state.followPlayerMode.value).toBe(true);
        expect(storage.get('followPlayerMode')).toBe('true');
        await pending;
        expect(ctx.utils.ensureTranscriptTime).toHaveBeenCalledWith(20);
        expect(ctx.state.currentPlayingSegmentIndex.value).toBe(1);
        expect(ctx.utils.revealTranscriptSegment).toHaveBeenCalledWith(1);
    });

    it('waits for the full record before copying its text', async () => {
        const ctx = setup({ record: { id: 7, has_transcription: true }, processed: transcript([]) });
        ctx.utils.ensureFullTranscript = vi.fn(async () => {
            const full = {
                id: 7, status: 'COMPLETED',
                transcription: JSON.stringify([{ speaker: 'A', sentence: 'hi' }, { speaker: 'B', sentence: 'yo' }]),
            };
            ctx.state.selectedRecording.value = full;
            return full;
        });

        await ctx.ui.copyTranscription();
        expect(globalThis.navigator.clipboard.writeText).toHaveBeenCalledWith('[A]: hi\n[B]: yo');
        await tick();
        expect(ctx.utils.showToast).toHaveBeenCalledWith('messages.transcriptionCopied');
    });

    it('does not copy when the selection changed while the full record loaded', async () => {
        const ctx = setup({ record: { id: 7, has_transcription: true }, processed: transcript([]) });
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        ctx.utils.ensureFullTranscript = vi.fn(async () => {
            await gate;
            return { id: 7, transcription: 'text' };
        });

        const pending = ctx.ui.copyTranscription();
        await Promise.resolve();
        ctx.state.selectedRecording.value = { id: 8, transcription: 'other' };
        finish();
        await pending;
        expect(globalThis.navigator.clipboard.writeText).not.toHaveBeenCalled();
        expect(ctx.utils.showToast).not.toHaveBeenCalled();
    });

    it('waits for the full record before downloading and keeps the captured language', async () => {
        const ctx = setup({
            record: { id: 7, has_transcription: true, has_transcription_translation: true },
            processed: transcript([]), translation: true,
        });
        ctx.utils.ensureFullTranscript = vi.fn(async () => {
            const full = {
                id: 7, status: 'COMPLETED', transcription: 'text',
                transcription_translation: JSON.stringify([{ speaker: 'A', sentence: 'salut' }]),
            };
            ctx.state.selectedRecording.value = full;
            return full;
        });
        const requests = [];
        globalThis.fetch = vi.fn(async (url) => {
            requests.push(url);
            if (url === '/api/transcript-templates') return { ok: true, json: async () => [] };
            return {
                ok: true,
                headers: { get: () => 'attachment; filename="transcript.txt"' },
                blob: async () => new Blob(['salut']),
            };
        });

        await ctx.ui.downloadTranscript();
        expect(requests).toEqual([
            '/api/transcript-templates',
            '/recording/7/download/transcript?format=txt&translation=1',
        ]);
        expect(anchorClicks).toHaveLength(1);
        expect(anchorClicks[0].download).toBe('transcript.txt');
        expect(ctx.utils.showToast).toHaveBeenCalledWith('messages.transcriptDownloadSuccess');
    });

    it('does not download when the selection changed while the full record loaded', async () => {
        const ctx = setup({ record: { id: 7, has_transcription: true }, processed: transcript([]) });
        let finish;
        const gate = new Promise((resolve) => { finish = resolve; });
        ctx.utils.ensureFullTranscript = vi.fn(async () => {
            await gate;
            return { id: 7, transcription: 'text' };
        });
        globalThis.fetch = vi.fn();

        const pending = ctx.ui.downloadTranscript();
        await Promise.resolve();
        ctx.state.selectedRecording.value = { id: 8, transcription: 'other' };
        finish();
        await pending;
        expect(globalThis.fetch).not.toHaveBeenCalled();
        expect(anchorClicks).toHaveLength(0);
        expect(ctx.utils.showToast).not.toHaveBeenCalled();
    });

    it('uses the captured translation for the default template download', async () => {
        const ctx = setup({
            record: { id: 7, has_transcription: true, has_transcription_translation: true },
            processed: transcript([]), translation: true,
        });
        ctx.utils.ensureFullTranscript = vi.fn(async () => {
            const full = { id: 7, transcription: 'text', transcription_translation: 'salut' };
            ctx.state.selectedRecording.value = full;
            return full;
        });
        const requests = [];
        globalThis.fetch = vi.fn(async (url) => {
            requests.push(url);
            return {
                ok: true,
                headers: { get: () => 'attachment; filename="transcript.txt"' },
                blob: async () => new Blob(['salut']),
            };
        });

        await ctx.ui.downloadWithDefaultTemplate();
        expect(requests).toEqual(['/recording/7/download/transcript?format=txt&translation=1']);
        expect(anchorClicks).toHaveLength(1);
        expect(ctx.utils.showToast).toHaveBeenCalledWith('messages.transcriptDownloadSuccess');
    });
});
