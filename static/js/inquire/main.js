// The Inquire (Ambrose) page app. Moved from templates/inquire.html, which
// carries only its bootstrap JSON and this module's script tag.
import { useNotifications, showToast, responseWithQuestion, folderMarkColor, useAssistantChat, useSearchIn, installPageShortcuts } from '../inquire-modules.js';
import { createChatStore, ChatStoreError } from '../modules/composables/chat-store.js';
import { chatErrorText, normalizeErrorCode } from '../modules/assistant/chat.js';
import {
    hasActiveStream,
    pollAfterSeq,
    hydrateAskChat,
    memoryStateFromChat,
    memoryStateAfterCompaction,
} from './ask-chat.js';
import {
    CHAT_SEARCH_DEBOUNCE_MS,
    chatActivityTime,
    chatHistoryConfig,
    chatHistoryErrorStatus,
    chatListViewState,
    chatTitle,
    chatTitleErrorKey,
    createDebouncer,
    groupChats,
    latestChatByActivity,
    messageCountText,
    normalizeChatTitle,
    sortChats,
} from '../modules/utils/chat-history-ui.js';
import { chatPersistenceStatus } from '../modules/utils/recording-chat-ui.js';
import { confirmDialog, promptDialog } from '../modules/utils/dialogs.js';

const { createApp, ref, reactive, computed, onMounted, onUnmounted, nextTick } = Vue;

// Initialize i18n
let t = (key) => key; // Default fallback
let bootstrapData = {};
const assistantName = window.speakrAssistantName || 'Ambrose';

async function initializeI18n() {
    const bootstrapEl = document.getElementById('inquire-bootstrap');
    if (bootstrapEl) {
        try { bootstrapData = JSON.parse(bootstrapEl.textContent || '{}'); }
        catch (_) { bootstrapData = {}; }
    }
    const userLanguage = bootstrapData.userLanguage;

    // Initialize the global i18n instance
    if (window.i18n) {
        await window.i18n.init(userLanguage);

        // Create a shorthand translation function
        t = (key, params) => window.i18n.t(key, params);
    }
}

const ASK_SCOPE = 'ask';
const POLL_INTERVAL_MS = 2000;
const POLL_BACKOFF_MS = 5000;
const POLL_BACKOFF_AFTER_MS = 30000;
const DISABLED_CHAT_CODES = new Set(['persistent_chats_disabled', 'chat_history_disabled']);

