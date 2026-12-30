/**
 * Saved Ambrose chats: the one client store for recording chats and Ask chats.
 *
 * It owns the list per scope (`recording:<id>` / `ask`), the open chat and its
 * message turns, unsaved drafts, pending sends and polling, and the small
 * local UI keys (last opened chat, import prompt dismissed, history rail).
 * Server messages are converted to the shared AssistantChat turn shape here;
 * HTML is always produced locally by renderAnswer, never read from the server.
 *
 * Response-like API values (`ok`, `status`, `json`) and already-parsed JSON
 * objects are both accepted, so the store runs under vitest without fetch or
 * a DOM.
 */

import {
    chatErrorText, newClientMessageId, normalizeErrorCode, turnFromServer, turnsFromServer,
} from '../assistant/chat.js';
import { priorNumbers } from '../assistant/citations.js';
import { renderAnswer } from '../assistant/render.js';
import {
    DRAFT_PREFIX, IMPORT_DISMISSED_PREFIX, LAST_CHAT_PREFIX, RAIL_OPEN_KEY,
    importableChats, removeStoredThreadsForRecordings,
} from './chat-threads.js';

export const ASK_SCOPE = 'ask';
export const DRAFT_MAX_CHARS = 10000;

/** A translated refusal from the store; code is the stable server error code. */
export class ChatStoreError extends Error {
    constructor(code, status = 0, data = null) {
        super(code);
        this.name = 'ChatStoreError';
        this.code = normalizeErrorCode(code);
        this.status = status || 0;
        this.data = data;
        this.isHttp = this.status >= 400;
    }
}

const safeStorage = (getter) => {
    try { return getter ? getter() || null : null; } catch (_) { return null; }
};
const readItem = (storage, key) => {
    if (!storage || !key) return null;
    try { return storage.getItem(key); } catch (_) { return null; }
};
const writeItem = (storage, key, value) => {
    if (!storage || !key) return false;
    try { storage.setItem(key, String(value)); return true; } catch (_) { return false; }
};
const removeItem = (storage, key) => {
    if (!storage || !key) return false;
    try { storage.removeItem(key); return true; } catch (_) { return false; }
};
const storageKeys = (storage) => {
    const keys = [];
    if (!storage) return keys;
    try {
        for (let i = 0; i < storage.length; i += 1) {
            const k = storage.key(i);
            if (k) keys.push(k);
        }
    } catch (_) { /* storage unavailable */ }
    return keys;
};

export const recordingScope = (recordingId) => `recording:${String(recordingId)}`;

/** Accept `recording:<id>`, an id, an object or `ask` as a scope. */
export function normalizeScope(scope) {
    if (scope === undefined || scope === null || scope === '') return ASK_SCOPE;
    if (typeof scope === 'object') {
        if (scope.scope) return normalizeScope(scope.scope);
        const rid = scope.recordingId !== undefined ? scope.recordingId
            : (scope.recording_id !== undefined ? scope.recording_id : scope.id);
        if (scope.kind === 'ask' || (scope.kind === undefined && rid === undefined)) return ASK_SCOPE;
        return recordingScope(rid);
    }
    if (typeof scope === 'number') return recordingScope(scope);
    const value = String(scope);
    if (value === 'ask') return ASK_SCOPE;
    if (value.startsWith('recording:')) return value;
    if (/^\d+$/.test(value)) return recordingScope(value);
    return value;
}

const scopeInfo = (scope) => {
    const normalized = normalizeScope(scope);
    if (normalized === ASK_SCOPE) return { scope: ASK_SCOPE, kind: 'ask' };
    const rawId = normalized.slice('recording:'.length);
    const recordingId = /^\d+$/.test(rawId) ? Number(rawId) : rawId;
    return { scope: normalized, kind: 'recording', recordingId, recording_id: recordingId };
};

const draftMapKey = (scope) => {
    const normalized = normalizeScope(scope);
    return normalized === ASK_SCOPE ? ASK_SCOPE : normalized.slice('recording:'.length);
};

const numericId = (value) => {
    if (value === null || value === undefined || value === '') return null;
    if (typeof value === 'object') {
        if (value.id !== undefined && value.id !== null) return numericId(value.id);
        if (value.chatId !== undefined && value.chatId !== null) return numericId(value.chatId);
        if (value.chat_id !== undefined && value.chat_id !== null) return numericId(value.chat_id);
        return null;
    }
    const text = String(value);
    return /^\d+$/.test(text) ? Number(text) : value;
};

const isNumericId = (value) => typeof value === 'number' || /^\d+$/.test(String(value));

const chatScope = (chat) => {
    if (!chat) return null;
    if (chat.kind === 'recording' || (chat.kind === undefined && chat.recording_id != null)) {
        return recordingScope(chat.recording_id);
    }
    if (chat.kind === 'ask') return ASK_SCOPE;
    return null;
};

const sortChats = (items) => (Array.isArray(items) ? items.slice() : []).sort((a, b) => {
    const pa = a && a.pinned ? 1 : 0;
    const pb = b && b.pinned ? 1 : 0;
    if (pa !== pb) return pb - pa;
    const ta = Date.parse((a && (a.last_activity_at || a.updated_at || a.created_at)) || 0) || 0;
    const tb = Date.parse((b && (b.last_activity_at || b.updated_at || b.created_at)) || 0) || 0;
    if (ta !== tb) return tb - ta;
    return Number((b && b.id) || 0) - Number((a && a.id) || 0);
});

const responseCode = (body, status) => {
    const raw = body && typeof body === 'object'
        ? (body.code || body.errorCode || body.error_code || null) : null;
    if (raw && typeof raw === 'string') {
        const normalized = normalizeErrorCode(raw);
        if (normalized !== 'chat_error' || /^[A-Za-z0-9_.-]{1,40}$/.test(raw)) return normalized;
    }
    if (status === 404) return 'chat_not_found';
    if (status === 403) return 'chat_history_disabled';
    return 'chat_error';
};

const errorFromResponse = async (res) => {
    let body = {};
    if (res && typeof res.json === 'function') {
        try { body = await res.json(); } catch (_) { body = {}; }
    } else if (res && res.body && typeof res.body === 'object') {
        body = res.body;
    } else if (res && typeof res === 'object') {
        body = res;
    }
    const status = res && typeof res.status === 'number' ? res.status : 0;
    return new ChatStoreError(responseCode(body, status), status, body);
};

const normalizeStoreError = (error) => {
    if (error instanceof ChatStoreError) return error;
    if (error && typeof error === 'object') {
        if (error.name === 'AbortError') return new ChatStoreError('aborted', 0, error);
        const status = typeof error.status === 'number' ? error.status : 0;
        const code = error.code ? normalizeErrorCode(error.code) : null;
        if (code || status >= 400) {
            return new ChatStoreError(code || 'chat_error', status, error.data || error);
        }
    }
    return new ChatStoreError('network_error', 0, error);
};

const csrfHeaders = () => {
    try {
        const meta = typeof document !== 'undefined' && document.querySelector
            ? document.querySelector('meta[name="csrf-token"]') : null;
        const token = meta && meta.getAttribute ? meta.getAttribute('content') : '';
        return token ? { 'X-CSRFToken': token } : {};
    } catch (_) { return {}; }
};

/**
 * opts:
 *   reactive, api, config, t, toast
 *   storage / sessionStorage / localStorage   injected stores for tests
 *   fetch                              fetch for stop/send SSE fallback
 *   now()                              clock for list updates and keys
 *   timers                             {setTimeout} for polling/reconciliation
 *   pollIntervalMs, pollMaxAttempts, reconcileDelayMs
 */
