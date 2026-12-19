/**
 * Lazy transcript loading for the recording page.
 *
 * Recording metadata (GET /api/recordings/<id>?include=metadata) says whether
 * a transcript and a translation exist without sending either. The transcript
 * is then read in windows from GET /api/v1/recordings/<id>/transcript: JSON
 * transcripts in pages of segments, plain-text transcripts in one answer.
 * The slot of each transcript (the original and the translation) accumulates
 * the pages, keyed by the canonical segment index, so a page that overlaps
 * the previous one does not duplicate a segment.
 *
 * Pure orchestration, no DOM and no Vue. The slots are plain mutable objects
 * (reactive() wraps them on the page). Fetch and AbortController are injected
 * so the state machine can be tested without a browser.
 */

export const TRANSCRIPT_WINDOW_SIZE = 500;

export const metadataDetailUrl = (id) => `/api/recordings/${id}?include=metadata`;
export const fullDetailUrl = (id) => `/api/recordings/${id}`;

export const transcriptWindowUrl = (id, {
    translation = false, start = null, end = null, maxSegments = null,
} = {}) => {
    const params = new URLSearchParams();
    params.set('format', 'json');
    if (translation) params.set('translation', 'true');
    if (Number.isFinite(start)) params.set('start', String(start));
    if (Number.isFinite(end)) params.set('end', String(end));
    if (Number.isFinite(maxSegments)) params.set('max_segments', String(maxSegments));
    return `/api/v1/recordings/${id}/transcript?${params.toString()}`;
};

export const fullTranscriptUrl = (id, { translation = false } = {}) => {
    const params = new URLSearchParams();
    params.set('format', 'json');
    if (translation) params.set('translation', 'true');
    return `/api/v1/recordings/${id}/transcript?${params.toString()}`;
};

const numberOrNull = (value) => {
    if (value === null || value === undefined || value === '' || typeof value === 'boolean') return null;
    const n = Number(value);
    return Number.isFinite(n) ? n : null;
};

const textOf = (segment) => {
    if (typeof segment.sentence === 'string') return segment.sentence;
    if (typeof segment.text === 'string') return segment.text;
    return segment.sentence ?? segment.text ?? '';
};

/** One canonical segment of the API transcript shape. */
export const canonicalSegment = (segment, fallbackIndex = 0) => {
    if (!segment || typeof segment !== 'object') return null;
    const index = numberOrNull(segment.index);
    const speaker = segment.speaker ?? null;
    return {
        index: index === null ? fallbackIndex : index,
        speaker,
        speaker_label: segment.speaker_label ?? speaker,
        speaker_id: segment.speaker_id ?? null,
        text: textOf(segment),
        sentence: textOf(segment),
        start_time: numberOrNull(segment.start_time ?? segment.start ?? segment.startTime),
        end_time: numberOrNull(segment.end_time ?? segment.end ?? segment.endTime),
    };
};

export const normalizeSegments = (segments) => {
    const result = [];
    for (let i = 0; i < (segments || []).length; i++) {
        const canonical = canonicalSegment(segments[i], i);
        if (canonical) result.push(canonical);
    }
    return result;
};

/** Canonical segments merged and deduplicated by index. */
export const mergeCanonicalSegments = (existing, incoming) => {
    const byIndex = new Map();
    for (const segment of existing || []) byIndex.set(segment.index, segment);
    for (const segment of incoming || []) byIndex.set(segment.index, segment);
    return [...byIndex.values()].sort((a, b) => a.index - b.index);
};

export const emptySlot = () => ({
    status: 'idle',
    available: false,
    kind: null,
    segments: [],
    raw: null,
    complete: false,
    nextStart: null,
    loadingMore: false,
    error: null,
    duration: null,
    translationLanguage: null,
});

export const resetSlot = (slot, available) => {
    Object.assign(slot, emptySlot(), { available: !!available });
    if (!available) {
        slot.status = 'ready';
        slot.complete = true;
    }
    return slot;
};

/** Apply one API answer to a slot. Returns { added, body } for the caller. */
export const applyTranscriptResponse = (slot, body) => {
    const kind = body && body.kind === 'plain' ? 'plain' : 'segments';
    slot.duration = numberOrNull(body && body.duration);
    slot.translationLanguage = body && body.translation_language ? body.translation_language : null;
    if (kind === 'plain') {
        slot.kind = 'plain';
        slot.raw = typeof body.raw === 'string' ? body.raw : String(body.raw ?? '');
        slot.segments = [];
        slot.complete = true;
        slot.nextStart = null;
        return { added: 1, incoming: [] };
    }
    const before = slot.segments.length;
    const incoming = normalizeSegments(body && Array.isArray(body.segments) ? body.segments : []);
    slot.kind = 'segments';
    slot.raw = null;
    slot.segments = mergeCanonicalSegments(slot.segments, incoming);
    slot.complete = !body || body.next_start === null || body.next_start === undefined;
    slot.nextStart = slot.complete ? null : numberOrNull(body.next_start);
    if (!slot.complete && slot.nextStart === null) slot.complete = true;
    return { added: slot.segments.length - before, incoming };
};