document.addEventListener('DOMContentLoaded', async () => {
    await initializeI18n();
    // The page modules are imported statically at the top of this file.

    const csrfToken = ref(document.querySelector('meta[name="csrf-token"]')?.getAttribute('content'));
    const i18nInstance = window.i18n;
    const translate = (key, params) => (i18nInstance ? i18nInstance.t(key, params) : key);
    const localized = (key, params) => {
        const value = translate(key, params);
        return typeof value === 'string' && value && value !== key ? value : '';
    };
    const tc = (key, count, params = {}) => {
        if (i18nInstance && typeof i18nInstance.tc === 'function') {
            return i18nInstance.tc(key, count, params);
        }
        return translate(count === 1 ? key : `${key}Plural`, Object.assign({}, params, { count }));
    };

    createApp({
        setup() {
            // --- State ---
            // The library filters of the filter column (a theme slot),
            // in modules/assistant/search-in.js. The names below are the
            // ones the theme slots read.
            const searchIn = useSearchIn({ t: translate });
            const inquireFilters = searchIn.filters;
            const tagSearchQuery = Vue.toRef(searchIn, 'tagQuery');
            const folderSearchQuery = Vue.toRef(searchIn, 'folderQuery');
            const speakerSearchQuery = Vue.toRef(searchIn, 'speakerQuery');

            // Use shared components
            const { isDarkMode, toggleDarkMode, initializeDarkMode } = window.SharedComponents.useDarkMode();
            const {
                showColorSchemeModal,
                currentColorScheme,
                colorSchemes,
                openColorSchemeModal,
                closeColorSchemeModal,
                selectColorScheme,
                resetColorScheme,
                applyColorScheme,
                initializeColorScheme
            } = window.SharedComponents.useColorScheme();
            // UI theme (includes/ui_theme.html): the filter column is a
            // theme slot (themes/slot.html) and switches on this value.
            const uiTheme = ref(document.documentElement.getAttribute('data-ui-theme') || 'default');
            window.addEventListener('speakr:ui-theme', (e) => { uiTheme.value = (e.detail && e.detail.id) || 'default'; });
            const setUiTheme = (id) => (window.speakrApplyUiTheme ? window.speakrApplyUiTheme(id) : uiTheme.value);
            const {
                showSharesListModal,
                userShares,
                isLoadingShares,
                openSharesList,
                closeSharesList,
                copyShareLink,
                deleteShare
            } = window.SharedComponents.useSharesModal();
            const { isUserMenuOpen, toggleUserMenu, closeUserMenu } = window.SharedComponents.useUserMenu();
            const isMobileSidebarOpen = ref(false);

            const availableFilters = searchIn.available;

            // --- Saved Ask chats (when chat history is on) ---
            const chatConfig = chatHistoryConfig(bootstrapData.chatHistory || {});
            const chatUserId = bootstrapData.userId !== undefined && bootstrapData.userId !== null
                ? bootstrapData.userId : chatConfig.userId;
            const store = createChatStore({
                reactive: Vue.reactive,
                config: { chatHistory: chatConfig, userId: chatUserId },
                t: translate,
                toast: showToast,
                pollIntervalMs: POLL_INTERVAL_MS,
            });
            const persistBindings = store.assistantBindings(ASK_SCOPE);
            const basePersist = persistBindings.persist;
            const chatHistoryEnabled = ref(store.enabled === true);
            const isOnline = ref(typeof navigator === 'undefined' ? true : navigator.onLine !== false);
            const savedChat = reactive({ loading: false, openingId: null });
            const openChatError = ref(null);
            const bannerCode = ref(null);
            const railOpen = ref(chatHistoryEnabled.value ? store.isRailOpen() : false);
            const chatSearchQuery = ref('');
            const chatListLoadingMore = ref(false);
            const chatSearchEl = ref(null);
            const headerMenuOpen = ref(false);
            const renameMode = ref(null);       // 'header' | 'row'
            const renamingChatId = ref(null);
            const chatRenameValue = ref('');
            const renameError = ref('');
            const liveMessage = ref('');
            const remoteStreaming = ref(false);

            const inquireChatMessages = ref([]);
            const inquireChatInput = ref('');
            const isInquireChatLoading = ref(false);
            // Context accounting: 0-100 estimate from the server, and
            // the compaction state. `memory` is the server-produced
            // summary of folded turns; `fromIndex` is where verbatim
            // history starts in the active messages; `dividerIndex`
            // marks where the "summarized" divider renders. `pinned`
            // places the divider at the top when older messages are not loaded.
            const contextUsage = ref(0);
            const memoryState = reactive({ memory: '', fromIndex: 0, dividerIndex: -1, showMemory: false, pinned: false });
            const globalError = ref(null);
            const tokenBudget = ref({
                has_budget: false,
                budget: null,
                usage: 0,
                percentage: 0
            });

            // Narrow viewports overlay the rail on the chat panel.
            const narrowQuery = typeof window.matchMedia === 'function'
                ? window.matchMedia('(max-width: 1279px)') : null;
            const isNarrow = ref(narrowQuery ? narrowQuery.matches : false);
            const onNarrowChange = (event) => { isNarrow.value = !!event.matches; };
            if (narrowQuery) {
                if (typeof narrowQuery.addEventListener === 'function') narrowQuery.addEventListener('change', onNarrowChange);
                else if (typeof narrowQuery.addListener === 'function') narrowQuery.addListener(onNarrowChange);
            }

            // --- Computed ---
            const hasActiveFilters = computed(() => searchIn.active);

            const persistedLoading = computed({
                get: () => !!persistBindings.loading.value || remoteStreaming.value,
                set: (value) => { persistBindings.loading.value = !!value; },
            });
            const persistedHistoryLoading = computed(() =>
                !!savedChat.loading || !!store.state.current.loading);
            const activeMessages = computed(() => (chatHistoryEnabled.value
                ? persistBindings.messages.value : inquireChatMessages.value) || []);
            const hasTurnContent = (message) => typeof message.content === 'string' && message.content !== '';
            const canDownloadInquire = computed(() => activeMessages.value.some(hasTurnContent));

            const currentChatId = computed(() => (chatHistoryEnabled.value
                && store.state.current.chatId !== null && store.state.current.chatId !== undefined)
                ? store.state.current.chatId : null);
            const activeChatId = currentChatId;
            const currentChat = computed(() => (chatHistoryEnabled.value
                ? store.state.current.chat : null));
            const currentChatPinned = computed(() => !!(
                chatHistoryEnabled.value && store.state.current.chat
                && store.state.current.chat.pinned));
            const currentChatTitle = computed(() => {
                if (!currentChatId.value) return translate('chatHistory.newChat');
                return chatTitle(store.state.current.chat, translate);
            });
            const isHeaderRenaming = computed(() => renameMode.value === 'header'
                && currentChatId.value !== null
                && renamingChatId.value !== null
                && String(renamingChatId.value) === String(currentChatId.value));
            const isRowRenaming = (chat) => renameMode.value === 'row'
                && !!chat && chat.id !== undefined && chat.id !== null
                && renamingChatId.value !== null
                && String(renamingChatId.value) === String(chat.id);

            const isSavedChatOpen = computed(() => {
                if (!chatHistoryEnabled.value) return false;
                if (savedChat.loading && savedChat.openingId !== null && savedChat.openingId !== undefined) return true;
                if (store.state.current.chatId === null || store.state.current.chatId === undefined) return false;
                if (store.state.current.loading || persistBindings.loading.value) return true;
                return (persistBindings.messages.value || []).some((m) => m && m.saved);
            });

            const persistenceStatus = computed(() => chatPersistenceStatus({
                enabled: chatHistoryEnabled.value,
                adminEnabled: chatConfig.adminEnabled,
                userEnabled: chatConfig.userEnabled,
                days: chatConfig.days,
                streaming: !!persistedLoading.value,
                hasSavedChat: isSavedChatOpen.value,
                hasDraftText: !!((persistBindings.input.value || '').trim()),
            }));
            const footerStatusText = computed(() => {
                const status = persistenceStatus.value;
                const key = status.indicatorKey || status.primaryKey;
                return key ? translate(key) : '';
            });
            const footerRetentionText = computed(() => {
                const status = persistenceStatus.value;
                return status.retentionKey ? translate(status.retentionKey, status.retentionParams) : '';
            });

            const bannerMessage = computed(() => {
                const code = bannerCode.value;
                if (!code) return '';
                if (code === 'network_error') {
                    const key = !isOnline.value
                        ? 'chatHistory.status.offline' : 'chatHistory.status.networkError';
                    return localized(key) || chatErrorText('network_error', translate);
                }
                return localized(`chatHistory.errors.${code}`) || chatErrorText(code, translate);
            });
            const bannerRetryAvailable = computed(() => {
                const code = bannerCode.value;
                if (!code) return false;
                if (code === 'network_error') return true;
                return (activeMessages.value || []).some((m) => m && m.role === 'user' && m.notSent);
            });
            const bannerNewChatAvailable = computed(() => {
                const code = bannerCode.value;
                return code === 'chat_limit_reached' || code === 'chat_context_stale';
            });

            const askListState = computed(() => store.state.listByScope.get(ASK_SCOPE) || {
                items: [], total: 0, hasMore: false, loading: false, error: null,
                errorCode: null, query: '', loaded: false,
            });
            const railChats = computed(() => askListState.value.items || []);
            const railLoading = computed(() => !!askListState.value.loading);
            const railError = computed(() => askListState.value.error || null);
            const chatListHasMore = computed(() => !!askListState.value.hasMore);
            const chatListSearching = computed(() => railLoading.value
                && !!chatSearchQuery.value.trim());
            const chatListView = computed(() => chatListViewState({
                loading: railLoading.value,
                error: railError.value,
                items: railChats.value,
                query: chatSearchQuery.value,
            }));
            const chatGroups = computed(() => groupChats(railChats.value, { now: Date.now() }));

            // An answer streams while the request runs and it is the
            // last message; its Copy and Download appear after that.
            // Short readout of the active filters for the conversation
            // header ("2 tags · Date Range"), and the scope chip: that, or
            // "All recordings".
            const inquireFilterSummary = computed(() => searchIn.summary);
            const inquireScopeLabel = computed(() => searchIn.label);
            const filteredTags = computed(() => searchIn.filteredTags);
            const filteredFolders = computed(() => searchIn.filteredFolders);
            const filteredSpeakers = computed(() => searchIn.filteredSpeakers);

            // --- Functions ---
            const setGlobalError = (message, duration = 7000) => {
                globalError.value = message;
                if (duration > 0) {
                    setTimeout(() => { if (globalError.value === message) globalError.value = null; }, duration);
                }
            };

            const loadTokenBudget = async () => {
                try {
                    const response = await fetch('/api/user/token-budget');
                    if (response.ok) {
                        tokenBudget.value = await response.json();
                    }
                } catch (error) {
                    console.error('Error loading token budget:', error);
                }
            };

            const loadAvailableFilters = () => searchIn.load();

            const resetMemory = () => {
                memoryState.memory = '';
                memoryState.fromIndex = 0;
                memoryState.dividerIndex = -1;
                memoryState.showMemory = false;
                memoryState.pinned = false;
                contextUsage.value = 0;
            };

            let liveTimer = null;
            const announceLive = (message) => {
                if (!message) return;
                liveMessage.value = message;
                if (liveTimer) clearTimeout(liveTimer);
                liveTimer = setTimeout(() => { liveMessage.value = ''; liveTimer = null; }, 4000);
            };

            // --- Shared chat callbacks ---
            let sentFromIndex = 0;
            const handleAssistantEvent = (data) => {
                if (data.context_usage !== undefined) {
                    contextUsage.value = data.context_usage;
                    return true;
                }
                if (data.context_compacted) {
                    const list = activeMessages.value || [];
                    const next = memoryStateAfterCompaction(memoryState, list.length, sentFromIndex, data);
                    Object.assign(memoryState, next);
                    return true;
                }
                if (data.conversation_memory) {
                    memoryState.memory = data.conversation_memory;
                    return true;
                }
                return false;
            };

            // Polling for a saved chat that is streaming (opened from another tab).
            let pollTimer = null;
            let pollGeneration = 0;
            let pollActive = false;
            let pollChatId = null;
            let pollStartedAt = 0;
            const clearPollTimer = () => {
                if (pollTimer) {
                    clearTimeout(pollTimer);
                    pollTimer = null;
                }
            };
            const stopPolling = () => {
                pollGeneration += 1;
                pollActive = false;
                pollChatId = null;
                remoteStreaming.value = false;
                clearPollTimer();
            };

            const removeChatLocally = (chatId) => {
                const listState = store.state.listByScope.get(ASK_SCOPE);
                if (!listState) return;
                const items = listState.items || [];
                const at = items.findIndex((chat) => chat && String(chat.id) === String(chatId));
                if (at >= 0) {
                    items.splice(at, 1);
                    listState.total = Math.max(0, (Number(listState.total) || 0) - 1);
                }
            };

            const syncListChat = (chat, { add = false } = {}) => {
                if (!chat || chat.id === undefined || chat.id === null) return;
                const listState = store.state.listByScope.get(ASK_SCOPE);
                if (!listState) return;
                const items = listState.items || [];
                const keys = ['id', 'kind', 'recording_id', 'title', 'title_source', 'pinned',
                    'message_count', 'has_active_stream', 'stale_at', 'stale_reason',
                    'created_at', 'updated_at', 'last_activity_at', 'filters'];
                const at = items.findIndex((item) => item && String(item.id) === String(chat.id));
                if (at >= 0) {
                    const patch = {};
                    for (const key of keys) {
                        if (chat[key] !== undefined) patch[key] = chat[key];
                    }
                    items.splice(at, 1, Object.assign({}, items[at], patch));
                    listState.items = sortChats(items);
                } else if (add && (Number(chat.message_count) || 0) > 0) {
                    listState.items = sortChats(items.concat([Object.assign({ kind: 'ask' }, chat)]));
                    listState.total = Math.max(Number(listState.total) || 0, listState.items.length);
                }
            };

            // --- Legacy chat (persistence off, or after runtime fallback) ---
            const legacyAssistant = useAssistantChat({
                messages: inquireChatMessages, input: inquireChatInput, loading: isInquireChatLoading,
                t: translate,
                toast: showToast,
                historyFrom: () => memoryState.fromIndex,
                request: ({ message, history, signal }) => {
                    sentFromIndex = memoryState.fromIndex;
                    return fetch('/api/inquire/chat', {
                        method: 'POST',
                        headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrfToken.value },
                        signal,
                        body: JSON.stringify(Object.assign({
                            message,
                            message_history: history,
                            conversation_memory: memoryState.memory || undefined,
                            context_chunks: 8
                        }, searchIn.fields()))
                    });
                },
                onEvent: handleAssistantEvent,
                onDone: () => loadTokenBudget(),
            });

            // --- Saved-chat mode of the same shared chat ---
            const persistedAssistant = useAssistantChat({
                messages: persistBindings.messages,
                input: persistBindings.input,
                loading: persistedLoading,
                historyLoading: persistedHistoryLoading,
                t: translate,
                toast: showToast,
                isDisabled: () => !chatHistoryEnabled.value || savedChat.loading
                    || !!openChatError.value,
                onEvent: handleAssistantEvent,
                onDone: () => {
                    persistBindings.onDone();
                    if (chatHistoryEnabled.value && store.state.current.chatId !== null
                            && store.state.current.chatId !== undefined) {
                        const chat = Object.assign({}, store.state.current.chat, {
                            id: store.state.current.chatId,
                            message_count: Math.max(
                                Number(store.state.current.chat && store.state.current.chat.message_count) || 0,
                                (store.state.current.messages || []).length),
                            has_active_stream: false,
                        });
                        syncListChat(chat, { add: true });
                    }
                    loadTokenBudget();
                },
                persist: Object.assign({}, basePersist, {
                    ensureChat: async () => {
                        const fields = searchIn.fields();
                        store.setDraftFilters(ASK_SCOPE, fields);
                        const chat = await store.ensureChatForDraft(ASK_SCOPE, { filters: fields });
                        if (!chat || chat.id === undefined || chat.id === null) {
                            const code = store.state.errorCode || 'chat_not_found';
                            throw new ChatStoreError(code, chatHistoryErrorStatus(code));
                        }
                        return chat.id;
                    },
                    request: async (params) => {
                        sentFromIndex = memoryState.fromIndex;
                        const fields = searchIn.fields();
                        store.setDraftFilters(ASK_SCOPE, fields);
                        return basePersist.request(params);
                    },
                    onTurn: (meta) => {
                        basePersist.onTurn(meta);
                        if (!meta || typeof meta !== 'object') return;
                        if (meta.type === 'chat' || meta.type === 'replayed') {
                            if (meta.chat) syncListChat(meta.chat, { add: false });
                        }
                        if (meta.type === 'saved') {
                            stopPolling();
                            if (store.state.current.chat) syncListChat(store.state.current.chat, { add: true });
                            announceLive(translate('chatHistory.status.saved'));
                        }
                        if (meta.type === 'replayed') {
                            store.setDraftFilters(ASK_SCOPE, searchIn.fields());
                            const id = (meta.chat && meta.chat.id !== undefined && meta.chat.id !== null)
                                ? meta.chat.id : meta.chatId;
                            if (id !== undefined && id !== null
                                    && hasActiveStream(meta.chat || {}, persistBindings.messages.value)) {
                                startPolling(id);
                            }
                        }
                        if (meta.type === 'error') {
                            if (chatHistoryEnabled.value && !bannerCode.value) {
                                bannerCode.value = normalizeErrorCode(meta.code || 'chat_error');
                            }
                        }
                    },
                    onError: (info) => {
                        basePersist.onError(info);
                        const code = normalizeErrorCode(info && info.code ? info.code : 'chat_error');
                        if (DISABLED_CHAT_CODES.has(code)) {
                            disablePersistenceRuntime();
                            return;
                        }
                        bannerCode.value = code;
                    },
                }),
            });

            const activeAssistant = () => (chatHistoryEnabled.value ? persistedAssistant : legacyAssistant);

            // A plain facade selects the active mode while keeping the template's
            // `assistant.*` properties reactive and forwarding refs to both modes.
            const assistant = {
                get messages() { return activeAssistant().messages; },
                set messages(value) { activeAssistant().messages = value; },
                get input() { return activeAssistant().input; },
                set input(value) { activeAssistant().input = value; },
                get loading() { return activeAssistant().loading; },
                set loading(value) { activeAssistant().loading = value; },
                get following() { return activeAssistant().following; },
                set following(value) { activeAssistant().following = value; },
                get status() { return activeAssistant().status; },
                set status(value) { activeAssistant().status = value; },
                get runningLabel() { return activeAssistant().runningLabel; },
                get waiting() { return activeAssistant().waiting; },
                get historyLoading() { return activeAssistant().historyLoading; },
                get disabled() { return activeAssistant().disabled; },
                setScroller: (el) => {
                    legacyAssistant.setScroller(el);
                    persistedAssistant.setScroller(el);
                },
                setInput: (el) => {
                    legacyAssistant.setInput(el);
                    persistedAssistant.setInput(el);
                },
                send: () => {
                    if (chatHistoryEnabled.value) {
                        if (!(persistBindings.input.value || '').trim()) return undefined;
                        if (savedChat.loading || openChatError.value) return undefined;
                        store.setDraftFilters(ASK_SCOPE, searchIn.fields());
                        bannerCode.value = null;
                        announceLive(translate('chatHistory.status.saving'));
                    } else {
                        if (!(inquireChatInput.value || '').trim()) return undefined;
                    }
                    return activeAssistant().send();
                },
                stop: () => activeAssistant().stop(),
                retry: (message) => {
                    if (chatHistoryEnabled.value) {
                        if (savedChat.loading || openChatError.value) return undefined;
                        const text = (message && typeof message.content === 'string')
                            ? message.content : (persistBindings.input.value || '');
                        if (!text.trim()) return undefined;
                        store.setDraftFilters(ASK_SCOPE, searchIn.fields());
                        bannerCode.value = null;
                        announceLive(translate('chatHistory.status.saving'));
                    }
                    return activeAssistant().retry(message);
                },
                onKeydown: (event) => activeAssistant().onKeydown(event),
                onScroll: () => activeAssistant().onScroll(),
                jumpToLatest: () => activeAssistant().jumpToLatest(),
                onTimelineClick: (event) => activeAssistant().onTimelineClick(event),
                showActions: (message, index) => activeAssistant().showActions(message, index),
                stepsOpen: (message) => activeAssistant().stepsOpen(message),
                copy: (message, event) => activeAssistant().copy(message, event),
                render: (...args) => activeAssistant().render(...args),
                turnStatus: (message) => activeAssistant().turnStatus(message),
                notSentText: () => activeAssistant().notSentText(),
                retryLabel: () => activeAssistant().retryLabel(),
                continueHint: (message) => activeAssistant().continueHint(message),
                focusInput: () => activeAssistant().focusInput(),
                scrollToBottom: () => activeAssistant().scrollToBottom(),
                messageText: (message) => activeAssistant().messageText(message),
            };

            // --- Saved-chat state reset and runtime fallback ---
            const resetStoreCurrent = () => {
                const cur = store.state.current;
                cur.chatId = null;
                cur.chat = null;
                if (Array.isArray(cur.messages)) cur.messages.splice(0, cur.messages.length);
                else cur.messages = [];
                cur.loading = false;
                cur.error = null;
                cur.errorCode = null;
                cur.stale = false;
                cur.streamingSeq = null;
                cur.pollTimer = null;
                cur.scope = ASK_SCOPE;
                cur.hasMoreOlder = false;
            };

            const cancelChatRename = () => {
                renameMode.value = null;
                renamingChatId.value = null;
                chatRenameValue.value = '';
                renameError.value = '';
            };

            const closeMenus = () => {
                headerMenuOpen.value = false;
            };

            const disablePersistenceRuntime = () => {
                if (!chatHistoryEnabled.value) return;
                const persistedMessages = (persistBindings.messages.value || []).slice();
                const inputText = persistBindings.input.value || '';
                stopPolling();
                if (persistBindings.loading.value) persistBindings.loading.value = false;
                // Keep everything that was actually sent or answered; a refused
                // question stays in the composer.
                inquireChatMessages.value = persistedMessages
                    .filter((message) => message && !message.notSent)
                    .map((message) => Object.assign({}, message));
                inquireChatInput.value = inputText;
                isInquireChatLoading.value = false;
                chatHistoryEnabled.value = false;
                railOpen.value = false;
                headerMenuOpen.value = false;
                cancelChatRename();
                bannerCode.value = null;
                openChatError.value = null;
                savedChat.loading = false;
                savedChat.openingId = null;
                openToken += 1;
                clearPollTimer();
                store.discardDraft(ASK_SCOPE);
                resetStoreCurrent();
                closeRail({ returnFocus: false });
                showToast(translate('chatHistory.status.historyOff'), 'fa-clock-rotate-left', undefined, 'warning');
            };

            let openToken = 0;
            let restoringFilters = false;
            let lastFiltersSignature = JSON.stringify(searchIn.fields());

            const confirmDiscardDraft = async () => {
                const text = chatHistoryEnabled.value
                    ? (persistBindings.input.value || '') : (inquireChatInput.value || '');
                if (!text.trim()) return true;
                try {
                    return await confirmDialog({
                        title: translate('chatHistory.discardDraftTitle'),
                        message: translate('chatHistory.discardDraftMessage'),
                        confirmLabel: translate('chatHistory.discardDraftConfirm'),
                        cancelLabel: translate('chatHistory.cancel'),
                        danger: true,
                    });
                } catch (_) { return false; }
            };

            const resetPersistedToDraft = async ({ preserveText = false, toastMessage = false } = {}) => {
                const text = preserveText ? (persistBindings.input.value || '') : '';
                const token = ++openToken;
                stopPolling();
                if (persistBindings.loading.value) {
                    try { await persistedAssistant.stop(); } catch (_) { /* gone */ }
                }
                if (token !== openToken) return;
                savedChat.loading = false;
                savedChat.openingId = null;
                openChatError.value = null;
                bannerCode.value = null;
                cancelChatRename();
                closeMenus();
                store.discardDraft(ASK_SCOPE);
                resetStoreCurrent();
                resetMemory();
                store.setDraftFilters(ASK_SCOPE, searchIn.fields());
                if (preserveText && text) store.setDraftText(ASK_SCOPE, text);
                if (toastMessage) {
                    showToast(translate('chatHistory.filtersChangedNewChat'), 'fa-comment-dots', undefined, 'info');
                }
            };

            const openSavedChat = async (chatOrId, options = {}) => {
                if (!chatHistoryEnabled.value) return false;
                const rawId = chatOrId && typeof chatOrId === 'object' ? chatOrId.id : chatOrId;
                if (rawId === undefined || rawId === null || rawId === '') return false;
                if (savedChat.loading) return false;
                const sameOpen = store.state.current.chatId !== null
                    && store.state.current.chatId !== undefined
                    && String(store.state.current.chatId) === String(rawId)
                    && !openChatError.value && isSavedChatOpen.value;
                if (sameOpen && !options.force) {
                    if (isNarrow.value) closeRail();
                    return true;
                }
                if (!options.skipDraftConfirm) {
                    const ok = await confirmDiscardDraft();
                    if (!ok) return false;
                }

                const token = ++openToken;
                stopPolling();
                savedChat.loading = true;
                savedChat.openingId = rawId;
                openChatError.value = null;
                bannerCode.value = null;
                cancelChatRename();
                closeMenus();
                if (persistBindings.loading.value) {
                    try { await persistedAssistant.stop(); } catch (_) { /* gone */ }
                }
                if (token !== openToken) return false;
                const preserveText = options.preserveText !== undefined
                    ? (options.preserveText || '') : '';
                store.discardDraft(ASK_SCOPE);
                resetStoreCurrent();
                resetMemory();
                if (preserveText) store.setDraftText(ASK_SCOPE, preserveText);

                const result = await store.get(rawId, { limit: 200 });
                if (token !== openToken) {
                    if (store.state.current.chatId !== null
                            && store.state.current.chatId !== undefined
                            && String(store.state.current.chatId) === String(rawId)) {
                        resetStoreCurrent();
                        resetMemory();
                    }
                    return false;
                }
                if (!result) {
                    const code = store.state.errorCode || store.state.current.errorCode || 'chat_error';
                    if (DISABLED_CHAT_CODES.has(code)) {
                        disablePersistenceRuntime();
                        return true;
                    }
                    if (code === 'chat_not_found') {
                        savedChat.loading = false;
                        savedChat.openingId = null;
                        removeChatLocally(rawId);
                        showToast(translate('chatHistory.chatDeleted'), 'fa-trash', undefined, 'info');
                        announceLive(translate('chatHistory.chatDeleted'));
                        const latest = latestChatByActivity(railChats.value);
                        if (latest && chatHistoryEnabled.value) {
                            return await openSavedChat(latest.id, { skipDraftConfirm: true });
                        }
                        await resetPersistedToDraft({ preserveText: false, toastMessage: false });
                        return true;
                    }
                    savedChat.loading = false;
                    openChatError.value = translate('chatHistory.openError');
                    return true;
                }

                const chat = result.chat && typeof result.chat === 'object' ? result.chat : {};
                const hydrated = hydrateAskChat(chat, result.rawMessages || [], {
                    t: translate,
                    previousMemory: { showMemory: memoryState.showMemory },
                });
                restoringFilters = true;
                searchIn.setFilters(chat.filters || {});
                lastFiltersSignature = JSON.stringify(searchIn.fields());
                restoringFilters = false;
                persistBindings.messages.value = hydrated.messages;
                Object.assign(memoryState, hydrated.memoryState);
                contextUsage.value = hydrated.contextUsage;
                savedChat.loading = false;
                savedChat.openingId = chat.id !== undefined && chat.id !== null ? chat.id : rawId;
                openChatError.value = null;
                bannerCode.value = null;
                store.setDraftFilters(ASK_SCOPE, searchIn.fields());
                syncListChat(chat, { add: false });
                if (hasActiveStream(chat, persistBindings.messages.value)) {
                    startPolling(savedChat.openingId);
                } else {
                    stopPolling();
                }
                return true;
            };

            const retryOpenChat = async () => {
                if (!chatHistoryEnabled.value || savedChat.openingId === null
                        || savedChat.openingId === undefined) return;
                await openSavedChat(savedChat.openingId, { skipDraftConfirm: true, force: true });
            };

            const latestRemainingChat = () => {
                if (!chatHistoryEnabled.value) return null;
                return latestChatByActivity(railChats.value);
            };

            const newChat = async () => {
                if (!chatHistoryEnabled.value) {
                    clearInquireConversation();
                    return;
                }
                const ok = await confirmDiscardDraft();
                if (!ok) return;
                await resetPersistedToDraft({ preserveText: false, toastMessage: false });
                if (isNarrow.value) closeRail();
            };

            const newChatFromRail = async () => {
                await newChat();
            };

            const selectSavedChat = async (chat) => {
                if (!chat || chat.id === undefined || chat.id === null) return;
                closeMenus();
                const ok = await openSavedChat(chat.id);
                if (ok && isNarrow.value) closeRail();
            };

            // --- Saved-chat list, rail and actions ---
            const loadList = async (options = {}) => {
                if (!chatHistoryEnabled.value) return;
                const q = options.q !== undefined ? options.q : chatSearchQuery.value;
                await store.list(ASK_SCOPE, { q });
                const state = store.state.listByScope.get(ASK_SCOPE);
                if (state && DISABLED_CHAT_CODES.has(state.errorCode)) disablePersistenceRuntime();
            };

            const retryChatList = () => loadList({ q: chatSearchQuery.value });

            const loadMoreChats = async () => {
                if (!chatHistoryEnabled.value || !chatListHasMore.value
                        || railLoading.value || chatListLoadingMore.value) return;
                chatListLoadingMore.value = true;
                try {
                    await store.loadMore(ASK_SCOPE, { q: chatSearchQuery.value });
                } finally {
                    chatListLoadingMore.value = false;
                }
                const state = store.state.listByScope.get(ASK_SCOPE);
                if (state && DISABLED_CHAT_CODES.has(state.errorCode)) disablePersistenceRuntime();
            };

            const chatSearchDebouncer = createDebouncer(() => {
                if (!chatHistoryEnabled.value) return;
                loadList({ q: chatSearchQuery.value });
            }, CHAT_SEARCH_DEBOUNCE_MS);

            const onChatSearchInput = (value) => {
                const text = typeof value === 'string' ? value : '';
                chatSearchQuery.value = text;
                chatSearchDebouncer.cancel();
                if (!text.trim()) {
                    loadList({ q: '' });
                    return;
                }
                chatSearchDebouncer.schedule();
            };
            const setChatSearchInput = (el) => { chatSearchEl.value = el; };

            const focusRailSearch = () => {
                nextTick(() => {
                    const el = chatSearchEl.value
                        || document.querySelector('#ask-history-rail [data-chat-search]');
                    if (el && typeof el.focus === 'function') el.focus();
                });
            };

            const returnFocusToChatsTrigger = () => {
                nextTick(() => {
                    const triggers = [...document.querySelectorAll('[data-ask-chats-trigger]')];
                    if (!triggers.length) return;
                    const visible = triggers.find((el) => el.offsetParent !== null
                        || (el.getClientRects && el.getClientRects().length > 0));
                    const target = visible || triggers[0];
                    if (target && typeof target.focus === 'function') target.focus();
                });
            };

            const closeRail = (options = {}) => {
                const wasOpen = railOpen.value;
                railOpen.value = false;
                if (chatHistoryEnabled.value) store.setRailOpen(false);
                closeMenus();
                if (wasOpen && options.returnFocus !== false) returnFocusToChatsTrigger();
            };

            const openRail = () => {
                if (!chatHistoryEnabled.value) return;
                if (isNarrow.value) isMobileSidebarOpen.value = false;
                railOpen.value = true;
                store.setRailOpen(true);
                const state = askListState.value;
                if (!state.loaded || state.error) loadList({ q: chatSearchQuery.value });
                focusRailSearch();
            };

            const toggleRail = () => {
                if (railOpen.value) closeRail();
                else openRail();
            };

            const toggleFiltersSidebar = () => {
                const open = !isMobileSidebarOpen.value;
                if (open && railOpen.value) closeRail({ returnFocus: false });
                isMobileSidebarOpen.value = open;
            };

            const onRailKeydown = (event) => {
                if (event.key === 'Escape') {
                    event.preventDefault();
                    event.stopPropagation();
                    closeRail();
                    return;
                }
                if (!isNarrow.value || event.key !== 'Tab') return;
                const rail = document.getElementById('ask-history-rail');
                if (!rail) return;
                const focusables = [...rail.querySelectorAll(
                    'button:not([disabled]), input:not([disabled]), select:not([disabled]), textarea:not([disabled]), a[href], [tabindex]:not([tabindex="-1"])')]
                    .filter((el) => el.offsetParent !== null || (el.getClientRects && el.getClientRects().length > 0));
                if (!focusables.length) return;
                const first = focusables[0];
                const last = focusables[focusables.length - 1];
                if (event.shiftKey && document.activeElement === first) {
                    event.preventDefault();
                    last.focus();
                } else if (!event.shiftKey && document.activeElement === last) {
                    event.preventDefault();
                    first.focus();
                }
            };

            const openHeaderMenu = () => {
                headerMenuOpen.value = !headerMenuOpen.value;
            };

            const chatRowTitle = (chat) => chatTitle(chat, translate);
            const chatRowCount = (chat) => messageCountText(chat, translate, tc);
            const chatRowTime = (chat) => chatActivityTime(chat, {
                now: Date.now(),
                locale: window.i18n && window.i18n.getIntlLocale
                    ? window.i18n.getIntlLocale() : undefined,
            });
            const isChatAnswering = (chat) => {
                if (!chat) return false;
                if (chat.has_active_stream) return true;
                return currentChatId.value !== null
                    && String(chat.id) === String(currentChatId.value)
                    && !!persistedLoading.value;
            };

            const startHeaderRename = () => {
                if (!chatHistoryEnabled.value || currentChatId.value === null) return;
                const chat = store.state.current.chat || {};
                renameMode.value = 'header';
                renamingChatId.value = currentChatId.value;
                chatRenameValue.value = typeof chat.title === 'string' ? chat.title : '';
                renameError.value = '';
                closeMenus();
                nextTick(() => {
                    const el = document.querySelector('[data-chat-rename-input]');
                    if (el && typeof el.focus === 'function') { el.focus(); el.select && el.select(); }
                });
            };

            const beginChatRename = (chat) => {
                if (!chatHistoryEnabled.value || !chat || chat.id === undefined || chat.id === null) return;
                closeMenus();
                renameMode.value = 'row';
                renamingChatId.value = chat.id;
                chatRenameValue.value = typeof chat.title === 'string' ? chat.title : '';
                renameError.value = '';
                nextTick(() => {
                    const el = document.querySelector('[data-chat-rename-input]');
                    if (el && typeof el.focus === 'function') { el.focus(); el.select && el.select(); }
                });
            };

            const promptChatRename = async (chat) => {
                if (!chatHistoryEnabled.value || !chat || chat.id === undefined || chat.id === null) return;
                closeMenus();
                const value = await promptDialog({
                    title: translate('chatHistory.actions.renameTitle'),
                    value: typeof chat.title === 'string' ? chat.title : '',
                    placeholder: translate('chatHistory.actions.renamePlaceholder'),
                    confirmLabel: translate('chatHistory.save'),
                    cancelLabel: translate('chatHistory.cancel'),
                });
                if (value === null || value === undefined) return;
                const checked = normalizeChatTitle(value);
                if (!checked.ok) {
                    const key = chatTitleErrorKey(checked.code);
                    showToast(localized(key) || translate(key), 'fa-exclamation-circle', undefined, 'error');
                    return;
                }
                const currentTitle = typeof chat.title === 'string' ? chat.title.trim() : '';
                if (currentTitle === checked.title) return;
                const updated = await store.rename(chat.id, checked.title);
                if (!updated) {
                    const code = store.state.errorCode || 'chat_error';
                    if (DISABLED_CHAT_CODES.has(code)) {
                        disablePersistenceRuntime();
                        return;
                    }
                    showToast(translate('chatHistory.actions.renameFailed'), 'fa-exclamation-circle', undefined, 'error');
                    return;
                }
                syncListChat(updated, { add: false });
            };

            const commitChatRename = async () => {
                if (renamingChatId.value === null || renamingChatId.value === undefined) return;
                const checked = normalizeChatTitle(chatRenameValue.value);
                if (!checked.ok) {
                    const key = chatTitleErrorKey(checked.code);
                    renameError.value = localized(key) || translate(key);
                    return;
                }
                const id = renamingChatId.value;
                const chat = railChats.value.find((item) => item && String(item.id) === String(id))
                    || (store.state.current.chatId !== null
                        && String(store.state.current.chatId) === String(id)
                        ? store.state.current.chat : null);
                const currentTitle = chat && typeof chat.title === 'string' ? chat.title.trim() : '';
                if (currentTitle === checked.title) {
                    cancelChatRename();
                    return;
                }
                const updated = await store.rename(id, checked.title);
                if (!updated) {
                    const code = store.state.errorCode || 'chat_error';
                    if (DISABLED_CHAT_CODES.has(code)) {
                        disablePersistenceRuntime();
                        return;
                    }
                    renameError.value = translate('chatHistory.actions.renameFailed');
                    return;
                }
                cancelChatRename();
                syncListChat(updated, { add: false });
            };

            const togglePin = async (chatId, pinned) => {
                if (!chatHistoryEnabled.value || chatId === null || chatId === undefined) return;
                closeMenus();
                const listState = store.state.listByScope.get(ASK_SCOPE);
                const items = listState ? listState.items || [] : [];
                const item = items.find((chat) => chat && String(chat.id) === String(chatId));
                const itemPrev = item ? !!item.pinned : null;
                const currentIsTarget = store.state.current.chatId !== null
                    && String(store.state.current.chatId) === String(chatId);
                const currentPrev = currentIsTarget && store.state.current.chat
                    ? !!store.state.current.chat.pinned : null;
                if (item) item.pinned = !!pinned;
                if (currentIsTarget && store.state.current.chat) {
                    store.state.current.chat = Object.assign({}, store.state.current.chat, { pinned: !!pinned });
                }
                const updated = await store.pin(chatId, pinned);
                if (!updated) {
                    const code = store.state.errorCode || 'chat_error';
                    if (DISABLED_CHAT_CODES.has(code)) {
                        disablePersistenceRuntime();
                        return;
                    }
                    const nowItem = items.find((chat) => chat && String(chat.id) === String(chatId));
                    if (nowItem && itemPrev !== null) nowItem.pinned = itemPrev;
                    if (currentIsTarget && currentPrev !== null && store.state.current.chat) {
                        store.state.current.chat = Object.assign({}, store.state.current.chat, { pinned: currentPrev });
                    }
                    showToast(translate('chatHistory.actions.pinFailed'), 'fa-exclamation-circle', undefined, 'error');
                    return;
                }
                syncListChat(updated, { add: false });
            };

            const toggleChatPin = (chat) => {
                if (!chat || chat.id === undefined || chat.id === null) return undefined;
                return togglePin(chat.id, !chat.pinned);
            };

            const toggleCurrentPin = () => {
                if (!currentChatId.value) return;
                togglePin(currentChatId.value, !currentChatPinned.value);
            };

            const confirmDeleteChat = async (chat) => {
                if (!chatHistoryEnabled.value || !chat || chat.id === undefined || chat.id === null) return;
                closeMenus();
                let confirmed = false;
                try {
                    confirmed = await confirmDialog({
                        title: translate('chatHistory.actions.deleteConfirmTitle'),
                        message: translate('chatHistory.actions.deleteConfirmMessage'),
                        confirmLabel: translate('chatHistory.actions.deleteConfirm'),
                        cancelLabel: translate('chatHistory.cancel'),
                        danger: true,
                    });
                } catch (_) { confirmed = false; }
                if (!confirmed) return;
                const id = chat.id;
                const isCurrent = store.state.current.chatId !== null
                    && store.state.current.chatId !== undefined
                    && String(store.state.current.chatId) === String(id);
                const typed = isCurrent ? (persistBindings.input.value || '') : '';
                stopPolling();
                if (isCurrent && persistBindings.loading.value) {
                    try { await persistedAssistant.stop(); } catch (_) { /* gone */ }
                }
                const removed = await store.remove(id);
                if (!removed) {
                    const code = store.state.errorCode || 'chat_error';
                    if (DISABLED_CHAT_CODES.has(code)) {
                        disablePersistenceRuntime();
                        return;
                    }
                    showToast(translate('chatHistory.actions.deleteFailed'), 'fa-exclamation-circle', undefined, 'error');
                    return;
                }
                if (renamingChatId.value !== null && String(renamingChatId.value) === String(id)) cancelChatRename();
                announceLive(translate('chatHistory.chatDeleted'));
                if (isCurrent || (savedChat.openingId !== null && savedChat.openingId !== undefined
                        && String(savedChat.openingId) === String(id))) {
                    if (typed.trim()) {
                        await resetPersistedToDraft({ preserveText: true, toastMessage: false });
                    } else {
                        const latest = latestRemainingChat();
                        if (latest && chatHistoryEnabled.value) {
                            await openSavedChat(latest.id, { skipDraftConfirm: true });
                        } else {
                            await resetPersistedToDraft({ preserveText: false, toastMessage: false });
                        }
                    }
                }
            };

            const dismissBanner = () => { bannerCode.value = null; };
            const deleteCurrentChat = () => {
                if (currentChatId.value === null) return undefined;
                const chat = store.state.current.chat || {
                    id: currentChatId.value,
                    title: currentChatTitle.value,
                    pinned: currentChatPinned.value,
                };
                return confirmDeleteChat(Object.assign({}, chat, { id: currentChatId.value }));
            };
            const retryBanner = async () => {
                if (!bannerCode.value) return;
                const notSent = [...(activeMessages.value || [])].reverse()
                    .find((m) => m && m.role === 'user' && m.notSent);
                if (notSent) {
                    assistant.retry(notSent);
                    return;
                }
                if (bannerCode.value === 'network_error' && chatHistoryEnabled.value) {
                    if (currentChatId.value !== null) {
                        await openSavedChat(currentChatId.value, {
                            skipDraftConfirm: true,
                            force: true,
                            preserveText: persistBindings.input.value || '',
                        });
                    } else if ((persistBindings.input.value || '').trim()) {
                        assistant.send();
                    }
                }
            };

            const schedulePoll = (generation, delayMs) => {
                if (!pollActive || generation !== pollGeneration) return;
                clearPollTimer();
                pollTimer = setTimeout(() => {
                    pollTimer = null;
                    runPoll(generation);
                }, Math.max(0, delayMs));
            };

            const runPoll = async (generation) => {
                if (!pollActive || generation !== pollGeneration || !chatHistoryEnabled.value) return;
                if (typeof document !== 'undefined' && document.hidden) return;
                const chatId = pollChatId;
                if (chatId === null || chatId === undefined) return;
                const afterSeq = pollAfterSeq(store.state.current.messages);
                const result = await store.get(chatId, { afterSeq, limit: 200 });
                if (!pollActive || generation !== pollGeneration || !chatHistoryEnabled.value) return;
                const currentStillSame = store.state.current.chatId !== null
                    && store.state.current.chatId !== undefined
                    && String(store.state.current.chatId) === String(chatId);
                if (!result) {
                    const code = store.state.errorCode || store.state.current.errorCode || 'network_error';
                    if (DISABLED_CHAT_CODES.has(code)) {
                        disablePersistenceRuntime();
                        return;
                    }
                    if (code === 'chat_not_found') {
                        handleGoneChat(chatId);
                        return;
                    }
                    bannerCode.value = code;
                    const elapsed = Date.now() - pollStartedAt;
                    schedulePoll(generation, elapsed >= POLL_BACKOFF_AFTER_MS
                        ? POLL_BACKOFF_MS : POLL_BACKOFF_MS);
                    return;
                }
                const chat = result.chat && typeof result.chat === 'object' ? result.chat : {};
                if (chat.memory !== undefined || chat.memory_start_seq !== undefined) {
                    const ms = memoryStateFromChat(chat, store.state.current.messages, memoryState);
                    Object.assign(memoryState, ms);
                }
                if (chat.context_usage !== undefined && chat.context_usage !== null) {
                    const usage = Number(chat.context_usage);
                    if (Number.isFinite(usage)) contextUsage.value = Math.max(0, Math.min(100, usage));
                }
                if (bannerCode.value === 'network_error') bannerCode.value = null;
                syncListChat(chat, { add: false });
                if (!currentStillSame) {
                    stopPolling();
                    return;
                }
                const active = hasActiveStream(chat, store.state.current.messages);
                if (active) {
                    const elapsed = Date.now() - pollStartedAt;
                    schedulePoll(generation, elapsed >= POLL_BACKOFF_AFTER_MS
                        ? POLL_BACKOFF_MS : POLL_INTERVAL_MS);
                } else {
                    stopPolling();
                    const latest = [...(store.state.current.messages || [])].reverse()
                        .find((m) => m && m.role === 'assistant');
                    if (latest && latest.status === 'failed' && latest.errorCode && !bannerCode.value) {
                        bannerCode.value = latest.errorCode;
                    }
                    loadTokenBudget();
                }
            };

            const startPolling = (chatId) => {
                if (!chatHistoryEnabled.value || chatId === null || chatId === undefined) return;
                if (pollActive && pollChatId !== null && String(pollChatId) === String(chatId)) {
                    remoteStreaming.value = true;
                    return;
                }
                stopPolling();
                pollActive = true;
                pollChatId = chatId;
                pollStartedAt = Date.now();
                remoteStreaming.value = true;
                const generation = ++pollGeneration;
                schedulePoll(generation, POLL_INTERVAL_MS);
            };

            const handleGoneChat = async (chatId) => {
                stopPolling();
                const typed = (persistBindings.input.value || '');
                removeChatLocally(chatId);
                showToast(translate('chatHistory.chatDeleted'), 'fa-trash', undefined, 'info');
                announceLive(translate('chatHistory.chatDeleted'));
                if (typed.trim()) {
                    await resetPersistedToDraft({ preserveText: true, toastMessage: false });
                    return;
                }
                const latest = latestRemainingChat();
                if (latest && chatHistoryEnabled.value) {
                    await openSavedChat(latest.id, { skipDraftConfirm: true });
                } else {
                    await resetPersistedToDraft({ preserveText: false, toastMessage: false });
                }
            };

            const onVisibilityChange = () => {
                if (typeof document !== 'undefined' && !document.hidden
                        && pollActive && !pollTimer && chatHistoryEnabled.value) {
                    schedulePoll(pollGeneration, 0);
                }
            };

            // Filter changes while a saved chat is open start a fresh draft with
            // the new filters; in an empty draft they only update the draft.
            const applyPersistedFilterReset = (wasSaved) => {
                if (wasSaved || openChatError.value) {
                    resetPersistedToDraft({ preserveText: true, toastMessage: !!wasSaved });
                } else if (store.state.current.chatId !== null
                        && store.state.current.chatId !== undefined) {
                    resetPersistedToDraft({ preserveText: true, toastMessage: false });
                } else {
                    store.setDraftFilters(ASK_SCOPE, searchIn.fields());
                }
            };

            Vue.watch(() => JSON.stringify(searchIn.fields()), () => {
                const signature = JSON.stringify(searchIn.fields());
                if (signature === lastFiltersSignature) return;
                if (restoringFilters) {
                    lastFiltersSignature = signature;
                    return;
                }
                if (!chatHistoryEnabled.value) {
                    lastFiltersSignature = signature;
                    return;
                }
                lastFiltersSignature = signature;
                applyPersistedFilterReset(isSavedChatOpen.value);
            }, { flush: 'sync' });

            // Keyboard shortcuts (docs/user-guide/keyboard-shortcuts.md)
            const { openHelp: openShortcutsHelp } = installPageShortcuts({
                t: translate,
                extra: [{ keys: ['/'], scope: 'global', group: 'assistant', label: 'shortcuts.focusQuestion',
                    params: { name: assistantName }, run: () => assistant.focusInput() }],
            });

            // An answer streams while the request runs and it is the
            // last message; its Copy and Download appear after that.
            const showAnswerActions = (message, index) => assistant.showActions(message, index);
            const stopInquireChat = () => assistant.stop();
            const copyInquireAnswer = (message, event) => assistant.copy(message, event);

            // Filter names for the downloaded file; ids no longer in availableFilters are skipped
            const inquireDownloadFilters = () => {
                const namesFor = (ids, options) => ids
                    .map(id => options.find(option => option.id === id))
                    .filter(Boolean)
                    .map(option => option.name);
                const groups = {
                    tags: namesFor(inquireFilters.selectedTags, availableFilters.tags),
                    folders: namesFor(inquireFilters.selectedFolders, availableFilters.folders),
                    speakers: [...inquireFilters.selectedSpeakers],
                    dates: [inquireFilters.dateFrom, inquireFilters.dateTo].filter(Boolean)
                };
                const filters = {};
                for (const [key, names] of Object.entries(groups)) {
                    if (names.length > 0) filters[key] = names;
                }
                return Object.keys(filters).length > 0 ? filters : undefined;
            };

            // The Sources list under an answer, as {title, url}
            // pairs in the numbered order the page shows.
            // Numbers continue through the chat, so each source carries its own.
            const downloadSources = (message) => {
                if (message.role !== 'assistant') return undefined;
                const rendered = Array.isArray(message.sources) && message.sources.length
                    ? message.sources
                    : (Array.isArray(message.persistedSources) ? message.persistedSources : []);
                const library = rendered.filter(s => s && s.kind === 'library');
                if (!library.length) return undefined;
                return library.map(s => ({
                    n: s.n,
                    title: s.title || ('#' + s.recording_id),
                    url: '/recordings/' + s.recording_id
                }));
            };

            const downloadTurn = (m) => ({ role: m.role, content: m.content, sources: downloadSources(m) });

            const downloadInquireConversation = () => postInquireDownload(
                activeMessages.value.filter(hasTurnContent).map(downloadTurn));

            // One answer and the question before it, as inquire-response.docx.
            const downloadInquireResponse = (index) => postInquireDownload(
                responseWithQuestion(activeMessages.value, index).map(downloadTurn), 'response');

            // scope 'response' marks a one-answer download; it only changes the filename.
            const postInquireDownload = async (messages, scope) => {
                if (messages.length === 0) return;

                const tFailed = translate('chat.downloadFailed');
                const failedMessage = tFailed !== 'chat.downloadFailed' ? tFailed : 'Couldn\'t download the chat';
                try {
                    const response = await fetch('/api/inquire/download', {
                        method: 'POST',
                        headers: {
                            'Content-Type': 'application/json',
                            'X-CSRFToken': csrfToken.value
                        },
                        body: JSON.stringify({ messages, filters: inquireDownloadFilters(), scope })
                    });

                    if (!response.ok) {
                        const error = await response.json().catch(() => ({}));
                        setGlobalError(error.error || failedMessage);
                        return;
                    }

                    const blob = await response.blob();
                    const url = window.URL.createObjectURL(blob);
                    const a = document.createElement('a');
                    a.style.display = 'none';
                    a.href = url;
                    a.download = scope === 'response' ? 'inquire-response.docx' : 'inquire.docx';
                    document.body.appendChild(a);
                    a.click();
                    window.URL.revokeObjectURL(a.href);
                    document.body.removeChild(a);
                } catch (error) {
                    console.error('Inquire download failed:', error);
                    setGlobalError(failedMessage);
                }
            };

            // Empty the conversation and the agent's memory; the
            // filters stay. An answer still streaming is stopped
            // first, so it cannot add to the emptied conversation.
            const clearInquireConversation = () => {
                stopInquireChat();
                inquireChatMessages.value = [];
                // New conversation: drop the agent's memory/compaction state.
                resetMemory();
                bannerCode.value = null;
                openChatError.value = null;
            };

            const clearInquireFilters = () => {
                if (!chatHistoryEnabled.value) {
                    searchIn.clear();
                    lastFiltersSignature = JSON.stringify(searchIn.fields());
                    clearInquireConversation();
                    return;
                }
                const wasSaved = isSavedChatOpen.value;
                restoringFilters = true;
                searchIn.setFilters({});
                lastFiltersSignature = JSON.stringify(searchIn.fields());
                restoringFilters = false;
                applyPersistedFilterReset(wasSaved);
            };

            const formatDate = (dateString) => {
                if (!dateString) return '';
                // meeting_date is naive UTC — parse via the shared instant
                // convention so the date renders in the viewer's timezone.
                const date = window.SpeakrInstant.parseServerInstant(dateString);
                return date.toLocaleDateString(window.i18n?.getIntlLocale?.());
            };

            // For INSTANT timestamps (e.g. share created_at): parse naive
            // UTC via the shared convention so it renders in local time.
            const formatInstant = (dateString) => {
                if (!dateString) return '';
                const date = window.SpeakrInstant.parseServerInstant(dateString);
                return date.toLocaleDateString(window.i18n?.getIntlLocale?.()) + ' ' + date.toLocaleTimeString(window.i18n?.getIntlLocale?.(), { hour: '2-digit', minute: '2-digit' });
            };

            // --- Theme Management (from main app.js) ---
            const applyThemeFromStorage = () => {
                const savedDarkMode = localStorage.getItem('darkMode');
                const prefersDark = window.matchMedia('(prefers-color-scheme: dark)').matches;
                const isDark = savedDarkMode !== null ? savedDarkMode === 'true' : prefersDark;

                document.documentElement.classList.toggle('dark', isDark);

                const savedScheme = localStorage.getItem('colorScheme') || (window.speakrThemeDefaults || {}).colorScheme || 'blue';
                const currentMode = isDark ? 'dark' : 'light';
                const themeClass = savedScheme === 'blue' ? '' : `theme-${currentMode}-${savedScheme}`;

                // Remove all existing theme classes
                document.documentElement.className = document.documentElement.className
                    .replace(/theme-(?:light|dark)-\w+/g, '');

                if (themeClass) {
                    document.documentElement.classList.add(themeClass);
                }
            };

            /**
             * Set up global click handler to close dropdowns when clicking outside
             * Provides elegant UX by closing menus when users click elsewhere
             */
            const onDocumentClick = (event) => {
                const target = event.target;
                const closest = (selector) => target && typeof target.closest === 'function'
                    ? target.closest(selector) : null;

                // Close user menu if clicking outside of it
                if (isUserMenuOpen.value) {
                    const userMenuButton = closest('[data-user-menu-toggle]');
                    const userMenuDropdown = closest('[data-user-menu-dropdown]');

                    if (!userMenuButton && !userMenuDropdown) {
                        isUserMenuOpen.value = false;
                    }
                }
                if (headerMenuOpen.value && !closest('[data-ask-header-overflow]')
                        && !closest('[data-ask-header-menu]')) {
                    headerMenuOpen.value = false;
                }
            };

            const onOnline = () => { isOnline.value = true; };
            const onOffline = () => { isOnline.value = false; };

            // --- Lifecycle ---
            onMounted(async () => {
                // Initialize dark mode and color scheme
                initializeDarkMode();
                initializeColorScheme(isDarkMode.value);
                document.addEventListener('click', onDocumentClick);
                document.addEventListener('visibilitychange', onVisibilityChange);
                window.addEventListener('online', onOnline);
                window.addEventListener('offline', onOffline);

                // Watch dark mode changes to update color scheme
                Vue.watch(isDarkMode, (newValue) => {
                    initializeColorScheme(newValue);
                });

                // Apply theme from localStorage on page load
                applyThemeFromStorage();

                if (chatHistoryEnabled.value) {
                    store.setDraftFilters(ASK_SCOPE, searchIn.fields());
                    loadList({ q: '' });
                }
                loadAvailableFilters();
                loadTokenBudget();
            });

            onUnmounted(() => {
                document.removeEventListener('click', onDocumentClick);
                document.removeEventListener('visibilitychange', onVisibilityChange);
                window.removeEventListener('online', onOnline);
                window.removeEventListener('offline', onOffline);
                if (narrowQuery) {
                    if (typeof narrowQuery.removeEventListener === 'function') narrowQuery.removeEventListener('change', onNarrowChange);
                    else if (typeof narrowQuery.removeListener === 'function') narrowQuery.removeListener(onNarrowChange);
                }
                stopPolling();
                chatSearchDebouncer.cancel();
                if (liveTimer) clearTimeout(liveTimer);
            });

            const headerNotifications = useNotifications({}, { t: translate });
            onMounted(() => headerNotifications.startNotificationPolling());

            return {
                // i18n - bind to i18n instance to maintain context
                t: translate,
                // The assistant's name for the name placeholder of its strings (includes/i18n_bootstrap.html)
                assistantName,
                // components/header-controls.html formats numbers with this (#480)
                uiLocale: () => window.i18n?.getIntlLocale?.(),
                formatPercent: (pct, options) => (window.i18n?.formatPercent ? window.i18n.formatPercent(pct, options) : `${Math.round((Number(pct) || 0) * 10) / 10}%`),

                // Shared header controls (components/header-controls.html)
                ...headerNotifications,
                switchToUploadView: () => { window.location.href = '/?upload=1'; },
                showInstallButton: false,
                isPWAInstalled: true,
                promptInstall: () => {},

                // State
                inquireFilters,
                availableFilters,
                inquireChatMessages,
                inquireChatInput,
                isInquireChatLoading,
                contextUsage,
                memoryState,
                stopInquireChat,
                globalError,
                tokenBudget,
                isUserMenuOpen,
                isMobileSidebarOpen,
                tagSearchQuery,
                folderSearchQuery,
                speakerSearchQuery,

                // Saved Ask chats
                chatHistoryEnabled,
                isOnline,
                savedChat,
                openChatError,
                bannerCode,
                bannerMessage,
                bannerRetryAvailable,
                bannerNewChatAvailable,
                railOpen,
                isNarrow,
                chatSearchQuery,
                setChatSearchInput,
                onChatSearchInput,
                chatListSearching,
                chatListView,
                chatGroups,
                chatListHasMore,
                chatListLoadingMore,
                activeChatId,
                isRowRenaming,
                chatRowTitle,
                chatRowCount,
                chatRowTime,
                isChatAnswering,
                headerMenuOpen,
                renameMode,
                renamingChatId,
                chatRenameValue,
                renameError,
                isHeaderRenaming,
                liveMessage,
                currentChatId,
                currentChat,
                currentChatPinned,
                currentChatTitle,
                isSavedChatOpen,
                footerStatusText,
                footerRetentionText,
                askListState,

                // Dark Mode
                isDarkMode,
                toggleDarkMode,

                // UI theme
                uiTheme,
                setUiTheme,

                // Color Scheme
                showColorSchemeModal,
                currentColorScheme,
                colorSchemes,
                openColorSchemeModal,
                closeColorSchemeModal,
                selectColorScheme,
                resetColorScheme,

                // Shares Modal
                showSharesListModal,
                userShares,
                isLoadingShares,
                openSharesList,
                closeSharesList,
                copyShareLink,
                deleteShare,

                // Computed
                hasActiveFilters,
                canDownloadInquire,
                inquireFilterSummary,
                inquireScopeLabel,
                clearInquireConversation,
                filteredTags,
                filteredFolders,
                folderMarkColor,
                filteredSpeakers,

                // Functions
                clearInquireFilters,
                downloadInquireConversation,
                downloadInquireResponse,
                showAnswerActions,
                copyInquireAnswer,
                loadAvailableFilters,
                setGlobalError,
                formatDate,
                formatInstant,

                // Saved-chat functions
                toggleRail,
                openRail,
                closeRail,
                toggleFiltersSidebar,
                onRailKeydown,
                loadMoreChats,
                retryChatList,
                selectSavedChat,
                newChat,
                newChatFromRail,
                openSavedChat,
                retryOpenChat,
                retryBanner,
                dismissBanner,
                openHeaderMenu,
                toggleCurrentPin,
                toggleChatPin,
                startHeaderRename,
                beginChatRename,
                promptChatRename,
                commitChatRename,
                cancelChatRename,
                confirmDeleteChat,
                deleteCurrentChat,

                // The shared chat (components/assistant/chat.html)
                assistant,
                openShortcutsHelp,
            };
        },
        delimiters: ['${', '}']
    }).mount('#inquire-app');

    // Hide loading overlay after app mounts
    Vue.nextTick(() => {
        if (window.AppLoader) {
            AppLoader.waitForReady();
        }
    });
});
