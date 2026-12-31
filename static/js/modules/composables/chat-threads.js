/**
 * The recording chat's threads: one Ambrose conversation per recording,
 * kept in this browser tab.
 *
 * The shared AssistantChat (modules/assistant/chat.js) reads and writes the
 * thread of the recording on screen (its `thread` option), and a turn keeps
 * writing to the thread it started in, so an answer that is still arriving
 * when another recording opens stays with its own recording.
 *
 * Finished messages and drafts go to sessionStorage under a key per user:
 * they survive a reload and are gone when the tab closes. An incognito
 * recording's thread is never stored and is dropped when it is left.
 * At most `max` threads are kept; the least recently used idle thread goes
 * first, and a thread that is answering is never dropped.
 */

export const STORAGE_PREFIX = 'speakr.chatThreads.v1.';
export const DRAFT_PREFIX = 'speakr.chatDraft.';
export const LAST_CHAT_PREFIX = 'speakr.lastChat.';
export const IMPORT_DISMISSED_PREFIX = 'speakr.chatImportDismissed.';
export const IMPORT_KEPT_PREFIX = 'speakr.chatImportKept.';
export const RAIL_OPEN_KEY = 'speakr.chatHistoryRailOpen';
export const MAX_THREADS = 20;
export const MAX_STORED_CHARS = 1500000;
export const MAX_IMPORT_MESSAGES = 200;
export const INCOGNITO_KEY = 'incognito';

// The parts of a turn worth keeping; html is the rendered answer as shown.
const KEPT_FIELDS = ['role', 'content', 'html', 'thinking', 'steps', 'stepsLabel', 'activitySummary',
    'agentStepCount', 'segmentSources', 'sources', 'failed', 'notice'];

const safeStorage = (getStorage) => {
    try { return getStorage() || null; } catch (_) { return null; }
};

/** The key a recording's thread is kept under, or null for none. */
export function threadKey(recording) {
    if (!recording || recording.id === undefined || recording.id === null) return null;
    if (recording.incognito === true || recording.id === INCOGNITO_KEY) return INCOGNITO_KEY;
    return String(recording.id);
}

/** The finished messages of a thread: an answer still arriving and its question are left out. */
export function finishedMessages(thread) {
    let list = Array.isArray(thread.messages) ? thread.messages.slice() : [];
    if (thread.loading) {
        let lastQuestion = -1;
        list.forEach((m, i) => { if (m && m.role === 'user') lastQuestion = i; });
        if (lastQuestion >= 0) list = list.slice(0, lastQuestion);
    }
    return list.filter((m) => m && !m.streaming).map((m) => {
        const kept = {};
        KEPT_FIELDS.forEach((f) => { if (m[f] !== undefined) kept[f] = m[f]; });
        return kept;
    });
}

// The source fields an imported chat may carry: references only, never quote
// text, titles, markers or rendered HTML. The server recomputes quote_hash.
function importSources(sources) {
    const out = [];
    for (const raw of Array.isArray(sources) ? sources : []) {
        if (!raw || typeof raw !== 'object') continue;
        if (out.length >= 100) break;
        const n = raw.n;
        if (!Number.isInteger(n) || n < 1) continue;
        const kind = raw.kind;
        if (kind === 'library' || (kind === undefined && raw.recording_id != null)) {
            if (!Number.isInteger(raw.recording_id) || raw.recording_id < 1) continue;
            const entry = { n, kind: 'library', recording_id: raw.recording_id };
            if (typeof raw.seconds === 'number' && isFinite(raw.seconds)) entry.seconds = raw.seconds;
            out.push(entry);
            continue;
        }
        if (kind !== 'segment' && !(kind === undefined && (
            'segment_index' in raw || 'start_time' in raw || 'speaker' in raw))) continue;
        const entry = {
            n,
            kind: 'segment',
            segment_index: Number.isInteger(raw.segment_index) ? raw.segment_index : null,
            verified: !!raw.verified,
        };
        for (const key of ['start_time', 'end_time']) {
            if (typeof raw[key] === 'number' && isFinite(raw[key])) entry[key] = raw[key];
        }
        if (typeof raw.speaker === 'string') entry.speaker = raw.speaker.slice(0, 120);
        out.push(entry);
    }
    return out;
}

/**
 * The local threads eligible for explicit import: non-incognito recordings
 * with at least one finished, non-failed question/answer pair. Drafts,
 * unfinished answers, failed rows, rendered HTML, titles, quote text and
 * markers are left out. Each returned chat is in the POST /api/chats/import
 * shape.
 */