const responseError = async (response) => {
    try {
        const data = await response.json();
        if (data && (data.error || data.message)) return String(data.error || data.message);
    } catch (_) { /* not JSON */ }
    return `Request failed (${response.status})`;
};

const slotHasIndex = (slot, index) => {
    if (slot.complete || slot.kind === 'plain') return true;
    // A slot whose first window is still loading has no segments yet
    if (slot.kind === null) return false;
    return slot.segments.some((segment) => segment.index === index);
};

const slotReachesTime = (slot, time) => {
    if (slot.complete || slot.kind !== 'segments') return true;
    if (Number.isFinite(slot.nextStart) && time < slot.nextStart) return true;
    let last = null;
    for (const segment of slot.segments) {
        const edge = segment.end_time ?? segment.start_time;
        if (edge !== null && (last === null || edge > last)) last = edge;
    }
    if (last === null) return false;
    return time <= last;
};

/**
 * The two transcript slots of one recording, filling them on demand.
 *
 *   createTranscriptFeed({ slots })
 *
 * `slots` is { transcription, translation } (plain objects; created when
 * omitted). open(recording) starts from a metadata or full recording object:
 * a full object already carries its transcript, so the app does not use the
 * feed for it. Every operation returns a Promise; close() aborts what is in
 * flight and makes its answers ignored.
 */
