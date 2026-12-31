/**
 * Citations in an Ambrose answer (phase 2b): one numbering for a whole chat.
 *
 * Two kinds of citation reach the browser:
 *   - segment markers [S12 "exact words"] for the recording open in the
 *     panel; the server sends a `source` event for each one before the text
 *     that carries it (src/services/assistant_events.py);
 *   - links to other recordings, [Title @ 12:34](/recordings/73?t=754),
 *     which the model writes for what it found with the library tools (the
 *     Ask page, and the panel when it searched other recordings).
 *
 * Both are shown as numbered markers with one Sources list under the answer.
 * Numbers continue through the chat: an earlier answer's numbers stay, and
 * citing the same segment quote or the same recording again reuses its
 * number. The numbering an answer showed is kept on it as `sources` and sent
 * back with the history, so "tell me more about 3" means what the user saw.
 *
 * Pure string functions, so they run under vitest without a DOM; render.js
 * turns the placeholders into elements.
 */

// Wraps an occurrence number put in place of a citation, so only our
// placeholders become markers (a "[1]" the model writes stays text).
export const CITE_MARK = '⁣';
export const PLACEHOLDER_RE = /⁣\[(\d+)\]⁣/g;

// [S12 "quote"] or [S12], then [text](/recordings/<id>?t=<seconds>)
const CITE_RE = /\[S(\d+)(?:\s+"([^"\]]*)")?\]|\[([^\]\n]+)\]\((\/recordings\/(\d+)(?:\?t=(\d+))?)\)/g;
const STATED_TIME_RE = /@\s*(\d+(?::\d{1,2}){0,2})\s*$/;

export const normQuote = (text) => String(text || '').replace(/\s+/g, ' ').trim().toLowerCase();

