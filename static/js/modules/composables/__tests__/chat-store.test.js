/**
 * Saved Ambrose chat store: scopes, lists, current chat conversion, drafts,
 * send/stop/poll/reconciliation, import and local keys.
 */
import { describe, expect, it, vi } from 'vitest';

vi.mock('../../assistant/render.js', async () => {
    const { numberAnswer } = await import('../../assistant/citations.js');
    return {
        renderAnswer(message, prior) {
            const result = numberAnswer(message.content, message.segmentSources || [], prior,
                message.persistedSources || []);
            message.sources = result.sources;
            return `<p>${result.text}</p>`;
        },
    };
});

import { quoteHash } from '../../assistant/citations.js';
import {
    ASK_SCOPE, ChatStoreError, DRAFT_MAX_CHARS, createChatStore, normalizeScope, recordingScope,
} from '../chat-store.js';

const memoryStorage = () => {
    const data = new Map();
    return {
        data,
        get length() { return data.size; },
        key: (i) => [...data.keys()][i] ?? null,
        getItem: (k) => (data.has(k) ? data.get(k) : null),
        setItem: (k, v) => { data.set(k, String(v)); },
        removeItem: (k) => { data.delete(k); },
    };
};

const jsonResponse = (body = {}, status = 200) => ({
    ok: status >= 200 && status < 300,
    status,
    json: async () => body,
});

const makeApi = (handlers = {}) => {
    const calls = [];
    const api = {};
    for (const method of ['get', 'post', 'patch', 'delete']) {
        api[method] = vi.fn(async (...args) => {
            calls.push({ method, args });
            const handler = handlers[method];
            if (!handler) throw new Error(`unexpected ${method}`);
            const result = await handler(...args);
            if (result && result.ok === false) return result;
            if (result && typeof result.json === 'function') return result;
            return jsonResponse(result === undefined ? {} : result);
        });
    }
    return { api, calls };
};

const storeOf = (handlers = {}, overrides = {}) => {
    const sessionStorage = overrides.sessionStorage || memoryStorage();
    const localStorage = overrides.localStorage || memoryStorage();
    const { api, calls } = makeApi(handlers);
    const store = createChatStore({
        reactive: (value) => value,
        api,
        config: { enabled: true, userId: 5, ...(overrides.config || {}) },
        t: overrides.t,
        sessionStorage,
        localStorage,
        timers: overrides.timers,
        now: () => Date.parse('2026-01-05T12:00:00Z'),
        ...overrides.store,
    });
    return { store, api, calls, sessionStorage, localStorage };
};

// A minimal Vue stand-in with cached computeds: a computed only re-runs
// when reactive state it read was written (including Map/Set writes through
// the reactive state). A loading map kept outside reactive state would stay
// stale, which is the regression the loading test below guards.
const fakeVue = () => {
    let version = 0;
    const bump = () => { version += 1; };
    const cache = new WeakMap();
    const wrapMap = (map) => {
        if (cache.has(map)) return cache.get(map);
        const wrapped = {
            get size() { return map.size; },
            get: (k) => map.get(k),
            set: (k, v) => { bump(); return map.set(k, v); },
            has: (k) => map.has(k),
            delete: (k) => { bump(); return map.delete(k); },
            clear: () => { bump(); map.clear(); },
            keys: () => map.keys(),
            values: () => map.values(),
            entries: () => map.entries(),
            forEach: (fn) => map.forEach(fn),
            [Symbol.iterator]: () => map[Symbol.iterator](),
        };
        cache.set(map, wrapped);
        return wrapped;
    };
    const wrapSet = (set) => {
        if (cache.has(set)) return cache.get(set);
        const wrapped = {
            get size() { return set.size; },
            add: (v) => { bump(); set.add(v); return wrapped; },
            has: (v) => set.has(v),
            delete: (v) => { bump(); return set.delete(v); },
            clear: () => { bump(); set.clear(); },
            values: () => set.values(),
            forEach: (fn) => set.forEach(fn),
            [Symbol.iterator]: () => set[Symbol.iterator](),
        };
        cache.set(set, wrapped);
        return wrapped;
    };
    const reactive = (obj) => {
        if (!obj || typeof obj !== 'object') return obj;
        if (obj instanceof Map) return wrapMap(obj);
        if (obj instanceof Set) return wrapSet(obj);
        if (cache.has(obj)) return cache.get(obj);
        const proxy = new Proxy(obj, {
            get(t, p, r) {
                const v = Reflect.get(t, p, r);
                return v && typeof v === 'object' ? reactive(v) : v;
            },
            set(t, p, v) {
                const had = Object.prototype.hasOwnProperty.call(t, p);
                const old = t[p];
                const ok = Reflect.set(t, p, v);
                if (!had || !Object.is(old, v)) bump();
                return ok;
            },
            deleteProperty(t, p) {
                const ok = Reflect.deleteProperty(t, p);
                bump();
                return ok;
            },
        });
        cache.set(obj, proxy);
        return proxy;
    };
    const computed = (arg) => {
        const get = typeof arg === 'function' ? arg : arg.get;
        const set = typeof arg === 'object' ? arg.set : undefined;
        let cached;
        let at = -1;
        return {
            get value() {
                if (at !== version) { cached = get(); at = version; }
                return cached;
            },
            set value(v) { if (set) set(v); },
        };
    };
    return { reactive, computed };
};