export function importableChats(threads) {
    let source = threads;
    if (source && source.state && source.state.threads) source = source.state.threads;
    let rows;
    if (Array.isArray(source)) rows = source.slice();
    else if (source && typeof source === 'object') {
        rows = Object.entries(source).map(([key, thread]) => (
            thread && typeof thread === 'object' ? Object.assign({ key }, thread) : thread));
    } else rows = [];
    const chats = [];
    for (const thread of rows) {
        if (!thread || typeof thread !== 'object') continue;
        const key = thread.key !== undefined && thread.key !== null ? String(thread.key) : null;
        if (thread.incognito === true || key === INCOGNITO_KEY || thread.recordingId === INCOGNITO_KEY) continue;
        const rawId = thread.recordingId !== undefined && thread.recordingId !== null ? thread.recordingId : key;
        if (rawId === null || rawId === undefined || rawId === '' || !/^\d+$/.test(String(rawId))) continue;
        const recordingId = parseInt(String(rawId), 10);
        if (!(recordingId >= 1)) continue;
        const finished = finishedMessages(thread);
        const messages = [];
        for (let i = 0; i < finished.length;) {
            const user = finished[i];
            const assistant = finished[i + 1];
            if (!user || !assistant || user.role !== 'user' || assistant.role !== 'assistant'
                    || user.failed || assistant.failed) {
                i += 1;
                continue;
            }
            const q = typeof user.content === 'string' ? user.content.trim() : '';
            const a = typeof assistant.content === 'string' ? assistant.content.trim() : '';
            if (!q || !a) { i += 1; continue; }
            const answer = { role: 'assistant', content: a };
            const sources = importSources(assistant.sources);
            if (sources.length) answer.sources = sources;
            const activity = typeof assistant.activitySummary === 'string'
                ? assistant.activitySummary.trim().slice(0, 240) : '';
            if (activity) answer.activity = activity;
            messages.push({ role: 'user', content: q }, answer);
            i += 2;
        }
        if (messages.length > MAX_IMPORT_MESSAGES) {
            messages.splice(0, messages.length - MAX_IMPORT_MESSAGES);
        }
        if (messages.length >= 2) chats.push({ recording_id: recordingId, messages });
    }
    return chats;
}

/**
 * opts:
 *   reactive         Vue's reactive (an identity function in tests)
 *   storage()        the sessionStorage to use; may throw or return null
 *   userId           the signed-in user; no id means nothing is stored
 *   max, maxChars    limits (defaults above)
 *   now()            clock for least-recently-used order
 */
