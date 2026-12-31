/**
 * Recording chat orchestrator (phase 5): connects the saved-chat store
 * (chat-store.js) and the shared AssistantChat to the recording page's
 * floating panel and mobile Ambrose tab.
 *
 * It owns:
 *   - the transport used by the store (CSRF + 403 persistence-disabled
 *     detection),
 *   - one synthetic AssistantChat thread per saved chat and draft,
 *   - loading the recording's list and last-opened chat,
 *   - search (250 ms debounced), grouping, rename, pin, delete, drafts,
 *   - polling another tab's stream and refreshing on context changes,
 *   - the desktop drawer / mobile Chats sheet view state.
 *
 * Persistence-off and incognito recordings never call `/api/chats`; the
 * shared AssistantChat then uses the legacy tab thread (chat-threads.js).
 */

import {
    CHAT_POLL_INTERVAL_MS,
    CHAT_SEARCH_DEBOUNCE_MS,
    chatActivityTime,
    chatHistoryConfig,
    chatHistoryErrorStatus,
    chatListViewState,
    chatPollDelay,
    chatTitle,
    chatTitleErrorKey,
    createDebouncer,
    groupChats,
    messageCountText,
    normalizeChatTitle,
    pickNextChatAfterDelete,
    sortChats,
} from '../utils/chat-history-ui.js';
import { focusFirst, trapTabKey } from '../utils/focus-trap.js';
import {
    chatDrawerPlacement,
    chatPersistenceStatus,
    isPersistentRecordingChat,
    recordingChatFooter,
    staleChatInfo,
} from '../utils/recording-chat-ui.js';
import { normalizeScope, recordingScope } from './chat-store.js';
import { IMPORT_KEPT_PREFIX, importableChats } from './chat-threads.js';
import { chatErrorText } from '../assistant/chat.js';
import { confirmDialog, promptDialog } from '../utils/dialogs.js';

const DISABLED_CODES = new Set(['persistent_chats_disabled', 'chat_history_disabled']);
const isDisabledCode = (code) => DISABLED_CODES.has(code);

const csrfToken = () => {
    try {
        const meta = typeof document !== 'undefined' && document.querySelector
            ? document.querySelector('meta[name="csrf-token"]') : null;
        return meta && meta.getAttribute ? (meta.getAttribute('content') || '') : '';
    } catch (_) { return ''; }
};

/**
 * The fetch wrapper handed to createChatStore as `api`.
 *
 * It adds the CSRF header and JSON body, forwards abort/keepalive, and
 * inspects a 403 before the store reads it. The persistence-disabled codes
 * are reported to the handler (which switches the page to tab-only mode),
 * while the original response stays untouched for the store's error path.
 */
export function createChatTransport({ fetchImpl = null } = {}) {
    let disabledHandler = null;
    const request = async ({ method = 'GET', url, body, signal, keepalive } = {}) => {
        const headers = {};
        if (body !== undefined) headers['Content-Type'] = 'application/json';
        const token = csrfToken();
        if (token) headers['X-CSRFToken'] = token;
        const init = { method: String(method).toUpperCase(), headers };
        if (body !== undefined) init.body = JSON.stringify(body);
        if (signal) init.signal = signal;
        if (keepalive) init.keepalive = true;
        const doFetch = typeof fetchImpl === 'function' ? fetchImpl : ((...args) => fetch(...args));
        const response = await doFetch(url, init);
        if (response && response.status === 403) {
            try {
                const copy = typeof response.clone === 'function' ? response.clone() : null;
                let data = null;
                if (copy && typeof copy.json === 'function') data = await copy.json();
                else if (response.body && typeof response.body === 'object') data = response.body;
                const code = data && (data.code || data.errorCode || data.error_code);
                if (isDisabledCode(code) && typeof disabledHandler === 'function') {
                    disabledHandler(code);
                }
            } catch (_) { /* the store still reads the error below */ }
        }
        return response;
    };
    return {
        request,
        setDisabledHandler(handler) { disabledHandler = typeof handler === 'function' ? handler : null; },
    };
}

const emptyThreadFields = () => ({
    key: null, messages: [], input: '', loading: false, status: '', following: true,
    controller: null, scope: null, recordingId: null, chatId: null, chat: null,
    stale: false, historical: false, isDraft: false, trackDraft: false,
    sendError: null, remoteStreaming: false, removed: false,
});

const countMessages = (messages) => {
    if (!Array.isArray(messages)) return 0;
    let count = 0;
    for (const m of messages) {
        if (m && (m.role === 'user' || m.role === 'assistant')) count += 1;
    }
    return count;
};

const CHAT_META_KEYS = [
    'id', 'kind', 'recording_id', 'title', 'title_source', 'pinned',
    'stale_at', 'stale_reason', 'filters', 'memory_start_seq', 'context_usage',
    'citation_next', 'message_count', 'updated_at', 'last_activity_at',
    'has_active_stream', 'last_message_status',
];

const pickChatMeta = (chat) => {
    const patch = {};
    if (!chat || typeof chat !== 'object') return patch;
    for (const key of CHAT_META_KEYS) {
        if (chat[key] !== undefined) patch[key] = chat[key];
    }
    return patch;
};

