/**
 * Saved Ambrose chats: the one controller behind the chat of a recording and
 * the Ask page. It has the list of chats (search, rename, pin, delete), the
 * chat on screen with its messages, the questions on their way, answers that
 * arrive from another tab, and drafts. A host (recording-chats.js,
 * inquire/main.js) adds what differs: which chats, where the list is shown,
 * and the filters of the Ask page.
 *
 * Every chat has its own thread, the object the shared chat displays
 * (assistant/chat.js). Whatever arrives late is written to its own thread
 * and never changes which one is on screen, so an answer finishes in the
 * background, and New chat is not undone by a chat that was still loading.
 *
 * Messages from the server are merged into the ones shown: opened steps stay
 * open and questions that were not sent stay in their place.
 */

import { readEvents } from '../assistant/chat.js';
import { chatErrorText, isOlderThan, newClientMessageId, setStatus, turnFromServer } from '../assistant/turns.js';
import {
    chatActivityTime, chatListViewState, chatPollDelay, chatTitle, chatTitleProblem,
    groupChats, sortChats,
} from '../utils/chat-history-ui.js';
import { ChatError, asChatError, requestChats } from '../utils/chats-api.js';
import { confirmDialog, promptDialog } from '../utils/dialogs.js';

// service-worker-client.js removes the entries of localStorage at sign-out
// and clears sessionStorage.
const DRAFT_PREFIX = 'speakr.chatDraft.';       // sessionStorage: text not sent, per chat
const LAST_CHAT_PREFIX = 'speakr.lastChat.';    // localStorage: the chat last open, per recording

const LIST_PAGE = 50;
const MESSAGE_PAGE = 100;
const MAX_PAGE = 200;
const MAX_THREADS = 30;
const SEARCH_PAUSE_MS = 250;
// How long the server may take to store a question or to notice Stop
const LOOK_AGAIN_MS = 1500;
const TURNED_OFF = new Set(['persistent_chats_disabled', 'chat_history_disabled']);

const pause = (ms) => new Promise((resolve) => { setTimeout(resolve, ms); });

/** An entry of a browser storage that may be refused or full; null removes it. */
const stored = (storageName, key, value) => {
    try {
        const storage = window[storageName];
        if (value === undefined) return storage.getItem(key);
        if (value) storage.setItem(key, value);
        else storage.removeItem(key);
    } catch (_) { /* the entry is not kept */ }
    return null;
};

const version = (chat) => [chat.message_count, chat.last_activity_at, chat.updated_at, chat.stale_at].join('|');
const lastOf = (list, test) => [...list].reverse().find(test);
const isSaved = (message) => message.id != null;

/**
 * opts:
 *   config            the chatHistory block of the page: {enabled, days, userId}
 *   scope()           the chats shown: 'ask', 'recording:<id>' or null for none
 *   filters()         the filters a new Ask chat gets
 *   render(turn, list, thread)   the renderer of the shared chat
 *   onShown(thread)   a chat or draft came on screen, or its messages arrived
 *   onTurnedOff({messages, input})   saved chats were turned off: the chat on screen
 *   t, tc, toast, locale()
 */