const SHA256_K = new Uint32Array([
    0x428a2f98, 0x71374491, 0xb5c0fbcf, 0xe9b5dba5, 0x3956c25b, 0x59f111f1, 0x923f82a4, 0xab1c5ed5,
    0xd807aa98, 0x12835b01, 0x243185be, 0x550c7dc3, 0x72be5d74, 0x80deb1fe, 0x9bdc06a7, 0xc19bf174,
    0xe49b69c1, 0xefbe4786, 0x0fc19dc6, 0x240ca1cc, 0x2de92c6f, 0x4a7484aa, 0x5cb0a9dc, 0x76f988da,
    0x983e5152, 0xa831c66d, 0xb00327c8, 0xbf597fc7, 0xc6e00bf3, 0xd5a79147, 0x06ca6351, 0x14292967,
    0x27b70a85, 0x2e1b2138, 0x4d2c6dfc, 0x53380d13, 0x650a7354, 0x766a0abb, 0x81c2c92e, 0x92722c85,
    0xa2bfe8a1, 0xa81a664b, 0xc24b8b70, 0xc76c51a3, 0xd192e819, 0xd6990624, 0xf40e3585, 0x106aa070,
    0x19a4c116, 0x1e376c08, 0x2748774c, 0x34b0bcb5, 0x391c0cb3, 0x4ed8aa4a, 0x5b9cca4f, 0x682e6ff3,
    0x748f82ee, 0x78a5636f, 0x84c87814, 0x8cc70208, 0x90befffa, 0xa4506ceb, 0xbef9a3f7, 0xc67178f2,
]);
const rotr = (x, n) => ((x >>> n) | (x << (32 - n))) >>> 0;
const utf8Bytes = (text) => {
    if (typeof TextEncoder !== 'undefined') return new TextEncoder().encode(text);
    const out = [];
    for (let i = 0; i < text.length; i++) {
        let c = text.charCodeAt(i);
        if (c >= 0xd800 && c <= 0xdbff && i + 1 < text.length) {
            const next = text.charCodeAt(++i);
            if (next >= 0xdc00 && next <= 0xdfff) c = 0x10000 + ((c - 0xd800) << 10) + (next - 0xdc00);
            else i--;
        }
        if (c < 0x80) out.push(c);
        else if (c < 0x800) out.push(0xc0 | (c >> 6), 0x80 | (c & 0x3f));
        else if (c < 0x10000) out.push(0xe0 | (c >> 12), 0x80 | ((c >> 6) & 0x3f), 0x80 | (c & 0x3f));
        else out.push(0xf0 | (c >> 18), 0x80 | ((c >> 12) & 0x3f), 0x80 | ((c >> 6) & 0x3f), 0x80 | (c & 0x3f));
    }
    return Uint8Array.from(out);
};
const sha256Hex = (text) => {
    const bytes = utf8Bytes(text);
    const bitLength = bytes.length * 8;
    const total = (((bytes.length + 9 + 63) >> 6) << 6);
    const data = new Uint8Array(total);
    data.set(bytes);
    data[bytes.length] = 0x80;
    const view = new DataView(data.buffer);
    view.setUint32(total - 8, Math.floor(bitLength / 4294967296));
    view.setUint32(total - 4, bitLength % 4294967296);
    let h0 = 0x6a09e667, h1 = 0xbb67ae85, h2 = 0x3c6ef372, h3 = 0xa54ff53a;
    let h4 = 0x510e527f, h5 = 0x9b05688c, h6 = 0x1f83d9ab, h7 = 0x5be0cd19;
    const w = new Uint32Array(64);
    for (let offset = 0; offset < total; offset += 64) {
        for (let i = 0; i < 16; i++) w[i] = view.getUint32(offset + i * 4);
        for (let i = 16; i < 64; i++) {
            const s0 = (rotr(w[i - 15], 7) ^ rotr(w[i - 15], 18) ^ (w[i - 15] >>> 3)) >>> 0;
            const s1 = (rotr(w[i - 2], 17) ^ rotr(w[i - 2], 19) ^ (w[i - 2] >>> 10)) >>> 0;
            w[i] = (w[i - 16] + s0 + w[i - 7] + s1) >>> 0;
        }
        let a = h0, b = h1, c = h2, d = h3, e = h4, f = h5, g = h6, h = h7;
        for (let i = 0; i < 64; i++) {
            const s1 = (rotr(e, 6) ^ rotr(e, 11) ^ rotr(e, 25)) >>> 0;
            const ch = ((e & f) ^ (~e & g)) >>> 0;
            const temp1 = (h + s1 + ch + SHA256_K[i] + w[i]) >>> 0;
            const s0 = (rotr(a, 2) ^ rotr(a, 13) ^ rotr(a, 22)) >>> 0;
            const maj = ((a & b) ^ (a & c) ^ (b & c)) >>> 0;
            const temp2 = (s0 + maj) >>> 0;
            h = g; g = f; f = e; e = (d + temp1) >>> 0;
            d = c; c = b; b = a; a = (temp1 + temp2) >>> 0;
        }
        h0 = (h0 + a) >>> 0; h1 = (h1 + b) >>> 0; h2 = (h2 + c) >>> 0; h3 = (h3 + d) >>> 0;
        h4 = (h4 + e) >>> 0; h5 = (h5 + f) >>> 0; h6 = (h6 + g) >>> 0; h7 = (h7 + h) >>> 0;
    }
    return [h0, h1, h2, h3, h4, h5, h6, h7].map((v) => v.toString(16).padStart(8, '0')).join('');
};

/** The first 16 hex characters of SHA-256 over the normalized quote (server quote_hash). */
export function quoteHash(text) {
    return sha256Hex(normQuote(text)).slice(0, 16);
}

const isStoredSegment = (entry) => !!entry && entry.quote == null &&
    (entry.quote_hash !== undefined || entry.kind === 'segment');
const isStoredLibrary = (entry) => !!entry &&
    (entry.kind === 'library' || (entry.kind === undefined && entry.recording_id != null));

/** The identity of a cited thing: a recording, or a quote in a segment. */
export function citationKey(entry) {
    if (!entry) return '';
    if (entry.kind === 'library' || (entry.kind === undefined && entry.recording_id != null)) {
        return 'R' + entry.recording_id;
    }
    const where = entry.segment_index != null ? entry.segment_index : (entry.marker || '');
    if (entry.quote == null && entry.quote_hash !== undefined) {
        return 'S' + where + '|h:' + (entry.quote_hash || '');
    }
    return 'S' + where + '|' + normQuote(entry.quote);
}

/** The numbers shown in the messages before `index`: {numbers: key -> n, next}. */
export function priorNumbers(messages, index) {
    const numbers = new Map();
    let max = 0;
    const list = Array.isArray(messages) ? messages : [];
    for (let i = 0; i < Math.min(index, list.length); i++) {
        const sources = list[i] && Array.isArray(list[i].sources) ? list[i].sources : [];
        for (const source of sources) {
            if (!source || !Number.isInteger(source.n)) continue;
            const key = citationKey(source);
            if (!numbers.has(key)) numbers.set(key, source.n);
            if (source.n > max) max = source.n;
        }
    }
    return { numbers, next: max + 1 };
}

