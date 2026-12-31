/**
 * What the tests of saved chats share: a small Vue, a browser without a page,
 * and a server with the /api/chats routes that keeps chats in memory.
 */
import { vi } from 'vitest';

const isPlain = (value) => Array.isArray(value)
    || (value !== null && typeof value === 'object' && Object.getPrototypeOf(value) === Object.prototype);

/** ref, reactive, computed and watch: deep and proxied as in Vue; computed values are never cached. */
export function smallVue() {
    const proxies = new WeakMap();
    const raws = new WeakMap();
    const watchers = new Set();
    const isRef = (value) => !!(value && value.isRef);
    const raw = (value) => raws.get(value) || value;
    const changed = () => [...watchers].forEach((check) => check());
    const reactive = (object) => {
        if (!isPlain(object) || raws.has(object)) return object;
        if (!proxies.has(object)) {
            const proxy = new Proxy(object, {
                get(target, key, receiver) {
                    const value = Reflect.get(target, key, receiver);
                    return isRef(value) ? value.value : reactive(value);
                },
                set(target, key, value) {
                    if (isRef(target[key]) && !isRef(value)) target[key].value = value;
                    else target[key] = raw(value);
                    changed();
                    return true;
                },
                deleteProperty(target, key) {
                    delete target[key];
                    changed();
                    return true;
                },
            });
            proxies.set(object, proxy);
            raws.set(proxy, object);
        }
        return proxies.get(object);
    };
    const ref = (initial) => {
        let current = raw(initial);
        return {
            isRef: true,
            get value() { return reactive(current); },
            set value(next) { current = raw(next); changed(); },
        };
    };
    const computed = (options) => {
        const get = options.get || options;
        return { isRef: true, get value() { return get(); }, set value(next) { options.set(next); } };
    };
    const watch = (source, callback, { flush, immediate } = {}) => {
        const get = isRef(source) ? () => source.value : source;
        let before = get();
        let queued = false;
        const check = () => {
            queued = false;
            const now = get();
            if (now === before) return;
            const old = before;
            before = now;
            callback(now, old);
        };
        watchers.add(flush === 'sync' ? check : () => {
            if (!queued) { queued = true; Promise.resolve().then(check); }
        });
        if (immediate) callback(before);
    };
    return {
        ref, shallowRef: ref, reactive, computed, watch,
        nextTick: (fn) => Promise.resolve().then(fn),
    };
}

export const memoryStorage = (data = {}) => ({
    data,
    get length() { return Object.keys(data).length; },
    key: (i) => Object.keys(data)[i] ?? null,
    getItem: (key) => (key in data ? data[key] : null),
    setItem: (key, value) => { data[key] = String(value); },
    removeItem: (key) => { delete data[key]; },
});

const abortError = () => Object.assign(new Error('aborted'), { name: 'AbortError' });
const json = (body, status = 200) => ({
    ok: status < 400, status, headers: { get: () => 'application/json' }, json: async () => structuredClone(body),
});

/** A server-sent event response whose events the test sends. */
function eventStream() {
    const queue = [];
    let wake = () => {};
    const push = (item) => { queue.push(item); wake(); };
    const stream = {
        aborted: false,
        send: (data) => push(new TextEncoder().encode(`data: ${JSON.stringify(data)}\n\n`)),
        end: () => push(null),
        breakOff: () => push(new Error('network')),
        response(signal) {
            const onAbort = () => { stream.aborted = true; push(abortError()); };
            if (signal) signal.addEventListener('abort', onAbort);
            return {
                ok: true, status: 200, headers: { get: () => 'text/event-stream' },
                body: {
                    getReader: () => ({
                        async read() {
                            while (!queue.length) await new Promise((resolve) => { wake = resolve; });
                            const item = queue.shift();
                            if (item instanceof Error) throw item;
                            return item === null ? { done: true } : { done: false, value: item };
                        },
                        cancel() {},
                    }),
                },
            };
        },
    };
    return stream;
}

