// The Inquire (Ambrose) page app. Moved from templates/inquire.html, which
// carries only its bootstrap JSON and this module's script tag.
import { useNotifications, showToast, responseWithQuestion, folderMarkColor, useAssistantChat, useSearchIn, installPageShortcuts } from '../inquire-modules.js';
import { installCloseOutside } from '../inquire-modules.js';
import { downloadSources, useAskChats } from './ask-chat.js';

const { createApp, ref, reactive, computed, onMounted, onUnmounted, nextTick } = Vue;

// Initialize i18n
let t = (key) => key; // Default fallback
const bootstrap = JSON.parse(document.getElementById('inquire-bootstrap').textContent);
const assistantName = window.speakrAssistantName || 'Ambrose';

async function initializeI18n() {
    const { userLanguage } = bootstrap;

    // Initialize the global i18n instance
    if (window.i18n) {
        await window.i18n.init(userLanguage);

        // Create a shorthand translation function
        t = (key, params) => window.i18n.t(key, params);
    }
}

document.addEventListener('DOMContentLoaded', async () => {
    await initializeI18n();
    // The page modules are imported statically at the top of this file.

    const csrfToken = ref(document.querySelector('meta[name="csrf-token"]')?.getAttribute('content'));
    const i18nInstance = window.i18n;

    createApp({
        setup() {
            // --- State ---
            // The library filters of the filter column (a theme slot),
            // in modules/assistant/search-in.js. The names below are the
            // ones the theme slots read.
            const searchIn = useSearchIn({ t: (key, params) => i18nInstance ? i18nInstance.t(key, params) : key });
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

            const inquireChatMessages = ref([]);
            const inquireChatInput = ref('');
            const isInquireChatLoading = ref(false);
            // Context accounting: 0-100 estimate from the server, and
            // the compaction state. `memory` is the server-produced
            // summary of folded turns; `fromIndex` is where verbatim
            // history starts in inquireChatMessages; `dividerIndex`
            // marks where the "summarized" divider renders.
            const contextUsage = ref(0);
            const memoryState = reactive({ memory: '', fromIndex: 0, dividerIndex: -1, showMemory: false });
            const globalError = ref(null);
            const tokenBudget = ref({
                has_budget: false,
                budget: null,
                usage: 0,
                percentage: 0
            });

            // --- Computed ---
            const hasActiveFilters = computed(() => searchIn.active);

            const hasTurnContent = (message) => typeof message.content === 'string' && message.content !== '';

            const canDownloadInquire = computed(() => assistant.messages.some(hasTurnContent));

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

            // The chat: the shared AssistantChat (modules/assistant/chat.js).
            // The question goes to /api/inquire/chat with the filters, the
            // verbatim history and the agent's memory of older turns.
            // Saved chats, when they are turned on: the assistant then shows
            // theirs, and the refs above stay empty.
            const chats = bootstrap.chatHistory.enabled ? useAskChats({
                config: bootstrap.chatHistory,
                searchIn,
                t: (key, params) => i18nInstance ? i18nInstance.t(key, params) : key,
                tc: (key, count, params) => i18nInstance ? i18nInstance.tc(key, count, params) : key,
                toast: showToast,
                locale: () => window.i18n?.getIntlLocale?.(),
                render: (...args) => assistant.render(...args),
                onShown: () => assistant.jumpToLatest(),
                focusInput: () => assistant.focusInput(),
                closeFilters: () => { isMobileSidebarOpen.value = false; },
                onTurnedOff: ({ messages, input }) => {
                    inquireChatMessages.value = messages;
                    inquireChatInput.value = input;
                },
            }) : null;
            const savedChatsOn = computed(() => !!chats && chats.saved.enabled.value);
            if (chats) {
                installCloseOutside();
                Vue.watch(isMobileSidebarOpen, (open) => { if (open) chats.uncover(); });
            }

            let sentFromIndex = 0;
            const assistant = useAssistantChat({
                messages: inquireChatMessages, input: inquireChatInput, loading: isInquireChatLoading,
                t: (key, params) => i18nInstance ? i18nInstance.t(key, params) : key,
                toast: showToast,
                thread: chats ? chats.thread : undefined,
                saved: chats ? chats.saved : undefined,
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
                // The agent's context events; the rest is the shared stream.
                onEvent: (data, thread) => {
                    if (thread.saved) return chats.onEvent(data, thread);
                    if (data.context_usage !== undefined) {
                        contextUsage.value = data.context_usage;
                        return true;
                    }
                    if (data.context_compacted) {
                        // Older turns were folded into a memory block; verbatim
                        // history now starts keep_last messages from the end of
                        // what was sent.
                        const kept = data.context_compacted.keep_last || 0;
                        memoryState.memory = data.context_compacted.memory || '';
                        const newFrom = Math.max(sentFromIndex, inquireChatMessages.value.length - 1 - kept);
                        memoryState.fromIndex = newFrom;
                        memoryState.dividerIndex = newFrom;
                        return true;
                    }
                    if (data.conversation_memory) {
                        memoryState.memory = data.conversation_memory;
                        return true;
                    }
                    return false;
                },
                onDone: () => loadTokenBudget(),
            });

            // Keyboard shortcuts (docs/user-guide/keyboard-shortcuts.md)
            const { openHelp: openShortcutsHelp } = installPageShortcuts({
                t: (key, params) => i18nInstance ? i18nInstance.t(key, params) : key,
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
            const downloadTurn = (m) => ({
                role: m.role, content: assistant.answerText(m),
                sources: downloadSources(m, i18nInstance ? i18nInstance.t('chatHistory.unavailableSource') : ''),
            });

            const downloadInquireConversation = async () => {
                if (assistant.hasOlder && !await chats.saved.loadWhole()) return;
                await postInquireDownload(assistant.messages.filter(hasTurnContent).map(downloadTurn));
            };

            // One answer and the question before it, as inquire-response.docx.
            const downloadInquireResponse = (index) => postInquireDownload(
                responseWithQuestion(assistant.messages, index).map(downloadTurn), 'response');

            // scope 'response' marks a one-answer download; it only changes the filename.
            const postInquireDownload = async (messages, scope) => {
                if (messages.length === 0) return;

                const tFailed = t('chat.downloadFailed');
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
                    window.URL.revokeObjectURL(url);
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
                memoryState.memory = '';
                memoryState.fromIndex = 0;
                memoryState.dividerIndex = -1;
                memoryState.showMemory = false;
                contextUsage.value = 0;
            };

            const clearInquireFilters = () => {
                inquireFilters.selectedTags = [];
                inquireFilters.selectedFolders = [];
                inquireFilters.selectedSpeakers = [];
                inquireFilters.selectedRecordings = [];
                inquireFilters.dateFrom = null;
                inquireFilters.dateTo = null;
                // A saved chat stays; other filters start another one (ask-chat.js)
                if (!savedChatsOn.value) clearInquireConversation();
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
            const setupGlobalClickHandler = () => {
                document.addEventListener('click', (event) => {
                    const target = event.target;

                    // Close user menu if clicking outside of it
                    if (isUserMenuOpen.value) {
                        const userMenuButton = target.closest('[data-user-menu-toggle]');
                        const userMenuDropdown = target.closest('[data-user-menu-dropdown]');

                        if (!userMenuButton && !userMenuDropdown) {
                            isUserMenuOpen.value = false;
                        }
                    }
                });
            };

            // --- Lifecycle ---
            onMounted(async () => {
                // Initialize dark mode and color scheme
                initializeDarkMode();
                initializeColorScheme(isDarkMode.value);
                setupGlobalClickHandler();

                // Watch dark mode changes to update color scheme
                Vue.watch(isDarkMode, (newValue) => {
                    initializeColorScheme(newValue);
                });

                // Apply theme from localStorage on page load
                applyThemeFromStorage();

                loadAvailableFilters();
                loadTokenBudget();
                if (chats) chats.saved.start();
            });

            const headerNotifications = useNotifications({}, {
                t: (key, params) => i18nInstance ? i18nInstance.t(key, params) : key,
            });
            onMounted(() => headerNotifications.startNotificationPolling());

            return {
                // i18n - bind to i18n instance to maintain context
                t: (key, params) => i18nInstance ? i18nInstance.t(key, params) : key,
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
                contextUsage: computed(() => (savedChatsOn.value ? chats.contextUsage.value : contextUsage.value)),
                memoryState: computed(() => (savedChatsOn.value ? chats.memoryState : memoryState)),
                stopInquireChat,
                globalError,
                tokenBudget,
                isUserMenuOpen,
                isMobileSidebarOpen,
                tagSearchQuery,
                folderSearchQuery,
                speakerSearchQuery,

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

                // The shared chat (components/assistant/chat.html)
                assistant,
                savedChatsOn,
                ...(chats ? chats.bindings : {}),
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
