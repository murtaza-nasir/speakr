/**
 * Ask Ambrose saved chats: pure helpers for loading a saved Ask chat,
 * restoring its memory divider and context meter, and choosing the
 * polling window. Generic chat list, grouping, title and debounce helpers
 * live in modules/utils/chat-history-ui.js.
 */

import { turnsFromServer } from '../modules/assistant/chat.js';
import { priorNumbers, sourceAvailable, sourceTitle } from '../modules/assistant/citations.js';
import { renderAnswer } from '../modules/assistant/render.js';

/**
 * Convert saved-chat messages to the shared AssistantChat turn shape and
 * render their answer HTML locally. `render(turn, turns, index)` may be
 * supplied; outside a browser no HTML is rendered so the conversion stays
 * usable in node tests.
 */
export function savedTurnsFromServer(rawMessages, options = {}) {
    const turns = turnsFromServer(rawMessages);
    const render = options && typeof options.render === 'function' ? options.render : null;
    const translate = options && typeof options.t === 'function' ? options.t : (key) => key;
    if (options && options.render === false) return turns;
    for (let index = 0; index < turns.length; index += 1) {
        const turn = turns[index];
        if (!turn || turn.role !== 'assistant') continue;
        try {
            if (render) {
                render(turn, turns, index);
            } else if (typeof document !== 'undefined') {
                turn.html = renderAnswer(turn, priorNumbers(turns, index), {
                    t: translate, timestamps: false, openRecordingId: null,
                });
            }
        } catch (_) { /* rendering unavailable (node tests) */ }
    }
    return turns;
}

/**
 * The divider and memory state of a loaded saved chat.
 *
 * `memory_start_seq` is the first verbatim message seq the server still sends
 * to the model. When the newest loaded page starts after it, the summarized
 * block sits above the loaded range and gets a pinned divider at the top.
 */
export function memoryStateFromChat(chat, messages, previous = null) {
    const keepOpen = !!(previous && previous.showMemory);
    const empty = { memory: '', fromIndex: 0, dividerIndex: -1, showMemory: keepOpen, pinned: false };
    if (!chat || typeof chat !== 'object') return empty;
    const memory = typeof chat.memory === 'string' ? chat.memory : '';
    const rawStart = chat.memory_start_seq;
    if (rawStart === null || rawStart === undefined || rawStart === '' ||
            !Number.isFinite(Number(rawStart))) {
        return { memory, fromIndex: 0, dividerIndex: -1, showMemory: keepOpen, pinned: false };
    }
    const startSeq = Number(rawStart);
    const list = Array.isArray(messages) ? messages : [];
    if (list.length === 0) {
        return { memory, fromIndex: 0, dividerIndex: -1, showMemory: keepOpen, pinned: false };
    }
    let firstIndex = -1;
    for (let index = 0; index < list.length; index += 1) {
        const message = list[index];
        if (!message || message.seq === null || message.seq === undefined || message.seq === '') continue;
        const seq = Number(message.seq);
        if (!Number.isFinite(seq)) continue;
        if (seq >= startSeq) {
            firstIndex = index;
            break;
        }
    }
    if (firstIndex < 0) {
        // Every loaded message is before the verbatim range (an older page).
        return { memory, fromIndex: list.length, dividerIndex: -1, showMemory: keepOpen, pinned: false };
    }
    if (firstIndex === 0) {
        const firstSeq = Number(list[0] && list[0].seq);
        if (Number.isFinite(firstSeq) && firstSeq > startSeq) {
            return { memory, fromIndex: 0, dividerIndex: -1, showMemory: keepOpen, pinned: true };
        }
        return { memory, fromIndex: 0, dividerIndex: 0, showMemory: keepOpen, pinned: false };
    }
    return { memory, fromIndex: firstIndex, dividerIndex: firstIndex, showMemory: keepOpen, pinned: false };
}

/** Apply a live `context_compacted` event the same way the legacy Ask page does. */
export function memoryStateAfterCompaction(previous, messagesLength, sentFromIndex, data) {
    const previousState = previous && typeof previous === 'object' ? previous : {};
    const kept = Math.max(0, Number(data && data.keep_last) || 0);
    const length = Number(messagesLength) || 0;
    const sentFrom = Math.max(0, Number(sentFromIndex) || 0);
    const newFrom = Math.max(sentFrom, length - 1 - kept);
    return Object.assign({}, previousState, {
        memory: data && typeof data.memory === 'string' ? data.memory : (previousState.memory || ''),
        fromIndex: newFrom,
        dividerIndex: newFrom,
        pinned: false,
    });
}

/**
 * The library sources of one answer for the Word download, as {n, title, url}
 * in shown order. Unavailable or untitled library sources are omitted: there
 * is no live recording to link to and never an internal recording id.
 */
export function libraryDownloadSources(message) {
    if (!message || message.role !== 'assistant') return undefined;
    const rendered = Array.isArray(message.sources) && message.sources.length
        ? message.sources
        : (Array.isArray(message.persistedSources) ? message.persistedSources : []);
    const library = rendered.filter((s) => s && s.kind === 'library'
        && s.recording_id !== null && s.recording_id !== undefined
        && sourceAvailable(s) && sourceTitle(s));
    if (!library.length) return undefined;
    return library.map((s) => ({ n: s.n, title: sourceTitle(s), url: '/recordings/' + s.recording_id }));
}

/**
 * Convert one saved Ask chat page to turns and restore its memory/context state.
 * `options.turns` may carry turns the chat store already converted and
 * rendered, so opening a saved chat converts and renders only once.
 */
export function hydrateAskChat(chat, rawMessages, options = {}) {
    const turns = options && Array.isArray(options.turns)
        ? options.turns
        : savedTurnsFromServer(rawMessages, options);
    const memoryState = memoryStateFromChat(chat, turns, options.previousMemory || null);
    const rawUsage = Number(chat && chat.context_usage);
    const contextUsage = Number.isFinite(rawUsage) ? Math.max(0, Math.min(100, rawUsage)) : 0;
    return { messages: turns, memoryState, contextUsage };
}

/** True while the loaded chat has an active or streaming assistant row. */
export function hasActiveStream(chat, messages) {
    if (chat && chat.has_active_stream) return true;
    return (Array.isArray(messages) ? messages : []).some((message) =>
        message && message.role === 'assistant' && message.streaming);
}

/**
 * The `after_seq` for polling the open chat: include the streaming assistant
 * row itself so its changed partial content is fetched again, else everything
 * after the newest loaded seq.
 */
export function pollAfterSeq(messages) {
    const list = Array.isArray(messages) ? messages : [];
    for (let index = list.length - 1; index >= 0; index -= 1) {
        const message = list[index];
        if (!message || message.role !== 'assistant' || !message.streaming) continue;
        if (message.seq === null || message.seq === undefined || message.seq === '') continue;
        const seq = Number(message.seq);
        if (Number.isFinite(seq)) return Math.max(0, seq - 1);
    }
    let newest = 0;
    for (const message of list) {
        if (!message || message.seq === null || message.seq === undefined || message.seq === '') continue;
        const seq = Number(message.seq);
        if (Number.isFinite(seq)) newest = Math.max(newest, seq);
    }
    return newest;
}