function statedSeconds(text) {
    const m = String(text || '').match(STATED_TIME_RE);
    if (!m) return null;
    return m[1].split(':').map(Number).reduce((acc, part) => acc * 60 + part, 0);
}

/**
 * Number the citations of one answer.
 *
 * Returns {text, occurrences, sources}: the markdown with each citation
 * replaced by a placeholder for its occurrence, the occurrences in order
 * ({n, kind, seconds, recording_id, title, verified}), and this answer's
 * sources once each in number order. A segment marker without its `source`
 * event (a plain-text transcript) is left as text.
 */
export function numberAnswer(content, segmentSources, prior, persistedSources) {
    const legacySources = [];
    const storedList = [];
    const collect = (list, forceStored) => {
        for (const s of Array.isArray(list) ? list : []) {
            if (!s) continue;
            if (forceStored) storedList.push(s);
            else if (typeof s.marker === 'string' && s.marker) legacySources.push(s);
            else if (isStoredLibrary(s) || isStoredSegment(s)) storedList.push(s);
        }
    };
    collect(segmentSources, false);
    collect(persistedSources, true);

    const byMarker = new Map();
    for (const s of legacySources) byMarker.set(s.marker, s);

    const storedSegments = [];
    const storedByHash = new Map();
    const storedBySegment = new Map();
    const storedByRecording = new Map();
    for (const s of storedList) {
        if (isStoredLibrary(s) || s.kind === 'library') {
            if (s.recording_id != null) storedByRecording.set(Number(s.recording_id), s);
            continue;
        }
        storedSegments.push(s);
        const segmentIndex = s.segment_index != null ? s.segment_index : null;
        const indexKey = segmentIndex === null ? 'null' : String(segmentIndex);
        if (s.quote_hash) storedByHash.set(indexKey + '|' + s.quote_hash, s);
        if (!storedBySegment.has(segmentIndex)) storedBySegment.set(segmentIndex, []);
        storedBySegment.get(segmentIndex).push(s);
    }
    for (const list of storedBySegment.values()) list.sort((a, b) => (Number(a.n) || 0) - (Number(b.n) || 0));

    const numbers = new Map(prior && prior.numbers ? prior.numbers : []);
    let next = prior && prior.next ? prior.next : 1;
    const occurrences = [];
    const listed = new Map();

    const numberOf = (entry, storedN) => {
        const key = citationKey(entry);
        if (Number.isInteger(storedN) && storedN >= 1) {
            entry.n = storedN;
            numbers.set(key, storedN);
            if (storedN >= next) next = storedN + 1;
        } else {
            if (!numbers.has(key)) numbers.set(key, next++);
            entry.n = numbers.get(key);
            if (entry.n >= next) next = entry.n + 1;
        }
        const seen = listed.get(key);
        if (!seen) listed.set(key, entry);
        else {
            if (entry.title && (!seen.title || entry.title.length > seen.title.length)) seen.title = entry.title;
            if (entry.available === false) seen.available = false;
        }
        return entry.n;
    };
    const placeholder = (occurrence) => {
        occurrences.push(occurrence);
        return `${CITE_MARK}[${occurrences.length - 1}]${CITE_MARK}`;
    };

    const text = (typeof content === 'string' ? content : '').replace(CITE_RE,
        (match, segIndex, _quote, linkText, href, recId, seek) => {
            if (segIndex !== undefined) {
                const source = byMarker.get(match);
                if (source) {
                    const entry = {
                        kind: 'segment', segment_index: source.segment_index ?? null, marker: source.marker,
                        start_time: source.start_time ?? null, end_time: source.end_time ?? null,
                        speaker: source.speaker || null, quote: source.quote || null, verified: !!source.verified,
                    };
                    const n = numberOf(entry);
                    return placeholder({ n, kind: 'segment', seconds: entry.start_time, verified: entry.verified });
                }
                if (storedSegments.length) {
                    const segmentIndex = Number(segIndex);
                    const quote = _quote || '';
                    const hash = quote ? quoteHash(quote) : null;
                    const indexKey = String(segmentIndex);
                    let stored = hash ? storedByHash.get(indexKey + '|' + hash) : null;
                    if (!stored && storedBySegment.has(segmentIndex)) {
                        const candidates = storedBySegment.get(segmentIndex);
                        stored = candidates.length ? candidates[0] : null;
                    }
                    if (!stored && hash) stored = storedByHash.get('null|' + hash) || null;
                    if (!stored) return match;
                    const entry = {
                        kind: 'segment',
                        segment_index: stored.segment_index ?? null,
                        start_time: stored.start_time ?? null,
                        end_time: stored.end_time ?? null,
                        speaker: stored.speaker || null,
                        quote: null,
                        verified: !!stored.verified,
                    };
                    if (stored.quote_hash !== undefined) entry.quote_hash = stored.quote_hash;
                    const n = numberOf(entry, stored.n);
                    return placeholder({ n, kind: 'segment', seconds: entry.start_time, verified: entry.verified });
                }
                return match;
            }
            const raw = linkText.trim();
            const stated = raw.match(STATED_TIME_RE);
            let seconds = seek !== undefined ? parseInt(seek, 10) : statedSeconds(raw);
            const title = (stated ? raw.slice(0, stated.index) : raw).trim() || null;
            const recordingId = Number(recId);
            const stored = storedByRecording.get(recordingId);
            if (stored) {
                if (seconds == null && stored.seconds != null) seconds = stored.seconds;
                const entry = {
                    kind: 'library', recording_id: recordingId,
                    title: stored.title !== undefined ? stored.title : title,
                    seconds,
                };
                if (stored.available !== undefined) entry.available = !!stored.available;
                const n = numberOf(entry, stored.n);
                const occurrence = { n, kind: 'library', recording_id: recordingId, seconds,
                    title: entry.title !== null && entry.title !== undefined ? entry.title : title };
                if (entry.available === false) occurrence.available = false;
                return placeholder(occurrence);
            }
            const entry = { kind: 'library', recording_id: recordingId, title };
            const n = numberOf(entry);
            return placeholder({ n, kind: 'library', recording_id: recordingId, seconds, title });
        });

    const sources = [...listed.values()].sort((a, b) => a.n - b.n);
    return { text, occurrences, sources };
}