export function createChatStore(opts = {}) {
    const reactive = opts.reactive || ((value) => value);
    const api = opts.api || null;
    const config = opts.config || {};
    const t = opts.t;
    const toast = opts.toast;
    const vue = opts.vue || (typeof window !== 'undefined' ? window.Vue : null)
        || (typeof globalThis !== 'undefined' ? globalThis.Vue : null);
    const computedFn = opts.computed || (vue && vue.computed);
    const nowFn = typeof opts.now === 'function' ? opts.now : () => Date.now();
    const fetchImpl = opts.fetch || ((...args) => fetch(...args));
    const timers = opts.timers || null;
    const pollIntervalMs = opts.pollIntervalMs !== undefined ? opts.pollIntervalMs : 1000;
    const pollMaxAttempts = opts.pollMaxAttempts !== undefined ? opts.pollMaxAttempts : 60;
    const reconcileDelayMs = opts.reconcileDelayMs !== undefined ? opts.reconcileDelayMs : 2000;

    const sessionGetter = opts.sessionStorage !== undefined
        ? (typeof opts.sessionStorage === 'function' ? opts.sessionStorage : () => opts.sessionStorage)
        : (opts.storage !== undefined
            ? (typeof opts.storage === 'function' ? opts.storage : () => opts.storage)
            : () => window.sessionStorage);
    const localGetter = opts.localStorage !== undefined
        ? (typeof opts.localStorage === 'function' ? opts.localStorage : () => opts.localStorage)
        : (opts.storage !== undefined
            ? (typeof opts.storage === 'function' ? opts.storage : () => opts.storage)
            : () => window.localStorage);

    const chatConfig = (config && (config.chatHistory || config.chat_history)) || {};
    const enabled = config && typeof config.enabled === 'boolean'
        ? config.enabled
        : (chatConfig.enabled === true);
    const rawUserId = config && config.userId !== undefined ? config.userId
        : (config && config.currentUserId !== undefined ? config.currentUserId
            : (config && config.current_user_id !== undefined ? config.current_user_id
                : (chatConfig.userId !== undefined ? chatConfig.userId : chatConfig.user_id)));
    const userId = rawUserId === undefined || rawUserId === null ? '' : String(rawUserId);

    const session = () => safeStorage(sessionGetter);
    const local = () => safeStorage(localGetter);

    const draftStorageKey = (scope) => {
        if (!userId) return null;
        return `${DRAFT_PREFIX}${userId}.${normalizeScope(scope)}`;
    };
    const lastChatStorageKey = (recordingId) => {
        if (!userId || recordingId === undefined || recordingId === null) return null;
        return `${LAST_CHAT_PREFIX}${userId}.${String(recordingId)}`;
    };
    const importDismissedStorageKey = () => (userId ? `${IMPORT_DISMISSED_PREFIX}${userId}` : null);

    const state = reactive({
        listByScope: new Map(),
        current: {
            chatId: null, chat: null, messages: [], loading: false, error: null, errorCode: null,
            stale: false, streamingSeq: null, pollTimer: null, scope: null, hasMoreOlder: false,
        },
        drafts: new Map(),
        pendingSendByChat: new Map(),
        activeStreams: new Set(),
        error: null,
        errorCode: null,
    });

    const draftEntry = (scope, create = false) => {
        const key = draftMapKey(scope);
        let entry = state.drafts.get(key);
        if (!entry && create) {
            state.drafts.set(key, { text: '', chatId: null, filters: null });
            entry = state.drafts.get(key);
        }
        return entry || null;
    };

    // Load any stored drafts for this user (text only).
    if (userId) {
        const prefix = `${DRAFT_PREFIX}${userId}.`;
        const storage = session();
        for (const key of storageKeys(storage)) {
            if (!key.startsWith(prefix)) continue;
            const scope = normalizeScope(key.slice(prefix.length));
            const text = readItem(storage, key);
            if (typeof text !== 'string' || !text) continue;
            const entry = draftEntry(scope, true);
            entry.text = text.slice(0, DRAFT_MAX_CHARS);
        }
    }

    const findListState = (scope) => state.listByScope.get(normalizeScope(scope)) || null;
    const ensureListState = (scope) => {
        const key = normalizeScope(scope);
        let listState = state.listByScope.get(key);
        if (!listState) {
            state.listByScope.set(key, {
                items: [], total: 0, hasMore: false, loading: false, error: null,
                errorCode: null, query: '', loaded: false,
            });
            listState = state.listByScope.get(key);
        }
        return listState;
    };
    const findChatById = (chatId) => {
        if (chatId === null || chatId === undefined) return null;
        const id = numericId(chatId);
        for (const listState of state.listByScope.values()) {
            const found = (listState.items || []).find((chat) => chat && String(chat.id) === String(id));
            if (found) return found;
        }
        if (state.current.chat && String(state.current.chat.id) === String(id)) return state.current.chat;
        return null;
    };

    const setStoreError = (error, target = null) => {
        const normalized = normalizeStoreError(error);
        const text = chatErrorText(normalized.code || 'chat_error', t);
        state.error = text;
        state.errorCode = normalized.code;
        if (target) {
            target.error = text;
            target.errorCode = normalized.code;
            if (normalized.code === 'chat_context_stale' && 'stale' in target) target.stale = true;
        }
        if (normalized.code === 'chat_context_stale') state.current.stale = true;
        return normalized;
    };
    const clearStoreError = (target = null) => {
        state.error = null;
        state.errorCode = null;
        if (target) {
            target.error = null;
            target.errorCode = null;
        }
    };

    const rememberLastChat = (recordingId, chatId) => {
        const key = lastChatStorageKey(recordingId);
        if (!key) return;
        if (chatId === null || chatId === undefined) removeItem(local(), key);
        else writeItem(local(), key, String(chatId));
    };
    const lastChatId = (recordingId) => {
        const key = lastChatStorageKey(recordingId);
        if (!key) return null;
        const raw = readItem(local(), key);
        if (raw === null || raw === '') return null;
        return /^\d+$/.test(raw) ? Number(raw) : raw;
    };
    const clearLastChatForChat = (chatId, recordingId) => {
        const storage = local();
        if (!storage || !userId) return;
        const prefix = `${LAST_CHAT_PREFIX}${userId}.`;
        const keys = storageKeys(storage).filter((key) => key.startsWith(prefix));
        for (const key of keys) {
            const raw = readItem(storage, key);
            if (String(raw) === String(chatId)
                    || (recordingId !== undefined && recordingId !== null
                        && key === `${prefix}${String(recordingId)}` && String(raw) === String(chatId))) {
                removeItem(storage, key);
            }
        }
    };

    // ------------------------------------------------------------ transport
    const callApi = async (method, url, body, requestOpts = {}) => {
        const upper = method.toUpperCase();
        const lower = method.toLowerCase();
        let res;
        try {
            if (api && typeof api[lower] === 'function') {
                if (lower === 'get' || lower === 'delete') res = await api[lower](url, requestOpts);
                else res = await api[lower](url, body, requestOpts);
            } else if (api && typeof api.request === 'function') {
                res = await api.request(Object.assign({ method: upper, url, body }, requestOpts));
            } else if (typeof api === 'function') {
                res = await api(Object.assign({ method: upper, url, body }, requestOpts));
            } else if (typeof fetchImpl === 'function') {
                const headers = Object.assign(
                    body !== undefined ? { 'Content-Type': 'application/json' } : {},
                    csrfHeaders());
                const init = { method: upper, headers };
                if (body !== undefined) init.body = JSON.stringify(body);
                if (requestOpts.keepalive) init.keepalive = true;
                if (requestOpts.signal) init.signal = requestOpts.signal;
                res = await fetchImpl(url, init);
            } else {
                throw new ChatStoreError('network_error', 0);
            }
        } catch (error) {
            if (error instanceof ChatStoreError) throw error;
            throw normalizeStoreError(error);
        }
        const failed = res && (res.ok === false
            || (typeof res.status === 'number' && res.status >= 400));
        if (failed) throw await errorFromResponse(res);
        if (res && typeof res === 'object' && res.ok === undefined && res.status === undefined
                && res.body === undefined && (res.error || res.code)
                && !res.chats && !res.chat && !res.messages && !res.replayed
                && !res.imported && !res.deleted && !res.stopping) {
            throw new ChatStoreError(responseCode(res, 0), 0, res);
        }
        return res;
    };

    const apiJson = async (method, url, body, requestOpts) => {
        const res = await callApi(method, url, body, requestOpts);
        if (res && typeof res.json === 'function') {
            try { return await res.json(); } catch (_) { return {}; }
        }
        if (res && typeof res === 'object' && res.body && typeof res.body === 'object'
                && res.ok === undefined && res.status === undefined) {
            return res.body;
        }
        return res === undefined || res === null ? {} : res;
    };

    const apiRaw = (method, url, body, requestOpts) => callApi(method, url, body, requestOpts);

    // ------------------------------------------------------------ rendering
    const renderStoredMessages = (messages, chat) => {
        const options = {
            t,
            timestamps: !!opts.timestamps,
            openRecordingId: chat && chat.kind === 'recording' ? chat.recording_id : null,
            historical: !!(chat && chat.stale_at),
        };
        for (let index = 0; index < messages.length; index += 1) {
            const message = messages[index];
            if (!message || message.role !== 'assistant') continue;
            try {
                message.html = renderAnswer(message, priorNumbers(messages, index), options);
            } catch (_) { /* DOM/renderer unavailable in unit tests */ }
        }
        return messages;
    };

    // Always a new array: a background stream captured the old message list
    // (the synthetic AssistantChat thread), and must keep writing to it
    // while another chat opens in state.current.
    const replaceCurrentMessages = (next) => {
        state.current.messages = Array.isArray(next) ? next : [];
    };

    const resetCurrent = (scope = null) => {
        const cur = state.current;
        cur.chatId = null;
        cur.chat = null;
        replaceCurrentMessages([]);
        cur.loading = false;
        cur.error = null;
        cur.errorCode = null;
        cur.stale = false;
        cur.streamingSeq = null;
        cur.pollTimer = null;
        cur.scope = scope;
        cur.hasMoreOlder = false;
    };

    const convertMessages = (rawMessages, chat) => {
        const converted = turnsFromServer(rawMessages);
        renderStoredMessages(converted, chat);
        return converted;
    };

    const mergeServerMessages = (rawMessages, chat = null) => {
        const converted = convertMessages(rawMessages, chat || state.current.chat || {});
        const list = state.current.messages;
        for (const item of converted) {
            let at = -1;
            if (item.role === 'user') {
                at = list.findIndex((m) => m && m.role === 'user' && (
                    (item.clientMessageId && (m.clientMessageId === item.clientMessageId
                        || m.client_message_id === item.clientMessageId))
                    || (item.seq !== null && item.seq !== undefined && String(m.seq) === String(item.seq))
                    || (item.id !== null && item.id !== undefined && String(m.id) === String(item.id))));
            } else {
                at = list.findIndex((m) => m && m.role === 'assistant' && (
                    (item.id !== null && item.id !== undefined && String(m.id) === String(item.id))
                    || (item.seq !== null && item.seq !== undefined && String(m.seq) === String(item.seq))));
                if (at < 0) {
                    for (let i = list.length - 1; i >= 0; i -= 1) {
                        const candidate = list[i];
                        if (candidate && candidate.role === 'assistant' && candidate.streaming
                                && candidate.id === null && candidate.seq === null) {
                            at = i;
                            break;
                        }
                    }
                }
            }
            if (at >= 0) Object.assign(list[at], item);
            else list.push(item);
        }
        if (list.length && list.every((m) => m && m.seq !== null && m.seq !== undefined
                && isFinite(Number(m.seq)))) {
            list.sort((a, b) => Number(a.seq) - Number(b.seq));
        }
        return converted;
    };

    const upsertChatInLists = (chat, { add = false, scopeHint = null } = {}) => {
        if (!chat || chat.id === undefined || chat.id === null) return;
        const targetScope = scopeHint ? normalizeScope(scopeHint) : chatScope(chat);
        if (add && targetScope && !state.listByScope.has(targetScope)) {
            const listState = ensureListState(targetScope);
            listState.items = [chat];
            listState.total = 1;
            listState.loaded = true;
            return;
        }
        for (const [scopeKey, listState] of state.listByScope.entries()) {
            const at = (listState.items || []).findIndex((item) => item && String(item.id) === String(chat.id));
            if (at >= 0) {
                listState.items.splice(at, 1, Object.assign({}, listState.items[at], chat));
                listState.items = sortChats(listState.items);
            } else if (add && targetScope && scopeKey === targetScope) {
                listState.items.push(chat);
                listState.total = Math.max(Number(listState.total) || 0, listState.items.length);
                listState.items = sortChats(listState.items);
            }
        }
    };
    const upsertChat = (chat, options = {}) => {
        upsertChatInLists(chat, options);
        return chat;
    };

    /** Recording deleted (or access lost): drop its list, drafts and last-open key. */
    const forgetRecording = (recordingId) => {
        const scope = recordingScope(recordingId);
        const listState = state.listByScope.get(scope);
        const chatIds = new Set();
        if (listState && Array.isArray(listState.items)) {
            for (const chat of listState.items) {
                if (chat && chat.id !== undefined && chat.id !== null) chatIds.add(String(chat.id));
            }
        }
        if (state.current.scope === scope && state.current.chatId !== null
                && state.current.chatId !== undefined) {
            chatIds.add(String(state.current.chatId));
        }
        for (const key of [...state.pendingSendByChat.keys()]) {
            if (!chatIds.has(String(key))) continue;
            const pending = state.pendingSendByChat.get(key);
            if (pending && pending.controller) {
                try { pending.controller.abort(); } catch (_) { /* gone */ }
            }
            state.pendingSendByChat.delete(key);
        }
        for (const id of [...state.activeStreams]) {
            if (chatIds.has(String(id))) state.activeStreams.delete(id);
        }
        state.listByScope.delete(scope);
        clearDraftContent(scope);
        const lastKey = lastChatStorageKey(recordingId);
        if (lastKey) removeItem(local(), lastKey);
        if (state.current.scope === scope) resetCurrent(scope);
        return true;
    };

    // ------------------------------------------------------------ list
    const buildListUrl = (scope, { q = '', limit = 50, offset = 0 } = {}) => {
        const info = scopeInfo(scope);
        const parts = [`kind=${encodeURIComponent(info.kind)}`];
        if (info.kind === 'recording') parts.push(`recording_id=${encodeURIComponent(info.recordingId)}`);
        const query = String(q || '').trim();
        if (query) parts.push(`q=${encodeURIComponent(query)}`);
        parts.push(`limit=${encodeURIComponent(limit)}`);
        parts.push(`offset=${encodeURIComponent(offset)}`);
        return `/api/chats?${parts.join('&')}`;
    };

    const list = async (scope, options = {}) => {
        const info = scopeInfo(scope);
        const listState = ensureListState(info.scope);
        const query = options.q !== undefined ? String(options.q || '') : listState.query || '';
        if (!enabled) {
            listState.loading = false;
            listState.items = [];
            listState.total = 0;
            listState.hasMore = false;
            try { listState.error = chatErrorText('persistent_chats_disabled', t); } catch (_) { listState.error = null; }
            listState.errorCode = 'persistent_chats_disabled';
            return listState;
        }
        if (options.refresh === false && listState.loaded && query === listState.query) return listState;
        const limit = options.limit !== undefined ? options.limit : 50;
        const append = !!options.append;
        const offset = options.offset !== undefined ? options.offset : (append ? (listState.items || []).length : 0);
        listState.loading = true;
        clearStoreError(listState);
        try {
            const data = await apiJson('GET', buildListUrl(info.scope, { q: query, limit, offset }));
            const rawItems = Array.isArray(data && data.chats) ? data.chats : [];
            const sorted = sortChats(rawItems);
            if (append && offset > 0) {
                const seen = new Set((listState.items || []).map((item) => String(item.id)));
                listState.items = sortChats((listState.items || []).concat(
                    sorted.filter((item) => !seen.has(String(item.id)))));
            } else {
                listState.items = sorted;
            }
            listState.total = data && typeof data.total === 'number' ? data.total : listState.items.length;
            listState.hasMore = data && data.has_more !== undefined
                ? !!data.has_more : listState.items.length < listState.total;
            listState.query = query;
            listState.loaded = true;
            listState.loading = false;
            return listState;
        } catch (error) {
            const normalized = setStoreError(error, listState);
            listState.loading = false;
            listState.items = append ? listState.items : [];
            listState.total = append ? listState.total : 0;
            listState.hasMore = false;
            listState.loaded = true;
            listState.error = chatErrorText(normalized.code, t);
            listState.errorCode = normalized.code;
            return listState;
        }
    };

    const loadMore = (scope, options = {}) => {
        const listState = ensureListState(scope);
        return list(listState ? scope : scope, Object.assign({}, options, {
            q: options.q !== undefined ? options.q : listState.query,
            append: true,
            offset: options.offset !== undefined ? options.offset : (listState.items || []).length,
        }));
    };

    // ------------------------------------------------------------ get / open
    const get = async (chatId, options = {}) => {
        const id = numericId(chatId);
        if (id === null) return null;
        const beforeSeq = options.beforeSeq !== undefined ? options.beforeSeq : options.before_seq;
        const afterSeq = options.afterSeq !== undefined ? options.afterSeq : options.after_seq;
        const limit = options.limit !== undefined ? options.limit : 200;
        const paging = (beforeSeq !== undefined && beforeSeq !== null)
            || (afterSeq !== undefined && afterSeq !== null);
        if (!paging) {
            state.current.loading = true;
            clearStoreError(state.current);
        }
        try {
            const parts = [];
            if (limit !== undefined && limit !== null) parts.push(`limit=${encodeURIComponent(limit)}`);
            if (beforeSeq !== undefined && beforeSeq !== null) parts.push(`before_seq=${encodeURIComponent(beforeSeq)}`);
            if (afterSeq !== undefined && afterSeq !== null) parts.push(`after_seq=${encodeURIComponent(afterSeq)}`);
            const url = `/api/chats/${encodeURIComponent(id)}${parts.length ? `?${parts.join('&')}` : ''}`;
            const data = await apiJson('GET', url);
            const chat = data && data.chat && typeof data.chat === 'object' ? Object.assign({}, data.chat) : {};
            if (chat.id === undefined || chat.id === null) chat.id = id;
            const rawMessages = Array.isArray(data && data.messages) ? data.messages : [];
            const sameCurrent = state.current.chatId !== null && state.current.chatId !== undefined
                && String(state.current.chatId) === String(id);
            if (beforeSeq !== undefined && beforeSeq !== null && sameCurrent) {
                const older = convertMessages(rawMessages, chat);
                const seen = new Set(state.current.messages.map((m) => (
                    m && m.seq !== undefined && m.seq !== null ? `seq:${m.seq}:${m.role}` : '')));
                const add = older.filter((m) => !seen.has(m.seq !== null && m.seq !== undefined ? `seq:${m.seq}:${m.role}` : ''));
                state.current.messages.splice(0, 0, ...add);
                state.current.chat = Object.assign({}, state.current.chat || {}, chat);
                state.current.hasMoreOlder = !!(data && data.has_more_older);
                renderStoredMessages(state.current.messages, state.current.chat);
            } else if (afterSeq !== undefined && afterSeq !== null && sameCurrent) {
                mergeServerMessages(rawMessages, chat);
                state.current.chat = Object.assign({}, state.current.chat || {}, chat);
                state.current.hasMoreOlder = state.current.hasMoreOlder || !!(data && data.has_more_older);
            } else if (paging && sameCurrent) {
                // no-op: paging already merged above
            } else {
                resetCurrent(chatScope(chat));
                state.current.chatId = chat.id;
                state.current.chat = chat;
                state.current.scope = chatScope(chat);
                state.current.stale = !!chat.stale_at;
                state.current.hasMoreOlder = !!(data && data.has_more_older);
                const converted = convertMessages(rawMessages, chat);
                replaceCurrentMessages(converted);
                const streaming = [...converted].reverse().find((m) => m.role === 'assistant' && m.streaming);
                state.current.streamingSeq = streaming ? streaming.seq : null;
                if (chat.kind === 'recording' && chat.recording_id !== undefined && chat.recording_id !== null) {
                    rememberLastChat(chat.recording_id, chat.id);
                }
            }
            state.current.loading = false;
            return Object.assign({}, state.current, {
                rawMessages, hasMoreOlder: state.current.hasMoreOlder,
            });
        } catch (error) {
            const normalized = setStoreError(error, state.current);
            state.current.loading = false;
            if (normalized.code === 'chat_context_stale') state.current.stale = true;
            return null;
        }
    };

    // ------------------------------------------------------------ drafts
    const draftText = (scope) => {
        const entry = draftEntry(scope, false);
        return entry && typeof entry.text === 'string' ? entry.text : '';
    };
    const setDraftText = (scope, text) => {
        const value = typeof text === 'string' ? text.slice(0, DRAFT_MAX_CHARS) : '';
        const entry = draftEntry(scope, true);
        entry.text = value;
        const key = draftStorageKey(scope);
        if (key) {
            if (value) writeItem(session(), key, value);
            else removeItem(session(), key);
        }
        return value;
    };
    const setDraft = setDraftText;
    const setDraftFilters = (scope, filters) => {
        const entry = draftEntry(scope, true);
        entry.filters = filters || null;
        return entry;
    };
    /** Forget the open chat without touching stored rows or drafts (new draft, recording switch). */
    const clearCurrent = (scope = null) => {
        resetCurrent(scope === null || scope === undefined ? null : normalizeScope(scope));
        return state.current;
    };
    const clearDraftContent = (scope) => {
        const key = draftMapKey(scope);
        state.drafts.delete(key);
        const storageKey = draftStorageKey(scope);
        if (storageKey) removeItem(session(), storageKey);
    };
    const discardDraft = (scope) => {
        const normalized = normalizeScope(scope);
        const entry = draftEntry(normalized, false);
        const scratchId = entry ? entry.chatId : null;
        clearDraftContent(normalized);
        if (scratchId !== null && scratchId !== undefined
                && state.current.chatId !== null && state.current.chatId !== undefined
                && String(state.current.chatId) === String(scratchId)) {
            resetCurrent(normalized);
        }
        return true;
    };
    const draftFor = (scope) => draftEntry(scope, false);

    // ------------------------------------------------------------ create/update
    const create = async (kind, options = {}) => {
        const targetKind = kind === 'recording' ? 'recording' : (kind === 'ask' ? 'ask' : null);
        const body = {};
        if (!targetKind) {
            const error = new ChatStoreError('invalid_parameter', 0);
            setStoreError(error);
            return null;
        }
        body.kind = targetKind;
        if (targetKind === 'recording') {
            const rid = numericId(options.recordingId !== undefined ? options.recordingId
                : (options.recording_id !== undefined ? options.recording_id
                    : (options.recording ? options.recording.id : null)));
            if (rid === null || !isNumericId(rid) || Number(rid) < 1) {
                const error = new ChatStoreError('invalid_parameter', 0);
                setStoreError(error);
                return null;
            }
            body.recording_id = Number(rid);
            if (options.filters !== undefined && options.filters !== null) {
                const error = new ChatStoreError('invalid_parameter', 0);
                setStoreError(error);
                return null;
            }
        } else if (options.filters !== undefined && options.filters !== null) {
            body.filters = options.filters;
        }
        if (options.title !== undefined && options.title !== null) body.title = options.title;
        if (!enabled) {
            setStoreError(new ChatStoreError('persistent_chats_disabled', 403));
            return null;
        }
        try {
            const data = await apiJson('POST', '/api/chats', body);
            const chat = data && data.chat && typeof data.chat === 'object' ? data.chat : null;
            if (chat) {
                clearStoreError();
                if ((Number(chat.message_count) || 0) > 0) {
                    upsertChatInLists(chat, { add: true, scopeHint: chatScope(chat) });
                }
            }
            return chat;
        } catch (error) {
            setStoreError(error);
            return null;
        }
    };

    const ensureChatForDraft = async (scope, options = {}) => {
        const info = scopeInfo(scope);
        const entry = draftEntry(info.scope, true);
        if (entry.chatId !== null && entry.chatId !== undefined) {
            if (state.current.chatId !== null && state.current.chatId !== undefined
                    && String(state.current.chatId) === String(entry.chatId)) {
                return state.current.chat || { id: entry.chatId, kind: info.kind,
                    recording_id: info.kind === 'recording' ? info.recordingId : null, message_count: 0 };
            }
            const listed = findChatById(entry.chatId);
            if (listed) return listed;
            return { id: entry.chatId, kind: info.kind,
                recording_id: info.kind === 'recording' ? info.recordingId : null, message_count: 0 };
        }
        const createOptions = Object.assign({}, options.createOpts || {});
        if (info.kind === 'recording') createOptions.recordingId = info.recordingId;
        else if (entry.filters) createOptions.filters = entry.filters;
        else if (options.filters !== undefined) createOptions.filters = options.filters;
        const chat = await create(info.kind, createOptions);
        if (!chat || chat.id === undefined || chat.id === null) return null;
        entry.chatId = chat.id;
        if (!entry.filters && chat.filters) entry.filters = chat.filters;
        if (state.current.chatId === null || state.current.chatId === undefined
                || String(state.current.chatId) === String(chat.id)) {
            if (state.current.scope !== null && state.current.scope !== undefined
                    && state.current.scope !== info.scope && state.current.chatId === null) {
                resetCurrent(info.scope);
            }
            if (state.current.scope === null || state.current.scope === undefined) {
                state.current.scope = info.scope;
            }
            if (state.current.scope === info.scope) {
                state.current.chatId = chat.id;
                state.current.chat = chat;
                state.current.stale = !!chat.stale_at;
            }
        }
        return chat;
    };

    const updateChat = async (chatId, data, action) => {
        const id = numericId(chatId);
        if (id === null) return null;
        try {
            const response = await apiJson('PATCH', `/api/chats/${encodeURIComponent(id)}`, data);
            const chat = response && response.chat && typeof response.chat === 'object'
                ? response.chat : response;
            if (chat && typeof chat === 'object') {
                clearStoreError(state.current);
                upsertChatInLists(chat, { add: false });
                if (state.current.chatId !== null && state.current.chatId !== undefined
                        && String(state.current.chatId) === String(id)) {
                    state.current.chat = Object.assign({}, state.current.chat || {}, chat);
                    state.current.stale = !!state.current.chat.stale_at;
                }
                return chat;
            }
            return chat || null;
        } catch (error) {
            const target = state.current.chatId !== null && state.current.chatId !== undefined
                && String(state.current.chatId) === String(id) ? state.current : null;
            setStoreError(error, target);
            return null;
        }
    };

    const rename = (chatId, title) => updateChat(chatId, { title }, 'rename');
    const pin = (chatId, pinned) => updateChat(chatId, { pinned: !!pinned }, 'pin');

    const remove = async (chatId) => {
        const id = numericId(chatId);
        if (id === null) return false;
        const known = findChatById(id);
        try {
            if (enabled) await apiJson('DELETE', `/api/chats/${encodeURIComponent(id)}`);
        } catch (error) {
            const normalized = normalizeStoreError(error);
            if (!(normalized.status === 404 || normalized.code === 'chat_not_found')) {
                setStoreError(normalized, state.current.chatId !== null
                    && String(state.current.chatId) === String(id) ? state.current : null);
                return false;
            }
        }
        for (const listState of state.listByScope.values()) {
            const at = (listState.items || []).findIndex((item) => item && String(item.id) === String(id));
            if (at >= 0) {
                listState.items.splice(at, 1);
                listState.total = Math.max(0, (Number(listState.total) || 0) - 1);
            }
        }
        if (state.current.chatId !== null && state.current.chatId !== undefined
                && String(state.current.chatId) === String(id)) {
            const scope = state.current.scope;
            resetCurrent(scope);
        }
        for (const entry of state.drafts.values()) {
            if (entry && entry.chatId !== null && String(entry.chatId) === String(id)) entry.chatId = null;
        }
        const pendingKey = id;
        const pending = state.pendingSendByChat.get(pendingKey);
        if (pending) {
            try { if (pending.controller) pending.controller.abort(); } catch (_) { /* gone */ }
            state.pendingSendByChat.delete(pendingKey);
        }
        if (known && known.recording_id !== undefined && known.recording_id !== null) {
            clearLastChatForChat(id, known.recording_id);
        } else {
            clearLastChatForChat(id);
        }
        clearStoreError();
        return true;
    };

    // ------------------------------------------------------------ send/stop
    const wait = (ms) => new Promise((resolve) => {
        if (!(ms > 0)) { resolve(); return; }
        const setter = timers && typeof timers.setTimeout === 'function' ? timers.setTimeout : setTimeout;
        setter(resolve, ms);
    });

    const send = async (chatId, text, clientMessageId, options = {}) => {
        const id = numericId(chatId);
        const message = (text || '').trim();
        const cid = clientMessageId || newClientMessageId();
        if (id === null || !message) {
            const error = new ChatStoreError(id === null ? 'chat_not_found' : 'no_message_provided', 0);
            setStoreError(error);
            throw error;
        }
        const existing = typeof AbortController !== 'undefined' ? new AbortController() : null;
        if (existing && options.signal) {
            if (options.signal.aborted) existing.abort();
            else options.signal.addEventListener('abort', () => {
                try { existing.abort(); } catch (_) { /* gone */ }
            }, { once: true });
        }
        const controller = existing || options.controller || null;
        const scope = options.scope || state.current.scope || chatScope(findChatById(id)) || null;
        const pending = {
            clientMessageId: cid,
            controller,
            savedByThisTab: true,
            scope,
            text: message,
            assistantMessageId: null,
            assistantSeq: null,
            userMessageId: null,
            userSeq: null,
            title: null,
            titleSource: null,
            stopRequested: false,
            notSent: false,
        };
        state.pendingSendByChat.set(id, pending);
        clearStoreError(state.current);
        if (state.current.scope === scope && state.current.chatId !== null
                && String(state.current.chatId) === String(id)) {
            state.current.chat = state.current.chat || { id };
        }
        try {
            const response = await apiRaw('POST', `/api/chats/${encodeURIComponent(id)}/messages`, {
                message, client_message_id: cid,
            }, { signal: controller ? controller.signal : options.signal });
            if (response && response.ok !== false) {
                const draftScope = scope || state.current.scope || null;
                if (draftScope) clearDraftContent(draftScope);
            }
            return response;
        } catch (error) {
            const normalized = normalizeStoreError(error);
            if (normalized.status >= 400) {
                state.pendingSendByChat.delete(id);
                setStoreError(normalized, state.current.chatId !== null
                    && String(state.current.chatId) === String(id) ? state.current : null);
            } else {
                state.error = chatErrorText('network_error', t);
                state.errorCode = 'network_error';
            }
            throw normalized;
        }
    };

    const stop = async (chatId, messageId) => {
        const id = numericId(chatId);
        if (id === null) return null;
        const pending = state.pendingSendByChat.get(id);
        let mid = messageId !== undefined && messageId !== null ? numericId(messageId) : null;
        if (mid === null && pending) mid = numericId(pending.assistantMessageId);
        if (mid === null) {
            const streaming = [...(state.current.messages || [])].reverse()
                .find((m) => m && m.role === 'assistant' && m.streaming && m.id !== undefined && m.id !== null);
            if (streaming) mid = numericId(streaming.id);
        }
        if (pending) pending.stopRequested = true;
        if (state.current.chatId !== null && state.current.chatId !== undefined
                && String(state.current.chatId) === String(id)) {
            for (const m of state.current.messages || []) {
                if (m && m.role === 'assistant' && m.streaming) m.stopRequested = true;
            }
        }
        let result = null;
        let failure = null;
        try {
            if (mid !== null) {
                const res = await callApi('POST', `/api/chats/${encodeURIComponent(id)}/stop`,
                    { message_id: mid }, { keepalive: true });
                if (res && typeof res.json === 'function') {
                    try { result = await res.json(); } catch (_) { result = res; }
                } else {
                    result = res;
                }
            }
        } catch (error) {
            failure = normalizeStoreError(error);
            setStoreError(failure, state.current.chatId !== null
                && String(state.current.chatId) === String(id) ? state.current : null);
        } finally {
            if (pending && pending.controller) {
                try { pending.controller.abort(); } catch (_) { /* gone */ }
            }
        }
        return failure ? null : result;
    };

    const pollUntilTerminal = async (chatId, options = {}) => {
        const id = numericId(chatId);
        if (id === null) return { done: false, status: null, chat: null, messages: [] };
        const interval = options.intervalMs !== undefined ? options.intervalMs : pollIntervalMs;
        const maxAttempts = options.maxAttempts !== undefined ? options.maxAttempts : pollMaxAttempts;
        let lastChat = null;
        let lastMessages = [];
        for (let attempt = 0; attempt < maxAttempts; attempt += 1) {
            let data;
            try {
                data = await apiJson('GET', `/api/chats/${encodeURIComponent(id)}?limit=200`);
            } catch (error) {
                const normalized = normalizeStoreError(error);
                if (normalized.status === 404 || normalized.code === 'chat_not_found') {
                    if (state.current.chatId !== null && String(state.current.chatId) === String(id)) {
                        state.current.streamingSeq = null;
                        mergeServerMessages([], state.current.chat || {});
                    }
                    return { done: true, status: 'gone', chat: null, messages: [], error: normalized };
                }
                setStoreError(normalized, state.current.chatId !== null
                    && String(state.current.chatId) === String(id) ? state.current : null);
                return { done: false, status: null, chat: lastChat, messages: lastMessages, error: normalized };
            }
            const chat = data && data.chat && typeof data.chat === 'object' ? data.chat : {};
            const rawMessages = Array.isArray(data && data.messages) ? data.messages : [];
            lastChat = chat;
            lastMessages = rawMessages;
            const sameCurrent = state.current.chatId !== null && state.current.chatId !== undefined
                && String(state.current.chatId) === String(id);
            if (sameCurrent) {
                mergeServerMessages(rawMessages, chat);
                state.current.chat = Object.assign({}, state.current.chat || {}, chat);
                state.current.stale = !!chat.stale_at;
            }
            const assistant = [...rawMessages].reverse().find((m) => m && m.role === 'assistant');
            const streaming = rawMessages.some((m) => m && m.role === 'assistant' && m.status === 'streaming');
            if (!streaming) {
                if (sameCurrent) {
                    state.current.streamingSeq = null;
                    state.current.chat = Object.assign({}, state.current.chat || {}, { has_active_stream: false });
                }
                return {
                    done: true, status: assistant ? assistant.status : 'complete',
                    chat, messages: rawMessages, assistant: assistant || null,
                };
            }
            if (sameCurrent) state.current.streamingSeq = assistant ? assistant.seq : null;
            if (attempt < maxAttempts - 1) await wait(interval);
        }
        return { done: false, status: null, chat: lastChat, messages: lastMessages, timeout: true };
    };

    const reconcilePending = async (chatIdOrOptions, clientMessageIdArg, lastSeqArg, optionsArg) => {
        let args;
        if (chatIdOrOptions && typeof chatIdOrOptions === 'object') {
            args = chatIdOrOptions;
        } else {
            args = Object.assign({ chatId: chatIdOrOptions, clientMessageId: clientMessageIdArg,
                lastSeq: lastSeqArg }, optionsArg || {});
        }
        const id = numericId(args.chatId !== undefined ? args.chatId : args.chat_id);
        const clientMessageId = args.clientMessageId !== undefined ? args.clientMessageId
            : (args.client_message_id !== undefined ? args.client_message_id : null);
        const lastSeq = args.lastSeq !== undefined ? args.lastSeq : (args.last_seq || 0);
        if (id === null || !clientMessageId) return { found: false };
        const delay = args.delayMs !== undefined ? args.delayMs : reconcileDelayMs;
        await wait(delay);
        try {
            const data = await apiJson('GET',
                `/api/chats/${encodeURIComponent(id)}?after_seq=${encodeURIComponent(lastSeq || 0)}`);
            const rawMessages = Array.isArray(data && data.messages) ? data.messages : [];
            const userMessage = rawMessages.find((m) => m && m.role === 'user'
                && m.client_message_id === clientMessageId);
            if (!userMessage) return { found: false };
            let chat = data && data.chat && typeof data.chat === 'object' ? data.chat : {};
            let messages = rawMessages;
            if (state.current.chatId !== null && state.current.chatId !== undefined
                    && String(state.current.chatId) === String(id)) {
                mergeServerMessages(rawMessages, chat);
                state.current.chat = Object.assign({}, state.current.chat || {}, chat);
            }
            let assistant = messages.find((m) => m && m.role === 'assistant'
                && Number(m.seq) > Number(userMessage.seq))
                || [...messages].reverse().find((m) => m && m.role === 'assistant');
            if (assistant && assistant.status === 'streaming') {
                const polled = await pollUntilTerminal(id, {
                    intervalMs: args.pollIntervalMs !== undefined ? args.pollIntervalMs : undefined,
                    maxAttempts: args.pollMaxAttempts !== undefined ? args.pollMaxAttempts : undefined,
                });
                if (polled && Array.isArray(polled.messages) && polled.messages.length) {
                    messages = polled.messages;
                    chat = polled.chat || chat;
                    assistant = [...messages].reverse().find((m) => m && m.role === 'assistant') || assistant;
                    const mergedUser = messages.find((m) => m && m.role === 'user'
                        && m.client_message_id === clientMessageId);
                    if (mergedUser) {
                        // keep the authoritative complete message page
                    }
                }
            }
            return {
                found: true, chat, messages, assistant: assistant || null,
                userMessage: messages.find((m) => m && m.role === 'user'
                    && m.client_message_id === clientMessageId) || userMessage,
            };
        } catch (error) {
            setStoreError(error, state.current.chatId !== null
                && String(state.current.chatId) === String(id) ? state.current : null);
            return { found: false, error: normalizeStoreError(error) };
        }
    };

    // ------------------------------------------------------------ local keys/import
    const isImportDismissed = () => {
        const key = importDismissedStorageKey();
        return !!(key && readItem(local(), key) === '1');
    };
    const dismissImportPrompt = () => {
        const key = importDismissedStorageKey();
        if (key) writeItem(local(), key, '1');
        return true;
    };
    const getRailOpen = () => {
        const raw = readItem(local(), RAIL_OPEN_KEY);
        if (raw === null) return false;
        return raw === '1' || raw === 'true';
    };
    const setRailOpen = (open) => {
        const value = open ? '1' : '0';
        writeItem(local(), RAIL_OPEN_KEY, value);
        return !!open;
    };

    const importLocalChats = async (threads) => {
        const chats = importableChats(threads);
        if (!chats.length) return { imported: 0, skipped: 0, chats: [], errors: [] };
        if (!enabled) {
            setStoreError(new ChatStoreError('persistent_chats_disabled', 403));
            return null;
        }
        let data;
        try {
            data = await apiJson('POST', '/api/chats/import', { chats });
            clearStoreError();
        } catch (error) {
            setStoreError(error);
            return null;
        }
        const errors = Array.isArray(data && data.errors) ? data.errors : [];
        const failed = new Set(errors.map((entry) => entry && entry.index).filter((index) => Number.isInteger(index)));
        const succeededIds = [];
        chats.forEach((chat, index) => {
            if (!failed.has(index)) succeededIds.push(chat.recording_id);
        });
        if (succeededIds.length) {
            removeStoredThreadsForRecordings(succeededIds, { getStorage: sessionGetter, userId });
            if (threads && typeof threads.drop === 'function') {
                try { threads.drop(succeededIds); } catch (_) { /* legacy thread store */ }
            } else if (threads && threads.state && threads.state.threads) {
                const map = threads.state.threads;
                for (const key of Object.keys(map)) {
                    const thread = map[key];
                    if (!thread) continue;
                    const rid = thread.recordingId !== undefined && thread.recordingId !== null
                        ? String(thread.recordingId) : String(key);
                    if (succeededIds.map(String).includes(rid)) delete map[key];
                }
            }
            const seen = new Set();
            for (const rid of succeededIds) {
                const text = String(rid);
                if (seen.has(text)) continue;
                seen.add(text);
                await list(recordingScope(rid));
            }
            const currentScope = state.current.scope;
            if (currentScope && String(currentScope).startsWith('recording:')) {
                const rid = String(currentScope).slice('recording:'.length);
                if (seen.has(rid)) {
                    const imported = (Array.isArray(data && data.chats) ? data.chats : [])
                        .filter((chat) => chat && String(chat.recording_id) === rid);
                    const latest = sortChats(imported)[0];
                    if (latest && latest.id !== undefined && latest.id !== null) await get(latest.id);
                }
            }
        }
        return data;
    };

    // ------------------------------------------------------------ bindings
    const resolveBindingScope = (scopeArg) => {
        let raw = scopeArg;
        if (typeof raw === 'function') raw = raw();
        if (raw && typeof raw === 'object' && 'value' in raw) raw = raw.value;
        if (raw === undefined || raw === null) raw = state.current.scope;
        if (raw === undefined || raw === null) {
            if (state.current.chat) raw = chatScope(state.current.chat);
            else raw = ASK_SCOPE;
        }
        return normalizeScope(raw);
    };

    const makeRef = (get, set) => {
        if (typeof computedFn === 'function') {
            try { return computedFn(set ? { get, set } : get); } catch (_) { /* fall through */ }
        }
        return {
            get value() { return get(); },
            set value(v) { if (set) set(v); },
        };
    };

    const loadingByScope = new Map();

    const assistantBindings = (scopeArg) => {
        let activeChatId = null;
        let activeClientMessageId = null;
        let activeScope = null;
        const scope = () => resolveBindingScope(scopeArg);

        const messages = makeRef(() => {
            const currentScope = scope();
            if (state.current.scope === null || state.current.scope === undefined
                    || state.current.scope === currentScope || state.current.chatId === null
                    || state.current.chatId === undefined) {
                return state.current.messages;
            }
            return [];
        }, (value) => {
            const currentScope = scope();
            if (state.current.scope === null || state.current.scope === undefined
                    || state.current.scope === currentScope) {
                replaceCurrentMessages(Array.isArray(value) ? value : []);
            }
        });
        const input = makeRef(() => draftText(scope()), (value) => { setDraftText(scope(), value); });
        const loading = makeRef(() => !!loadingByScope.get(scope()), (value) => {
            loadingByScope.set(scope(), !!value);
        });
        const historyLoading = makeRef(() => {
            const currentScope = scope();
            return !!(state.current.scope === currentScope && state.current.loading);
        });

        const request = async (params = {}) => {
            const currentScope = scope();
            activeScope = currentScope;
            let cid = numericId(params.chatId !== undefined ? params.chatId : persistObj.chatId());
            if (cid === null) {
                const chat = await ensureChatForDraft(currentScope);
                if (!chat || chat.id === undefined || chat.id === null) {
                    const error = new ChatStoreError(state.errorCode || 'chat_not_found',
                        state.errorStatus || 0);
                    throw error;
                }
                cid = numericId(chat.id);
            }
            activeChatId = cid;
            activeClientMessageId = params.clientMessageId || null;
            return send(cid, params.message, params.clientMessageId, {
                signal: params.signal, scope: currentScope,
            });
        };

        const onTurn = (meta) => {
            if (!meta || typeof meta !== 'object') return;
            const metaScope = meta.scope || activeScope || scope();
            const id = numericId(meta.chatId !== undefined && meta.chatId !== null
                ? meta.chatId : activeChatId);
            const sameCurrent = id !== null && state.current.chatId !== null
                && state.current.chatId !== undefined && String(state.current.chatId) === String(id);
            if (meta.type === 'chat' || meta.type === 'replayed') {
                const chatMeta = meta.chat && typeof meta.chat === 'object' ? meta.chat : null;
                const pending = id !== null ? state.pendingSendByChat.get(id) : null;
                if (pending) {
                    if (meta.assistantMessageId !== undefined && meta.assistantMessageId !== null) {
                        pending.assistantMessageId = meta.assistantMessageId;
                    }
                    if (meta.assistantSeq !== undefined && meta.assistantSeq !== null) {
                        pending.assistantSeq = meta.assistantSeq;
                    }
                    if (meta.userMessageId !== undefined && meta.userMessageId !== null) {
                        pending.userMessageId = meta.userMessageId;
                    }
                    if (meta.seq !== undefined && meta.seq !== null) pending.userSeq = meta.seq;
                    if (meta.title !== undefined) pending.title = meta.title;
                    if (meta.titleSource !== undefined) pending.titleSource = meta.titleSource;
                    if (meta.clientMessageId) pending.clientMessageId = meta.clientMessageId;
                }
                if (chatMeta) {
                    const patch = {};
                    for (const key of ['id', 'kind', 'recording_id', 'title', 'title_source', 'pinned',
                        'stale_at', 'stale_reason', 'filters', 'memory_start_seq', 'context_usage',
                        'citation_next']) {
                        if (chatMeta[key] !== undefined) patch[key] = chatMeta[key];
                    }
                    if (sameCurrent) {
                        state.current.chat = Object.assign({}, state.current.chat || {}, patch);
                        state.current.stale = !!state.current.chat.stale_at;
                        if (activeScope) state.current.scope = activeScope;
                    }
                    const existing = (id !== null ? findChatById(id) : null) || {};
                    upsertChatInLists(Object.assign({}, existing, patch), {
                        add: false, scopeHint: metaScope,
                    });
                }
                if (sameCurrent) {
                    const streamingSeq = meta.assistantSeq !== undefined && meta.assistantSeq !== null
                        ? meta.assistantSeq : (pending ? pending.assistantSeq : null);
                    if (streamingSeq !== null && streamingSeq !== undefined) state.current.streamingSeq = streamingSeq;
                    if (meta.title !== undefined) {
                        state.current.chat = Object.assign({}, state.current.chat || {}, {
                            title: meta.title,
                            title_source: meta.titleSource !== undefined
                                ? meta.titleSource : (state.current.chat || {}).title_source,
                        });
                    }
                    clearStoreError(state.current);
                }
                if (id !== null) state.activeStreams.add(id);
            } else if (meta.type === 'stopping') {
                if (id !== null) {
                    const pending = state.pendingSendByChat.get(id);
                    if (pending) pending.stopRequested = true;
                }
            } else if (meta.type === 'saved') {
                const pending = id !== null ? state.pendingSendByChat.get(id) : null;
                const existing = (id !== null ? findChatById(id) : null)
                    || (sameCurrent ? state.current.chat : null) || {};
                const info = scopeInfo(metaScope);
                const messageCount = Math.max(
                    Number(existing.message_count) || 0,
                    sameCurrent ? (state.current.messages || []).length : 0);
                const stamp = new Date(nowFn()).toISOString();
                const patch = {
                    id: id !== null ? id : existing.id,
                    kind: existing.kind || info.kind,
                    recording_id: existing.recording_id !== undefined && existing.recording_id !== null
                        ? existing.recording_id : (info.kind === 'recording' ? info.recordingId : null),
                    title: pending && pending.title !== null ? pending.title : (existing.title || null),
                    title_source: pending && pending.titleSource !== null
                        ? pending.titleSource : (existing.title_source || 'auto'),
                    has_active_stream: false,
                    message_count: messageCount,
                    updated_at: stamp,
                    last_activity_at: stamp,
                };
                if (id !== null) {
                    upsertChatInLists(Object.assign({}, existing, patch), { add: true, scopeHint: metaScope });
                }
                if (sameCurrent) {
                    state.current.streamingSeq = null;
                    state.current.chat = Object.assign({}, state.current.chat || {}, patch);
                    if (meta.status === 'failed') state.current.chat.last_message_status = 'failed';
                }
                if (pending) {
                    pending.saved = true;
                    pending.status = meta.status;
                    if (meta.messageId !== undefined && meta.messageId !== null) {
                        pending.assistantMessageId = meta.messageId;
                    }
                }
                if (id !== null) state.activeStreams.delete(id);
                clearDraftContent(metaScope);
            } else if (meta.type === 'error') {
                const code = normalizeErrorCode(meta.code || 'chat_error');
                const text = meta.text || chatErrorText(code, t);
                state.error = text;
                state.errorCode = code;
                if (sameCurrent || id === null) {
                    state.current.error = text;
                    state.current.errorCode = code;
                    if (code === 'chat_context_stale') state.current.stale = true;
                }
                if (meta.notSent && id !== null) {
                    const pending = state.pendingSendByChat.get(id);
                    if (pending) pending.notSent = true;
                }
                if (id !== null && meta.notSent !== true) state.activeStreams.delete(id);
            }
        };

        const onDone = () => {
            const currentScope = activeScope || scope();
            loadingByScope.set(currentScope, false);
            const id = activeChatId;
            if (id !== null) {
                const pending = state.pendingSendByChat.get(id);
                if (pending && pending.controller) {
                    // The send is finished; the controller has no remaining work.
                }
                state.pendingSendByChat.delete(id);
                state.activeStreams.delete(id);
                const sameCurrent = state.current.chatId !== null && state.current.chatId !== undefined
                    && String(state.current.chatId) === String(id);
                if (sameCurrent) {
                    state.current.streamingSeq = null;
                    if (state.current.chat) {
                        state.current.chat = Object.assign({}, state.current.chat, { has_active_stream: false });
                    }
                }
                const listed = findChatById(id);
                if (listed) upsertChatInLists(Object.assign({}, listed, { has_active_stream: false }), {
                    add: false, scopeHint: currentScope,
                });
            }
            activeChatId = null;
            activeClientMessageId = null;
        };

        const persistObj = {
            chatId: () => {
                const currentScope = scope();
                if (state.current.chatId !== null && state.current.chatId !== undefined
                        && (state.current.scope === null || state.current.scope === undefined
                            || state.current.scope === currentScope)) {
                    return state.current.chatId;
                }
                const entry = draftEntry(currentScope, false);
                return entry && entry.chatId !== null && entry.chatId !== undefined
                    ? entry.chatId : null;
            },
            ensureChat: async () => {
                const currentScope = scope();
                const chat = await ensureChatForDraft(currentScope);
                if (!chat || chat.id === undefined || chat.id === null) {
                    throw new ChatStoreError(state.errorCode || 'chat_not_found',
                        state.errorStatus || 0);
                }
                return chat.id;
            },
            onTurn,
            onTurnMeta: onTurn,
            request,
            stop: ({ chatId, messageId } = {}) => stop(chatId, messageId),
            reconcile: (args) => reconcilePending(args),
            onError: ({ code, text } = {}) => {
                const normalized = normalizeErrorCode(code || 'chat_error');
                const message = text || chatErrorText(normalized, t);
                state.error = message;
                state.errorCode = normalized;
                const currentScope = scope();
                if (state.current.scope === currentScope || state.current.scope === null) {
                    state.current.error = message;
                    state.current.errorCode = normalized;
                    if (normalized === 'chat_context_stale') state.current.stale = true;
                }
            },
            isStale: () => !!state.current.stale || !!(state.current.chat && state.current.chat.stale_at),
            scope: () => scope(),
        };

        return {
            messages, input, loading, historyLoading, request, stop, onEvent: () => false,
            onDone, onTurnMeta: onTurn, onTurn, persist: persistObj,
        };
    };

    return {
        state,
        list, loadMore, get, create, ensureChatForDraft, rename, pin, remove,
        upsertChat, forgetRecording,
        send, stop, pollUntilTerminal, reconcilePending, importLocalChats,
        assistantBindings,
        // drafts
        draftText, getDraft: draftText, setDraftText, setDraft, saveDraft: setDraftText,
        setDraftFilters, draftFor, discardDraft, clearCurrent,
        // local keys
        lastChatId, rememberLastChat, isImportDismissed, dismissImportPrompt,
        isRailOpen: getRailOpen, getRailOpen, setRailOpen,
        // misc
        errorText: (code) => chatErrorText(code, t),
        refreshConfig: () => enabled,
        enabled,
    };
}