const userRow = (overrides = {}) => ({
    seq: 1, id: 11, role: 'user', content: 'What did we decide?', status: 'complete',
    client_message_id: 'cid-12345678', ...overrides,
});
const assistantRow = (overrides = {}) => ({
    seq: 2, id: 22, role: 'assistant', content: 'The budget.', status: 'complete',
    sources: [], steps: [], ...overrides,
});

describe('scopes and drafts', () => {
    it('normalizes recording and ask scopes', () => {
        expect(recordingScope(7)).toBe('recording:7');
        expect(normalizeScope(7)).toBe('recording:7');
        expect(normalizeScope('recording:7')).toBe('recording:7');
        expect(normalizeScope({ recording_id: 7 })).toBe('recording:7');
        expect(normalizeScope('ask')).toBe(ASK_SCOPE);
        expect(normalizeScope(null)).toBe(ASK_SCOPE);
    });

    it('persists capped draft text per user and restores it', () => {
        const sessionStorage = memoryStorage();
        const { store } = storeOf({}, { sessionStorage });
        store.setDraftText('recording:7', 'hello');
        expect(store.draftText('recording:7')).toBe('hello');
        expect(sessionStorage.getItem('speakr.chatDraft.5.recording:7')).toBe('hello');

        store.setDraftText('ask', 'x'.repeat(DRAFT_MAX_CHARS + 50));
        expect(store.draftText('ask')).toHaveLength(DRAFT_MAX_CHARS);

        const again = storeOf({}, { sessionStorage }).store;
        expect(again.draftText('recording:7')).toBe('hello');
        expect(again.draftText('ask')).toHaveLength(DRAFT_MAX_CHARS);

        again.setDraftText('recording:7', '');
        expect(sessionStorage.getItem('speakr.chatDraft.5.recording:7')).toBe(null);
        expect(again.discardDraft('ask')).toBe(true);
        expect(again.draftText('ask')).toBe('');
        expect(sessionStorage.getItem('speakr.chatDraft.5.ask')).toBe(null);
    });

    it('keeps last chat, import dismissal and rail keys per user or globally', () => {
        const { store, localStorage } = storeOf();
        store.rememberLastChat(7, 30);
        expect(localStorage.getItem('speakr.lastChat.5.7')).toBe('30');
        expect(store.lastChatId(7)).toBe(30);
        store.rememberLastChat(7, null);
        expect(store.lastChatId(7)).toBe(null);

        expect(store.isImportDismissed()).toBe(false);
        store.dismissImportPrompt();
        expect(store.isImportDismissed()).toBe(true);
        expect(localStorage.getItem('speakr.chatImportDismissed.5')).toBe('1');

        expect(store.isRailOpen()).toBe(false);
        store.setRailOpen(true);
        expect(store.isRailOpen()).toBe(true);
        expect(localStorage.getItem('speakr.chatHistoryRailOpen')).toBe('1');
        store.setRailOpen(false);
        expect(store.isRailOpen()).toBe(false);
    });
});

