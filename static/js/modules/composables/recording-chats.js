/**
 * Saved Ambrose chats on a recording: the shared controller (saved-chats.js)
 * for the chats of the open recording, and where their list is shown: a
 * drawer in the floating panel, a sheet on a phone.
 *
 * With saved chats turned off, for an incognito recording, and while the
 * chat kept in this tab is on screen, the chat works on the tab's own thread
 * (chat-threads.js).
 */

import { trapTabKey } from '../utils/focus-trap.js';
import { useChatImport } from './chat-import.js';
import { useSavedChats } from './saved-chats.js';

const DRAWER_BESIDE_MIN_PX = 520;

/**
 * Put messages copied from a saved chat into a tab thread, replacing earlier
 * copies of the same server messages and leaving other messages as they are.
 */
const mergeServerCopies = (existing, copies) => {
    const incoming = new Map();
    copies.forEach((message) => {
        if (message && message.serverId != null && !incoming.has(message.serverId)) {
            incoming.set(message.serverId, message);
        }
    });
    const placed = new Set();
    const merged = [];
    existing.forEach((message) => {
        const id = message && message.serverCopy ? message.serverId : null;
        if (id != null && incoming.has(id)) {
            if (!placed.has(id)) {
                merged.push(incoming.get(id));
                placed.add(id);
            }
            return;
        }
        merged.push(message);
    });
    copies.forEach((message) => {
        const id = message && message.serverId != null ? message.serverId : null;
        if (id == null) {
            merged.push(message);
        } else if (!placed.has(id)) {
            placed.add(id);
            merged.push(message);
        }
    });
    return merged;
};

/** Where the drawer goes: beside the chat, or in its place in a narrow panel. */
export function chatDrawerPlacement(panelState, width) {
    if (width < DRAWER_BESIDE_MIN_PX) return 'replace';
    return { 'dock-right': 'right', 'dock-full': 'rail' }[panelState] || 'left';
}

/**
 * opts: {config (chatHistory of the page), selectedRecording, recordings,
 * threads (chat-threads.js), panelState(), panelWidth(), sheet {open, close},
 * render(), onShown(), focusInput(), t, tc, toast, locale()}
 */