/** m:ss or h:mm:ss. */
export function formatClock(seconds) {
    const s = Math.max(0, Math.floor(Number(seconds) || 0));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
    return h > 0
        ? h + ':' + String(m).padStart(2, '0') + ':' + String(sec).padStart(2, '0')
        : m + ':' + String(sec).padStart(2, '0');
}

/**
 * A library source's title, or its id when the model gave none. A recording
 * the user cannot open any more has neither: the caller shows its own label.
 */
export const sourceTitle = (source) => {
    if (source && typeof source.title === 'string' && source.title) return source.title;
    return source && source.available === false ? '' : '#' + (source ? source.recording_id : '');
};

/** Whether a library source's recording is still available to the user. */
export const sourceAvailable = (source) => !(source && source.available === false);

/**
 * An answer as plain text for copy and download: citations as [n], an
 * optional notice under the answer, and the sources listed under `label`.
 */
export function plainAnswer(content, segmentSources, prior, label, notice, persistedSources, unavailableLabel = '') {
    const { text, occurrences, sources } = numberAnswer(content, segmentSources, prior, persistedSources);
    const plain = text.replace(PLACEHOLDER_RE, (_m, k) => `[${occurrences[Number(k)].n}]`);
    const note = notice == null ? '' : String(notice).trim();
    const answer = note ? `${plain}\n\n${note}` : plain;
    if (!sources.length) return answer;
    const lines = sources.map((s) => {
        if (s.kind === 'library') {
            return `${s.n}. ${sourceTitle(s) || (sourceAvailable(s) ? '' : unavailableLabel || '')}`;
        }
        const head = [s.start_time != null ? formatClock(s.start_time) : '', s.speaker || ''].filter(Boolean).join(' ');
        const quote = s.quote ? `“${s.quote}”` : '';
        return `${s.n}. ${[head, quote].filter(Boolean).join(': ')}`;
    });
    return `${answer}\n\n${label}\n${lines.join('\n')}`;
}

/** The sources as the history sends them back: only the fields the server reads. */
export function historySources(sources) {
    if (!Array.isArray(sources) || !sources.length) return undefined;
    return sources.map((s) => (s.kind === 'library'
        ? { n: s.n, recording_id: s.recording_id, title: s.title || '' }
        : { n: s.n, segment_index: s.segment_index, start_time: s.start_time, speaker: s.speaker, quote: s.quote }));
}