describe('lists', () => {
    it('loads a scope in pinned/recent order, searches and appends pages', async () => {
        const { store, calls } = storeOf({
            get: (url) => {
                if (url.includes('offset=0')) {
                    return {
                        chats: [
                            { id: 1, pinned: false, last_activity_at: '2026-01-03T00:00:00Z' },
                            { id: 2, pinned: true, last_activity_at: '2026-01-01T00:00:00Z' },
                        ],
                        total: 3,
                        has_more: true,
                    };
                }
                return {
                    chats: [{ id: 3, pinned: false, last_activity_at: '2026-01-02T00:00:00Z' }],
                    total: 3,
                    has_more: false,
                };
            },
        });
        const first = await store.list('recording:7', { q: 'budget freeze', limit: 2 });
        expect(first.items.map((c) => c.id)).toEqual([2, 1]);
        expect(first.total).toBe(3);
        expect(first.hasMore).toBe(true);
        expect(calls[0].args[0]).toBe('/api/chats?kind=recording&recording_id=7&q=budget%20freeze&limit=2&offset=0');

        const more = await store.loadMore('recording:7');
        expect(more.items.map((c) => c.id)).toEqual([2, 1, 3]);
        expect(more.hasMore).toBe(false);
        expect(calls[1].args[0]).toBe('/api/chats?kind=recording&recording_id=7&q=budget%20freeze&limit=50&offset=2');

        await store.list('ask');
        expect(calls[2].args[0]).toBe('/api/chats?kind=ask&limit=50&offset=0');
    });

    it('maps list errors through translations and handles disabled persistence', async () => {
        const translations = { 'chatHistory.errors.chat_history_disabled': 'History is off' };
        const { store } = storeOf({
            get: () => jsonResponse({ code: 'chat_history_disabled' }, 403),
        }, { t: (key) => translations[key] || key });
        const state = await store.list('recording:7');
        expect(state.items).toEqual([]);
        expect(state.error).toBe('History is off');
        expect(state.errorCode).toBe('chat_history_disabled');

        const off = storeOf({}, { config: { enabled: false } }).store;
        const disabled = await off.list('recording:7');
        expect(disabled.errorCode).toBe('persistent_chats_disabled');
        expect(disabled.items).toEqual([]);
    });
});

describe('opening a chat', () => {
    it('converts server messages, renders locally and keeps stored citation numbers', async () => {
        const travel = {
            n: 4, kind: 'segment', segment_index: 1, start_time: 5, end_time: 9,
            speaker: 'Dana', verified: true, quote_hash: quoteHash('budget freeze'),
        };
        const library = {
            n: 2, kind: 'library', recording_id: 9, title: 'Other recording', seconds: 12,
        };
        const { store, localStorage } = storeOf({
            get: () => ({
                chat: {
                    id: 10, kind: 'recording', recording_id: 7, title: 'Budget', title_source: 'auto',
                    message_count: 2,
                },
                messages: [
                    userRow(),
                    assistantRow({
                        content: 'Budget [S1 "budget freeze"] and [Other](/recordings/9?t=12).',
                        sources: [travel, library],
                    }),
                ],
                has_more_older: false,
            }),
        });
        const opened = await store.get(10);
        expect(opened.chatId).toBe(10);
        expect(store.state.current.scope).toBe('recording:7');
        expect(store.state.current.chat.title).toBe('Budget');
        expect(store.state.current.messages).toHaveLength(2);
        const answer = store.state.current.messages[1];
        expect(answer.persistedSources).toHaveLength(2);
        expect(answer.html).toContain('<p>');
        expect(answer.html).not.toContain('[S1');
        expect(answer.sources.map((s) => s.n)).toEqual([2, 4]);
        expect(answer.sources[1]).toMatchObject({ kind: 'segment', segment_index: 1, start_time: 5 });
        expect(localStorage.getItem('speakr.lastChat.5.7')).toBe('10');
    });

    it('merges older pages without duplicating messages', async () => {
        const pages = [];
        pages.push({
            chat: { id: 10, kind: 'recording', recording_id: 7 },
            messages: [userRow({ seq: 3, id: 13 }), assistantRow({ seq: 4, id: 14 })],
            has_more_older: true,
        });
        pages.push({
            chat: { id: 10, kind: 'recording', recording_id: 7 },
            messages: [userRow({ seq: 1, id: 11 }), assistantRow({ seq: 2, id: 12 })],
            has_more_older: false,
        });
        const { store } = storeOf({ get: () => pages.shift() });
        await store.get(10);
        expect(store.state.current.hasMoreOlder).toBe(true);
        await store.get(10, { beforeSeq: 3 });
        expect(store.state.current.messages.map((m) => m.seq)).toEqual([1, 2, 3, 4]);
        expect(store.state.current.hasMoreOlder).toBe(false);
    });

    it('maps stale context on load and on send errors', async () => {
        const { store } = storeOf({
            get: () => ({
                chat: { id: 10, kind: 'recording', recording_id: 7, stale_at: '2026-01-01T00:00:00Z' },
                messages: [], has_more_older: false,
            }),
        });
        await store.get(10);
        expect(store.state.current.stale).toBe(true);
    });
});