export function useRecordingChats(opts) {
    const { ref, computed, nextTick } = window.Vue;
    const { config, selectedRecording, threads, t, tc, toast } = opts;

    const scopeId = computed(() => {
        const recording = selectedRecording.value;
        return recording && !recording.incognito && /^\d+$/.test(String(recording.id)) ? recording.id : null;
    });
    const tabChatShown = ref(false);
    const saved = useSavedChats({
        config, t, tc, toast,
        scope: () => (scopeId.value === null ? null : `recording:${scopeId.value}`),
        render: opts.render,
        locale: opts.locale,
        onShown: opts.onShown,
        onTurnedOff: ({ messages, input }) => {
            closeChats();
            const thread = threads.current();
            thread.messages = mergeServerCopies(thread.messages || [], messages || []);
            thread.input = input;
            threads.save();
        },
    });
    const persistentMode = computed(() => saved.enabled.value && scopeId.value !== null);
    /** The thread the chat shows: a saved chat, or the one of this tab. */
    const thread = () => (persistentMode.value && !tabChatShown.value ? saved.active.value : threads.current());

    // ------------------------------------------------------------ the list
    const chatListOpen = ref(false);
    const placement = computed(() => chatDrawerPlacement(opts.panelState(), opts.panelWidth()));
    const focus = (selector) => nextTick(() => {
        const el = document.querySelector(selector);
        if (el) el.focus({ preventScroll: true });
    });
    const closeChatsDrawer = () => {
        chatListOpen.value = false;
        focus('[data-chat-history-toggle]');
    };
    const toggleChatsDrawer = () => {
        if (chatListOpen.value) {
            closeChatsDrawer();
            return;
        }
        chatListOpen.value = true;
        saved.lookForChanges();
        focus('#chat-history-drawer [data-chat-search]');
    };
    const onChatDrawerKeydown = (event) => {
        if (event.key === 'Escape') {
            event.stopPropagation();
            closeChatsDrawer();
        } else if (placement.value === 'replace') {
            trapTabKey(event.currentTarget, event);
        }
    };
    const openChatsSheet = () => {
        saved.lookForChanges();
        opts.sheet.open('chats');
    };
    /** After a choice: the sheet, and a drawer in the place of the chat, make way for the chat. */
    const closeChats = () => {
        opts.sheet.close();
        if (placement.value === 'replace') chatListOpen.value = false;
    };

    const selectChat = (chat) => {
        tabChatShown.value = false;
        closeChats();
        return saved.open(chat.id);
    };
    const newChat = () => {
        tabChatShown.value = false;
        closeChats();
        saved.newChat();
        opts.focusInput();
    };
    /** The chat of this recording that was kept in this tab, to read and to go on with. */
    const openTabChat = () => {
        tabChatShown.value = true;
        closeChats();
        opts.onShown();
    };

    const chatImport = useChatImport({
        threads, userId: config.userId, t, tc, toast,
        isOn: () => persistentMode.value,
        keepDraft: saved.keepDraft,
        onImported: async (chats) => {
            threads.select(selectedRecording.value);
            await saved.loadList();
            const mine = chats.find((chat) => chat.recording_id === scopeId.value);
            if (mine) await selectChat(mine);
        },
    });

    /** Another recording is on screen. */
    const onRecordingChanged = async () => {
        tabChatShown.value = false;
        chatListOpen.value = false;
        const tab = threads.current();
        if (persistentMode.value && tab.input && !tab.messages.length) {
            // Typed before saved chats were turned on
            saved.keepDraft(`recording:${scopeId.value}`, tab.input);
            tab.input = '';
        }
        await saved.start({ resume: true });
        if (persistentMode.value) await chatImport.offerImport();
    };

    /**
     * The mark on a recording's row in the list: 'answering' while an answer
     * arrives in a recording that is not open, 'chat' when it has a chat.
     */
    const chatRowMark = (id) => {
        if (!saved.enabled.value) {
            if (threads.isAnsweringElsewhere(id)) return 'answering';
            return threads.hasChat(id) ? 'chat' : null;
        }
        if (saved.isAnswering(`recording:${id}`) && String(id) !== String(scopeId.value)) return 'answering';
        const list = saved.lists[`recording:${id}`];
        if (list && list.loaded) return list.total > 0 ? 'chat' : null;
        const recording = opts.recordings.value.find((item) => item.id === id);
        return recording && recording.has_saved_chats ? 'chat' : null;
    };

    const { bindings } = saved;
    return {
        saved, thread, chatRowMark, onRecordingChanged,
        bindings: {
            ...bindings,
            savedChatsOn: saved.enabled, persistentMode, tabChatShown,
            chatTitle: computed(() => (tabChatShown.value ? t('chat.chatInThisTab') : bindings.chatTitle.value)),
            chatActive: computed(() => (tabChatShown.value ? null : bindings.chatActive.value)),
            chatChanged: computed(() => !tabChatShown.value && bindings.chatChanged.value),
            chatError: computed(() => (tabChatShown.value ? '' : bindings.chatError.value)),
            chatOpenError: computed(() => (persistentMode.value && !tabChatShown.value ? bindings.chatOpenError.value : null)),
            chatListOpen, chatDrawerPlacement: placement,
            toggleChatsDrawer, closeChatsDrawer, onChatDrawerKeydown, openChatsSheet,
            selectChat, newChat, openTabChat,
            hasTabChat: computed(() => persistentMode.value && threads.hasChat(scopeId.value)),
            importCount: chatImport.importCount, importBusy: chatImport.importBusy, runChatImport: chatImport.runChatImport,
        },
    };
}