export function useSavedChats(opts) {
    const { ref, reactive, computed, watch, nextTick } = window.Vue;
    const { config, t, tc, toast } = opts;
    const enabled = ref(config.enabled === true);
    const userId = config.userId;

    const toastError = (text) => toast(text, 'fa-exclamation-circle', 4000, 'error');
    const errorText = (error) => {
        if (error.code === 'network_error' && navigator.onLine === false) return t('chatHistory.status.offline');
        return error.text || chatErrorText(error.code, t);
    };

    const api = async (...args) => {
        try {
            return await requestChats(...args);
        } catch (error) {
            if (TURNED_OFF.has(error.code)) turnOff(error);
            throw error;
        }
    };
    const chatPath = (id, rest = '') => `/api/chats/${id}${rest}`;

    // ------------------------------------------------------------ threads
    const recordingOf = (scope) => (scope && scope.startsWith('recording:') ? Number(scope.slice(10)) : null);
    const threads = reactive({});   // by key: chat:<id>, or draft:<scope> before the first question
    const blankThread = (key, scope) => ({
        key, scope, recordingId: recordingOf(scope), saved: true,
        chatId: null, chat: {},     // the chat's row as the server last sent it
        messages: [], input: '', loading: false, status: '', following: true, controller: null,
        loaded: false, opening: false, openError: null,
        outdated: false,            // the list shows a newer state than the messages
        hasOlder: false, loadingOlder: false,
        remote: false,              // the answer arrives without a request of this thread
        answerId: null, stopped: false, error: null, turns: 0, requests: 0, removed: false,
    });
    const active = ref(reactive(blankThread(null, null)));
    const threadOf = (chatId) => threads[`chat:${chatId}`];
    const isChat = (thread) => !!thread.key && thread.key.startsWith('chat:');

    const draftKey = (key) => `${DRAFT_PREFIX}${userId}.${key}`;
    /** Keep the text not sent of a thread: the composer's, else that of a question that was not sent. */
    const storeDraft = (thread) => {
        if (threads[thread.key] !== thread) return;
        const unsent = lastOf(thread.messages, (m) => m.notSent);
        stored('sessionStorage', draftKey(thread.key), thread.input || (unsent ? unsent.content : null));
    };

    const newThread = (key, scope, fields = {}) => {
        const input = stored('sessionStorage', draftKey(key)) || '';
        for (const old of Object.values(threads)) {
            if (Object.keys(threads).length < MAX_THREADS) break;
            if (old !== active.value && !old.loading && !old.messages.some((m) => m.notSent)) delete threads[old.key];
        }
        threads[key] = { ...blankThread(key, scope), input, ...fields };
        return threads[key];
    };
    const draftOf = (scope) => threads[`draft:${scope}`] || newThread(`draft:${scope}`, scope);

    /** Put text in the draft of a scope that has none. */
    const keepDraft = (scope, text) => {
        const draft = draftOf(scope);
        if (!text || draft.input) return;
        draft.input = text;
        storeDraft(draft);
    };

    /** A draft becomes a chat when the server has accepted its first question. */
    const keep = (thread) => {
        if (!isChat(thread)) {
            // A newer draft may have its place already (newChat)
            if (threads[thread.key] === thread) {
                stored('sessionStorage', draftKey(thread.key), null);
                delete threads[thread.key];
            }
            thread.key = `chat:${thread.chatId}`;
            thread.loaded = true;
            threads[thread.key] = thread;
            if (thread === active.value) remember(thread);
        }
        storeDraft(thread);
    };

    const lastChatKey = (recordingId) => `${LAST_CHAT_PREFIX}${userId}.${recordingId}`;
    const remember = (thread) => {
        if (thread.recordingId) stored('localStorage', lastChatKey(thread.recordingId), isChat(thread) ? String(thread.chatId) : null);
    };

    watch(() => active.value.input, () => storeDraft(active.value), { flush: 'sync' });

    // ------------------------------------------------------------ the list
    const lists = reactive({});     // by scope
    // total: how many chats the scope has, also while a search shows some of them
    const noList = { items: [], total: 0, hasMore: false, loading: false, loadingMore: false, error: null, query: '', loaded: false };
    const list = computed(() => lists[opts.scope()] || noList);
    const now = ref(Date.now());

    const loadList = async ({ query, more = false, quiet = false } = {}) => {
        const scope = opts.scope();
        if (!scope || !enabled.value) return;
        if (!lists[scope]) lists[scope] = { ...noList, items: [], request: 0 };
        const state = lists[scope];
        if (quiet && state.loading) return;
        const changed = query !== undefined && query !== state.query;
        if (changed) state.query = query;
        const request = state.request += 1;
        if (!quiet) state[more ? 'loadingMore' : 'loading'] = true;
        const recordingId = recordingOf(scope);
        const params = new URLSearchParams({
            kind: recordingId ? 'recording' : 'ask',
            limit: more ? LIST_PAGE : Math.min(100, Math.max(LIST_PAGE, state.items.length)),
            offset: more ? state.items.length : 0,
        });
        if (recordingId) params.set('recording_id', recordingId);
        if (state.query.trim()) params.set('q', state.query.trim());
        try {
            const data = await api('GET', `/api/chats?${params}`);
            if (request !== state.request) return;
            const rows = more ? [...state.items.filter((row) => !data.chats.some((chat) => chat.id === row.id)), ...data.chats]
                : data.chats;
            state.items = sortChats(rows);
            state.hasMore = data.has_more;
            if (!state.query.trim()) state.total = rows.length;
            state.loaded = true;
            state.error = null;
            now.value = Date.now();
            data.chats.forEach(compare);
        } catch (error) {
            if (request !== state.request) return;
            state.error = errorText(error);
            if (changed) state.items = [];
        }
        state.loading = false;
        state.loadingMore = false;
        schedule();
    };

    /** A row of the list newer than its thread marks the thread for another look. */
    const compare = (row) => {
        const thread = threadOf(row.id);
        if (!thread) return;
        if (thread.loaded && (version(row) !== version(thread.chat) || (row.has_active_stream && !thread.loading))) {
            thread.outdated = true;
        }
        Object.assign(thread.chat, row);
    };

    /** Take over what the server says of a chat, in its thread and its row; `add` makes the row of a new chat. */
    const adopt = (chat, thread = threadOf(chat.id), add = false) => {
        if (thread) Object.assign(thread.chat, chat);
        for (const [scope, state] of Object.entries(lists)) {
            const row = state.items.find((item) => item.id === chat.id);
            if (row) Object.assign(row, chat);
            else if (add && thread.scope === scope) {
                state.total += 1;
                if (state.query) continue;
                state.items.push({ ...thread.chat });
            } else continue;
            state.items = sortChats(state.items);
        }
    };

    // ------------------------------------------------------------ messages
    /**
     * Bring rows of the server into a thread. In the range of seq they cover
     * (from included, to not), messages the server no longer has are removed.
     */
    const merge = (thread, rows, from, to = Infinity) => {
        const { messages } = thread;
        const places = new Map();
        let last = 0;
        for (const message of messages) {
            if (isSaved(message)) last = message.seq;
            places.set(message, isSaved(message) ? last : last + 0.5);
        }
        const same = (message, turn) => (isSaved(message) ? message.id === turn.id
            : message.role === turn.role && !!turn.clientMessageId && message.clientMessageId === turn.clientMessageId);
        const incoming = rows.map((row) => {
            const turn = turnFromServer(row);
            const shown = messages.find((message) => same(message, turn));
            if (!shown) return turn;
            const { html, sources, showSteps, thinkingExpanded } = shown;
            return Object.assign(shown, turn, turn.role === 'user' ? {} : { html, sources, showSteps, thinkingExpanded });
        });
        const others = messages.filter((message) => !incoming.includes(message)
            && (!isSaved(message) || message.seq < from || message.seq >= to));
        const place = (message) => (isSaved(message) ? message.seq : places.get(message));
        const next = [...others, ...incoming].sort((a, b) => place(a) - place(b));
        if (next.length !== messages.length || next.some((message, i) => message !== messages[i])) {
            messages.splice(0, messages.length, ...next);
        }
        draw(thread);
    };

    /** Render the answers that changed since they were last rendered. */
    const draw = (thread) => {
        for (const turn of thread.messages) {
            if (turn.role !== 'assistant' || !turn.content) continue;
            const shown = JSON.stringify([turn.content, turn.notice, turn.segmentSources, turn.librarySources,
                isOlderThan(turn, thread.chat.stale_at)]);
            if (turn.drawn === shown) continue;
            opts.render(turn, thread.messages, thread);
            turn.drawn = shown;
        }
    };

    /**
     * Fetch the messages of a thread: the last question and what follows, or
     * the newest page when more may have changed. False when something newer
     * happened meanwhile; then the reply is not used.
     */
    const load = async (thread, { asking = false, all = false } = {}) => {
        const question = lastOf(thread.messages, (m) => m.role === 'user' && isSaved(m));
        const after = thread.loaded && !thread.outdated && !all && question ? question.seq - 1 : null;
        const request = thread.requests += 1;
        const { turns } = thread;
        let data;
        try {
            data = await api('GET', chatPath(thread.chatId, after === null
                ? `?limit=${MESSAGE_PAGE}` : `?limit=${MAX_PAGE}&after_seq=${after}`));
        } catch (error) {
            if (error.code === 'chat_not_found') gone(thread);
            throw error;
        }
        if (thread.removed || request !== thread.requests || turns !== thread.turns
            || (thread.controller && !asking)) return false;

        Object.assign(thread.chat, data.chat);
        if (after === null) {
            const first = data.messages.length ? data.messages[0].seq : 0;
            // With no message in common, the ones shown before are too old to join
            const joins = thread.messages.some((m) => isSaved(m) && m.seq >= first);
            const keepsOlder = joins && data.has_more_older && thread.messages.some((m) => isSaved(m) && m.seq < first);
            if (!keepsOlder) thread.hasOlder = data.has_more_older;
            merge(thread, data.messages, keepsOlder ? first : 0);
            thread.outdated = false;
        } else {
            merge(thread, data.messages, after + 1);
        }
        thread.loaded = true;
        const isNew = !isChat(thread) && data.messages.length > 0;
        if (isNew) keep(thread);
        if (!thread.messages.some((m) => m.notSent)) thread.error = null;
        thread.remote = thread.messages.some((m) => m.streaming);
        if (!asking) thread.loading = thread.remote;
        adopt(data.chat, thread, isNew);
        // Messages from another tab: go on showing the newest, unless the user has scrolled away
        if (thread === active.value && thread.following && !asking && !thread.opening) opts.onShown(thread);
        // Another tab asked in between
        if (after !== null && !thread.hasOlder && thread.messages.filter(isSaved).length !== data.chat.message_count) {
            return load(thread, { asking, all: true });
        }
        return true;
    };

    /** load() in the background: a failure leaves the messages as they are. */
    const refresh = async (thread) => {
        if (!thread.chatId || thread.removed || thread.controller || !enabled.value) return;
        try { await load(thread); } catch (_) { thread.outdated = true; }
    };

    const loadOlder = async (thread = active.value, limit = MESSAGE_PAGE) => {
        const first = thread.messages.find(isSaved);
        if (!thread.hasOlder || !first || thread.loadingOlder) return false;
        thread.loadingOlder = true;
        try {
            const data = await api('GET', chatPath(thread.chatId, `?limit=${limit}&before_seq=${first.seq}`));
            if (thread.removed) return false;
            thread.hasOlder = data.has_more_older && data.messages.length > 0;
            merge(thread, data.messages, 0, first.seq);
            return true;
        } catch (error) {
            if (enabled.value) toastError(t('chatHistory.loadEarlierFailed'));
            return false;
        } finally {
            thread.loadingOlder = false;
        }
    };

    /** Load every message of the chat on screen, for a download or a note. False when that failed. */
    const loadWhole = async () => {
        const thread = active.value;
        while (thread.hasOlder) {
            if (!await loadOlder(thread, MAX_PAGE)) return false;
        }
        return thread === active.value;
    };

    // ------------------------------------------------------------ on screen
    let navigation = 0;
    const show = (thread) => {
        navigation += 1;
        active.value = thread;
        opts.onShown(thread);
    };

    const open = async (chatId) => {
        const row = list.value.items.find((chat) => chat.id === chatId) || {};
        const thread = threadOf(chatId)
            || newThread(`chat:${chatId}`, opts.scope(), { chatId, chat: { ...row, id: chatId } });
        show(thread);
        remember(thread);
        if (thread.loaded) {
            if (thread.outdated) await refresh(thread);
            return;
        }
        thread.opening = true;
        thread.openError = null;
        try {
            await load(thread);
        } catch (error) {
            if (thread.removed || !enabled.value) return;
            thread.openError = errorText(error);
        } finally {
            thread.opening = false;
        }
        if (thread === active.value) opts.onShown(thread);
        schedule();
    };

    /** An empty chat. Text that was typed and not sent is still there. */
    const newChat = () => {
        const scope = opts.scope();
        if (!scope) return;
        let draft = draftOf(scope);
        if (draft.messages.length) {
            // Its question is on the way or was not sent: another draft takes the text
            const before = draft;
            draft = newThread(`draft:${scope}`, scope);
            if (before.loading) before.input = '';
        }
        draft.opening = false;
        show(draft);
        remember(draft);
    };

    /** The scope changed: show its draft, then (with `resume`) the chat last open there. */
    const start = async ({ resume = false } = {}) => {
        clearTimeout(searchTimer);
        chatSearchQuery.value = '';
        cancelChatRename();
        const scope = opts.scope();
        if (!scope || !enabled.value) {
            show(reactive(blankThread(null, null)));
            return;
        }
        const draft = draftOf(scope);
        show(draft);
        const here = navigation;
        draft.opening = resume;
        await loadList({ query: '' });
        draft.opening = false;
        if (!resume || here !== navigation || !enabled.value || draft.messages.length) return;
        const { items, hasMore, error } = list.value;
        if (error) return;
        const last = Number(stored('localStorage', lastChatKey(draft.recordingId)));
        const known = last && (hasMore || items.some((chat) => chat.id === last));
        if (known) await open(last);
        else if (!draft.input && items.length) await open(items[0].id);
    };

    /** Forget a chat that no longer exists. */
    const drop = (chatId) => {
        for (const state of Object.values(lists)) {
            const items = state.items.filter((chat) => chat.id !== chatId);
            state.total -= state.items.length - items.length;
            state.items = items;
        }
        const thread = threadOf(chatId);
        stored('sessionStorage', draftKey(`chat:${chatId}`), null);
        if (!thread) return;
        if (thread.recordingId && Number(stored('localStorage', lastChatKey(thread.recordingId))) === chatId) {
            stored('localStorage', lastChatKey(thread.recordingId), null);
        }
        delete threads[thread.key];
        end(thread);
    };
    const end = (thread) => {
        thread.removed = true;
        if (thread.controller) thread.controller.abort();
    };

    /** After the chat on screen went: the next one, or a draft with the text that was typed. */
    const leave = async (text) => {
        const [next] = list.value.items;
        if (!text && next) {
            await open(next.id);
            return;
        }
        newChat();
        if (text) active.value.input = text;
    };

    const gone = (thread, text = thread.input) => {
        if (thread.removed) return;
        const shown = thread === active.value;
        drop(thread.chatId);
        if (!shown) return;
        toast(t('chatHistory.chatDeleted'), 'fa-info-circle', 4000, 'info');
        leave(text);
    };

    /** Deleted recordings: their chats went with them. */
    const dropRecordings = (ids) => {
        for (const scope of [].concat(ids).map((id) => `recording:${id}`)) {
            for (const thread of Object.values(threads)) {
                if (thread.scope !== scope) continue;
                thread.input = '';
                thread.messages = [];
                storeDraft(thread);
                delete threads[thread.key];
                end(thread);
            }
            stored('localStorage', lastChatKey(recordingOf(scope)), null);
            delete lists[scope];
        }
    };

    // ------------------------------------------------------------ asking
    const finish = (thread, turn, status, errorCode) => {
        setStatus(turn, status, errorCode);
        if (turn.content) opts.render(turn, thread.messages, thread);
    };

    /** The question of a run: a new one, or the same message again with its identifier. */
    const questionOf = ({ thread, list: messages, text, again }) => {
        let question = again || lastOf(messages, (m) => m.notSent && m.content === text);
        if (question && question.role === 'assistant') {
            const at = messages.indexOf(question);
            question = messages[at - 1];
            messages.splice(at, 1);
        }
        if (question && !isSaved(question)) messages.splice(messages.indexOf(question), 1);
        if (!question) question = { role: 'user', content: text, id: null, seq: null, clientMessageId: newClientMessageId() };
        if (!isSaved(question)) {
            messages.push(question);
            question = messages[messages.length - 1];
        }
        question.notSent = false;
        if (thread.input.trim() === question.content) thread.input = '';
        return question;
    };

    /** Send a question and show its answer (assistant/chat.js calls this for a saved thread). */
    const answer = async (run) => {
        const { thread } = run;
        thread.turns += 1;
        thread.error = null;
        thread.answerId = null;
        thread.stopped = false;
        const question = questionOf(run);
        const isNew = !isSaved(question);
        let saved = false;
        const onEvent = (data) => {
            if (data.chat) {
                question.id = data.chat.user_message_id;
                question.seq = data.chat.seq;
                thread.answerId = data.chat.assistant_message_id;
                run.answerSeq = data.chat.assistant_seq;
                adopt({
                    id: thread.chatId, title: data.chat.title, title_source: data.chat.title_source,
                    message_count: (thread.chat.message_count || 0) + (isNew ? 2 : 0),
                    last_activity_at: new Date().toISOString(),
                }, thread, true);
            } else if (data.saved) {
                saved = true;
                if (run.turn || data.status !== 'complete') finish(thread, numbered(), data.status);
                return 'done';
            } else if (data.error) {
                numbered().errorCode = data.code || (data.budget_exceeded ? 'budget_exceeded' : 'chat_error');
            } else {
                run.show(data);
                if (run.turn && !isSaved(run.turn)) numbered();
            }
            return undefined;
        };
        const numbered = () => Object.assign(run.ensureTurn(), { id: thread.answerId, seq: run.answerSeq });
        try {
            if (!thread.chatId) {
                const { chat } = await api('POST', '/api/chats', thread.recordingId
                    ? { kind: 'recording', recording_id: thread.recordingId }
                    : { kind: 'ask', filters: opts.filters() }, { signal: run.signal });
                thread.chatId = chat.id;
                thread.chat = chat;
            }
            const response = await api('POST', chatPath(thread.chatId, '/messages'),
                { message: question.content, client_message_id: question.clientMessageId },
                { signal: run.signal, stream: true });
            keep(thread);
            if ((response.headers.get('content-type') || '').includes('application/json')) {
                // The server has this question already: its answer, perhaps still arriving
                const { chat, messages } = await response.json();
                merge(thread, messages, Infinity);
                thread.remote = thread.messages.some((m) => m.streaming);
                adopt(chat, thread, true);
                return;
            }
            await readEvents(response, onEvent);
            if (!saved) throw new ChatError('network_error');
        } catch (error) {
            if (!thread.removed && enabled.value) await notAnswered(run, question, asChatError(error));
        }
    };

    const notAnswered = async (run, question, error) => {
        const { thread } = run;
        const notSent = () => {
            question.notSent = true;
            if (!run.signal.aborted) thread.error = { code: error.code, text: errorText(error) };
            storeDraft(thread);
        };
        if (error.status) {
            thread.outdated = true;
            if (error.code === 'chat_not_found') gone(thread, thread.input || question.content);
            else notSent();
            return;
        }
        if (error.code === 'aborted' && thread.answerId) {
            if (run.turn) finish(thread, run.turn, 'stopped');
            return;
        }
        // The connection ended, or Stop came first: only the server knows whether it has the question
        if (run.signal.aborted) thread.status = t('chatHistory.status.stopping');
        let looked = false;
        if (thread.chatId) {
            await pause(LOOK_AGAIN_MS);
            try { looked = await load(thread, { asking: true }); } catch (_) { thread.outdated = true; }
            if (thread.removed || !enabled.value) return;
        }
        if (!isSaved(question)) {
            notSent();
        } else {
            if (!looked) {
                if (run.turn) finish(thread, run.turn, 'interrupted');
                thread.error = { code: error.code, text: errorText(error) };
            } else if (thread.remote && run.signal.aborted) {
                stop(thread);
            }
        }
    };

    /** Stop the answer arriving in a thread: on the server first, then here. */
    const stop = async (thread) => {
        thread.stopped = true;
        const turn = lastOf(thread.messages, (m) => m.streaming);
        if (turn) turn.stopRequested = true;
        const messageId = turn && isSaved(turn) ? turn.id : thread.answerId;
        const { controller } = thread;
        if (messageId) {
            try {
                await api('POST', chatPath(thread.chatId, '/stop'), { message_id: messageId }, { keepalive: true });
            } catch (_) { /* the request below ends all the same */ }
        }
        if (controller) controller.abort();
    };

    /** A question of this tab was answered, or not: take over what the server has now. */
    const ended = async (thread) => {
        const { turns } = thread;
        if (thread.stopped) await pause(LOOK_AGAIN_MS);
        if (turns === thread.turns) await refresh(thread);
        schedule();
    };

    // ------------------------------------------------------------ answers from elsewhere
    let pollTimer = null;
    let pollStart = 0;
    const schedule = () => {
        clearTimeout(pollTimer);
        const arriving = Object.values(threads).filter((thread) => thread.remote);
        const unseen = list.value.items.some((row) => row.has_active_stream && !(threadOf(row.id) || {}).loading);
        if (!enabled.value || document.hidden || !(arriving.length || unseen)) {
            pollStart = 0;
            return;
        }
        pollStart = pollStart || Date.now();
        pollTimer = setTimeout(async () => {
            await Promise.all(arriving.map(refresh));
            if (unseen) await loadList({ quiet: true });
            schedule();
        }, chatPollDelay(Date.now() - pollStart));
    };

    /** Look for changes: the list first, and the chat on screen only when its row changed. */
    const lookForChanges = async () => {
        if (!enabled.value || !opts.scope()) return;
        await loadList({ quiet: true });
        const thread = active.value;
        const listed = list.value.items.some((row) => row.id === thread.chatId);
        if (thread.loaded && !thread.remote && (thread.outdated || !listed)) await refresh(thread);
        schedule();
    };

    let lookedAt = 0;
    const onReturn = () => {
        if (document.hidden) {
            clearTimeout(pollTimer);
        } else if (Date.now() - lookedAt > 1000) {
            lookedAt = Date.now();
            lookForChanges();
        }
    };
    if (enabled.value) {
        window.addEventListener('focus', onReturn);
        document.addEventListener('visibilitychange', onReturn);
    }

    // ------------------------------------------------------------ rename, pin, delete
    const chatRename = reactive({ id: null, where: '', title: '', value: '', error: '' });
    const isRenaming = (chat, where = 'row') => !!chat && chatRename.id === chat.id && chatRename.where === where;
    const beginChatRename = (chat, where = 'row') => {
        Object.assign(chatRename, { id: chat.id, where, title: chat.title, value: chat.title || '', error: '' });
        nextTick(() => {
            const input = document.querySelector('[data-chat-rename-input]');
            if (input) input.select();
        });
    };
    const cancelChatRename = () => { chatRename.id = null; };

    const rename = async (chat, title) => {
        if (title === chat.title) return;
        try {
            adopt((await api('PATCH', chatPath(chat.id), { title })).chat);
        } catch (_) {
            if (enabled.value) toastError(t('chatHistory.actions.renameFailed'));
        }
    };
    const commitChatRename = async () => {
        const { id, title, value } = chatRename;
        if (id === null) return;
        const problem = chatTitleProblem(value.trim());
        if (problem) {
            chatRename.error = t(problem);
            return;
        }
        cancelChatRename();
        await rename({ id, title }, value.trim());
    };
    /** Rename in a dialog (phones). */
    const promptChatRename = async (chat) => {
        const value = await promptDialog({
            title: t('chatHistory.actions.renameChat'), value: chat.title || '',
            placeholder: t('chatHistory.actions.renamePlaceholder'),
            confirmLabel: t('common.save'), cancelLabel: t('common.cancel'),
        });
        if (value === null) return;
        const problem = chatTitleProblem(value.trim());
        if (problem) toastError(t(problem));
        else await rename(chat, value.trim());
    };

    const toggleChatPin = async ({ id, pinned }) => {
        adopt({ id, pinned: !pinned });
        try {
            adopt((await api('PATCH', chatPath(id), { pinned: !pinned })).chat);
        } catch (_) {
            adopt({ id, pinned });
            if (enabled.value) toastError(t('chatHistory.actions.pinFailed'));
        }
    };

    const confirmDeleteChat = async (chat) => {
        const confirmed = await confirmDialog({
            title: t('chatHistory.actions.deleteConfirmTitle'),
            message: t('chatHistory.actions.deleteConfirmMessage', { title: chatTitle(chat, t) }),
            confirmLabel: t('chatHistory.actions.deleteChat'), cancelLabel: t('common.cancel'), danger: true,
        });
        if (!confirmed) return;
        try {
            await api('DELETE', chatPath(chat.id));
        } catch (error) {
            if (error.code !== 'chat_not_found') {
                if (enabled.value) toastError(t('chatHistory.actions.deleteFailed'));
                return;
            }
        }
        const { chatId, input } = active.value;
        drop(chat.id);
        if (chatId === chat.id) await leave(input);
    };

    // ------------------------------------------------------------ search
    let searchTimer = null;
    const chatSearchQuery = ref('');
    const onChatSearchInput = (value) => {
        chatSearchQuery.value = value;
        clearTimeout(searchTimer);
        searchTimer = setTimeout(() => loadList({ query: value }), value.trim() ? SEARCH_PAUSE_MS : 0);
    };

    // ------------------------------------------------------------ the end
    /** Saved chats were turned off meanwhile: the page goes on with a chat in this tab. */
    const turnOff = (error) => {
        if (!enabled.value) return;
        enabled.value = false;
        clearTimeout(pollTimer);
        const { messages, input } = active.value;
        const asked = lastOf(messages, (m) => m.role === 'user' && !isSaved(m));
        opts.onTurnedOff({
            // Copies stay marked as server chats, without the server id that isSaved reads.
            messages: messages.filter(isSaved).map(({ id, ...m }) =>
                ({ ...m, serverCopy: true, serverId: id, streaming: false })),
            input: input || (asked ? asked.content : ''),
        });
        toast(errorText(error), 'fa-info-circle', 5000, 'info');
        Object.values(threads).forEach(end);
    };

    /** The state under the composer: saved and for how long, being saved, or a draft. */
    const chatStatusLines = computed(() => {
        const thread = active.value;
        if (thread.loading) return [{ key: 'chatHistory.status.saving', busy: true }];
        if (thread.messages.some(isSaved)) {
            return [{ key: 'chatHistory.status.savedToAccount' }, config.days > 0
                ? { key: 'chatHistory.status.keptDays', params: { days: config.days } }
                : { key: 'chatHistory.status.keptUntilDeleted' }];
        }
        return thread.input.trim() ? [{ key: 'chatHistory.status.draft' }] : [];
    });
    const chatActive = computed(() => (isChat(active.value) ? active.value.chat : null));

    return {
        enabled, active, lists, api,
        // for the shared chat (assistant/chat.js)
        answer, ended, stop, loadOlder: () => loadOlder(),
        // for the hosts
        start, open, newChat, keepDraft, loadList, loadWhole, lookForChanges, dropRecordings,
        isAnswering: (scope) => Object.values(threads).some((thread) => thread.scope === scope && thread.loading),
        // for the templates (components/assistant/chat-list.html, saved-chat.html)
        bindings: {
            chatSearchQuery, onChatSearchInput,
            chatListView: computed(() => chatListViewState(list.value)),
            chatListHasMore: computed(() => list.value.hasMore),
            chatListLoadingMore: computed(() => list.value.loadingMore),
            chatGroups: computed(() => groupChats(list.value.items, now.value)),
            retryChatList: () => loadList(),
            loadMoreChats: () => loadList({ more: true }),
            chatRowTitle: (chat) => chatTitle(chat, t),
            chatRowCount: (chat) => tc('chatHistory.messageCount', chat.message_count || 0),
            chatRowTime: (chat) => chatActivityTime(chat, { now: now.value, locale: opts.locale() }),
            isChatAnswering: (chat) => !!chat && (!!chat.has_active_stream || !!(threadOf(chat.id) || {}).loading),
            chatRename, isRenaming, beginChatRename, commitChatRename, cancelChatRename, promptChatRename,
            toggleChatPin, confirmDeleteChat,
            chatActive,
            chatTitle: computed(() => (chatActive.value ? chatTitle(chatActive.value, t) : t('chatHistory.newChat'))),
            chatStatusLines,
            chatChanged: computed(() => active.value.messages.some((m) => isOlderThan(m, active.value.chat.stale_at))),
            chatError: computed(() => (active.value.error ? active.value.error.text : '')),
            dismissChatError: () => { active.value.error = null; },
            chatOpenError: computed(() => active.value.openError),
            retryOpenChat: () => open(active.value.chatId),
        },
    };
}