describe('create, rename, pin and remove', () => {
    it('creates on first send, reuses the draft chat, updates and deletes it', async () => {
        let chat = {
            id: 30, kind: 'recording', recording_id: 7, title: null, title_source: 'auto',
            pinned: false, message_count: 2, last_activity_at: '2026-01-04T00:00:00Z',
        };
        const sends = [];
        const { store, calls, localStorage } = storeOf({
            get: () => ({ chats: [], total: 0, has_more: false }),
            post: (url, body) => {
                if (url === '/api/chats') return { chat };
                sends.push({ url, body });
                return { ok: true };
            },
            patch: (url, body) => {
                chat = { ...chat, ...body };
                return { chat };
            },
            delete: () => ({ deleted: true, id: 30 }),
        });
        await store.list('recording:7');
        const created = await store.ensureChatForDraft('recording:7');
        expect(created.id).toBe(30);
        expect(calls.find((c) => c.method === 'post').args[0]).toBe('/api/chats');
        expect(calls.find((c) => c.method === 'post').args[1]).toEqual({ kind: 'recording', recording_id: 7 });
        expect(store.draftFor('recording:7').chatId).toBe(30);
        expect(store.state.listByScope.get('recording:7').items.map((c) => c.id)).toEqual([30]);

        const reused = await store.ensureChatForDraft('recording:7');
        expect(reused.id).toBe(30);
        expect(calls.filter((c) => c.method === 'post')).toHaveLength(1);

        const renamed = await store.rename(30, 'Renamed');
        expect(renamed.title).toBe('Renamed');
        expect(store.state.listByScope.get('recording:7').items[0].title).toBe('Renamed');
        const pinned = await store.pin(30, true);
        expect(pinned.pinned).toBe(true);
        expect(store.state.current.chat.pinned).toBe(true);

        store.rememberLastChat(7, 30);
        expect(await store.remove(30)).toBe(true);
        expect(calls.find((c) => c.method === 'delete').args[0]).toBe('/api/chats/30');
        expect(store.state.listByScope.get('recording:7').items).toEqual([]);
        expect(store.state.current.chatId).toBe(null);
        expect(store.draftFor('recording:7').chatId).toBe(null);
        expect(localStorage.getItem('speakr.lastChat.5.7')).toBe(null);
    });

    it('sends Ask filters only at creation', async () => {
        const { store, calls } = storeOf({
            post: () => ({ chat: { id: 31, kind: 'ask', filters: { tags: [1] }, message_count: 0 } }),
        });
        store.setDraftFilters('ask', { tags: [1] });
        const chat = await store.ensureChatForDraft('ask');
        expect(chat.id).toBe(31);
        expect(calls[0].args[1]).toEqual({ kind: 'ask', filters: { tags: [1] } });
    });
});

