/**
 * Saved Ambrose chats on the Ask page: the shared controller
 * (modules/composables/saved-chats.js) with what this page adds. A chat
 * keeps the filters it was asked with, so other filters start another chat;
 * older turns are folded into a memory; and the list is a rail beside the
 * chat, or over it on a narrow page.
 */

import { useSavedChats, trapTabKey } from '../inquire-modules.js';

const RAIL_KEY = 'speakr.chatHistoryRailOpen';
const RAIL_BESIDE = '(min-width: 1280px)';

/** Where verbatim history starts in the loaded messages: 0 when that is further up, -1 without a memory. */
export function memoryDividerIndex(chat, messages) {
    if (!chat.memory || chat.memory_start_seq == null) return -1;
    return messages.findIndex((message) => message.id != null && message.seq >= chat.memory_start_seq);
}

/** The agent's context events, kept in the chat as the server keeps them. True when the event was one. */
export function applyContextEvent({ chat, messages }, data) {
    if (data.context_usage !== undefined) {
        chat.context_usage = data.context_usage;
    } else if (data.context_compacted) {
        // Verbatim history now starts keep_last messages before the question
        const question = messages.findLastIndex((message) => message.role === 'user');
        const first = messages[Math.max(0, question - (data.context_compacted.keep_last || 0))];
        chat.memory = data.context_compacted.memory || '';
        chat.memory_start_seq = Math.max(chat.memory_start_seq || 0, first ? first.seq : 0);
    } else if (data.conversation_memory) {
        chat.memory = data.conversation_memory;
    } else {
        return false;
    }
    return true;
}

/** The recordings an answer cites, for the Word file; undefined for a question. */
export function downloadSources(message, unavailable) {
    if (message.role !== 'assistant' || !Array.isArray(message.sources)) return undefined;
    return message.sources.filter((source) => source.kind === 'library').map((source) => ({
        n: source.n,
        title: source.available === false ? unavailable : source.title || ('#' + source.recording_id),
        url: '/recordings/' + source.recording_id,
    }));
}

/**
 * opts: {config, searchIn, render(), onShown(), focusInput(),
 * onTurnedOff({messages, input}), closeFilters(), t, tc, toast, locale()}
 */
export function useAskChats(opts) {
    const { ref, reactive, computed, watch, nextTick } = window.Vue;
    const { searchIn, t } = opts;

    const filterKey = () => JSON.stringify(searchIn.fields());
    let shownKey = filterKey();
    const saved = useSavedChats({
        ...opts,
        scope: () => 'ask',
        filters: () => searchIn.fields(),
        onShown: (thread) => {
            if (thread.chatId && thread.chat.filters) searchIn.setFilters(thread.chat.filters);
            shownKey = filterKey();
            opts.onShown();
        },
    });
    const { active, enabled } = saved;

    /** Start a chat; the text that was typed goes with the user. */
    const startWith = (text) => {
        saved.newChat();
        if (text) active.value.input = text;
    };
    watch(filterKey, (key) => {
        if (!enabled.value || key === shownKey) return;
        shownKey = key;
        const thread = active.value;
        const { input } = thread;
        if (thread.messages.length || thread.opening || thread.openError) {
            thread.input = '';
            startWith(input);
            opts.toast(t('chatHistory.filtersChangedNewChat'), 'fa-info-circle', 4000, 'info');
        } else {
            thread.chatId = null;   // made with the filters before, and never used
        }
    });

    // ------------------------------------------------------------ the rail
    const wide = window.matchMedia(RAIL_BESIDE);
    const railOverlay = ref(!wide.matches);
    const railOpen = ref(wide.matches && localStorage.getItem(RAIL_KEY) !== '0');
    wide.addEventListener('change', () => {
        railOverlay.value = !wide.matches;
        railOpen.value = wide.matches && localStorage.getItem(RAIL_KEY) !== '0';
    });
    const focus = (selector) => nextTick(() => document.querySelector(selector)?.focus());
    const setRail = (open) => {
        railOpen.value = open;
        if (!railOverlay.value) localStorage.setItem(RAIL_KEY, open ? '1' : '0');
    };
    const closeRail = () => {
        setRail(false);
        focus('[data-chat-history-toggle]');
    };
    const toggleRail = () => {
        if (railOpen.value) {
            closeRail();
            return;
        }
        opts.closeFilters();
        setRail(true);
        saved.lookForChanges();
        focus('#chat-history-rail [data-chat-search]');
    };
    const onRailKeydown = (event) => {
        if (!railOverlay.value) return;
        if (event.key === 'Escape') closeRail();
        else trapTabKey(event.currentTarget, event);
    };
    /** Close a list that covers the chat. */
    const uncover = () => { if (railOverlay.value) railOpen.value = false; };

    return {
        saved, uncover,
        /** The saved chat on screen, or null with saved chats turned off. */
        thread: () => (enabled.value ? active.value : null),
        onEvent: (data, thread) => applyContextEvent(thread, data),
        memoryState: reactive({
            memory: computed(() => active.value.chat.memory || ''),
            dividerIndex: computed(() => memoryDividerIndex(active.value.chat, active.value.messages)),
            showMemory: false,
        }),
        contextUsage: computed(() => active.value.chat.context_usage || 0),
        bindings: {
            ...saved.bindings,
            railOpen, railOverlay, toggleRail, closeRail, onRailKeydown,
            selectChat: (chat) => {
                uncover();
                return saved.open(chat.id);
            },
            newChat: () => {
                uncover();
                saved.newChat();
                opts.focusInput();
            },
        },
    };
}