/** The routes of saved chats. `calls` has every request; `hold(test)` keeps matching ones until released. */
export function chatServer() {
    let nextId = 1;
    let clock = Date.parse('2026-12-30T10:00:00Z');
    const now = () => new Date(clock += 1000).toISOString();
    const chats = [];
    const calls = [];
    const holds = [];
    const streams = [];
    const failures = [];

    const touch = (chat) => { chat.last_activity_at = now(); chat.updated_at = chat.last_activity_at; };
    const row = (chat) => {
        const { messages, memory, ...rest } = chat;
        return {
            ...rest, message_count: messages.length,
            has_active_stream: messages.some((message) => message.status === 'streaming'),
        };
    };
    const addMessage = (chat, fields) => {
        const message = {
            id: nextId++, seq: (chat.messages.at(-1)?.seq || 0) + 1, status: 'complete', error_code: null,
            sources: [], steps: [], created_at: now(), client_message_id: null, stop_requested: false, ...fields,
        };
        chat.messages.push(message);
        touch(chat);
        return message;
    };
    const addChat = (fields = {}, ...turns) => {
        const chat = {
            id: nextId++, kind: fields.recording_id ? 'recording' : 'ask', recording_id: null, title: null,
            title_source: null, pinned: false, stale_at: null, stale_reason: null, created_at: now(), messages: [],
            ...fields,
        };
        touch(chat);
        chats.push(chat);
        turns.forEach(([question, answer]) => {
            addMessage(chat, { role: 'user', content: question });
            addMessage(chat, { role: 'assistant', content: answer });
        });
        return chat;
    };

    const ask = (chat, { message, client_message_id: clientId }) => {
        const asked = chat.messages.find((item) => item.client_message_id === clientId);
        if (asked) {
            const answer = chat.messages.find((item) => item.seq === asked.seq + 1);
            if (answer.status !== 'failed' && (answer.content || answer.status === 'streaming')) {
                return json({ replayed: true, chat: row(chat), messages: [asked, answer] });
            }
            Object.assign(answer, { status: 'streaming', content: '', error_code: null });
            return answerStream(chat, asked, answer);
        }
        if (row(chat).has_active_stream) return json({ code: 'turn_in_progress', error: 'Still answering' }, 409);
        if (!chat.title) Object.assign(chat, { title: message, title_source: 'auto' });
        const question = addMessage(chat, { role: 'user', content: message, client_message_id: clientId });
        if (api.refuseNext) {
            // Refused after the question was stored, as for a used-up budget
            addMessage(chat, { role: 'assistant', content: '', ...api.refuseNext });
            api.refuseNext = null;
            return json({ error: 'Refused', budget_exceeded: true }, 403);
        }
        return answerStream(chat, question, addMessage(chat, { role: 'assistant', content: '', status: 'streaming' }));
    };
    const answerStream = (chat, question, answer) => {
        const stream = eventStream();
        Object.assign(stream, {
            chat, question, answer,
            write(text) {
                answer.content += text;
                stream.send({ delta: text });
            },
            finish(status = 'complete', code = null) {
                Object.assign(answer, { status, error_code: code });
                touch(chat);
                stream.send(code ? { error: 'failed', code } : { end_of_stream: true });
                stream.send({ saved: true, assistant_message_id: answer.id, status, seq: answer.seq });
                stream.end();
            },
        });
        stream.send({ chat: {
            id: chat.id, title: chat.title, title_source: chat.title_source, seq: question.seq,
            assistant_seq: answer.seq, user_message_id: question.id, assistant_message_id: answer.id,
        } });
        streams.push(stream);
        return stream;
    };

    const page = (chat, params) => {
        const limit = Number(params.get('limit') || 100);
        const before = Number(params.get('before_seq') || Infinity);
        const after = Number(params.get('after_seq') || 0);
        const found = chat.messages.filter((message) => message.seq < before && message.seq > after);
        const messages = params.has('after_seq') ? found.slice(0, limit) : found.slice(-limit);
        const older = messages.length > 0 && chat.messages.some((message) => message.seq < messages[0].seq);
        return json({ chat: { ...row(chat), memory: chat.memory || null }, messages, has_more_older: older });
    };

    const answer = (method, url, body) => {
        const [, idText, rest = ''] = url.pathname.match(/^\/api\/chats(?:\/(\d+|import))?(\/\w+)?$/);
        if (idText === 'import') return api.onImport(body);
        if (!idText && method === 'GET') {
            const [recordingId, q] = [url.searchParams.get('recording_id'), url.searchParams.get('q')];
            const found = chats.filter((chat) => chat.kind === url.searchParams.get('kind') && chat.messages.length
                && (!recordingId || chat.recording_id === Number(recordingId))
                && (!q || (chat.title || '').toLowerCase().includes(q.toLowerCase())))
                .sort((a, b) => Date.parse(b.last_activity_at) - Date.parse(a.last_activity_at));
            const offset = Number(url.searchParams.get('offset'));
            const limit = Number(url.searchParams.get('limit'));
            return json({ chats: found.slice(offset, offset + limit).map(row), total: found.length, has_more: found.length > offset + limit });
        }
        if (!idText) return json({ chat: row(addChat(body)) }, 201);
        const chat = chats.find((item) => item.id === Number(idText));
        if (!chat) return json({ code: 'chat_not_found', error: 'Gone' }, 404);
        if (rest === '/messages') return ask(chat, body);
        if (rest === '/stop') {
            const message = chat.messages.find((item) => item.id === body.message_id);
            message.stop_requested = true;
            if (message.status === 'streaming') { message.status = 'stopped'; touch(chat); }
            return json({ stopping: true }, 202);
        }
        if (method === 'PATCH') { Object.assign(chat, body); return json({ chat: row(chat) }); }
        if (method === 'DELETE') { chats.splice(chats.indexOf(chat), 1); return json({ deleted: true }); }
        return page(chat, url.searchParams);
    };

    const api = {
        chats, calls, streams, addChat, addMessage, row,
        onImport: () => json({ imported: 0, skipped: 0, chats: [], errors: [] }),
        json,
        /** Requests whose "METHOD /path?query" matches wait; the reply is that of the time they arrived. */
        hold(pattern) {
            let release;
            const hold = { pattern, wait: new Promise((resolve) => { release = resolve; }) };
            holds.push(hold);
            return () => { holds.splice(holds.indexOf(hold), 1); release(); };
        },
        /** The next request that matches fails: with a response, or without one ('network'). */
        failNext: (pattern, failure) => failures.push({ pattern, failure }),
        sent: (pattern) => calls.filter((call) => pattern.test(call.line)),
        async fetch(path, { method = 'GET', body, signal } = {}) {
            const url = new URL(path, 'http://speakr');
            const line = `${method} ${path}`;
            const parsed = body ? JSON.parse(body) : undefined;
            calls.push({ line, body: parsed });
            const failing = failures.find((item) => item.pattern.test(line));
            if (failing) {
                failures.splice(failures.indexOf(failing), 1);
                if (failing.failure === 'network') throw new TypeError('Failed to fetch');
                return failing.failure;
            }
            const reply = answer(method, url, parsed);
            const response = reply.response ? reply.response(signal) : reply;
            const aborted = new Promise((_resolve, reject) => {
                if (signal) signal.addEventListener('abort', () => reject(abortError()));
            });
            aborted.catch(() => {});
            const held = holds.filter((hold) => hold.pattern.test(line)).map((hold) => hold.wait);
            await Promise.race([Promise.all(held), aborted]);
            return response;
        },
    };
    return api;
}