describe('send, stop, polling and reconciliation', () => {
    it('sends only message/client_message_id and clears the draft on success', async () => {
        const { store, calls, sessionStorage } = storeOf({
            post: () => ({ ok: true }),
        });
        store.setDraftText('recording:7', 'hello');
        await store.send(10, ' hello ', 'cid-12345678', { scope: 'recording:7' });
        const [, body] = calls[0].args;
        expect(calls[0].args[0]).toBe('/api/chats/10/messages');
        expect(Object.keys(body).sort()).toEqual(['client_message_id', 'message']);
        expect(body).toEqual({ message: 'hello', client_message_id: 'cid-12345678' });
        expect(store.draftText('recording:7')).toBe('');
        expect(sessionStorage.getItem('speakr.chatDraft.5.recording:7')).toBe(null);
        expect(store.state.pendingSendByChat.get(10)).toMatchObject({
            clientMessageId: 'cid-12345678', savedByThisTab: true,
        });
    });

    it('marks stale and drops pending on an HTTP error', async () => {
        const { store } = storeOf({
            post: () => jsonResponse({ code: 'chat_context_stale' }, 409),
        });
        store.state.current.chatId = 10;
        store.state.current.scope = 'recording:7';
        await expect(store.send(10, 'hello', 'cid-12345678', { scope: 'recording:7' }))
            .rejects.toMatchObject({ code: 'chat_context_stale', status: 409, isHttp: true });
        expect(store.state.current.stale).toBe(true);
        expect(store.state.pendingSendByChat.has(10)).toBe(false);
    });

    it('posts stop before aborting the stream', async () => {
        const order = [];
        const abort = vi.fn(() => order.push('abort'));
        const { store, calls } = storeOf({
            post: () => {
                order.push('stop');
                return { stopping: true };
            },
        });
        const pending = {
            clientMessageId: 'cid', controller: { abort }, assistantMessageId: 55, stopRequested: false,
        };
        store.state.pendingSendByChat.set(10, pending);
        store.state.current.chatId = 10;
        store.state.current.scope = 'recording:7';
        store.state.current.messages = [
            { role: 'assistant', streaming: true, stopRequested: false, id: 55, status: 'streaming' },
        ];
        await store.stop(10);
        expect(order).toEqual(['stop', 'abort']);
        expect(calls[0].args[0]).toBe('/api/chats/10/stop');
        expect(calls[0].args[1]).toEqual({ message_id: 55 });
        expect(calls[0].args[2]).toMatchObject({ keepalive: true });
        expect(pending.stopRequested).toBe(true);
        expect(store.state.current.messages[0].stopRequested).toBe(true);
    });

    it('polls until the assistant turn is terminal', async () => {
        let call = 0;
        const { store } = storeOf({
            get: () => {
                call += 1;
                return {
                    chat: { id: 10, kind: 'recording', recording_id: 7, has_active_stream: call === 1 },
                    messages: [
                        userRow(),
                        assistantRow({
                            status: call === 1 ? 'streaming' : 'complete',
                            content: call === 1 ? 'par' : 'partial answer',
                        }),
                    ],
                };
            },
        });
        store.state.current.chatId = 10;
        store.state.current.scope = 'recording:7';
        const result = await store.pollUntilTerminal(10, { intervalMs: 0, maxAttempts: 3 });
        expect(result.done).toBe(true);
        expect(result.status).toBe('complete');
        expect(result.assistant.content).toBe('partial answer');
        expect(store.state.current.streamingSeq).toBe(null);
        expect(store.state.current.chat.has_active_stream).toBe(false);
        expect(store.state.current.messages[1].content).toBe('partial answer');
        expect(call).toBe(2);
    });

    it('reconciles a network error by client_message_id', async () => {
        const { store, calls } = storeOf({
            get: () => ({
                chat: { id: 10, kind: 'recording', recording_id: 7 },
                messages: [userRow(), assistantRow()],
            }),
        });
        store.state.current.chatId = 10;
        store.state.current.scope = 'recording:7';
        store.state.current.messages = [
            { role: 'user', content: 'What did we decide?', clientMessageId: 'cid-12345678', saved: false },
        ];
        const result = await store.reconcilePending({
            chatId: 10, clientMessageId: 'cid-12345678', lastSeq: 1, delayMs: 0,
        });
        expect(calls[0].args[0]).toBe('/api/chats/10?after_seq=1');
        expect(result.found).toBe(true);
        expect(result.userMessage.id).toBe(11);
        expect(result.assistant.id).toBe(22);
        expect(store.state.current.messages[0]).toMatchObject({ id: 11, seq: 1, saved: true });
        expect(store.state.current.messages[1]).toMatchObject({ id: 22, role: 'assistant', content: 'The budget.' });
    });
});