export function createChatThreads(opts = {}) {
    const reactive = opts.reactive || ((o) => o);
    const getStorage = opts.storage || (() => window.sessionStorage);
    const userId = opts.userId === undefined || opts.userId === null ? '' : String(opts.userId);
    const max = opts.max || MAX_THREADS;
    const maxChars = opts.maxChars || MAX_STORED_CHARS;
    let tick = 0;
    const now = opts.now || (() => ++tick);
    const storageKey = userId ? STORAGE_PREFIX + userId : null;

    const state = reactive({ threads: {}, currentKey: null });
    // Shown when no recording is open; never kept.
    const none = reactive(blank(null, {}));

    function blank(key, recording) {
        return {
            key, recordingId: key === INCOGNITO_KEY ? null : (key === null ? null : recording.id),
            title: (recording && recording.title) || '', incognito: key === INCOGNITO_KEY,
            messages: [], input: '', loading: false, status: '', following: true,
            controller: null, lastUsed: 0, dropped: false,
        };
    }

    const get = (key) => (key === null || key === undefined ? null : state.threads[key] || null);
    const current = () => get(state.currentKey) || none;

    const abort = (thread) => {
        try { if (thread && thread.controller) thread.controller.abort(); } catch (_) { /* gone */ }
    };

    const remove = (key) => {
        const thread = state.threads[key];
        if (!thread) return;
        thread.dropped = true;
        abort(thread);
        delete state.threads[key];
    };

    /** Drop the least recently used idle threads beyond the limit (never the one on screen). */
    const evict = () => {
        const keys = Object.keys(state.threads);
        if (keys.length <= max) return;
        const idle = keys
            .filter((k) => k !== state.currentKey && !state.threads[k].loading)
            .sort((a, b) => state.threads[a].lastUsed - state.threads[b].lastUsed);
        let extra = keys.length - max;
        for (const k of idle) {
            if (extra <= 0) break;
            remove(k);
            extra -= 1;
        }
    };

    // ------------------------------------------------------------ storage
    const serialize = (keys) => JSON.stringify({
        threads: keys.map((k) => {
            const thread = state.threads[k];
            return { key: k, recordingId: thread.recordingId, title: thread.title, lastUsed: thread.lastUsed,
                input: thread.input || '', messages: finishedMessages(thread) };
        }).filter((t) => t.messages.length || t.input),
    });

    /** Write the stored threads; on a full quota, leave out the oldest until it fits. */
    const save = () => {
        if (!storageKey) return false;
        const storage = safeStorage(getStorage);
        if (!storage) return false;
        let keys = Object.keys(state.threads)
            .filter((k) => !state.threads[k].incognito)
            .sort((a, b) => state.threads[b].lastUsed - state.threads[a].lastUsed);
        while (true) {
            let text;
            try { text = serialize(keys); } catch (_) { return false; }
            if (text.length <= maxChars) {
                try { storage.setItem(storageKey, text); return true; } catch (_) { /* quota: try smaller */ }
            }
            if (!keys.length) break;
            keys = keys.slice(0, -1);
        }
        try { storage.removeItem(storageKey); } catch (_) { /* nothing to do */ }
        return false;
    };

    /** Bring back the threads this tab kept for this user; other users' threads are removed. */
    const restore = () => {
        const storage = safeStorage(getStorage);
        if (!storage) return 0;
        try {
            const stale = [];
            for (let i = 0; i < storage.length; i++) {
                const k = storage.key(i);
                if (k && k.startsWith(STORAGE_PREFIX) && k !== storageKey) stale.push(k);
            }
            stale.forEach((k) => storage.removeItem(k));
        } catch (_) { /* storage unavailable */ }
        if (!storageKey) return 0;
        let data = null;
        try { data = JSON.parse(storage.getItem(storageKey) || 'null'); } catch (_) { data = null; }
        if (!data || !Array.isArray(data.threads)) return 0;
        let count = 0;
        data.threads.forEach((saved) => {
            if (!saved || typeof saved.key !== 'string' || saved.key === INCOGNITO_KEY) return;
            if (state.threads[saved.key]) return;
            const thread = blank(saved.key, { id: saved.recordingId, title: saved.title });
            thread.input = typeof saved.input === 'string' ? saved.input : '';
            thread.messages = (Array.isArray(saved.messages) ? saved.messages : [])
                .filter((m) => m && (m.role === 'user' || m.role === 'assistant'))
                .map((m) => Object.assign({ streaming: false, showSteps: false, thinkingExpanded: false,
                    steps: [], segmentSources: [], sources: [], notice: null }, m));
            thread.lastUsed = typeof saved.lastUsed === 'number' ? saved.lastUsed : 0;
            state.threads[saved.key] = reactive(thread);
            count += 1;
        });
        // Keep the clock ahead of restored threads.
        const newest = Math.max(0, ...Object.values(state.threads).map((t) => t.lastUsed));
        if (!opts.now) tick = Math.max(tick, newest);
        evict();
        return count;
    };

    // ------------------------------------------------------------ switching
    /**
     * Show the thread of `recording` (null for none). Opening another
     * recording after an incognito one drops the incognito thread (as the
     * incognito recording itself goes). Returns the thread now on screen.
     */
    const select = (recording) => {
        const key = threadKey(recording);
        const previous = state.currentKey;
        if (key !== null && key !== INCOGNITO_KEY && state.threads[INCOGNITO_KEY]) remove(INCOGNITO_KEY);
        state.currentKey = key;
        if (key === null) { save(); return none; }
        let thread = state.threads[key];
        if (!thread) {
            state.threads[key] = reactive(blank(key, recording));
            thread = state.threads[key];
        }
        if (recording && recording.title) thread.title = recording.title;
        thread.lastUsed = now();
        evict();
        if (previous !== key) save();
        return thread;
    };

    /** Clear the thread on screen: stop its answer and empty it. */
    const clearCurrent = () => {
        const thread = current();
        abort(thread);
        thread.messages = [];
        save();
    };

    /** Drop the threads of deleted recordings. */
    const drop = (ids) => {
        (Array.isArray(ids) ? ids : [ids]).forEach((id) => {
            const key = threadKey({ id });
            if (key && key !== INCOGNITO_KEY) remove(key);
        });
        save();
    };

    /** Sign-out: drop every thread and every stored copy. */
    const clearAll = () => {
        Object.keys(state.threads).forEach(remove);
        removeStoredThreads(getStorage);
    };

    /** True while the thread of recording `id` is answering and another recording is on screen. */
    const isAnsweringElsewhere = (id) => {
        const key = threadKey({ id });
        const thread = get(key);
        return !!(thread && thread.loading && key !== state.currentKey);
    };

    /**
     * True when recording `id` has a chat in this tab: a thread with at least
     * one message. Incognito threads and empty ones (cleared, or only a
     * draft) do not count.
     */
    const hasChat = (id) => {
        const key = threadKey({ id });
        if (key === null || key === INCOGNITO_KEY) return false;
        const thread = get(key);
        return !!(thread && Array.isArray(thread.messages) && thread.messages.length > 0);
    };

    return {
        state, current, get, select, save, restore, clearCurrent, drop, clearAll,
        isAnsweringElsewhere, hasChat, storageKey,
        isCurrent: (thread) => !!thread && thread === current(),
        count: () => Object.keys(state.threads).length,
    };
}

