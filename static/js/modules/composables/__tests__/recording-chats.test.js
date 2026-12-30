/**
 * Recording chat orchestrator: opened-chat draft persistence, discard
 * confirmation, and replay-streaming preservation across host callbacks.
 *
 * Vue and the saved-chat store are small fakes: the fake Vue runs watchers
 * synchronously on reactive writes (the draft watcher depends on that) and
 * caches computeds by a version counter bumped on any reactive write.
 */
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useRecordingChats } from '../recording-chats.js';
import { importableChats } from '../chat-threads.js';
import { chatHistoryErrorStatus } from '../../utils/chat-history-ui.js';

const fakeVue = () => {
    let version = 0;
    const watchers = new Set();
    let flushing = false;
    const bump = () => { version += 1; };
    const flushWatchers = () => {
        if (flushing) return;
        flushing = true;
        try {
            for (const entry of [...watchers]) {
                const value = entry.getter();
                if (!Object.is(value, entry.last)) {
                    const previous = entry.last;
                    entry.last = value;
                    entry.cb(value, previous);
                }
            }
        } finally {
            flushing = false;
        }
    };
    const ref = (initial) => {
        let value = initial;
        return {
            get value() { return value; },
            set value(next) {
                if (!Object.is(value, next)) {
                    value = next;
                    bump();
                    flushWatchers();
                }
            },
        };
    };
    const cache = new WeakMap();
    const reactive = (obj) => {
        if (!obj || typeof obj !== 'object') return obj;
        if (cache.has(obj)) return cache.get(obj);
        const proxy = new Proxy(obj, {
            get(target, prop, receiver) {
                const value = Reflect.get(target, prop, receiver);
                return value && typeof value === 'object' ? reactive(value) : value;
            },
            set(target, prop, value) {
                const had = Object.prototype.hasOwnProperty.call(target, prop);
                const old = target[prop];
                const ok = Reflect.set(target, prop, value);
                if (!had || !Object.is(old, value)) {
                    bump();
                    flushWatchers();
                }
                return ok;
            },
            deleteProperty(target, prop) {
                const ok = Reflect.deleteProperty(target, prop);
                bump();
                flushWatchers();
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
            set value(next) { if (set) set(next); },
        };
    };
    const watch = (getter, cb) => {
        const entry = { getter, cb, last: getter() };
        watchers.add(entry);
        return () => { watchers.delete(entry); };
    };
    const nextTick = (fn) => Promise.resolve().then(() => { if (fn) fn(); });
    return { ref, reactive, computed, watch, nextTick };
};

const userRow = (overrides = {}) => ({
    seq: 1, id: 11, role: 'user', content: 'What did we decide?', status: 'complete', ...overrides,
});
const assistantRow = (overrides = {}) => ({
    seq: 2, id: 22, role: 'assistant', content: 'The budget.', status: 'complete', sources: [], ...overrides,
});

const fakeStore = ({ getResult, initialDrafts = {} } = {}) => {
    const drafts = new Map(Object.entries(initialDrafts));
    const scope = 'recording:7';
    const listState = {
        items: [{ id: 10, kind: 'recording', recording_id: 7, title: 'Budget', has_active_stream: false }],
        total: 1, hasMore: false, loading: false, error: null,
    };
    const state = {
        listByScope: new Map([[scope, listState]]),
        current: { chatId: null, chat: null, errorCode: null, errorStatus: 0 },
        errorCode: null,
        errorStatus: 0,
        activeStreams: new Set(),
        pendingSendByChat: new Map(),
    };
    return {
        state,
        listState,
        drafts,
        get: vi.fn(async () => getResult),
        list: vi.fn(async () => listState),
        upsertChat: vi.fn((chat) => {
            const at = listState.items.findIndex((c) => String(c.id) === String(chat.id));
            if (at >= 0) listState.items[at] = { ...listState.items[at], ...chat };
            else listState.items.push(chat);
        }),
        draftText: (s) => drafts.get(s) || '',
        setDraftText: (s, v) => { if (v) drafts.set(s, v); else drafts.delete(s); },
        draftFor: () => null,
        discardDraft: vi.fn((s) => { drafts.delete(s); }),
        rememberLastChat: vi.fn(),
        lastChatId: () => null,
        forgetRecording: vi.fn(),
        ensureChatForDraft: vi.fn(async () => null),
        send: vi.fn(async () => null),
        stop: vi.fn(),
    };
};

const makeOrchestrator = (storeOptions = {}) => {
    const vue = fakeVue();
    globalThis.window = {
        Vue: vue,
        addEventListener() {},
        removeEventListener() {},
        confirmDialog: vi.fn(async () => true),
    };
    globalThis.document = {
        hidden: false,
        activeElement: null,
        querySelector: () => null,
        addEventListener() {},
        removeEventListener() {},
    };
    const store = fakeStore(storeOptions);
    const orch = useRecordingChats({
        store,
        chatThreads: {},
        config: { chatHistory: { enabled: true, userId: 5 } },
        selectedRecording: vue.ref({ id: 7 }),
        processedTranscription: vue.ref(null),
        t: (key) => key,
        tc: (key) => key,
        showToast: vi.fn(),
        assistantName: 'Ambrose',
    });
    return { orch, store, vue };
};

const openTerminalChat = async (make) => {
    const made = make;
    const result = await made.orch.openChat(10);
    expect(result.ok).toBe(true);
    return { ...made, thread: made.orch.activeThread.value };
};

const terminalGet = {
    chat: { id: 10, kind: 'recording', recording_id: 7, title: 'Budget', has_active_stream: false },
    messages: [userRow(), assistantRow()],
};

afterEach(() => {
    delete globalThis.window;
    delete globalThis.document;
});

// Let chained promise callbacks from recording-chat refresh settle.
const flushImport = async () => {
    for (let i = 0; i < 50; i += 1) await Promise.resolve();
};

describe('recording opened-chat drafts', () => {
    it('restores the stored scope draft into an opened saved chat and persists edits', async () => {
        const made = makeOrchestrator({
            getResult: terminalGet,
            initialDrafts: { 'recording:7': 'saved draft text' },
        });
        const { orch, store, thread } = await openTerminalChat(made);
        expect(orch.openChatId.value).toBe(10);
        expect(thread.isDraft).toBe(false);
        expect(thread.input).toBe('saved draft text');
        thread.input = 'edited draft';
        expect(store.draftText('recording:7')).toBe('edited draft');
        expect(orch.hasUnsavedChatDraft()).toBe(true);
        orch.dispose();
    });

    it('discards the active saved thread text and the stored draft', async () => {
        const made = makeOrchestrator({ getResult: terminalGet });
        const { orch, store, thread } = await openTerminalChat(made);
        thread.input = 'unsent words';
        expect(orch.hasUnsavedChatDraft()).toBe(true);
        orch.discardChatDraft();
        expect(thread.input).toBe('');
        expect(store.draftText('recording:7')).toBe('');
        expect(orch.hasUnsavedChatDraft()).toBe(false);
        orch.dispose();
    });

    it('keeps the saved chat when discarding typed text is cancelled', async () => {
        const made = makeOrchestrator({ getResult: terminalGet });
        const { orch, thread } = await openTerminalChat(made);
        thread.input = 'keep me';
        globalThis.window.confirmDialog = vi.fn(async () => false);
        await orch.newChat();
        expect(globalThis.window.confirmDialog).toHaveBeenCalledTimes(1);
        expect(orch.openChatId.value).toBe(10);
        expect(orch.activeThread.value).toBe(thread);
        expect(thread.input).toBe('keep me');
        orch.dispose();
    });

    it('starts a fresh draft after confirming discard on a saved chat', async () => {
        const made = makeOrchestrator({ getResult: terminalGet });
        const { orch, store, thread } = await openTerminalChat(made);
        thread.input = 'discard me';
        await orch.newChat();
        expect(store.discardDraft).toHaveBeenCalledWith('recording:7');
        expect(orch.openChatId.value).toBeNull();
        expect(orch.activeThread.value.isDraft).toBe(true);
        expect(orch.activeThread.value.input).toBe('');
        expect(thread.input).toBe('');
        orch.dispose();
    });

    it('clears the saved chat input when the stored scope draft is empty', async () => {
        const made = makeOrchestrator({ getResult: terminalGet });
        const { orch, store, thread } = await openTerminalChat(made);
        thread.input = 'stale text';
        store.drafts.delete('recording:7');
        const again = await orch.openChat(10);
        expect(again.ok).toBe(true);
        expect(orch.activeThread.value.input).toBe('');
        expect(orch.hasUnsavedChatDraft()).toBe(false);
        orch.dispose();
    });

    it('does not keep a stale draft thread after the saved chat clears the scope draft', async () => {
        const made = makeOrchestrator({
            getResult: terminalGet,
            initialDrafts: { 'recording:7': 'old draft text' },
        });
        const { orch, store } = made;
        orch.onRecordingChanged();
        await flushImport();
        expect(orch.activeThread.value.isDraft).toBe(true);
        const opened = await orch.openChat(10);
        expect(opened.ok).toBe(true);
        const saved = orch.activeThread.value;
        expect(saved.isDraft).toBe(false);
        expect(saved.input).toBe('old draft text');
        saved.input = '';
        expect(store.draftText('recording:7')).toBe('');
        expect(orch.hasUnsavedChatDraft()).toBe(false);
        await orch.newChat();
        expect(orch.openChatId.value).toBeNull();
        expect(orch.activeThread.value.isDraft).toBe(true);
        expect(orch.activeThread.value.input).toBe('');
        orch.dispose();
    });

    it('resets the scope draft thread when discarding a saved chat draft', async () => {
        const made = makeOrchestrator({
            getResult: terminalGet,
            initialDrafts: { 'recording:7': 'old draft text' },
        });
        const { orch, store } = made;
        orch.onRecordingChanged();
        await flushImport();
        const opened = await orch.openChat(10);
        expect(opened.ok).toBe(true);
        expect(orch.activeThread.value.input).toBe('old draft text');
        await orch.newChat();
        expect(store.discardDraft).toHaveBeenCalledWith('recording:7');
        expect(orch.activeThread.value.isDraft).toBe(true);
        expect(orch.activeThread.value.input).toBe('');
        expect(orch.hasUnsavedChatDraft()).toBe(false);
        orch.dispose();
    });
});

describe('recording replay streaming preservation', () => {
    it('keeps remote streaming flags when a replayed turn is still streaming', async () => {
        const made = makeOrchestrator({ getResult: terminalGet });
        const { orch, store, thread } = await openTerminalChat(made);
        const streamingAssistant = assistantRow({ status: 'streaming', streaming: true });
        thread.messages = [userRow(), streamingAssistant];
        thread.loading = false;
        orch.persist.onTurn({
            type: 'replayed', chatId: 10, thread,
            chat: { id: 10, has_active_stream: false },
            assistantMessage: streamingAssistant,
        });
        expect(thread.remoteStreaming).toBe(true);
        expect(thread.loading).toBe(true);
        expect(store.state.activeStreams.has(10)).toBe(true);
        expect(thread.chat.has_active_stream).toBe(true);
        expect(store.listState.items[0].has_active_stream).toBe(true);
        orch.dispose();
    });

    it('clears streaming state for a terminal replay', async () => {
        const made = makeOrchestrator({ getResult: terminalGet });
        const { orch, store, thread } = await openTerminalChat(made);
        store.state.activeStreams.add(10);
        orch.persist.onTurn({
            type: 'replayed', chatId: 10, thread,
            chat: { id: 10, has_active_stream: false },
            assistantMessage: thread.messages[1],
        });
        expect(thread.remoteStreaming).toBe(false);
        expect(store.state.activeStreams.has(10)).toBe(false);
        expect(thread.chat.has_active_stream).toBe(false);
        orch.dispose();
    });

    it('preserves streaming through persistDone and clears it when terminal', async () => {
        const made = makeOrchestrator({ getResult: terminalGet });
        const { orch, store, thread } = await openTerminalChat(made);
        thread.messages = [userRow(), assistantRow({ status: 'streaming', streaming: true })];
        thread.loading = false;
        orch.persistDone(thread);
        expect(thread.remoteStreaming).toBe(true);
        expect(thread.loading).toBe(true);
        expect(store.state.activeStreams.has(10)).toBe(true);
        expect(store.listState.items[0].has_active_stream).toBe(true);

        thread.messages = [userRow(), assistantRow()];
        orch.persistDone(thread);
        expect(thread.remoteStreaming).toBe(false);
        expect(store.state.activeStreams.has(10)).toBe(false);
        expect(store.listState.items[0].has_active_stream).toBe(false);
        orch.dispose();
    });
});

describe('recording stored error status', () => {
    it('prefers the stored HTTP status over the generic code mapping', async () => {
        const made = makeOrchestrator({ getResult: terminalGet });
        const { orch, store, thread } = await openTerminalChat(made);
        store.state.errorCode = 'chat_limit_reached';
        store.state.errorStatus = 429;
        expect(chatHistoryErrorStatus('chat_limit_reached')).toBe(409);
        await expect(orch.persist.ensureChat(thread))
            .rejects.toMatchObject({ code: 'chat_limit_reached', status: 429 });
        orch.dispose();
    });
});

const memoryStorage = (initial = {}) => {
    const map = new Map(Object.entries(initial));
    return {
        getItem: (k) => (map.has(k) ? map.get(k) : null),
        setItem: (k, v) => { map.set(k, String(v)); },
        removeItem: (k) => { map.delete(k); },
        key: (i) => [...map.keys()][i] ?? null,
        get length() { return map.size; },
    };
};

const finishedThread = (id, overrides = {}) => ({
    key: String(id),
    recordingId: id,
    title: `Rec ${id}`,
    messages: [
        { role: 'user', content: `Question ${id}?` },
        {
            role: 'assistant', content: `Answer ${id}.`,
            sources: [{
                n: 1, kind: 'segment', segment_index: 0, verified: true,
                quote: 'secret quote', title: 'Secret title', html: '<p>secret</p>',
            }],
        },
    ],
    ...overrides,
});

const makeImportOrchestrator = ({
    enabled = true, threads = {}, dismissed = false, kept = false,
    importResult = null, confirmReply = true,
} = {}) => {
    const vue = fakeVue();
    const sessionStorage = memoryStorage(kept ? { 'speakr.chatImportKept.5': '1' } : {});
    const localStorage = memoryStorage(dismissed ? { 'speakr.chatImportDismissed.5': '1' } : {});
    const toasts = [];
    globalThis.window = {
        Vue: vue,
        addEventListener() {},
        removeEventListener() {},
        sessionStorage,
        localStorage,
        confirmDialog: vi.fn(async () => confirmReply),
    };
    globalThis.document = {
        hidden: false,
        activeElement: null,
        querySelector: () => null,
        addEventListener() {},
        removeEventListener() {},
    };
    const base = fakeStore({ getResult: terminalGet });
    const store = {
        ...base,
        get: vi.fn(async (id) => ({
            chat: { id, kind: 'recording', recording_id: 7, title: 'Imported', has_active_stream: false },
            messages: [userRow(), assistantRow()],
        })),
        isImportDismissed: vi.fn(() => localStorage.getItem('speakr.chatImportDismissed.5') === '1'),
        dismissImportPrompt: vi.fn(() => {
            localStorage.setItem('speakr.chatImportDismissed.5', '1');
            return true;
        }),
        importLocalChats: vi.fn(async (givenThreads) => {
            const chats = importableChats(givenThreads);
            const result = typeof importResult === 'function' ? importResult(chats) : importResult;
            if (result) {
                const errors = Array.isArray(result.errors) ? result.errors : [];
                const failed = new Set(errors.map((e) => e && e.index));
                chats.forEach((chat, index) => {
                    if (!failed.has(index)) delete givenThreads.state.threads[String(chat.recording_id)];
                });
            }
            return result;
        }),
    };
    const chatThreads = {
        state: { threads },
        drop: vi.fn((ids) => {
            (Array.isArray(ids) ? ids : [ids]).forEach((id) => { delete threads[String(id)]; });
        }),
    };
    const showToast = vi.fn((...args) => { toasts.push(args); });
    const orch = useRecordingChats({
        store,
        chatThreads,
        config: { chatHistory: { enabled, userId: 5 } },
        selectedRecording: vue.ref({ id: 7 }),
        processedTranscription: vue.ref(null),
        // Simulate a real translation lookup so chatErrorText resolves localized
        // error copy instead of falling back to English, as it does in the app.
        t: (key, params) => {
            const base = params ? `${key}:${JSON.stringify(params)}` : key;
            return key.startsWith('chatHistory.errors.') ? `${base}:translated` : base;
        },
        tc: (key) => key,
        showToast,
        assistantName: 'Ambrose',
    });
    return { orch, store, vue, sessionStorage, localStorage, toasts, chatThreads, threads };
};


describe('recording local chat import eligibility', () => {
    it('offers banner and drawer action only when persistence is on and chats remain', () => {
        const on = makeImportOrchestrator({ threads: { 7: finishedThread(7) } });
        expect(on.orch.importableCount.value).toBe(1);
        expect(on.orch.showImportBanner.value).toBe(true);
        expect(on.orch.showImportAction.value).toBe(true);
        on.orch.dispose();

        const off = makeImportOrchestrator({ enabled: false, threads: { 7: finishedThread(7) } });
        expect(off.orch.importableCount.value).toBe(0);
        expect(off.orch.showImportBanner.value).toBe(false);
        expect(off.orch.showImportAction.value).toBe(false);
        off.orch.dispose();
    });

    it('hides the banner but keeps the drawer action when kept or dismissed', () => {
        const kept = makeImportOrchestrator({ kept: true, threads: { 7: finishedThread(7) } });
        expect(kept.orch.importableCount.value).toBe(1);
        expect(kept.orch.showImportBanner.value).toBe(false);
        expect(kept.orch.showImportAction.value).toBe(true);
        kept.orch.dispose();

        const dismissed = makeImportOrchestrator({ dismissed: true, threads: { 7: finishedThread(7) } });
        expect(dismissed.orch.showImportBanner.value).toBe(false);
        expect(dismissed.orch.showImportAction.value).toBe(true);
        dismissed.orch.dispose();
    });

    it('leaves drafts, streaming and failed-only threads ineligible', () => {
        const made = makeImportOrchestrator({
            threads: {
                7: finishedThread(7, { messages: [], input: 'only a draft' }),
                8: finishedThread(8, {
                    messages: [
                        { role: 'user', content: 'Q?' },
                        { role: 'assistant', content: 'partial', streaming: true },
                    ],
                }),
                9: finishedThread(9, {
                    messages: [
                        { role: 'user', content: 'Q?' },
                        { role: 'assistant', content: 'boom', failed: true },
                    ],
                }),
                incognito: {
                    key: 'incognito', recordingId: null,
                    messages: [
                        { role: 'user', content: 'Q?' },
                        { role: 'assistant', content: 'never imported' },
                    ],
                },
            },
        });
        expect(made.orch.importableCount.value).toBe(0);
        expect(made.orch.showImportBanner.value).toBe(false);
        expect(made.orch.showImportAction.value).toBe(false);
        made.orch.dispose();
    });

    it('keepChatsInTab writes the session key and suppresses only the banner', () => {
        const made = makeImportOrchestrator({ threads: { 7: finishedThread(7) } });
        made.orch.keepChatsInTab();
        expect(made.sessionStorage.getItem('speakr.chatImportKept.5')).toBe('1');
        expect(made.orch.showImportBanner.value).toBe(false);
        expect(made.orch.showImportAction.value).toBe(true);
        made.orch.dispose();

        const viaBanner = makeImportOrchestrator({ threads: { 7: finishedThread(7) } });
        viaBanner.orch.dismissChatImportBanner();
        expect(viaBanner.sessionStorage.getItem('speakr.chatImportKept.5')).toBe('1');
        expect(viaBanner.orch.showImportBanner.value).toBe(false);
        viaBanner.orch.dispose();
    });
});

describe('recording local chat import modal replies', () => {
    it('alternate reply dismisses forever through the existing store key', async () => {
        const made = makeImportOrchestrator({
            threads: { 7: finishedThread(7) },
            confirmReply: 'alternate',
        });
        made.orch.onRecordingChanged();
        await flushImport();
        expect(globalThis.window.confirmDialog).toHaveBeenCalledTimes(1);
        const opts = globalThis.window.confirmDialog.mock.calls[0][0];
        expect(opts.title).toContain('chatHistory.import.title');
        expect(opts.message).toContain('chatHistory.import.body:');
        expect(opts.message).toContain('chatHistory.import.privacyNote');
        expect(opts.message).toContain('chatHistory.import.limitNote');
        expect(opts.confirmLabel).toContain('chatHistory.import.save:');
        expect(opts.cancelLabel).toContain('chatHistory.import.keep');
        expect(opts.alternateLabel).toContain('chatHistory.import.dismiss');
        expect(made.store.dismissImportPrompt).toHaveBeenCalledTimes(1);
        expect(made.localStorage.getItem('speakr.chatImportDismissed.5')).toBe('1');
        expect(made.store.importLocalChats).not.toHaveBeenCalled();
        expect(made.orch.showImportBanner.value).toBe(false);
        expect(made.orch.showImportAction.value).toBe(true);
        made.orch.dispose();
    });

    it('cancel reply keeps chats in this tab without importing', async () => {
        const made = makeImportOrchestrator({
            threads: { 7: finishedThread(7) },
            confirmReply: false,
        });
        made.orch.onRecordingChanged();
        await flushImport();
        expect(globalThis.window.confirmDialog).toHaveBeenCalledTimes(1);
        expect(made.sessionStorage.getItem('speakr.chatImportKept.5')).toBe('1');
        expect(made.store.dismissImportPrompt).not.toHaveBeenCalled();
        expect(made.store.importLocalChats).not.toHaveBeenCalled();
        expect(made.orch.showImportBanner.value).toBe(false);
        expect(made.orch.showImportAction.value).toBe(true);
        made.orch.dispose();
    });

    it('confirm reply saves importable chats and opens the imported chat', async () => {
        const made = makeImportOrchestrator({
            threads: { 7: finishedThread(7), 8: finishedThread(8) },
            confirmReply: true,
            importResult: (chats) => ({
                imported: chats.length,
                skipped: 0,
                chats: chats.map((c, i) => ({
                    id: 501 + i, recording_id: c.recording_id, title: 'Imported', has_active_stream: false,
                })),
                errors: [],
            }),
        });
        made.orch.onRecordingChanged();
        await flushImport();
        expect(made.store.importLocalChats).toHaveBeenCalledTimes(1);
        expect(made.store.importLocalChats).toHaveBeenCalledWith(made.chatThreads);
        const messages = made.toasts.map((a) => a[0]).join('\n');
        expect(messages).toContain('chatHistory.import.successPlural:{"count":2}');
        expect(made.orch.importableCount.value).toBe(0);
        expect(made.orch.showImportBanner.value).toBe(false);
        expect(made.orch.showImportAction.value).toBe(false);
        expect(made.orch.openChatId.value).toBe(501);
        made.orch.dispose();
    });
});

describe('recording local chat import run', () => {
    it('reports partial results with codes and keeps failed threads local', async () => {
        const made = makeImportOrchestrator({
            threads: {
                7: finishedThread(7),
                999999: finishedThread(999999),
                8: finishedThread(8),
            },
            importResult: {
                imported: 1,
                skipped: 2,
                chats: [{ id: 501, recording_id: 7, title: 'Imported', has_active_stream: false }],
                errors: [
                    { index: 1, code: 'recording_not_found' },
                    { index: 2, code: 'chat_limit_reached' },
                ],
            },
        });
        const result = await made.orch.runChatImport();
        expect(result && result.imported).toBe(1);
        expect(made.store.importLocalChats).toHaveBeenCalledWith(made.chatThreads);
        const messages = made.toasts.map((a) => a[0]).join('\n');
        expect(messages).toContain('chatHistory.import.partial:{"saved":1,"total":3}');
        expect(messages).toContain('chatHistory.errors.recording_not_found');
        expect(messages).toContain('chatHistory.errors.chat_limit_reached');
        expect(messages).toContain('chatHistory.import.skippedRecording');
        expect(messages).toContain('chatHistory.import.skippedLimit');
        expect(messages).not.toContain('chatHistory.import.success');
        expect('7' in made.threads).toBe(false);
        expect('999999' in made.threads).toBe(true);
        expect('8' in made.threads).toBe(true);
        expect(made.orch.importableCount.value).toBe(2);
        expect(made.orch.showImportAction.value).toBe(true);
        expect(made.orch.chatImportBusy.value).toBe(false);
        made.orch.dispose();
    });

    it('ignores re-entry while busy and handles a null result as failure', async () => {
        const made = makeImportOrchestrator({ threads: { 7: finishedThread(7) } });
        let release = null;
        const gate = new Promise((resolve) => { release = resolve; });
        made.store.importLocalChats = vi.fn(() => gate);
        const first = made.orch.runChatImport();
        expect(made.orch.chatImportBusy.value).toBe(true);
        const second = await made.orch.runChatImport();
        expect(second).toBeNull();
        expect(made.store.importLocalChats).toHaveBeenCalledTimes(1);
        release(null);
        await first;
        expect(made.orch.chatImportBusy.value).toBe(false);
        const messages = made.toasts.map((a) => a[0]).join('\n');
        expect(messages).toContain('chatHistory.import.failed');
        expect('7' in made.threads).toBe(true);
        made.orch.dispose();
    });

    it('refreshes the current list once and opens the imported chat with one get', async () => {
        const made = makeImportOrchestrator({
            threads: { 7: finishedThread(7) },
            importResult: {
                imported: 1, skipped: 0,
                chats: [{ id: 501, recording_id: 7, title: 'Imported', has_active_stream: false }],
                errors: [],
            },
        });
        const result = await made.orch.runChatImport();
        expect(result.imported).toBe(1);
        expect(made.store.list).toHaveBeenCalledTimes(1);
        expect(made.store.get).toHaveBeenCalledTimes(1);
        expect(made.store.get).toHaveBeenCalledWith(501);
        expect(made.orch.openChatId.value).toBe(501);
        expect(made.orch.chatImportBusy.value).toBe(false);
        made.orch.dispose();
    });

    it('resets busy and skips post-import work after sign-out', async () => {
        const made = makeImportOrchestrator({ threads: { 7: finishedThread(7) } });
        let release = null;
        const gate = new Promise((resolve) => { release = resolve; });
        made.store.importLocalChats = vi.fn(() => gate);
        const run = made.orch.runChatImport();
        expect(made.orch.chatImportBusy.value).toBe(true);
        made.orch.onSignOut();
        release({
            imported: 1, skipped: 0,
            chats: [{ id: 501, recording_id: 7, title: 'Imported', has_active_stream: false }],
            errors: [],
        });
        const result = await run;
        expect(result.imported).toBe(1);
        expect(made.store.list).not.toHaveBeenCalled();
        expect(made.store.get).not.toHaveBeenCalled();
        expect(made.orch.openChatId.value).toBeNull();
        expect(made.orch.chatImportBusy.value).toBe(false);
        made.orch.dispose();
    });
});