describe('import and bindings', () => {
    it('imports valid local chats, removes only the stored ones that succeeded', async () => {
        const sessionStorage = memoryStorage();
        sessionStorage.setItem('speakr.chatThreads.v1.5', JSON.stringify({
            threads: [
                { key: '1', recordingId: 1, messages: [{ role: 'user', content: 'q1' }, { role: 'assistant', content: 'a1' }] },
                { key: '2', recordingId: 2, messages: [{ role: 'user', content: 'q2' }, { role: 'assistant', content: 'a2' }] },
            ],
        }));
        const { store, calls } = storeOf({
            post: (url, body) => {
                expect(url).toBe('/api/chats/import');
                expect(body.chats.map((c) => c.recording_id)).toEqual([1, 2]);
                return {
                    imported: 1, skipped: 1,
                    chats: [{ id: 99, kind: 'recording', recording_id: 1, title: 'q1' }],
                    errors: [{ index: 1, code: 'recording_not_found' }],
                };
            },
            get: () => ({ chats: [], total: 0, has_more: false }),
        }, { sessionStorage });
        const drop = vi.fn();
        const legacy = {
            drop,
            state: {
                threads: {
                    1: { key: '1', recordingId: 1, messages: [{ role: 'user', content: 'q1' }, { role: 'assistant', content: 'a1' }] },
                    2: { key: '2', recordingId: 2, messages: [{ role: 'user', content: 'q2' }, { role: 'assistant', content: 'a2' }] },
                    incognito: { key: 'incognito', incognito: true,
                        messages: [{ role: 'user', content: 'secret' }, { role: 'assistant', content: 'x' }] },
                },
            },
        };
        const imported = await store.importLocalChats(legacy);
        expect(imported.imported).toBe(1);
        expect(calls.map((c) => c.method)).toEqual(['post']);
        expect(drop).toHaveBeenCalledWith([1]);
        const left = JSON.parse(sessionStorage.getItem('speakr.chatThreads.v1.5'));
        expect(left.threads.map((t) => t.key)).toEqual(['2']);
    });

    it('binds drafts, loading, chat metadata and saved state to AssistantChat', async () => {
        const { store } = storeOf({
            get: () => ({ chats: [], total: 0, has_more: false }),
            post: (url) => {
                if (url === '/api/chats') {
                    return { chat: { id: 40, kind: 'recording', recording_id: 7, message_count: 0 } };
                }
                return { ok: true };
            },
        });
        await store.list('recording:7');
        const bindings = store.assistantBindings(() => 'recording:7');
        bindings.input.value = 'Question';
        expect(store.draftText('recording:7')).toBe('Question');
        expect(bindings.historyLoading.value).toBe(false);
        bindings.loading.value = true;
        expect(bindings.loading.value).toBe(true);

        const chatId = await bindings.persist.ensureChat();
        expect(chatId).toBe(40);
        expect(store.state.current.chatId).toBe(40);
        bindings.onTurn({
            type: 'chat', chatId: 40,
            chat: { id: 40, kind: 'recording', recording_id: 7, title: 'Question', title_source: 'auto' },
            assistantSeq: 2, seq: 1, clientMessageId: 'cid',
        });
        expect(store.state.current.streamingSeq).toBe(2);
        expect(store.state.activeStreams.has(40)).toBe(true);
        expect(store.state.current.chat.title).toBe('Question');

        bindings.onTurn({
            type: 'saved', chatId: 40, status: 'complete', messageId: 22, seq: 2,
        });
        expect(store.state.activeStreams.has(40)).toBe(false);
        expect(store.state.current.streamingSeq).toBe(null);
        expect(store.draftText('recording:7')).toBe('');
        expect(store.state.listByScope.get('recording:7').items[0]).toMatchObject({
            id: 40, title: 'Question', has_active_stream: false,
        });
        bindings.onDone();
        expect(bindings.loading.value).toBe(false);
        expect(store.state.pendingSendByChat.has(40)).toBe(false);
    });

    it('maps unknown provider errors safely and uses localized messages', () => {
        const translations = {
            'chatHistory.errors.chat_history_disabled': 'Local history off',
            'chatHistory.errors.chat_error': 'Something failed',
        };
        const { store } = storeOf({}, { t: (key) => translations[key] || key });
        expect(store.errorText('raw provider stack trace')).toBe('Something failed');
        expect(store.errorText('chat_history_disabled')).toBe('Local history off');
        expect(new ChatStoreError('chat_not_found').isHttp).toBe(false);
    });
});