export function useRecordingChats({
    store, chatThreads, config, runtimeDisabled: runtimeDisabledRef,
    selectedRecording, processedTranscription, t, tc, showToast, assistantName,
    panelState = () => 'floating', panelWidth = () => 480,
    legacyThread = () => null, utils = null,
}) {
    const { ref, reactive, computed, watch, nextTick } = window.Vue;

    const tt = (key, params) => {
        if (typeof t !== 'function') return key;
        try {
            const value = t(key, params);
            return typeof value === 'string' && value ? value : key;
        } catch (_) { return key; }
    };
    const toast = (message, icon = 'fa-info-circle', duration = undefined, type = undefined, action = undefined) => {
        if (typeof showToast === 'function') showToast(message, icon, duration, type, action);
    };
    const toastError = (message) => toast(message, 'fa-exclamation-circle', 4000, 'error');

    const runtimeDisabled = runtimeDisabledRef || ref(false);
    const cfg = () => chatHistoryConfig(config);

    const currentScope = computed(() => {
        const rec = selectedRecording && selectedRecording.value;
        if (!rec || rec.id === 'incognito' || rec.id === undefined || rec.id === null) return null;
        if (!/^\d+$/.test(String(rec.id))) return null;
        return recordingScope(rec.id);
    });
    const currentRecordingId = computed(() => {
        const rec = selectedRecording && selectedRecording.value;
        if (!rec || rec.id === undefined || rec.id === null || rec.id === 'incognito') return null;
        return /^\d+$/.test(String(rec.id)) ? Number(rec.id) : rec.id;
    });
    const historyEnabled = computed(() => cfg().enabled && !runtimeDisabled.value);
    const isPersistent = computed(() => isPersistentRecordingChat(config, selectedRecording && selectedRecording.value, runtimeDisabled.value));
    const persistentMode = isPersistent;

    // ------------------------------------------------------------ threads
    const threads = new Map();
    const draftStops = new WeakMap();
    const fallbackThread = reactive(emptyThreadFields());

    const draftKeyFor = (scope) => `draft:${scope}`;
    const chatKeyFor = (id) => `chat:${String(id)}`;

    const stopDraftWatcher = (thread) => {
        const stop = thread ? draftStops.get(thread) : null;
        if (typeof stop === 'function') {
            try { stop(); } catch (_) { /* already stopped */ }
        }
        if (thread) draftStops.delete(thread);
    };

    const watchDraft = (thread) => {
        if (draftStops.has(thread)) return;
        const stop = watch(() => thread.input, (value) => {
            if (!thread.trackDraft || !thread.scope) return;
            try { store.setDraftText(thread.scope, typeof value === 'string' ? value : ''); } catch (_) { /* gone */ }
        }, { flush: 'sync' });
        draftStops.set(thread, stop);
    };

    const createThread = (key, fields = {}) => {
        const thread = reactive(Object.assign(emptyThreadFields(), fields, { key }));
        threads.set(key, thread);
        if (thread.trackDraft) watchDraft(thread);
        return thread;
    };

    const ensureDraftThread = (scope, { reset = false } = {}) => {
        if (!scope) return fallbackThread;
        const key = draftKeyFor(scope);
        let thread = threads.get(key);
        if (thread && !reset) {
            const stored = (() => {
                try { return store.draftText(scope) || ''; } catch (_) { return ''; }
            })();
            if (thread.input !== stored) thread.input = stored;
            return thread;
        }
        if (thread && reset) {
            thread.trackDraft = false;
            stopDraftWatcher(thread);
            if (thread.controller) {
                try { thread.controller.abort(); } catch (_) { /* gone */ }
            }
            thread.messages = [];
            thread.input = '';
            thread.loading = false;
            thread.status = '';
            thread.following = true;
            thread.controller = null;
            thread.chatId = null;
            thread.chat = null;
            thread.stale = false;
            thread.historical = false;
            thread.sendError = null;
            thread.remoteStreaming = false;
            thread.isDraft = true;
            thread.trackDraft = true;
            watchDraft(thread);
            return thread;
        }
        const recordingId = currentRecordingId.value;
        const stored = (() => {
            try { return store.draftText(scope) || ''; } catch (_) { return ''; }
        })();
        thread = createThread(key, {
            scope, recordingId, input: stored, isDraft: true, trackDraft: true,
        });
        return thread;
    };

    const findThreadByChatId = (chatId) => {
        if (chatId === undefined || chatId === null) return null;
        const direct = threads.get(chatKeyFor(chatId));
        if (direct) return direct;
        for (const thread of threads.values()) {
            if (thread && thread.chatId !== null && thread.chatId !== undefined
                    && String(thread.chatId) === String(chatId)) return thread;
        }
        return null;
    };

    const adoptThreadAsChat = (thread, chatId, chat) => {
        if (!thread || chatId === undefined || chatId === null) return;
        const wasActive = activeThread.value === thread;
        const oldKey = thread.key;
        const newKey = chatKeyFor(chatId);
        const existing = (findChatInLists(chatId) || {});
        const merged = Object.assign({}, existing, thread.chat || {}, chat || {}, {
            id: chatId,
            kind: (chat && chat.kind) || (thread.chat && thread.chat.kind) || existing.kind || 'recording',
            recording_id: (chat && chat.recording_id) || (thread.chat && thread.chat.recording_id)
                || existing.recording_id || thread.recordingId || currentRecordingId.value,
        });
        thread.isDraft = false;
        thread.trackDraft = true;
        watchDraft(thread);
        thread.chatId = chatId;
        thread.chat = merged;
        thread.scope = thread.scope || currentScope.value;
        thread.key = newKey;
        threads.set(newKey, thread);
        if (wasActive) openChatId.value = chatId;
        if (oldKey && oldKey !== newKey) threads.delete(oldKey);
        if (wasActive && thread.recordingId !== null && thread.recordingId !== undefined) {
            try { store.rememberLastChat(thread.recordingId, chatId); } catch (_) { /* ignored */ }
        }
    };

    // ------------------------------------------------------------ open state
    const openChatId = ref(null);
    const openLoading = ref(false);
    const openError = ref(null);

    const activeThread = computed(() => {
        const scope = currentScope.value;
        if (!scope) return fallbackThread;
        if (openChatId.value !== null && openChatId.value !== undefined) {
            const found = threads.get(chatKeyFor(openChatId.value));
            if (found) return found;
        }
        const draft = threads.get(draftKeyFor(scope));
        return draft || fallbackThread;
    });

    const activeMessagesRef = computed(() => (activeThread.value && activeThread.value.messages) || []);
    const activeInputRef = computed({
        get: () => (activeThread.value && typeof activeThread.value.input === 'string' ? activeThread.value.input : ''),
        set: (value) => { if (activeThread.value) activeThread.value.input = value; },
    });
    const activeLoadingRef = computed(() => !!(activeThread.value && activeThread.value.loading));
    const viewRefs = {
        messages: activeMessagesRef,
        input: activeInputRef,
        loading: activeLoadingRef,
    };

    // ------------------------------------------------------------ list state
    const chatListOpen = ref(false);
    const chatSearchQuery = ref('');
    const chatListLoadingMore = ref(false);
    const listNow = ref(Date.now());
    const chatMenuOpen = ref(false);
    const renamingChatId = ref(null);
    const chatRenameValue = ref('');
    const renameError = ref('');
    const chatSearchEl = ref(null);

    const listState = computed(() => {
        const scope = currentScope.value;
        if (!scope) return null;
        return store.state.listByScope.get(scope) || null;
    });
    const chatListItems = computed(() => {
        const items = listState.value && listState.value.items;
        return Array.isArray(items) ? items : [];
    });
    const chatListLoading = computed(() => !!(listState.value && listState.value.loading));
    const chatListError = computed(() => (listState.value && listState.value.error) || null);
    const chatListHasMore = computed(() => !!(listState.value && listState.value.hasMore));
    const chatListSearching = computed(() => chatListLoading.value && !!chatSearchQuery.value.trim());
    const chatListView = computed(() => chatListViewState({
        loading: chatListLoading.value,
        error: chatListError.value,
        items: chatListItems.value,
        query: chatSearchQuery.value,
    }));
    const chatGroups = computed(() => groupChats(chatListItems.value, { now: listNow.value }));

    const drawerPlacement = computed(() => chatDrawerPlacement(
        typeof panelState === 'function' ? panelState() : 'floating',
        typeof panelWidth === 'function' ? panelWidth() : 480,
    ));

    const findChatInLists = (chatId) => {
        if (chatId === undefined || chatId === null) return null;
        for (const state of store.state.listByScope.values()) {
            const items = state && state.items;
            if (!Array.isArray(items)) continue;
            const found = items.find((item) => item && item.id !== undefined && item.id !== null
                && String(item.id) === String(chatId));
            if (found) return found;
        }
        if (store.state.current && store.state.current.chat
                && String(store.state.current.chat.id) === String(chatId)) {
            return store.state.current.chat;
        }
        return null;
    };

    const upsertChatRow = (id, patch, scopeHint) => {
        if (id === undefined || id === null) return;
        const existing = findChatInLists(id) || {};
        const merged = Object.assign({}, existing, patch, { id });
        try {
            store.upsertChat(merged, { add: true, scopeHint: scopeHint || currentScope.value });
        } catch (_) { /* store unavailable */ }
    };

    const removeRowLocally = (chatId) => {
        for (const state of store.state.listByScope.values()) {
            if (!state || !Array.isArray(state.items)) continue;
            const next = state.items.filter((item) => !(item && String(item.id) === String(chatId)));
            if (next.length !== state.items.length) {
                state.items = next;
                state.total = Math.max(0, (Number(state.total) || 0) - 1);
            }
        }
        listNow.value = Date.now();
    };

    const syncChatToThread = (chatId, chat) => {
        if (!chat || typeof chat !== 'object') return;
        const thread = findThreadByChatId(chatId);
        if (!thread) return;
        thread.chat = Object.assign({}, thread.chat || {}, chat);
        if (chat.stale_at !== undefined) {
            const stale = !!chat.stale_at;
            const changed = stale !== !!thread.stale;
            thread.stale = stale;
            thread.historical = stale;
            if (changed) rerender();
        }
    };

    // ------------------------------------------------------------ list load/search
    let listChain = Promise.resolve();
    const queueList = (scope, options) => {
        const run = listChain.then(() => store.list(scope, options), () => store.list(scope, options));
        listChain = run.catch(() => {});
        return run;
    };

    const loadChatList = async ({ q = undefined, append = false } = {}) => {
        const scope = currentScope.value;
        if (!scope || !isPersistent.value) return null;
        const query = q !== undefined ? q : chatSearchQuery.value;
        let result = null;
        if (append) {
            chatListLoadingMore.value = true;
            try {
                result = await queueList(scope, { q: query, append: true });
            } finally {
                chatListLoadingMore.value = false;
            }
        } else {
            result = await queueList(scope, { q: query, refresh: true });
        }
        listNow.value = Date.now();
        return result;
    };

    const chatSearchDebouncer = createDebouncer(() => {
        if (!isPersistent.value) return;
        loadChatList({ q: chatSearchQuery.value });
    }, CHAT_SEARCH_DEBOUNCE_MS);

    const onChatSearchInput = (value) => {
        const text = typeof value === 'string' ? value : '';
        chatSearchQuery.value = text;
        chatSearchDebouncer.cancel();
        if (!text.trim()) {
            loadChatList({ q: '' });
            return;
        }
        chatSearchDebouncer.schedule();
    };

    const retryChatList = () => loadChatList({ q: chatSearchQuery.value });
    const loadMoreChats = () => {
        if (!chatListHasMore.value || chatListLoading.value || chatListLoadingMore.value) return;
        return loadChatList({ q: chatSearchQuery.value, append: true });
    };

    // ------------------------------------------------------------ errors/banners
    const openErrorCode = computed(() => openError.value);
    const sendError = computed(() => {
        if (!isPersistent.value) return null;
        const thread = activeThread.value;
        const error = thread && thread.sendError;
        if (!error) return null;
        let text = error.text || '';
        if (error.code === 'network_error') {
            text = tt(error.offline ? 'chatHistory.status.offline' : 'chatHistory.status.networkError');
        }
        if (!text) text = chatErrorText(error.code || 'chat_error', t);
        return {
            code: error.code || 'chat_error',
            text,
            offline: !!error.offline,
        };
    });

    // ------------------------------------------------------------ status/stale/footer
    const activeChat = computed(() => {
        if (!isPersistent.value) return null;
        const thread = activeThread.value;
        if (!thread || thread.isDraft) return null;
        return thread.chat || (thread.chatId !== null && thread.chatId !== undefined
            ? { id: thread.chatId, recording_id: thread.recordingId } : null);
    });

    const activeStaleInfo = computed(() => {
        if (!isPersistent.value) return { stale: false, bannerKey: null, reasonKey: null };
        const thread = activeThread.value;
        if (!thread) return { stale: false, bannerKey: null, reasonKey: null };
        const chat = Object.assign({}, thread.chat || {});
        if (thread.stale && !chat.stale_at) chat.stale_at = 'stale';
        return staleChatInfo(chat);
    });
    const chatStale = computed(() => activeStaleInfo.value.stale);
    const chatStaleInfo = activeStaleInfo;

    const chatStatus = computed(() => {
        const conf = cfg();
        const enabled = conf.enabled && !runtimeDisabled.value;
        const thread = activeThread.value;
        const streaming = !!(isPersistent.value && thread && thread.loading);
        const hasSavedChat = !!(isPersistent.value && thread && !thread.isDraft
            && thread.chatId !== null && thread.chatId !== undefined);
        const hasDraftText = !!(isPersistent.value && thread && thread.isDraft
            && typeof thread.input === 'string' && thread.input.trim() !== '');
        return chatPersistenceStatus({
            enabled, adminEnabled: conf.adminEnabled, userEnabled: conf.userEnabled,
            days: conf.days, streaming, saving: streaming, hasSavedChat, hasDraftText,
        });
    });
    const chatSaved = computed(() => chatStatus.value.mode === 'saved');

    const chatFooterLines = computed(() => {
        const rec = selectedRecording ? selectedRecording.value : null;
        const thread = activeThread.value;
        const persistent = isPersistent.value;
        let messageCount = 0;
        if (persistent) messageCount = thread ? (thread.messages || []).length : 0;
        else {
            const legacy = legacyThread ? legacyThread() : null;
            messageCount = legacy && Array.isArray(legacy.messages) ? legacy.messages.length : 0;
        }
        const streaming = !!(persistent && thread && thread.loading);
        const hasSavedChat = !!(persistent && thread && !thread.isDraft
            && thread.chatId !== null && thread.chatId !== undefined);
        const hasDraftText = !!(persistent && thread && thread.isDraft
            && typeof thread.input === 'string' && thread.input.trim() !== '');
        const processed = processedTranscription && processedTranscription.value
            ? processedTranscription.value : null;
        const lines = recordingChatFooter({
            chatHistory: config, recording: rec, processed, messageCount,
            streaming, saving: streaming, hasSavedChat, hasDraftText,
        });
        const name = assistantName || (utils && utils.assistantName) || 'Ambrose';
        return lines.map((line) => Object.assign({}, line, {
            params: Object.assign({ name }, line.params || {}),
        }));
    });

    const activeTitle = computed(() => {
        const thread = activeThread.value;
        if (!thread) return '';
        if (thread.isDraft) return tt('chatHistory.newChat');
        return chatTitle(thread.chat || {}, t);
    });
    const activePinned = computed(() => !!(activeChat.value && activeChat.value.pinned));
    const activeSaved = computed(() => !!(isPersistent.value && activeThread.value
        && !activeThread.value.isDraft && activeThread.value.chatId !== null && activeThread.value.chatId !== undefined));

    const composerDisabled = computed(() => {
        if (!isPersistent.value) return false;
        if (openLoading.value || openError.value) return true;
        const thread = activeThread.value;
        if (!thread) return true;
        if (thread.stale || (thread.chat && thread.chat.stale_at)) return true;
        return false;
    });

    // ------------------------------------------------------------ row helpers
    const isChatAnswering = (chat) => {
        if (!chat) return false;
        const thread = findThreadByChatId(chat.id);
        if (thread && (thread.loading || thread.remoteStreaming)) return true;
        return !!chat.has_active_stream;
    };
    const activeChatId = computed(() => openChatId.value);
    const isRowRenaming = (chat) => {
        if (!chat || chat.id === undefined || chat.id === null) return false;
        if (renamingChatId.value === null || String(renamingChatId.value) !== String(chat.id)) return false;
        const active = activeChat.value;
        return !(active && String(active.id) === String(chat.id))
            || (chatListOpen.value && drawerPlacement.value === 'replace');
    };
    const chatRowTitle = (chat) => chatTitle(chat, t);
    const chatRowCount = (chat) => messageCountText(chat, t, tc);
    const chatRowTime = (chat) => chatActivityTime(chat, {
        now: listNow.value,
        locale: typeof window !== 'undefined' ? window.i18n?.getIntlLocale?.() : undefined,
    });

    // ------------------------------------------------------------ polling / refresh
    let pollTimer = null;
    let pollChatId = null;
    let pollStartedAt = 0;
    let listRefreshTimer = null;
    let contextRefreshTimer = null;
    let disabledTimer = null;
    let pendingDisabledCode = null;
    let rerenderFn = null;
    let threadShownFn = null;
    let recordingToken = 0;
    let openRequestSeq = 0;
    let openChain = Promise.resolve();
    let getChain = Promise.resolve();

    const enqueueGet = (task) => {
        const run = getChain.then(task, task);
        getChain = run.catch(() => {});
        return run;
    };

    const rerender = () => {
        if (typeof rerenderFn !== 'function') return;
        try { rerenderFn(); } catch (_) { /* no active view */ }
    };
    const threadShown = (focus = false) => {
        if (typeof threadShownFn !== 'function') return;
        nextTick(() => {
            try { threadShownFn(focus); } catch (_) { /* no active view */ }
        });
    };

    const stopPoll = () => {
        if (pollTimer) {
            clearTimeout(pollTimer);
            pollTimer = null;
        }
        pollChatId = null;
    };
    const clearPollTimerOnly = () => {
        if (pollTimer) {
            clearTimeout(pollTimer);
            pollTimer = null;
        }
    };

    const schedulePoll = (thread, chatId) => {
        if (!thread || chatId === undefined || chatId === null) return;
        if (typeof document !== 'undefined' && document.hidden) return;
        pollChatId = chatId;
        if (pollTimer) clearTimeout(pollTimer);
        pollTimer = setTimeout(() => { pollTimer = null; runPoll(); }, chatPollDelay(Date.now() - pollStartedAt, { intervalMs: CHAT_POLL_INTERVAL_MS }));
    };

    const startPoll = (thread, chatId) => {
        if (pollChatId !== null && String(pollChatId) === String(chatId) && (pollTimer || pollStartedAt)) {
            schedulePoll(thread, chatId);
            return;
        }
        stopPoll();
        pollChatId = chatId;
        pollStartedAt = Date.now();
        schedulePoll(thread, chatId);
    };

    const resumePoll = () => {
        if (!isPersistent.value) return;
        const thread = activeThread.value;
        const id = openChatId.value;
        if (!thread || id === null || id === undefined) return;
        if (!thread.remoteStreaming) return;
        if (thread.loading && thread.controller) return;
        if (pollChatId === null || String(pollChatId) !== String(id)) {
            pollStartedAt = Date.now();
            pollChatId = id;
        }
        schedulePoll(thread, id);
    };

    const markThreadStale = (thread, code = 'chat_context_stale') => {
        if (!thread) return;
        const changed = !thread.stale;
        thread.stale = true;
        thread.historical = true;
        const stamp = (thread.chat && thread.chat.stale_at) || new Date().toISOString();
        thread.chat = Object.assign({}, thread.chat || {}, { stale_at: stamp });
        if (thread.chatId !== null && thread.chatId !== undefined) {
            upsertChatRow(thread.chatId, { stale_at: stamp }, thread.scope || currentScope.value);
        }
        if (changed || code === 'chat_context_stale') rerender();
    };

    const applyServerResultToThread = (thread, result) => {
        if (!thread || !result) return false;
        const chat = result.chat && typeof result.chat === 'object' ? result.chat : {};
        const previousStale = !!thread.stale;
        thread.messages = Array.isArray(result.messages) ? result.messages : [];
        thread.chat = Object.assign({}, thread.chat || {}, chat);
        if (chat.id !== undefined && chat.id !== null) thread.chatId = chat.id;
        if (chat.recording_id !== undefined && chat.recording_id !== null) {
            thread.recordingId = chat.recording_id;
        } else if (thread.recordingId === null || thread.recordingId === undefined) {
            thread.recordingId = currentRecordingId.value;
        }
        thread.stale = !!thread.chat.stale_at;
        thread.historical = !!thread.chat.stale_at;
        if (thread.stale !== previousStale) rerender();
        const streaming = (result.messages || []).some((m) => m && m.role === 'assistant'
            && (m.streaming === true || m.status === 'streaming'));
        if (streaming) {
            thread.loading = true;
            thread.remoteStreaming = true;
            thread.controller = null;
        } else {
            thread.loading = false;
            thread.remoteStreaming = false;
        }
        return streaming;
    };

    const applyRowFromThread = (thread, extra = {}) => {
        if (!thread || thread.chatId === null || thread.chatId === undefined) return;
        const existing = findChatInLists(thread.chatId) || {};
        const patch = Object.assign({}, existing, thread.chat || {}, {
            id: thread.chatId,
            message_count: Math.max(Number(existing.message_count) || 0, countMessages(thread.messages)),
        }, extra);
        upsertChatRow(thread.chatId, patch, thread.scope || currentScope.value);
        thread.chat = Object.assign({}, thread.chat || {}, patch);
    };

    const runPoll = async () => {
        pollTimer = null;
        if (typeof document !== 'undefined' && document.hidden) return;
        const thread = activeThread.value;
        const id = openChatId.value;
        if (!isPersistent.value || !thread || id === null || id === undefined
                || String(thread.chatId) !== String(id)) {
            stopPoll();
            return;
        }
        if (!thread.remoteStreaming) {
            stopPoll();
            return;
        }
        if (thread.loading && thread.controller) {
            stopPoll();
            return;
        }
        const scope = currentScope.value;
        const streamingTurn = [...(thread.messages || [])].reverse().find((m) => m
            && m.role === 'assistant' && (m.streaming || m.status === 'streaming'));
        const sameStoreCurrent = store.state.current
            && String(store.state.current.chatId) === String(id);
        const afterSeq = sameStoreCurrent && streamingTurn
            && streamingTurn.seq !== null && streamingTurn.seq !== undefined
            && isFinite(Number(streamingTurn.seq))
            ? Math.max(0, Number(streamingTurn.seq) - 1) : null;
        const result = await enqueueGet(() => (afterSeq === null
            ? store.get(id) : store.get(id, { afterSeq })));
        if (!isPersistent.value || currentScope.value !== scope
                || activeThread.value !== thread || String(openChatId.value) !== String(id)) {
            return;
        }
        if (!result) {
            const code = store.state.current.errorCode;
            if (code === 'chat_not_found') {
                handleChatGone(id, thread, { toast: true });
                return;
            }
            if (isDisabledCode(code)) return;
            schedulePoll(thread, id);
            return;
        }
        const streaming = applyServerResultToThread(thread, result);
        if (result.chat && result.chat.id !== undefined && result.chat.id !== null) {
            store.upsertChat(Object.assign({}, findChatInLists(id) || {}, result.chat, {
                has_active_stream: streaming,
            }), { add: true, scopeHint: scope });
        }
        if (streaming) {
            applyRowFromThread(thread, { has_active_stream: true });
            schedulePoll(thread, id);
        } else {
            applyRowFromThread(thread, { has_active_stream: false });
            deletePending(id);
            stopPoll();
            scheduleListRefresh();
        }
    };

    const pausePoll = () => {
        clearPollTimerOnly();
    };

    const refreshOpenFromServer = async ({ showError = false } = {}) => {
        if (!isPersistent.value) return;
        const id = openChatId.value;
        if (id === null || id === undefined) return;
        const thread = activeThread.value;
        if (!thread) return;
        if (openLoading.value) return;
        if (thread.loading && thread.controller) return;
        if (thread.remoteStreaming) {
            // the poll refreshes this chat
            resumePoll();
            return;
        }
        const scope = currentScope.value;
        const result = await enqueueGet(() => store.get(id));
        if (!isPersistent.value || currentScope.value !== scope) return;
        if (openChatId.value === null || String(openChatId.value) !== String(id)) return;
        if (!result) {
            const code = store.state.current.errorCode;
            if (code === 'chat_not_found') {
                handleChatGone(id, thread, { toast: true });
            } else if (code === 'chat_context_stale') {
                markThreadStale(thread, code);
            } else if (isDisabledCode(code)) {
                /* the transport switches to tab-only mode */
            } else if (showError && (thread.messages || []).length === 0) {
                openError.value = code;
            }
            return;
        }
        const streaming = applyServerResultToThread(thread, result);
        if (result.chat && result.chat.id !== undefined && result.chat.id !== null) {
            store.upsertChat(Object.assign({}, findChatInLists(id) || {}, result.chat, {
                has_active_stream: streaming,
            }), { add: true, scopeHint: scope });
        }
        openError.value = null;
        if (streaming) startPoll(thread, id);
    };

    const scheduleListRefresh = () => {
        if (!isPersistent.value) return;
        if (listRefreshTimer) return;
        listRefreshTimer = setTimeout(async () => {
            listRefreshTimer = null;
            if (!isPersistent.value) return;
            await loadChatList({ q: chatSearchQuery.value });
        }, 0);
    };

    const onChatContextChanged = (reason) => {
        void reason;
        if (!isPersistent.value) return;
        if (contextRefreshTimer) clearTimeout(contextRefreshTimer);
        const token = recordingToken;
        contextRefreshTimer = setTimeout(async () => {
            contextRefreshTimer = null;
            if (!isPersistent.value || token !== recordingToken) return;
            await loadChatList({ q: chatSearchQuery.value });
            if (!isPersistent.value || token !== recordingToken) return;
            await refreshOpenFromServer({ showError: false });
            if (!isPersistent.value || token !== recordingToken) return;
            void maybeShowImportPrompt(token);
        }, 50);
    };

    // ------------------------------------------------------------ open/new/delete
    const removeChatThread = (chatId) => {
        const key = chatKeyFor(chatId);
        const thread = threads.get(key);
        if (!thread) return;
        stopDraftWatcher(thread);
        thread.removed = true;
        if (thread.controller) {
            try { thread.controller.abort(); } catch (_) { /* gone */ }
        }
        threads.delete(key);
    };

    const showDraftThread = (scope, { clearLast = false, focus = false } = {}) => {
        ensureDraftThread(scope);
        openChatId.value = null;
        openError.value = null;
        openLoading.value = false;
        const recId = currentRecordingId.value;
        if (clearLast && recId !== null) {
            try { store.rememberLastChat(recId, null); } catch (_) { /* ignored */ }
        }
        threadShown(focus);
    };

    const scheduleFallbackAfterGone = (scope, deletedId) => {
        setTimeout(() => {
            if (!isPersistent.value || currentScope.value !== scope) return;
            if (openChatId.value !== null && openChatId.value !== undefined) return;
            const next = pickNextChatAfterDelete(chatListItems.value, deletedId);
            if (next && next.id !== undefined && next.id !== null) {
                openChat(next.id, { focus: true });
            } else {
                showDraftThread(scope, { clearLast: true, focus: false });
            }
        }, 0);
    };

    const handleChatGone = (chatId, thread, { toast: notify = false } = {}) => {
        const scope = currentScope.value;
        removeRowLocally(chatId);
        removeChatThread(chatId);
        if (thread && thread !== threads.get(chatKeyFor(chatId))) {
            // already removed
        }
        const recId = currentRecordingId.value;
        if (recId !== null) {
            try {
                const last = store.lastChatId(recId);
                if (last !== null && String(last) === String(chatId)) store.rememberLastChat(recId, null);
            } catch (_) { /* ignored */ }
        }
        if (openChatId.value !== null && String(openChatId.value) === String(chatId)) {
            openChatId.value = null;
        }
        openLoading.value = false;
        openError.value = null;
        if (pollChatId !== null && String(pollChatId) === String(chatId)) stopPoll();
        if (notify) toast(tt('chatHistory.chatDeleted'), 'fa-info-circle', 4000, 'info');
        if (openChatId.value === null) scheduleFallbackAfterGone(scope, chatId);
    };

    const chatErrorFromStore = () => {
        const code = store.state.errorCode || 'chat_not_found';
        const status = store.state.errorStatus || chatHistoryErrorStatus(code);
        const error = new Error(chatErrorText(code, t));
        error.code = code;
        error.status = status;
        error.isHttp = status >= 400;
        return error;
    };

    const openChat = (chatId, options = {}) => {
        if (chatId === undefined || chatId === null) return Promise.resolve({ ok: false });
        const token = ++openRequestSeq;
        const task = async () => {
            if (token !== openRequestSeq) return { ok: false, superseded: true };
            const scope = currentScope.value;
            if (!scope || !isPersistent.value) return { ok: false };
            const id = chatId;
            const existing = threads.get(chatKeyFor(id));
            if (existing && existing.loading && existing.controller) {
                openChatId.value = existing.chatId !== null && existing.chatId !== undefined
                    ? existing.chatId : id;
                existing.scope = scope;
                openError.value = null;
                openLoading.value = false;
                try { store.rememberLastChat(currentRecordingId.value, id); } catch (_) { /* ignored */ }
                threadShown(!!options.focus);
                return { ok: true, live: true, thread: existing };
            }
            let thread = existing;
            if (!thread) {
                thread = createThread(chatKeyFor(id), {
                    chatId: id, scope, recordingId: currentRecordingId.value, isDraft: false,
                    trackDraft: true,
                });
            } else {
                thread.scope = scope;
                thread.trackDraft = true;
                watchDraft(thread);
                if (thread.recordingId === null || thread.recordingId === undefined) {
                    thread.recordingId = currentRecordingId.value;
                }
            }
            const row = findChatInLists(id);
            if (row) thread.chat = Object.assign({}, thread.chat || {}, row);
            openChatId.value = id;
            openError.value = null;
            openLoading.value = true;
            if (pollChatId !== null && String(pollChatId) !== String(id)) stopPoll();
            const result = await enqueueGet(() => store.get(id));
            if (token !== openRequestSeq) return { ok: false, superseded: true };
            if (currentScope.value !== scope || !isPersistent.value) {
                openLoading.value = false;
                return { ok: false, superseded: true };
            }
            openLoading.value = false;
            if (!result) {
                const code = store.state.current.errorCode || 'chat_error';
                if (code === 'chat_not_found') {
                    handleChatGone(id, thread, { toast: true });
                    return { ok: false, gone: true };
                }
                if (isDisabledCode(code)) {
                    handleDisabledFromTransport(code);
                    return { ok: false, error: code };
                }
                openError.value = code;
                return { ok: false, error: code };
            }
            const streaming = applyServerResultToThread(thread, result);
            if (result.chat && result.chat.id !== undefined && result.chat.id !== null) {
                store.upsertChat(Object.assign({}, findChatInLists(id) || {}, result.chat, {
                    has_active_stream: streaming,
                }), { add: true, scopeHint: scope });
            }
            const storedDraft = (() => {
                try { return store.draftText(scope) || ''; } catch (_) { return ''; }
            })();
            thread.input = storedDraft;
            openError.value = null;
            openChatId.value = id;
            try { store.rememberLastChat(currentRecordingId.value, id); } catch (_) { /* ignored */ }
            if (streaming) startPoll(thread, id);
            else stopPoll();
            threadShown(!!options.focus);
            return { ok: true, thread };
        };
        const run = openChain.then(task, task).catch(() => ({ ok: false }));
        openChain = run;
        return run;
    };

    const retryOpenChat = async () => {
        if (!isPersistent.value) return;
        const id = openChatId.value;
        if (id !== null && id !== undefined) {
            openError.value = null;
            await openChat(id, { focus: false });
            return;
        }
        const scope = currentScope.value;
        if (scope) await resolveRecordingChats(scope, currentRecordingId.value, recordingToken, { retry: true });
    };

    const resolveRecordingChats = async (scope, recId, token, { retry = false } = {}) => {
        if (token !== recordingToken || currentScope.value !== scope || !isPersistent.value) return;
        const listResult = await queueList(scope, { q: '', refresh: true });
        if (token !== recordingToken || currentScope.value !== scope || !isPersistent.value) return;
        listNow.value = Date.now();
        if (!listResult || listResult.errorCode) {
            openLoading.value = false;
            if (listResult && isDisabledCode(listResult.errorCode)) return;
            // A list failure leaves the draft usable; the drawer shows the retry.
            if (!retry) showDraftThread(scope, { clearLast: false, focus: false });
            return;
        }
        const lastId = recId !== null && recId !== undefined
            ? (() => { try { return store.lastChatId(recId); } catch (_) { return null; } })() : null;
        if (lastId !== null && lastId !== undefined) {
            const opened = await openChat(lastId, { focus: false });
            if (token !== recordingToken || currentScope.value !== scope) return;
            if (opened && (opened.ok || opened.gone || opened.error)) {
                if (opened.ok || opened.error) {
                    openLoading.value = false;
                    threadShown(false);
                }
                return;
            }
        }
        const storedDraft = (() => { try { return store.draftText(scope) || ''; } catch (_) { return ''; } })();
        if (storedDraft) {
            showDraftThread(scope, { clearLast: false, focus: false });
            return;
        }
        const first = chatListItems.value.find((chat) => chat && chat.id !== undefined && chat.id !== null
            && String(chat.id) !== String(lastId));
        if (first) {
            const opened = await openChat(first.id, { focus: false });
            if (token !== recordingToken || currentScope.value !== scope) return;
            if (opened && (opened.ok || opened.gone || opened.error)) {
                if (opened.gone) return;
                openLoading.value = false;
                threadShown(false);
                return;
            }
        }
        openLoading.value = false;
        showDraftThread(scope, { clearLast: false, focus: false });
    };

    const onRecordingChanged = () => {
        const token = ++recordingToken;
        ++openRequestSeq;
        syncImportMirrors();
        stopPoll();
        chatSearchDebouncer.cancel();
        chatListOpen.value = false;
        chatMenuOpen.value = false;
        renamingChatId.value = null;
        chatSearchQuery.value = '';
        openError.value = null;
        openLoading.value = false;
        if (listRefreshTimer) {
            clearTimeout(listRefreshTimer);
            listRefreshTimer = null;
        }
        if (!isPersistent.value) return;
        const scope = currentScope.value;
        if (!scope) return;
        ensureDraftThread(scope);
        openChatId.value = null;
        openLoading.value = true;
        resolveRecordingChats(scope, currentRecordingId.value, token).then(() => {
            if (token !== recordingToken) return;
            void maybeShowImportPrompt(token);
        });
    };

    const newChat = async () => {
        if (!isPersistent.value) return;
        const scope = currentScope.value;
        if (!scope) return;
        const thread = activeThread.value;
        if (thread && !thread.isDraft) {
            const hasText = typeof thread.input === 'string' && thread.input.trim() !== '';
            const hasUnsent = (thread.messages || []).some((m) => m && m.role === 'user' && m.notSent);
            if (hasText || hasUnsent) {
                const ok = await confirmDialog({
                    title: tt('chatHistory.discardDraftTitle'),
                    message: tt('chatHistory.discardDraftMessage'),
                    confirmLabel: tt('chatHistory.discardDraftConfirm'),
                    cancelLabel: tt('chatHistory.cancel'),
                    danger: true,
                });
                if (!ok) return;
                try { store.discardDraft(scope); } catch (_) { /* gone */ }
                thread.input = '';
                if (threads.get(draftKeyFor(scope))) ensureDraftThread(scope, { reset: true });
            }
        }
        if (thread && thread.isDraft) {
            if (thread.loading && thread.isDraft) return;
            const hasText = typeof thread.input === 'string' && thread.input.trim() !== '';
            const hasUnsent = (thread.messages || []).some((m) => m && m.role === 'user' && m.notSent);
            if (hasText || hasUnsent) {
                const ok = await confirmDialog({
                    title: tt('chatHistory.discardDraftTitle'),
                    message: tt('chatHistory.discardDraftMessage'),
                    confirmLabel: tt('chatHistory.discardDraftConfirm'),
                    cancelLabel: tt('chatHistory.cancel'),
                    danger: true,
                });
                if (!ok) return;
            }
            try { store.discardDraft(scope); } catch (_) { /* gone */ }
            ensureDraftThread(scope, { reset: true });
            openChatId.value = null;
            openError.value = null;
            openLoading.value = false;
            const recId = currentRecordingId.value;
            if (recId !== null) {
                try { store.rememberLastChat(recId, null); } catch (_) { /* ignored */ }
            }
            closeChatList({ silent: true, noFocus: true });
            closeMobileSheet();
            threadShown(true);
            return;
        }
        ensureDraftThread(scope);
        openChatId.value = null;
        openError.value = null;
        openLoading.value = false;
        const recId = currentRecordingId.value;
        if (recId !== null) {
            try { store.rememberLastChat(recId, null); } catch (_) { /* ignored */ }
        }
        closeChatList({ silent: true, noFocus: true });
        closeMobileSheet();
        threadShown(true);
    };

    const openChatFromList = (chat) => {
        if (!chat || chat.id === undefined || chat.id === null) return Promise.resolve({ ok: false });
        if (drawerPlacement.value === 'replace') closeChatList({ silent: true, noFocus: true });
        chatMenuOpen.value = false;
        return openChat(chat.id, { focus: true });
    };

    const selectChatFromSheet = (chat) => {
        if (!chat || chat.id === undefined || chat.id === null) return Promise.resolve({ ok: false });
        closeMobileSheet();
        return openChat(chat.id, { focus: true });
    };

    // ------------------------------------------------------------ rename / pin / delete
    const beginChatRename = (chat) => {
        if (!isPersistent.value || !chat || chat.id === undefined || chat.id === null) return;
        chatMenuOpen.value = false;
        renameError.value = '';
        renamingChatId.value = chat.id;
        chatRenameValue.value = typeof chat.title === 'string' ? chat.title : '';
        nextTick(() => {
            if (typeof document === 'undefined' || !document.querySelector) return;
            const isActiveChat = activeChat.value
                && String(activeChat.value.id) === String(chat.id);
            const preferDrawer = chatListOpen.value && drawerPlacement.value === 'replace';
            const selectors = (preferDrawer || !isActiveChat)
                ? ['#chat-history-drawer', '[data-chat-titlebar]']
                : ['[data-chat-titlebar]', '#chat-history-drawer'];
            let input = null;
            for (const selector of selectors) {
                const root = document.querySelector(selector);
                if (root && root.querySelector) {
                    input = root.querySelector('[data-chat-rename-input]');
                    if (input) break;
                }
            }
            if (input && input.focus) {
                input.focus();
                if (input.select) input.select();
            }
        });
    };
    const cancelChatRename = () => {
        renamingChatId.value = null;
        chatRenameValue.value = '';
        renameError.value = '';
    };
    const commitChatRename = async () => {
        const id = renamingChatId.value;
        if (id === null || id === undefined) return;
        const checked = normalizeChatTitle(chatRenameValue.value);
        if (!checked.ok) {
            renameError.value = tt(chatTitleErrorKey(checked.code));
            return;
        }
        cancelChatRename();
        const result = await store.rename(id, checked.title);
        if (!result) {
            if (!isDisabledCode(store.state.errorCode)) {
                toastError(tt('chatHistory.actions.renameFailed'));
            }
            return;
        }
        syncChatToThread(id, result);
    };
    const promptChatRename = async (chat) => {
        if (!isPersistent.value || !chat || chat.id === undefined || chat.id === null) return;
        chatMenuOpen.value = false;
        const value = await promptDialog({
            title: tt('chatHistory.actions.renameTitle'),
            value: typeof chat.title === 'string' ? chat.title : '',
            placeholder: tt('chatHistory.actions.renamePlaceholder'),
            confirmLabel: tt('chatHistory.save'),
            cancelLabel: tt('chatHistory.cancel'),
        });
        if (value === null || value === undefined) return;
        const checked = normalizeChatTitle(value);
        if (!checked.ok) {
            toastError(tt(chatTitleErrorKey(checked.code)));
            return;
        }
        const result = await store.rename(chat.id, checked.title);
        if (!result) {
            if (!isDisabledCode(store.state.errorCode)) {
                toastError(tt('chatHistory.actions.renameFailed'));
            }
            return;
        }
        syncChatToThread(chat.id, result);
    };

    const setLocalPinned = (chatId, pinned) => {
        for (const state of store.state.listByScope.values()) {
            if (!state || !Array.isArray(state.items)) continue;
            let changed = false;
            const next = state.items.map((item) => {
                if (item && String(item.id) === String(chatId)) {
                    changed = true;
                    return Object.assign({}, item, { pinned: !!pinned });
                }
                return item;
            });
            if (changed) {
                state.items = sortChats(next);
            }
        }
        const thread = findThreadByChatId(chatId);
        if (thread) {
            thread.chat = Object.assign({}, thread.chat || {}, { pinned: !!pinned });
        }
        listNow.value = Date.now();
    };

    const toggleChatPin = async (chat) => {
        if (!isPersistent.value || !chat || chat.id === undefined || chat.id === null) return;
        const before = !!chat.pinned;
        const next = !before;
        chatMenuOpen.value = false;
        setLocalPinned(chat.id, next);
        const result = await store.pin(chat.id, next);
        if (!result) {
            setLocalPinned(chat.id, before);
            if (!isDisabledCode(store.state.errorCode)) {
                toastError(tt('chatHistory.actions.pinFailed'));
            }
            return;
        }
        const thread = findThreadByChatId(chat.id);
        if (thread) thread.chat = Object.assign({}, thread.chat || {}, result);
        setLocalPinned(chat.id, !!result.pinned);
    };

    const confirmDeleteChat = async (chat) => {
        if (!isPersistent.value || !chat || chat.id === undefined || chat.id === null) return;
        const id = chat.id;
        chatMenuOpen.value = false;
        const ok = await confirmDialog({
            title: tt('chatHistory.actions.deleteConfirmTitle'),
            message: tt('chatHistory.actions.deleteConfirmMessage'),
            confirmLabel: tt('chatHistory.actions.deleteConfirm'),
            cancelLabel: tt('chatHistory.cancel'),
            danger: true,
        });
        if (!ok) return;
        const thread = findThreadByChatId(id);
        if (thread) {
            const last = [...(thread.messages || [])].reverse()
                .find((m) => m && m.role === 'assistant' && (m.streaming || m.stopRequested));
            const messageId = last && last.id !== null && last.id !== undefined ? last.id : null;
            if (thread.controller || thread.loading || thread.remoteStreaming) {
                try { await store.stop(id, messageId); } catch (_) { /* still delete */ }
                if (thread.controller) {
                    try { thread.controller.abort(); } catch (_) { /* gone */ }
                }
                thread.loading = false;
                thread.remoteStreaming = false;
                thread.controller = null;
            }
        }
        if (pollChatId !== null && String(pollChatId) === String(id)) stopPoll();
        const removed = await store.remove(id);
        if (!removed) {
            if (!isDisabledCode(store.state.errorCode)) {
                toastError(tt('chatHistory.actions.deleteFailed'));
            }
            return;
        }
        removeChatThread(id);
        if (renamingChatId.value !== null && String(renamingChatId.value) === String(id)) {
            cancelChatRename();
        }
        const wasOpen = openChatId.value !== null && String(openChatId.value) === String(id);
        if (wasOpen) {
            openChatId.value = null;
            openError.value = null;
            openLoading.value = false;
            const next = pickNextChatAfterDelete(chatListItems.value, id);
            if (next && next.id !== undefined && next.id !== null) {
                await openChat(next.id, { focus: false });
            } else {
                const scope = currentScope.value;
                if (scope) showDraftThread(scope, { clearLast: true, focus: false });
            }
        }
    };

    // ------------------------------------------------------------ drawer / sheet / search focus
    let drawerOpener = null;
    const focusChatSearch = (containerSelector = null) => {
        nextTick(() => {
            if (typeof document === 'undefined' || !document.querySelector) return;
            const container = containerSelector ? document.querySelector(containerSelector) : null;
            const scoped = container && container.querySelector
                ? container.querySelector('[data-chat-search]') : null;
            const refEl = chatSearchEl.value;
            const refInside = container && refEl && typeof container.contains === 'function'
                && container.contains(refEl);
            const el = scoped || (refInside ? refEl : (!container ? refEl : null));
            if (el && typeof el.focus === 'function') {
                try { el.focus({ preventScroll: true }); } catch (_) { el.focus(); }
            } else if (container) {
                focusFirst(container);
            }
        });
    };
    const onChatDrawerKeydown = (event) => {
        if (!event || event.key !== 'Tab') return;
        if (drawerPlacement.value !== 'replace') return;
        if (event.currentTarget) trapTabKey(event.currentTarget, event);
    };
    const setChatSearchInput = (el) => { chatSearchEl.value = el; };

    const openChatsDrawer = () => {
        if (!isPersistent.value) return;
        if (!chatListOpen.value && typeof document !== 'undefined') drawerOpener = document.activeElement;
        chatListOpen.value = true;
        chatMenuOpen.value = false;
        loadChatList({ q: chatSearchQuery.value });
        focusChatSearch('#chat-history-drawer');
    };
    const closeChatList = ({ silent = false, noFocus = false } = {}) => {
        if (!chatListOpen.value) return;
        chatListOpen.value = false;
        chatMenuOpen.value = false;
        renamingChatId.value = null;
        if (silent) return;
        const back = drawerOpener;
        drawerOpener = null;
        if (noFocus) return;
        nextTick(() => {
            if (back && back.isConnected && typeof back.focus === 'function') {
                try { back.focus({ preventScroll: true }); } catch (_) { back.focus(); }
            } else if (typeof document !== 'undefined') {
                const trigger = document.querySelector('[data-chat-history-toggle]');
                if (trigger && typeof trigger.focus === 'function') {
                    try { trigger.focus({ preventScroll: true }); } catch (_) { trigger.focus(); }
                }
            }
        });
    };
    const closeChatsDrawer = () => closeChatList();
    const toggleChatsDrawer = () => {
        if (chatListOpen.value) closeChatList();
        else openChatsDrawer();
    };

    const openMobileSheet = () => {
        if (!isPersistent.value) return;
        chatMenuOpen.value = false;
        loadChatList({ q: chatSearchQuery.value });
        if (utils && typeof utils.openChatsSheet === 'function') utils.openChatsSheet('chats');
        nextTick(() => {
            nextTick(() => focusChatSearch('[data-phone-sheet="chats"] .ph-sheet'));
        });
    };
    const closeMobileSheet = () => {
        chatMenuOpen.value = false;
        renamingChatId.value = null;
        if (utils && typeof utils.closeChatsSheet === 'function') utils.closeChatsSheet();
    };
    const selectChatFromMobileSheet = selectChatFromSheet;

    // ------------------------------------------------------------ local import
    const chatImportBusy = ref(false);
    const importKept = ref(false);
    const importDismissed = ref(false);
    let importPromptShown = false;

    const importSessionStorage = () => {
        try { return (typeof window !== 'undefined' && window.sessionStorage) || null; } catch (_) { return null; }
    };
    const importKeptKey = () => {
        let uid = '';
        try { uid = cfg().userId || ''; } catch (_) { uid = ''; }
        return uid ? `${IMPORT_KEPT_PREFIX}${uid}` : null;
    };
    const readImportKept = () => {
        const key = importKeptKey();
        const storage = importSessionStorage();
        if (!key || !storage) return false;
        try { return storage.getItem(key) === '1'; } catch (_) { return false; }
    };
    const readImportDismissed = () => {
        try {
            return !!(store && typeof store.isImportDismissed === 'function' && store.isImportDismissed());
        } catch (_) { return false; }
    };
    const syncImportMirrors = () => {
        importKept.value = readImportKept();
        importDismissed.value = readImportDismissed();
    };
    const resetImportMirrors = () => {
        importKept.value = false;
        importDismissed.value = false;
        importPromptShown = false;
        chatImportBusy.value = false;
    };
    syncImportMirrors();

    const importableChatsList = computed(() => {
        if (!isPersistent.value) return [];
        try { return importableChats(chatThreads); } catch (_) { return []; }
    });
    const importableCount = computed(() => importableChatsList.value.length);
    const importEligible = computed(() => isPersistent.value && importableCount.value > 0);
    const showImportBanner = computed(() => importEligible.value && !importKept.value && !importDismissed.value);
    const showImportAction = computed(() => importEligible.value);

    const keepChatsInTab = () => {
        const key = importKeptKey();
        const storage = importSessionStorage();
        if (key && storage) {
            try { storage.setItem(key, '1'); } catch (_) { /* session only */ }
        }
        importKept.value = true;
    };
    const dismissChatImportBanner = () => keepChatsInTab();
    const dismissImportForever = () => {
        try {
            if (store && typeof store.dismissImportPrompt === 'function') store.dismissImportPrompt();
        } catch (_) { /* ignored */ }
        importDismissed.value = true;
        importPromptShown = true;
    };

    const runChatImport = async () => {
        if (chatImportBusy.value) return null;
        if (!isPersistent.value) return null;
        const token = recordingToken;
        const startRecordingId = currentRecordingId.value;
        const snapshot = importableChatsList.value.slice();
        const total = snapshot.length;
        if (!total) return null;
        if (!store || typeof store.importLocalChats !== 'function') {
            toastError(tt('chatHistory.import.failed'));
            return null;
        }
        chatImportBusy.value = true;
        try {
            let result = null;
            try {
                result = await store.importLocalChats(chatThreads);
            } catch (_) {
                result = null;
            }
            if (!result) {
                let disabled = false;
                try { disabled = isDisabledCode(store.state && store.state.errorCode); } catch (_) { disabled = false; }
                if (!disabled) toastError(tt('chatHistory.import.failed'));
                return null;
            }
            const errors = Array.isArray(result.errors) ? result.errors : [];
            const imported = Number.isInteger(result.imported)
                ? result.imported : Math.max(0, total - errors.length);
            if (token === recordingToken && isPersistent.value) {
                closeChatList({ silent: true, noFocus: true });
                closeMobileSheet();
                const scope = currentScope.value;
                if (scope) {
                    await loadChatList({ q: chatSearchQuery.value });
                    if (token === recordingToken && isPersistent.value && currentScope.value === scope) {
                        const mine = (Array.isArray(result.chats) ? result.chats : []).filter((chat) => chat
                            && String(chat.recording_id) === String(startRecordingId));
                        const latest = sortChats(mine)[0];
                        if (latest && latest.id !== undefined && latest.id !== null) {
                            await openChat(latest.id, { focus: false });
                        }
                    }
                }
            }
            if (errors.length || imported < total) {
                const parts = [tt('chatHistory.import.partial', { saved: imported, total })];
                const codes = [];
                for (const entry of errors) {
                    const code = entry && entry.code;
                    if (!code) continue;
                    codes.push(code);
                    parts.push(chatErrorText(code, t));
                }
                if (codes.includes('chat_limit_reached')) parts.push(tt('chatHistory.import.skippedLimit'));
                if (codes.includes('recording_not_found') || codes.includes('not_authorized')) {
                    parts.push(tt('chatHistory.import.skippedRecording'));
                }
                toastError(parts.join(' '));
            } else {
                toast(tt(imported === 1 ? 'chatHistory.import.success' : 'chatHistory.import.successPlural', { count: imported }), 'fa-check-circle', 4000, 'success');
            }
            return result;
        } finally {
            chatImportBusy.value = false;
        }
    };

    const maybeShowImportPrompt = async (token) => {
        if (importPromptShown || chatImportBusy.value) return;
        if (token !== undefined && token !== recordingToken) return;
        if (!showImportBanner.value) return;
        const count = importableCount.value;
        if (!count) return;
        importPromptShown = true;
        const body = tt(count === 1 ? 'chatHistory.import.body' : 'chatHistory.import.bodyPlural', { count });
        const message = [body, tt('chatHistory.import.privacyNote'), tt('chatHistory.import.limitNote')]
            .filter(Boolean).join('\n\n');
        const reply = await confirmDialog({
            title: tt('chatHistory.import.title'),
            message,
            confirmLabel: tt(count === 1 ? 'chatHistory.import.save' : 'chatHistory.import.savePlural', { count }),
            cancelLabel: tt('chatHistory.import.keep'),
            alternateLabel: tt('chatHistory.import.dismiss'),
        });
        if (reply === true) await runChatImport();
        else if (reply === 'alternate') dismissImportForever();
        else keepChatsInTab();
    };

    const toggleChatMenu = () => {
        chatMenuOpen.value = !chatMenuOpen.value;
    };
    const closeChatMenu = () => { chatMenuOpen.value = false; };

    // ------------------------------------------------------------ store callbacks
    const findPending = (chatId) => {
        if (chatId === undefined || chatId === null) return null;
        const pending = store.state.pendingSendByChat;
        if (!pending) return null;
        if (typeof pending.get === 'function') {
            const direct = pending.get(chatId);
            if (direct) return direct;
            for (const [key, value] of pending.entries()) {
                if (String(key) === String(chatId)) return value;
            }
        }
        return null;
    };
    const deletePending = (chatId) => {
        if (chatId === undefined || chatId === null) return;
        const pending = store.state.pendingSendByChat;
        if (!pending || typeof pending.keys !== 'function') return;
        for (const key of [...pending.keys()]) {
            if (String(key) === String(chatId)) pending.delete(key);
        }
    };
    const removeActiveStream = (chatId) => {
        if (chatId === undefined || chatId === null) return;
        const active = store.state.activeStreams;
        if (!active || typeof active[Symbol.iterator] !== 'function') return;
        for (const id of [...active]) {
            if (String(id) === String(chatId)) active.delete(id);
        }
    };

    const handleTurn = (meta) => {
        if (!meta || typeof meta !== 'object') return;
        if (runtimeDisabled.value) return;
        let thread = meta.thread || null;
        if (!thread) thread = findThreadByChatId(meta.chatId);
        if (!thread || thread.removed) return;
        const id = meta.chatId !== undefined && meta.chatId !== null ? meta.chatId : thread.chatId;
        const type = meta.type;
        const scopeHint = thread.scope || currentScope.value;
        if (type === 'chat' || type === 'replayed') {
            if (thread.sendError) thread.sendError = null;
            if (id !== undefined && id !== null) thread.chatId = id;
            const chatMeta = meta.chat && typeof meta.chat === 'object' ? meta.chat : null;
            if (chatMeta) {
                const patch = pickChatMeta(chatMeta);
                const existing = (id !== undefined && id !== null ? findChatInLists(id) : null)
                    || thread.chat || {};
                patch.id = id !== undefined && id !== null ? id : existing.id;
                patch.kind = patch.kind || existing.kind || 'recording';
                patch.recording_id = patch.recording_id !== undefined ? patch.recording_id
                    : (existing.recording_id !== undefined ? existing.recording_id
                        : (thread.recordingId !== null && thread.recordingId !== undefined
                            ? thread.recordingId : currentRecordingId.value));
                patch.message_count = Math.max(Number(existing.message_count) || 0, countMessages(thread.messages));
                if (type === 'chat') patch.has_active_stream = true;
                if (type === 'replayed') {
                    const replayStreaming = (thread.messages || []).some((m) => m
                        && m.role === 'assistant' && (m.streaming || m.status === 'streaming'))
                        || (meta.assistantMessage && (meta.assistantMessage.streaming
                            || meta.assistantMessage.status === 'streaming'));
                    patch.has_active_stream = replayStreaming ? true
                        : (patch.has_active_stream !== undefined ? patch.has_active_stream : false);
                }
                if (id !== undefined && id !== null) {
                    upsertChatRow(id, Object.assign({}, existing, patch), scopeHint);
                }
                thread.chat = Object.assign({}, thread.chat || {}, patch);
                if (patch.stale_at !== undefined) {
                    const stale = !!patch.stale_at;
                    const changed = stale !== !!thread.stale;
                    thread.stale = stale;
                    thread.historical = stale;
                    if (changed) rerender();
                }
            }
            const pending = findPending(id);
            if (pending && type === 'chat') {
                if (meta.assistantMessageId !== undefined && meta.assistantMessageId !== null) {
                    pending.assistantMessageId = meta.assistantMessageId;
                }
                if (meta.assistantSeq !== undefined && meta.assistantSeq !== null) pending.assistantSeq = meta.assistantSeq;
                if (meta.userMessageId !== undefined && meta.userMessageId !== null) pending.userMessageId = meta.userMessageId;
                if (meta.seq !== undefined && meta.seq !== null) pending.userSeq = meta.seq;
                if (meta.title !== undefined) pending.title = meta.title;
                if (meta.titleSource !== undefined) pending.titleSource = meta.titleSource;
                if (meta.clientMessageId) pending.clientMessageId = meta.clientMessageId;
            }
            if (id !== undefined && id !== null) {
                if (store.state.activeStreams && typeof store.state.activeStreams.add === 'function') {
                    store.state.activeStreams.add(id);
                }
            }
            if (thread.isDraft && id !== undefined && id !== null) {
                adoptThreadAsChat(thread, id, thread.chat);
            }
            if (type === 'replayed' && id !== undefined && id !== null) {
                const stillStreaming = (thread.messages || []).some((m) => m
                    && m.role === 'assistant' && (m.streaming || m.status === 'streaming'))
                    || (meta.assistantMessage && (meta.assistantMessage.streaming
                        || meta.assistantMessage.status === 'streaming'));
                if (stillStreaming) {
                    thread.remoteStreaming = true;
                    thread.loading = true;
                    if (thread === activeThread.value
                            && String(openChatId.value) === String(id)) {
                        startPoll(thread, id);
                    }
                } else {
                    removeActiveStream(id);
                }
            }
            if (type === 'replayed') scheduleListRefresh();
        } else if (type === 'stopping') {
            const pending = findPending(id);
            if (pending) pending.stopRequested = true;
        } else if (type === 'saved') {
            const pending = findPending(id);
            if (pending) {
                pending.saved = true;
                pending.status = meta.status;
                if (meta.messageId !== undefined && meta.messageId !== null) {
                    pending.assistantMessageId = meta.messageId;
                }
            }
            if (id !== undefined && id !== null) removeActiveStream(id);
            const existing = (id !== undefined && id !== null ? findChatInLists(id) : null)
                || thread.chat || {};
            const stamp = new Date().toISOString();
            const patch = Object.assign({}, existing, {
                id: id !== undefined && id !== null ? id : existing.id,
                kind: existing.kind || 'recording',
                recording_id: existing.recording_id !== undefined && existing.recording_id !== null
                    ? existing.recording_id
                    : (thread.recordingId !== null && thread.recordingId !== undefined
                        ? thread.recordingId : currentRecordingId.value),
                has_active_stream: false,
                message_count: Math.max(Number(existing.message_count) || 0, countMessages(thread.messages)),
                title: pending && pending.title !== null && pending.title !== undefined
                    ? pending.title : (existing.title || null),
                title_source: pending && pending.titleSource
                    ? pending.titleSource : (existing.title_source || 'auto'),
                updated_at: stamp,
                last_activity_at: stamp,
            });
            if (meta.status === 'failed') patch.last_message_status = 'failed';
            if (id !== undefined && id !== null) {
                upsertChatRow(id, patch, scopeHint);
                thread.chat = Object.assign({}, thread.chat || {}, patch);
            }
            if (thread === activeThread.value) openLoading.value = false;
            scheduleListRefresh();
        } else if (type === 'error') {
            if (meta.notSent && id !== undefined && id !== null) {
                const pending = findPending(id);
                if (pending) pending.notSent = true;
            }
            if (id !== undefined && id !== null && !meta.notSent) removeActiveStream(id);
            if (meta.code === 'chat_context_stale') markThreadStale(thread, meta.code);
        }
    };

    const clearThreadSendError = (thread) => {
        if (thread && thread.sendError) thread.sendError = null;
    };

    const persist = {
        chatId: (thread) => {
            const target = thread || activeThread.value;
            if (target && target.chatId !== null && target.chatId !== undefined) return target.chatId;
            const scope = (target && target.scope) || currentScope.value;
            if (!scope) return null;
            try {
                const entry = store.draftFor ? store.draftFor(scope) : null;
                if (entry && entry.chatId !== null && entry.chatId !== undefined) {
                    if (target) target.chatId = entry.chatId;
                    return entry.chatId;
                }
            } catch (_) { /* ignored */ }
            return null;
        },
        ensureChat: async (thread) => {
            const target = thread || activeThread.value;
            const scope = (target && target.scope) || currentScope.value;
            if (!scope) {
                const err = new Error(chatErrorText('chat_not_found', t));
                err.code = 'chat_not_found';
                err.status = 400;
                err.isHttp = true;
                throw err;
            }
            clearThreadSendError(target);
            const chat = await store.ensureChatForDraft(scope);
            if (!chat || chat.id === undefined || chat.id === null) {
                throw chatErrorFromStore();
            }
            if (target) {
                target.chatId = chat.id;
                target.chat = Object.assign({}, target.chat || {}, chat);
                if (chat.recording_id !== undefined && chat.recording_id !== null) {
                    target.recordingId = chat.recording_id;
                }
            }
            return chat.id;
        },
        request: async (params = {}) => {
            const thread = params.thread || null;
            const scope = (thread && thread.scope) || currentScope.value;
            clearThreadSendError(thread);
            const response = await store.send(params.chatId, params.message, params.clientMessageId, {
                signal: params.signal,
                scope,
            });
            if (thread && thread.isDraft && thread.chatId !== null && thread.chatId !== undefined) {
                const chat = thread.chat || findChatInLists(thread.chatId) || {};
                adoptThreadAsChat(thread, thread.chatId, chat);
            }
            return response;
        },
        onTurn: handleTurn,
        stop: ({ chatId, messageId } = {}) => store.stop(chatId, messageId),
        reconcile: async (args = {}) => {
            const chatId = args.chatId;
            if (chatId === undefined || chatId === null) return { found: false };
            const result = await store.reconcilePending(args);
            if (result && result.found) {
                const thread = findThreadByChatId(chatId);
                if (thread && thread.isDraft) adoptThreadAsChat(thread, chatId, result.chat || (thread.chat || {}));
                const existing = findChatInLists(chatId) || (thread && thread.chat) || {};
                const patch = Object.assign({}, existing, result.chat || {}, {
                    id: chatId,
                    message_count: Math.max(Number(existing.message_count) || 0,
                        countMessages(result.messages || [])),
                    has_active_stream: !!(result.assistant && result.assistant.status === 'streaming'),
                });
                upsertChatRow(chatId, patch, thread ? thread.scope : currentScope.value);
                if (thread) thread.chat = Object.assign({}, thread.chat || {}, patch);
                scheduleListRefresh();
            }
            return result;
        },
        onError: (info = {}) => {
            if (runtimeDisabled.value) return;
            const code = info.code || 'chat_error';
            if (isDisabledCode(code) || info.status === 403) {
                pendingDisabledCode = code;
                finalizeDisabled(code);
                return;
            }
            const target = info.thread || activeThread.value;
            if (!target) return;
            if (code === 'chat_context_stale') {
                markThreadStale(target, code);
                return;
            }
            if ((info.stage || 'send') === 'send') {
                const offline = code === 'network_error'
                    && typeof navigator !== 'undefined' && navigator.onLine === false;
                target.sendError = {
                    code, text: info.text || '', stage: 'send', offline,
                };
                if (target === activeThread.value) openError.value = null;
            }
        },
        isStale: (thread) => {
            const target = thread || activeThread.value;
            return !!(target && (target.stale || (target.chat && target.chat.stale_at)));
        },
        scope: () => currentScope.value || '',
    };

    const handleDisabledFromTransport = (code) => {
        if (!isDisabledCode(code)) return;
        pendingDisabledCode = code;
        if (disabledTimer) clearTimeout(disabledTimer);
        disabledTimer = setTimeout(() => {
            disabledTimer = null;
            if (pendingDisabledCode) finalizeDisabled(pendingDisabledCode);
        }, 0);
    };

    const abortAllThreads = () => {
        for (const thread of threads.values()) {
            stopDraftWatcher(thread);
            thread.removed = true;
            if (thread.controller) {
                try { thread.controller.abort(); } catch (_) { /* gone */ }
            }
        }
        threads.clear();
    };

    const finalizeDisabled = (code) => {
        if (runtimeDisabled.value) {
            pendingDisabledCode = null;
            return;
        }
        ++recordingToken;
        ++openRequestSeq;
        const active = activeThread.value;
        const legacy = legacyThread ? legacyThread() : null;
        let keepInput = '';
        let keepMessages = [];
        if (active) {
            keepInput = typeof active.input === 'string' ? active.input : '';
            keepMessages = (active.messages || [])
                .filter((m) => m && (m.role === 'user' || m.role === 'assistant')
                    && !(m.role === 'user' && m.notSent))
                .map((m) => {
                    const copy = Object.assign({}, m);
                    copy.streaming = false;
                    if (copy.status === 'streaming') copy.status = copy.stopRequested ? 'stopped' : 'interrupted';
                    return copy;
                });
        }
        stopPoll();
        if (pollTimer) clearTimeout(pollTimer);
        if (listRefreshTimer) clearTimeout(listRefreshTimer);
        if (contextRefreshTimer) clearTimeout(contextRefreshTimer);
        if (disabledTimer) clearTimeout(disabledTimer);
        listRefreshTimer = null;
        contextRefreshTimer = null;
        disabledTimer = null;
        if (legacy) {
            legacy.messages = keepMessages;
            legacy.input = keepInput;
            legacy.loading = false;
            legacy.status = '';
        }
        runtimeDisabled.value = true;
        pendingDisabledCode = null;
        openChatId.value = null;
        openError.value = null;
        openLoading.value = false;
        chatListOpen.value = false;
        chatMenuOpen.value = false;
        renamingChatId.value = null;
        abortAllThreads();
        resetImportMirrors();
        closeMobileSheet();
        if (code) {
            toast(chatErrorText(code, t), 'fa-info-circle', 5000, 'info');
        }
    };

    const persistDone = (thread) => {
        if (!thread) return;
        if (runtimeDisabled.value) return;
        const id = thread.chatId;
        const stillStreaming = (thread.messages || []).some((m) => m
            && m.role === 'assistant' && (m.streaming || m.status === 'streaming'));
        thread.remoteStreaming = stillStreaming;
        if (stillStreaming) thread.loading = true;
        if (id === undefined || id === null) return;
        if (stillStreaming) {
            if (store.state.activeStreams
                    && typeof store.state.activeStreams.add === 'function') {
                store.state.activeStreams.add(id);
            }
            const row = findChatInLists(id);
            if (row) {
                const patch = Object.assign({}, row, thread.chat || {}, {
                    id,
                    has_active_stream: true,
                    message_count: Math.max(Number(row.message_count) || 0, countMessages(thread.messages)),
                });
                upsertChatRow(id, patch, thread.scope || currentScope.value);
                thread.chat = Object.assign({}, thread.chat || {}, patch);
            } else if (thread.chat) {
                thread.chat = Object.assign({}, thread.chat, { has_active_stream: true });
            }
            if (thread === activeThread.value && String(openChatId.value) === String(id)) {
                startPoll(thread, id);
            }
            scheduleListRefresh();
            return;
        }
        deletePending(id);
        removeActiveStream(id);
        const row = findChatInLists(id);
        if (row) {
            const patch = Object.assign({}, row, thread.chat || {}, {
                id,
                has_active_stream: false,
                message_count: Math.max(Number(row.message_count) || 0, countMessages(thread.messages)),
            });
            upsertChatRow(id, patch, thread.scope || currentScope.value);
            thread.chat = Object.assign({}, thread.chat || {}, patch);
        } else if (thread.chat) {
            thread.chat = Object.assign({}, thread.chat, { has_active_stream: false });
        }
        scheduleListRefresh();
    };

    // ------------------------------------------------------------ lifecycle
    let lastFocusRefresh = 0;
    const onWindowFocus = () => {
        if (typeof document !== 'undefined' && document.hidden) return;
        const now = Date.now();
        if (now - lastFocusRefresh < 1000) return;
        lastFocusRefresh = now;
        onChatContextChanged('focus');
    };
    const onVisibilityChange = () => {
        if (typeof document !== 'undefined' && document.hidden) {
            pausePoll();
        } else {
            resumePoll();
            onWindowFocus();
        }
    };
    const onDocumentKeydown = (event) => {
        if (event.key === 'Tab') {
            const sheet = typeof document !== 'undefined' && document.querySelector
                ? document.querySelector('[data-phone-sheet="chats"] .ph-sheet') : null;
            if (sheet) trapTabKey(sheet, event);
            return;
        }
        if (event.key !== 'Escape') return;
        if (chatMenuOpen.value) {
            chatMenuOpen.value = false;
            return;
        }
        if (renamingChatId.value !== null) {
            cancelChatRename();
            return;
        }
        if (chatListOpen.value) {
            event.stopPropagation();
            closeChatList();
        }
    };
    const onDocumentClick = () => {
        if (chatMenuOpen.value) chatMenuOpen.value = false;
    };
    try {
        window.addEventListener('focus', onWindowFocus);
        document.addEventListener('visibilitychange', onVisibilityChange);
        document.addEventListener('keydown', onDocumentKeydown);
        document.addEventListener('click', onDocumentClick);
    } catch (_) { /* no DOM */ }

    const onSignOut = () => {
        ++recordingToken;
        ++openRequestSeq;
        stopPoll();
        if (pollTimer) clearTimeout(pollTimer);
        if (listRefreshTimer) clearTimeout(listRefreshTimer);
        if (contextRefreshTimer) clearTimeout(contextRefreshTimer);
        if (disabledTimer) clearTimeout(disabledTimer);
        listRefreshTimer = null;
        contextRefreshTimer = null;
        disabledTimer = null;
        pendingDisabledCode = null;
        chatSearchDebouncer.cancel();
        abortAllThreads();
        resetImportMirrors();
        openChatId.value = null;
        openError.value = null;
        openLoading.value = false;
        chatListOpen.value = false;
        chatMenuOpen.value = false;
        renamingChatId.value = null;
        chatSearchQuery.value = '';
    };

    const onRecordingsDeleted = (ids) => {
        const list = Array.isArray(ids) ? ids : [ids];
        let touchedCurrent = false;
        for (const recordingId of list) {
            const scope = recordingScope(recordingId);
            for (const [key, thread] of [...threads.entries()]) {
                if (!thread) continue;
                if (thread.scope !== scope) continue;
                if (thread === activeThread.value) touchedCurrent = true;
                stopDraftWatcher(thread);
                thread.removed = true;
                if (thread.controller) {
                    try { thread.controller.abort(); } catch (_) { /* gone */ }
                }
                threads.delete(key);
            }
            if (currentScope.value === scope) touchedCurrent = true;
            if (pollChatId !== null && pollChatId !== undefined) {
                const polled = findChatInLists(pollChatId);
                if (!polled) stopPoll();
            }
            try { store.forgetRecording(recordingId); } catch (_) { /* ignored */ }
        }
        if (touchedCurrent) {
            openChatId.value = null;
            openError.value = null;
            openLoading.value = false;
            chatListOpen.value = false;
            stopPoll();
            closeMobileSheet();
        }
    };

    const hasUnsavedChatDraft = (targetRecordingId = null) => {
        if (!isPersistent.value) return false;
        const rec = selectedRecording && selectedRecording.value;
        if (!rec) return false;
        if (targetRecordingId !== null && targetRecordingId !== undefined
                && String(rec.id) === String(targetRecordingId)) return false;
        const scope = currentScope.value;
        if (!scope) return false;
        const active = activeThread.value;
        if (active && active.loading && active.isDraft) return false;
        const activeText = active && typeof active.input === 'string' ? active.input : '';
        const activeUnsent = active
            && (active.messages || []).some((m) => m && m.role === 'user' && m.notSent);
        const stored = (() => { try { return store.draftText(scope) || ''; } catch (_) { return ''; } })();
        return !!(activeText.trim() || stored.trim() || activeUnsent);
    };
    const discardChatDraft = () => {
        const scope = currentScope.value;
        if (!scope) return;
        try { store.discardDraft(scope); } catch (_) { /* ignored */ }
        const active = activeThread.value;
        if (active && !active.isDraft) active.input = '';
        const thread = threads.get(draftKeyFor(scope));
        if (thread) {
            ensureDraftThread(scope, { reset: true });
        }
        if (openChatId.value === null) {
            openError.value = null;
            openLoading.value = false;
        }
    };

    const dispose = () => {
        stopPoll();
        if (pollTimer) clearTimeout(pollTimer);
        if (listRefreshTimer) clearTimeout(listRefreshTimer);
        if (contextRefreshTimer) clearTimeout(contextRefreshTimer);
        if (disabledTimer) clearTimeout(disabledTimer);
        listRefreshTimer = null;
        contextRefreshTimer = null;
        disabledTimer = null;
        pendingDisabledCode = null;
        chatSearchDebouncer.cancel();
        abortAllThreads();
        try {
            window.removeEventListener('focus', onWindowFocus);
            document.removeEventListener('visibilitychange', onVisibilityChange);
            document.removeEventListener('keydown', onDocumentKeydown);
            document.removeEventListener('click', onDocumentClick);
        } catch (_) { /* no DOM */ }
    };

    // A last-opened chat id set before this tab opened (localStorage) is read
    // through store.lastChatId by resolveRecordingChats; nothing else runs
    // until the recording watcher calls onRecordingChanged().

    return {
        // mode / threads
        persistentMode, chatHistoryEnabled: historyEnabled,
        activeThread, viewRefs,
        openChatId, openLoading, openError,
        chatStale, chatStaleInfo, chatActive: activeChat,
        chatTitle: activeTitle, chatPinned: activePinned, chatSaved: activeSaved,
        chatStatus, chatFooterLines, chatSendError: sendError, chatOpenError: openErrorCode,
        composerDisabled,
        // local import
        importableCount, chatImportBusy, showImportBanner, showImportAction,
        runChatImport, keepChatsInTab, dismissChatImportBanner,
        // list/search/drawer
        chatListOpen, chatSearchQuery, chatListSearching,
        chatListView, chatListHasMore, chatListLoadingMore, chatGroups,
        chatDrawerPlacement: drawerPlacement,
        chatMenuOpen, renamingChatId, chatRenameValue, renameError,
        activeChatId, isRowRenaming,
        chatRowTitle, chatRowCount, chatRowTime, isChatAnswering,
        // actions
        onRecordingChanged, onChatContextChanged, onRecordingsDeleted, onSignOut, dispose,
        openChat, retryOpenChat,
        closeChatsDrawer, toggleChatsDrawer, onChatDrawerKeydown, openChatsFromMobile: openMobileSheet,
        selectChatFromList: openChatFromList, selectChatFromSheet: selectChatFromMobileSheet,
        onChatSearchInput, retryChatList, loadMoreChats, setChatSearchInput,
        newChat, beginChatRename, cancelChatRename, commitChatRename, promptChatRename,
        toggleChatPin, confirmDeleteChat, toggleChatMenu,
        hasUnsavedChatDraft, discardChatDraft,
        // wiring
        setPersistHandler: (transport) => {
            if (transport && typeof transport.setDisabledHandler === 'function') {
                transport.setDisabledHandler(handleDisabledFromTransport);
            }
        },
        setDisabledHandler: handleDisabledFromTransport,
        persist, persistDone,
        setRerender: (fn) => { rerenderFn = typeof fn === 'function' ? fn : null; },
        setThreadShown: (fn) => { threadShownFn = typeof fn === 'function' ? fn : null; },
    };
}