/** Clear every stored thread when a sign-out form is sent (any page). */
export function clearThreadsOnSignOut(clear, doc = document) {
    try {
        doc.addEventListener('submit', (event) => {
            const form = event.target;
            const action = form && form.getAttribute ? form.getAttribute('action') || '' : '';
            if (/\/logout\/?$/.test(action)) clear();
        }, true);
    } catch (_) { /* no document */ }
}

const CLEARED_KEY = (k) => !!k && (
    k.startsWith(STORAGE_PREFIX) || k.startsWith(DRAFT_PREFIX)
    || k.startsWith(LAST_CHAT_PREFIX) || k.startsWith(IMPORT_DISMISSED_PREFIX)
    || k.startsWith(IMPORT_KEPT_PREFIX)
    || k === RAIL_OPEN_KEY);

const clearKeys = (storage) => {
    if (!storage) return;
    try {
        const keys = [];
        for (let i = 0; i < storage.length; i++) {
            const k = storage.key(i);
            if (CLEARED_KEY(k)) keys.push(k);
        }
        keys.forEach((k) => storage.removeItem(k));
    } catch (_) { /* storage unavailable */ }
};

/** Remove stored threads, drafts and saved-chat local state on sign-out. */
export function removeStoredThreads(getStorage = () => window.sessionStorage) {
    let passed = null;
    try { passed = typeof getStorage === 'function' ? getStorage() : getStorage; } catch (_) { passed = null; }
    clearKeys(passed);
    for (const name of ['sessionStorage', 'localStorage']) {
        try {
            const other = typeof window !== 'undefined' ? window[name] : null;
            if (other && other !== passed) clearKeys(other);
        } catch (_) { /* storage unavailable */ }
    }
}

/**
 * Drop only the imported legacy threads from their stored copy. Returns the
 * number of threads left in the stored document.
 */
export function removeStoredThreadsForRecordings(recordingIds, opts = {}) {
    const ids = new Set((Array.isArray(recordingIds) ? recordingIds : [recordingIds]).map(String));
    const getStorage = opts.getStorage || opts.storage || (() => window.sessionStorage);
    const storage = safeStorage(typeof getStorage === 'function' ? getStorage : () => getStorage);
    if (!storage) return 0;
    const userId = opts.userId === undefined || opts.userId === null ? '' : String(opts.userId);
    const preferred = userId ? STORAGE_PREFIX + userId : null;
    const keys = [];
    try {
        if (preferred) keys.push(preferred);
        else {
            for (let i = 0; i < storage.length; i++) {
                const k = storage.key(i);
                if (k && k.startsWith(STORAGE_PREFIX)) keys.push(k);
            }
        }
    } catch (_) { return 0; }
    let remaining = 0;
    for (const key of keys) {
        let data = null;
        try { data = JSON.parse(storage.getItem(key) || 'null'); } catch (_) { data = null; }
        if (!data || !Array.isArray(data.threads)) continue;
        const keep = data.threads.filter((t) => {
            if (!t || typeof t !== 'object') return false;
            const rid = t.recordingId !== undefined && t.recordingId !== null ? t.recordingId : t.key;
            return !ids.has(String(rid)) && !ids.has(String(t.key));
        });
        remaining += keep.length;
        try {
            if (keep.length) storage.setItem(key, JSON.stringify({ threads: keep }));
            else storage.removeItem(key);
        } catch (_) { /* storage unavailable */ }
    }
    return remaining;
}