describe('ChatStore reactive loading and list tokens', () => {
    const reactiveStoreOf = (handlers = {}, overrides = {}) => {
        const fake = fakeVue();
        const made = storeOf(handlers, {
            ...overrides,
            store: {
                reactive: fake.reactive,
                computed: fake.computed,
                ...(overrides.store || {}),
            },
        });
        return { ...made, fake };
    };

    it('toggles the reactive loading computed while a load is in flight', async () => {
        let release;
        const { store } = reactiveStoreOf({
            get: () => new Promise((resolve) => {
                release = () => resolve({
                    chat: { id: 10, kind: 'recording', recording_id: 7, title: 'Budget' },
                    messages: [userRow(), assistantRow()],
                    has_more_older: false,
                });
            }),
        });
        const bindings = store.assistantBindings(() => 'recording:7');
        // Prime the cached computed at false, then drive it through its setter:
        // the regression this guards is a loading map kept outside reactive
        // state, which would leave the cached computed stale at false.
        expect(bindings.loading.value).toBe(false);
        bindings.loading.value = true;
        expect(bindings.loading.value).toBe(true);
        bindings.loading.value = false;
        expect(bindings.loading.value).toBe(false);
        const loaded = store.get(10);
        expect(store.state.current.loading).toBe(true);
        release();
        await loaded;
        expect(store.state.current.loading).toBe(false);
        expect(bindings.loading.value).toBe(false);
        expect(store.state.current.chat.id).toBe(10);
    });

    it('ignores an out-of-order Ask list result', async () => {
        let resolveFirst;
        const { store } = reactiveStoreOf({
            get: (url) => {
                if (String(url).includes('q=old')) {
                    return new Promise((resolve) => { resolveFirst = resolve; });
                }
                return {
                    chats: [{ id: 22, kind: 'ask', title: 'Newer', last_activity_at: '2026-01-05T00:00:00Z' }],
                    total: 1, has_more: false,
                };
            },
        });
        const first = store.list('ask', { q: 'old' });
        const second = store.list('ask', { q: 'new' });
        const secondResult = await second;
        expect(secondResult.items.map((c) => c.id)).toEqual([22]);
        resolveFirst({
            chats: [{ id: 11, kind: 'ask', title: 'Older', last_activity_at: '2026-01-04T00:00:00Z' }],
            total: 1, has_more: false,
        });
        await first;
        const latest = await store.list('ask', { q: 'new' });
        expect(latest.items.map((c) => c.id)).toEqual([22]);
    });

    it('ignores a stale recording list error after a newer list settles', async () => {
        let resolveFirst;
        const { store } = reactiveStoreOf({
            get: (url) => {
                if (String(url).includes('q=old')) {
                    return new Promise((resolve) => { resolveFirst = resolve; });
                }
                return {
                    chats: [{ id: 33, pinned: false, last_activity_at: '2026-01-05T00:00:00Z' }],
                    total: 1, has_more: false,
                };
            },
        });
        const first = store.list('recording:7', { q: 'old' });
        const second = store.list('recording:7', { q: 'new' });
        await second;
        resolveFirst(jsonResponse({ error: 'missing', code: 'chat_not_found' }, 404));
        await first;
        expect(store.state.errorCode || '').toBe('');
        expect(store.state.listByScope.get('recording:7').items.map((c) => c.id)).toEqual([33]);
    });

    it('prefers the stored HTTP status over the generic code mapping in bindings', async () => {
        const err = new ChatStoreError('chat_limit_reached', 429);
        const { store } = reactiveStoreOf({
            post: () => { throw err; },
        });
        const bindings = store.assistantBindings(() => 'recording:7');
        await expect(bindings.persist.ensureChat('recording:7'))
            .rejects.toMatchObject({ code: 'chat_limit_reached', status: 429 });
        expect(store.state.errorStatus).toBe(429);
    });
});