export function createTranscriptFeed({
    slots = { transcription: emptySlot(), translation: emptySlot() },
    fetch: fetchOption = null,
    fetchImpl = fetchOption || ((...args) => fetch(...args)),
    AbortControllerImpl = typeof AbortController !== 'undefined' ? AbortController : null,
    windowSize = TRANSCRIPT_WINDOW_SIZE,
} = {}) {
    let recordingId = null;
    let generation = 0;
    let mode = 'transcription';
    const controllers = new Map();
    const flights = new Map();

    const slotName = (translation) => (translation ? 'translation' : 'transcription');
    const slotFor = (translation = mode === 'translation') => slots[slotName(translation)];

    const availabilityOf = (recording) => {
        const has = (fullKey, ...flags) => {
            if (recording && fullKey in recording) return !!recording[fullKey];
            for (const flag of flags) {
                if (recording && flag in recording && recording[flag] !== undefined && recording[flag] !== null) {
                    return !!recording[flag];
                }
            }
            return false;
        };
        return {
            transcription: has('transcription', 'has_transcription'),
            translation: has('transcription_translation', 'has_transcription_translation', 'has_translation'),
        };
    };

    const cancel = (name) => {
        const controller = controllers.get(name);
        if (controller) {
            try { controller.abort(); } catch (_) { /* ignore */ }
            controllers.delete(name);
        }
    };

    const requestJson = async (url, name, gen) => {
        cancel(name);
        const controller = AbortControllerImpl ? new AbortControllerImpl() : null;
        if (controller) controllers.set(name, controller);
        const response = await fetchImpl(url, controller ? { signal: controller.signal } : {});
        if (gen !== generation) return { stale: true };
        if (!response.ok) throw new Error(await responseError(response));
        const body = await response.json();
        if (gen !== generation) return { stale: true };
        return { body };
    };

    const loadSlot = (name) => {
        const slot = slots[name];
        if (!slot.available || slot.complete || slot.kind === 'plain') return Promise.resolve();
        if (flights.has(name)) return flights.get(name);
        const translation = name === 'translation';
        const gen = generation;
        const id = recordingId;
        if (id === null || id === undefined) return Promise.resolve();

        const task = (async () => {
            const first = slot.status === 'idle';
            const previousStart = Number.isFinite(slot.nextStart) ? slot.nextStart : null;
            const beforeCount = slot.segments.length;
            if (first) slot.status = 'loading';
            else slot.loadingMore = true;
            slot.error = null;

            try {
                const url = transcriptWindowUrl(id, {
                    translation,
                    start: previousStart,
                    maxSegments: windowSize,
                });
                const { body, stale } = await requestJson(url, name, gen);
                if (stale) return;
                if (!body || typeof body !== 'object') throw new Error('Invalid transcript response');
                if (body.kind === 'segments' && !Array.isArray(body.segments)) {
                    throw new Error('Invalid transcript response');
                }

                const result = applyTranscriptResponse(slot, body);
                slot.duration = numberOrNull(body.duration) ?? slot.duration;
                slot.translationLanguage = body.translation_language ?? slot.translationLanguage;

                if (!slot.complete) {
                    const stalledCursor = previousStart !== null && slot.nextStart !== null && slot.nextStart <= previousStart;
                    const capped = slot.nextStart !== null;
                    if ((capped && result.added === 0) || (result.added === 0 && beforeCount > 0) || stalledCursor) {
                        const full = await requestJson(fullTranscriptUrl(id, { translation }), name, gen);
                        if (full.stale) return;
                        const fullBody = full.body;
                        if (!fullBody || typeof fullBody !== 'object') throw new Error('Invalid transcript response');
                        if (fullBody.kind === 'plain') {
                            applyTranscriptResponse(slot, fullBody);
                        } else {
                            const all = normalizeSegments(Array.isArray(fullBody.segments) ? fullBody.segments : []);
                            slot.kind = 'segments';
                            slot.raw = null;
                            slot.segments = mergeCanonicalSegments([], all);
                            slot.complete = true;
                            slot.nextStart = null;
                        }
                        slot.duration = numberOrNull(fullBody.duration) ?? slot.duration;
                        slot.translationLanguage = fullBody.translation_language ?? slot.translationLanguage;
                    }
                }
                slot.status = 'ready';
            } catch (error) {
                if (gen !== generation) return;
                if (error && error.name === 'AbortError') return;
                slot.status = slot.segments.length > 0 || slot.kind === 'plain' ? 'ready' : 'error';
                slot.error = error && error.message ? error.message : String(error);
            } finally {
                slot.loadingMore = false;
                if (gen === generation) {
                    const controller = controllers.get(name);
                    controllers.delete(name);
                    void controller;
                }
            }
        })();

        const running = task.finally(() => {
            if (flights.get(name) === running) flights.delete(name);
        });
        flights.set(name, running);
        return running;
    };

    const loadActive = () => loadSlot(slotName(mode === 'translation'));

    return {
        slots,
        activeSlot: () => slotFor(),
        activeMode: () => mode,
        recordingId: () => recordingId,

        async open(recording) {
            generation += 1;
            for (const name of ['transcription', 'translation']) {
                cancel(name);
                flights.delete(name);
            }
            recordingId = recording && recording.id !== undefined ? recording.id : null;
            const available = availabilityOf(recording);
            resetSlot(slots.transcription, available.transcription);
            resetSlot(slots.translation, available.translation);
            if (recordingId === null) return;
            const active = slotFor();
            if (active.available) await loadActive();
        },

        async setMode(translation) {
            mode = translation ? 'translation' : 'transcription';
            const slot = slotFor();
            if (slot.available && slot.status === 'idle') await loadSlot(slotName(mode === 'translation'));
        },

        async loadMore() {
            const slot = slotFor();
            if (!slot.available || slot.error) return;
            if (slot.status === 'idle') return loadActive();
            if (slot.complete || slot.kind === 'plain') return;
            return loadActive();
        },

        async ensureIndex(index) {
            if (index === null || index === undefined || index < 0) return;
            const gen = generation;
            const initialMode = mode;
            const name = slotName(initialMode === 'translation');
            const slot = slots[name];
            if (!slot.available) return;
            if (slot.status === 'idle') await loadSlot(name);
            let guard = 0;
            while (gen === generation && mode === initialMode
                && slot.available && !slot.complete && !slot.error
                && !slotHasIndex(slot, index) && guard < 10000) {
                await loadSlot(name);
                guard += 1;
            }
        },

        async ensureTime(time) {
            if (!Number.isFinite(time)) return;
            const gen = generation;
            const initialMode = mode;
            const name = slotName(initialMode === 'translation');
            const slot = slots[name];
            if (!slot.available) return;
            if (slot.status === 'idle') await loadSlot(name);
            let guard = 0;
            while (gen === generation && mode === initialMode
                && slot.available && !slot.complete && !slot.error
                && slot.kind !== 'plain' && !slotReachesTime(slot, time) && guard < 10000) {
                await loadSlot(name);
                guard += 1;
            }
        },

        async retry() {
            const slot = slotFor();
            if (!slot.available) return;
            slot.error = null;
            if (slot.status === 'error') slot.status = 'idle';
            if (!slot.complete) await loadActive();
        },

        close() {
            generation += 1;
            for (const name of ['transcription', 'translation']) {
                cancel(name);
                flights.delete(name);
            }
            recordingId = null;
        },
    };
}