/** Stub the globals the modules use. Returns the server, the storages and the page's listeners. */
export function installPage({ server = chatServer(), session = memoryStorage(), local = memoryStorage() } = {}) {
    vi.unstubAllGlobals();
    const listeners = {};
    const on = (type, fn) => { (listeners[type] ||= []).push(fn); };
    const page = { server, session, local, toasts: [], confirm: true, dialogs: [] };
    vi.stubGlobal('window', {
        Vue: smallVue(), addEventListener: on, removeEventListener() {},
        sessionStorage: session, localStorage: local,
        confirmDialog: async (options) => { page.dialogs.push(options); return page.confirm; },
        matchMedia: () => ({ matches: true, addEventListener() {} }),
    });
    vi.stubGlobal('document', { hidden: false, addEventListener: on, removeEventListener() {}, querySelector: () => null });
    vi.stubGlobal('navigator', { onLine: true });
    vi.stubGlobal('sessionStorage', session);
    vi.stubGlobal('localStorage', local);
    vi.stubGlobal('fetch', server.fetch);
    page.toast = (text) => { page.toasts.push(text); };
    page.focusWindow = () => (listeners.focus || []).forEach((fn) => fn());
    return page;
}

const texts = {
    'chatHistory.errors.network_error': 'No connection',
    'server.apiError.llm_connection_failed': 'Model unreachable',
    'server.apiError.recording_not_found': 'Recording not found',
    'chatHistory.errors.budget_exceeded': 'Budget used up',
};
/** The key itself, as for a missing translation, but for the texts above. */
export const t = (key, params) => texts[key] || (params ? `${key} ${JSON.stringify(params)}` : key);
export const tc = (key, count) => `${key}:${count}`;

/** Let everything that needs no time happen, or that and `ms` of time (fake timers). */
export const settle = (ms = 0) => vi.advanceTimersByTimeAsync(ms);
