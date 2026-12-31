/**
 * AssistantChat: the one Ambrose chat (phase 2b), used by the recording's
 * floating panel, the mobile chat tab and the Ask page. Speakr has no build
 * step, so the component is this setup function plus one Jinja partial
 * (templates/components/assistant/chat.html), shared by the main app and the
 * Ask page's app the way components/header-controls.html is.
 *
 * The host app owns the message list, the input and the loading flag (its
 * other markup reads them) and says how a question is sent; this module
 * reads the event stream (src/services/assistant_events.py), keeps each turn
 * as a timeline (steps, reasoning, answer, sources), numbers citations
 * through the whole chat (citations.js, render.js), follows the newest text
 * unless the user scrolls away, and handles Stop, copy and keys.
 *
 * With `opts.persist` (saved Ambrose chats), a question goes only to the
 * saved-chat route with a stable client_message_id, Stop posts the stop route
 * before aborting, and the stream waits for its terminal `saved` event.
 *
 * The partial reads everything from the returned object, `assistant`.
 */

import { historySources, plainAnswer, priorNumbers } from './citations.js';
import { answerContent, answerNotice } from './notices.js';
import { renderAnswer } from './render.js';

const NEAR_BOTTOM_PX = 48;

const hasText = (message) => !!message && typeof message.content === 'string' && message.content !== '';

const ERROR_FALLBACKS = {
    persistent_chats_disabled: 'Saved chats are turned off.',
    chat_history_disabled: 'Saved chats are turned off for your account.',
    chat_not_found: 'This chat could not be found.',
    turn_in_progress: 'An answer is already running in this chat.',
    chat_context_stale: 'This transcript has changed since the chat started. Start a new chat to continue.',
    chat_limit_reached: 'The chat limit was reached.',
    message_too_long: 'This question is too long.',
    no_message_provided: 'Type a question first.',
    no_transcription_for_recording: 'This recording has no usable transcript yet.',
    chat_blocked_transcription_failed: 'This recording’s transcript failed, so it cannot answer questions.',
    chat_client_not_configured: 'The language model is not configured.',
    chat_openrouter_not_configured: 'The language model is not configured.',
    not_authorized: 'You do not have access to this recording.',
    recording_not_found: 'This recording could not be found.',
    invalid_parameter: 'That request was not valid.',
    invalid_title: 'Enter a valid title.',
    invalid_client_message_id: 'The message could not be sent.',
    history_not_allowed: 'The message could not be sent.',
    inquire_disabled: 'Inquire mode is turned off.',
    llm_connection_failed: 'The language model connection failed.',
    budget_exceeded: 'The token budget was reached.',
    chat_error: 'The answer could not be completed.',
    network_error: 'The connection failed. Check your connection and try again.',
    storage_limit: 'The answer was too large to store completely.',
    stream_timeout: 'The answer timed out and was interrupted.',
    unexpected_error: 'Something went wrong. Please try again.',
};

const STATUS_FALLBACKS = {
    stopping: 'Stopping…',
    stopped: 'Stopped',
    interrupted: 'The reply was interrupted.',
    truncated: 'The reply was cut off.',
    failed: 'The reply failed.',
    notSent: 'Not sent',
    retry: 'Retry',
};

const isCode = (value) => typeof value === 'string' && /^[A-Za-z0-9_.-]{1,40}$/.test(value) &&
    !/\s/.test(value);

/** A stable identifier for one send, as the saved-chat route requires (8..64 chars). */
export function newClientMessageId() {
    try {
        const cryptoObj = (typeof globalThis !== 'undefined' && globalThis.crypto)
            || (typeof window !== 'undefined' && window.crypto);
        if (cryptoObj && typeof cryptoObj.randomUUID === 'function') {
            return cryptoObj.randomUUID();
        }
        if (cryptoObj && typeof cryptoObj.getRandomValues === 'function') {
            const bytes = new Uint8Array(16);
            cryptoObj.getRandomValues(bytes);
            return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
        }
    } catch (_) { /* fall back below */ }
    let out = '';
    while (out.length < 32) out += Math.floor(Math.random() * 0x100000000).toString(16).padStart(8, '0');
    return out.slice(0, 32);
}

/** Normalize an error/event code; raw provider error strings never become codes. */
export function normalizeErrorCode(error) {
    if (!error) return 'chat_error';
    if (typeof error === 'string') {
        if (isCode(error)) return error;
        return 'chat_error';
    }
    if (typeof error === 'object') {
        if (error.budget_exceeded) return 'budget_exceeded';
        if (isCode(error.code)) return error.code;
        if (isCode(error.errorCode)) return error.errorCode;
        if (isCode(error.error_code)) return error.error_code;
        if (error.name === 'AbortError') return 'aborted';
    }
    return 'chat_error';
}

const localized = (t, key, params) => {
    if (typeof t !== 'function') return '';
    try {
        const value = t(key, params);
        if (typeof value === 'string' && value && value !== key) return value;
    } catch (_) { /* translation unavailable */ }
    return '';
};

/** User-facing copy for a server error code, falling back to English copy. */
export function chatErrorText(code, t) {
    const normalized = normalizeErrorCode(code);
    const translated = localized(t, `chatHistory.errors.${normalized}`);
    if (translated) return translated;
    if (normalized !== 'chat_error') {
        const generic = localized(t, 'chatHistory.errors.chat_error');
        if (generic && !ERROR_FALLBACKS[normalized]) return generic;
    }
    return ERROR_FALLBACKS[normalized] || ERROR_FALLBACKS.chat_error;
}

/** The row under an assistant answer: stopping, stopped, interrupted, failed or truncated. */
export function turnStatusText(message, t) {
    if (!message || message.role !== 'assistant') return '';
    const status = message.status;
    if (status === 'streaming') {
        return message.stopRequested ? (localized(t, 'chatHistory.status.stopping') || STATUS_FALLBACKS.stopping) : '';
    }
    if (status === 'failed') {
        return chatErrorText(message.errorCode || message.error_code || 'chat_error', t);
    }
    if (status === 'stopped' || status === 'interrupted' || status === 'truncated') {
        const translated = localized(t, `chatHistory.status.${status}`);
        return translated || STATUS_FALLBACKS[status] || '';
    }
    return '';
}

/** Convert one saved-chat message into the shared turn shape; html is always rendered locally. */
export function turnFromServer(message) {
    const m = message || {};
    const role = m.role === 'user' ? 'user' : 'assistant';
    const status = typeof m.status === 'string' && m.status ? m.status : 'complete';
    if (role === 'user') {
        return {
            role: 'user',
            content: typeof m.content === 'string' ? m.content : '',
            html: '',
            seq: m.seq !== undefined ? m.seq : null,
            id: m.id !== undefined ? m.id : null,
            status,
            clientMessageId: m.client_message_id !== undefined ? m.client_message_id : null,
            saved: true,
            notSent: false,
        };
    }
    let rawSources = m.sources;
    if (!Array.isArray(rawSources) && typeof m.sources_json === 'string') {
        try {
            const parsed = JSON.parse(m.sources_json);
            if (Array.isArray(parsed)) rawSources = parsed;
        } catch (_) { rawSources = []; }
    }
    const persistedSources = (Array.isArray(rawSources) ? rawSources : [])
        .filter((s) => s && typeof s === 'object')
        .map((s) => Object.assign({}, s));
    const steps = (Array.isArray(m.steps) ? m.steps : [])
        .filter((s) => s && typeof s === 'object')
        .map((s) => Object.assign({}, s));
    return {
        role: 'assistant',
        content: typeof m.content === 'string' ? m.content : '',
        html: '',
        thinking: typeof m.thinking === 'string' ? m.thinking : '',
        thinkingExpanded: false,
        steps,
        stepsLabel: m.steps_label || m.stepsLabel || '',
        activitySummary: m.activity_summary || m.activitySummary || '',
        agentStepCount: m.agent_step_count || m.agentStepCount || 0,
        showSteps: false,
        segmentSources: [],
        persistedSources,
        sources: [],
        streaming: status === 'streaming',
        failed: status === 'failed',
        keywordSearch: !!m.keyword_search,
        seq: m.seq !== undefined ? m.seq : null,
        id: m.id !== undefined ? m.id : null,
        status,
        errorCode: m.error_code !== undefined ? m.error_code : (m.errorCode || null),
        clientMessageId: m.client_message_id !== undefined ? m.client_message_id : null,
        saved: true,
        stopRequested: !!m.stop_requested,
    };
}

/** Convert a page of saved-chat messages to turns. */
export function turnsFromServer(messages) {
    return (Array.isArray(messages) ? messages : [])
        .filter((m) => m && (m.role === 'user' || m.role === 'assistant'))
        .map(turnFromServer);
}

const csrfHeaders = () => {
    try {
        const meta = typeof document !== 'undefined' && document.querySelector
            ? document.querySelector('meta[name="csrf-token"]') : null;
        const token = meta && meta.getAttribute ? meta.getAttribute('content') : '';
        return token ? { 'X-CSRFToken': token } : {};
    } catch (_) { return {}; }
};

const shortId = (value) => {
    if (value === null || value === undefined) return null;
    if (typeof value === 'object') {
        if (value.id !== undefined && value.id !== null) return value.id;
        if (value.chatId !== undefined && value.chatId !== null) return value.chatId;
        if (value.chat_id !== undefined && value.chat_id !== null) return value.chat_id;
        return null;
    }
    if (typeof value === 'string' && /^\s*$/.test(value)) return null;
    return value;
};

/** Add or replace a step by id: 'running' first, then its result. */
export function upsertStep(steps, step) {
    if (!step || step.id === undefined) return steps;
    const at = steps.findIndex((s) => s.id === step.id);
    if (at >= 0) steps.splice(at, 1, Object.assign({}, steps[at], step));
    else steps.push(Object.assign({}, step));
    return steps;
}

/** Add or replace a segment source by its marker text. */
export function upsertSegmentSource(sources, source) {
    if (!source || typeof source.marker !== 'string' || !source.marker) return sources;
    const at = sources.findIndex((s) => s.marker === source.marker);
    if (at >= 0) sources.splice(at, 1, source);
    else sources.push(source);
    return sources;
}

/** The history a question is sent with: role, content, the activity line and the numbering shown. */
export function historyOf(messages, from = 0) {
    return (Array.isArray(messages) ? messages : []).slice(from)
        .filter((m) => (m.role === 'user' || m.role === 'assistant') && hasText(m) && !m.failed)
        .map((m) => {
            const entry = { role: m.role, content: m.content };
            if (m.role === 'assistant') {
                if (m.activitySummary) entry.activity = m.activitySummary;
                const sources = historySources(m.sources);
                if (sources) entry.sources = sources;
            }
            return entry;
        });
}

/** Read a `data: {...}` event stream, calling onEvent for each payload. */
export async function readEvents(response, onEvent) {
    const reader = response.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    const handleLine = async (line) => {
        if (!line.startsWith('data: ')) return false;
        const body = line.slice(6);
        if (!body) return false;
        let data;
        if (body === '[DONE]') data = '[DONE]';
        else {
            try { data = JSON.parse(body); } catch (_) { return false; }
        }
        return (await onEvent(data)) === 'done';
    };
    while (true) {
        const { done, value } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split('\n');
        buffer = lines.pop();
        for (const line of lines) {
            if (await handleLine(line)) { try { reader.cancel(); } catch (_) { /* closed */ } return; }
        }
    }
    if (buffer) await handleLine(buffer);
}

/**
 * opts:
 *   messages, input, loading  refs owned by the host app
 *   scroller, inputEl         optional refs for the timeline and the textarea
 *   t                         translate
 *   request({message, history, signal, thread})  -> fetch Response (the surface's route)
 *   historyFrom()             first message sent verbatim (the Ask page's memory)
 *   onEvent(data)             surface events; return true when handled
 *   onDone(thread)            after a turn (token budget refresh)
 *   isDisabled()              composer disabled
 *   timestamps                bare [00:07:35] timestamps become seek chips (panel)
 *   openRecordingId(thread)   the recording the chat is about, if any
 *   toast(message, icon)
 *   thread()                  optional: the thread shown now (the recording
 *                             chat keeps one per recording, chat-threads.js).
 *                             A thread is an object with messages, input,
 *                             loading, status, following and controller; a
 *                             turn keeps writing to the thread it started in.
 *                             Without it, the one thread is the host's refs.
 *   historyLoading            optional ref: an existing saved chat is loading
 *   persist                   saved-chat mode:
 *                             {chatId(), ensureChat(), onTurn(meta),
 *                              request?, stop?, reconcile?, onError?, isStale?}
 */
export function useAssistantChat(opts) {
    const { ref, reactive, computed, nextTick } = window.Vue;
    const { messages, input, loading, t } = opts;
    const persist = opts.persist || null;
    const persisted = !!persist;
    const scroller = opts.scroller || ref(null);
    const inputEl = opts.inputEl || ref(null);
    const following = ref(true);
    const status = ref('');
    const historyLoading = opts.historyLoading || ref(false);
    const fetchImpl = opts.fetch || ((...args) => fetch(...args));

    // The one thread over the host's refs (the Ask page), or the host's
    // current thread (the recording chat).
    const single = {
        get messages() { return messages.value; }, set messages(v) { messages.value = v; },
        get input() { return input.value; }, set input(v) { input.value = v; },
        get loading() { return loading.value; }, set loading(v) { loading.value = v; },
        get status() { return status.value; }, set status(v) { status.value = v; },
        get following() { return following.value; }, set following(v) { following.value = v; },
        controller: null,
    };
    const current = () => (opts.thread ? opts.thread() : single);
    const field = (name) => (opts.thread
        ? computed({ get: () => current()[name], set: (v) => { current()[name] = v; } })
        : ({ messages, input, loading, following, status })[name]);

    // ---------------------------------------------------------------- scrolling
    const nearBottom = () => {
        const el = scroller.value;
        if (!el) return true;
        return el.scrollHeight - el.scrollTop - el.clientHeight <= NEAR_BOTTOM_PX;
    };
    const toBottom = () => {
        const el = scroller.value;
        if (!el) return;
        requestAnimationFrame(() => { if (scroller.value) scroller.value.scrollTop = scroller.value.scrollHeight; });
    };
    // Follow the newest text while the user is at the bottom; scrolling up
    // detaches, and "Jump to latest" (or sending) follows again.
    // A thread that is not on screen keeps its own following flag and
    // never moves the timeline.
    const onScroll = () => { current().following = nearBottom(); };
    const follow = async (thread = current()) => {
        await nextTick();
        if (thread === current() && thread.following) toBottom();
    };
    const jumpToLatest = () => { current().following = true; toBottom(); };

    const focusInput = () => nextTick(() => { try { inputEl.value && inputEl.value.focus(); } catch (_) { /* gone */ } });

    // ---------------------------------------------------------------- rendering
    const renderOptions = (thread) => ({
        t, timestamps: !!opts.timestamps,
        openRecordingId: opts.openRecordingId ? opts.openRecordingId(thread) : null,
        historical: !!(thread && (thread.stale || thread.historical
            || (thread.chat && thread.chat.stale_at))),
    });
    /** Render a turn, numbering its citations after those earlier in its own list. */
    const render = (turn, list = current().messages || [], thread = current()) => {
        const index = list.indexOf(turn);
        turn.html = renderAnswer(turn, priorNumbers(list, index < 0 ? list.length : index), renderOptions(thread));
    };

    /** The answer at index (or the message itself) as plain text: citations as [n] and the sources under it. */
    const messageText = (message) => {
        if (!message) return '';
        if (message.role !== 'assistant') return message.content || '';
        const list = current().messages || [];
        const index = list.indexOf(message);
        return plainAnswer(answerContent(message), message.segmentSources,
            priorNumbers(list, index < 0 ? list.length : index), t('chat.sources'),
            answerNotice(message, t), message.persistedSources, t('chatHistory.unavailableSource'));
    };

    /** The answer content and its readable notice, without the Sources list. */
    const answerText = (message) => {
        if (!message) return '';
        if (message.role !== 'assistant') return message.content || '';
        const content = answerContent(message);
        const notice = answerNotice(message, t);
        return notice ? content + '\n\n' + notice : content;
    };

    // ---------------------------------------------------------------- sending
    const newTurn = () => reactive({
        role: 'assistant', content: '', html: '', thinking: '', thinkingExpanded: false,
        steps: [], stepsLabel: '', activitySummary: '', agentStepCount: 0, showSteps: false,
        segmentSources: [], persistedSources: [], sources: [], streaming: true, failed: false,
        keywordSearch: false, seq: null, id: null, status: 'streaming', errorCode: null,
        clientMessageId: null, saved: !persisted, stopRequested: false,
        notice: null,
    });

    const persistedFetch = ({ chatId, message, clientMessageId, signal }) => fetchImpl(`/api/chats/${chatId}/messages`, {
        method: 'POST',
        headers: Object.assign({ 'Content-Type': 'application/json' }, csrfHeaders()),
        signal,
        body: JSON.stringify({ message, client_message_id: clientMessageId }),
    });

    const defaultReconcile = async (chatId, clientMessageId, lastSeq, delayMs) => {
        const wait = Number.isFinite(delayMs) ? delayMs : 2000;
        if (wait > 0) await new Promise((resolve) => setTimeout(resolve, wait));
        const headers = Object.assign({}, csrfHeaders());
        let response = await fetchImpl(`/api/chats/${chatId}?after_seq=${lastSeq || 0}`, { headers });
        if (!response || response.ok === false) return { found: false };
        let data = null;
        try { data = await response.json(); } catch (_) { return { found: false }; }
        let messages = Array.isArray(data.messages) ? data.messages : [];
        const found = messages.some((m) => m && m.role === 'user' && m.client_message_id === clientMessageId);
        if (!found) return { found: false };
        // The server may still be answering; poll the chat until it is terminal.
        for (let attempt = 0; attempt < 30; attempt += 1) {
            const assistant = [...messages].reverse().find((m) => m && m.role === 'assistant');
            if (!assistant || assistant.status !== 'streaming') break;
            await new Promise((resolve) => setTimeout(resolve, 1000));
            response = await fetchImpl(`/api/chats/${chatId}`, { headers });
            if (!response || response.ok === false) break;
            let page = null;
            try { page = await response.json(); } catch (_) { break; }
            if (!page || !Array.isArray(page.messages)) break;
            messages = page.messages;
        }
        return { found: true, messages, chat: data.chat };
    };

    const send = async () => {
        // The thread and list this question belongs to: the reply keeps
        // arriving there after another recording opens, and a reply still
        // arriving after Clear stays out of the new list.
        const thread = current();
        const text = (thread.input || '').trim();
        if (!text || thread.loading || (opts.isDisabled && opts.isDisabled())) return;
        if (persisted && persist.isStale && persist.isStale(thread)) return;
        if (!Array.isArray(thread.messages)) thread.messages = [];

        const list = thread.messages;
        let lastSeq = 0;
        for (const m of list) {
            if (m && m.seq !== null && m.seq !== undefined && isFinite(Number(m.seq))) {
                lastSeq = Math.max(lastSeq, Number(m.seq));
            }
        }
        const history = persisted ? null : historyOf(list, opts.historyFrom ? opts.historyFrom() : 0);
        let clientMessageId = null;
        let userTurn = null;
        if (persisted) {
            clientMessageId = newClientMessageId();
            userTurn = {
                role: 'user', content: text, clientMessageId, status: 'complete',
                seq: null, id: null, saved: false, notSent: false,
            };
            list.push(userTurn);
        } else {
            list.push({ role: 'user', content: text });
        }
        thread.input = '';
        thread.loading = true;
        thread.status = '';
        thread.following = true;
        focusInput();
        follow(thread);

        let turn = null;
        let serverMeta = null;
        let chatId = null;
        let responseStarted = false;
        let replayHandled = false;
        const ensureTurn = () => {
            if (!turn) {
                turn = newTurn();
                if (persisted) {
                    if (serverMeta) {
                        if (serverMeta.assistant_seq !== undefined && serverMeta.assistant_seq !== null) turn.seq = serverMeta.assistant_seq;
                        if (serverMeta.assistant_message_id !== undefined && serverMeta.assistant_message_id !== null) turn.id = serverMeta.assistant_message_id;
                    }
                }
                list.push(turn);
            }
            return turn;
        };
        const controller = new AbortController();
        thread.controller = controller;

        const applyReconciled = (result) => {
            if (!result || !result.found) return false;
            const raw = Array.isArray(result.messages) ? result.messages : [];
            const serverUser = raw.find((m) => m && m.role === 'user' && m.client_message_id === clientMessageId)
                || [...raw].reverse().find((m) => m && m.role === 'user');
            const serverAssistant = raw.find((m) => m && m.role === 'assistant'
                && (!serverUser || Number(m.seq) > Number(serverUser.seq)))
                || [...raw].reverse().find((m) => m && m.role === 'assistant');
            if (serverUser) {
                const existingUser = list.find((m) => m && m.role === 'user' && m.clientMessageId === clientMessageId)
                    || userTurn;
                if (existingUser) {
                    if (serverUser.seq !== undefined) existingUser.seq = serverUser.seq;
                    if (serverUser.id !== undefined) existingUser.id = serverUser.id;
                    existingUser.saved = true;
                    existingUser.notSent = false;
                    existingUser.status = 'complete';
                    userTurn = existingUser;
                }
            }
            if (serverAssistant) {
                const converted = turnFromServer(serverAssistant);
                const existing = list.find((m) => m && m.role === 'assistant'
                    && ((serverAssistant.id != null && m.id === serverAssistant.id)
                        || (serverAssistant.seq != null && m.seq === serverAssistant.seq)));
                if (existing) {
                    Object.assign(existing, converted);
                    turn = existing;
                } else if (turn && list.indexOf(turn) >= 0 && turn.id == null && turn.seq == null) {
                    const at = list.indexOf(turn);
                    list.splice(at, 1, converted);
                    turn = converted;
                } else {
                    list.push(converted);
                    turn = converted;
                }
                try { render(turn, list, thread); } catch (_) { /* DOM not available */ }
            }
            return true;
        };

        const onEvent = async (data) => {
            if (data === '[DONE]') return 'done';
            if (typeof data !== 'object' || data === null) return undefined;
            if (opts.onEvent && opts.onEvent(data)) return undefined;

            // Saved chats: the leading chat metadata and the terminal saved event.
            if (persisted && data.chat && typeof data.chat === 'object') {
                serverMeta = data.chat;
                if (serverMeta.id !== undefined && serverMeta.id !== null && chatId == null) chatId = serverMeta.id;
                if (userTurn) {
                    if (serverMeta.seq !== undefined && serverMeta.seq !== null) userTurn.seq = serverMeta.seq;
                    if (serverMeta.user_message_id !== undefined && serverMeta.user_message_id !== null) userTurn.id = serverMeta.user_message_id;
                }
                if (turn) {
                    if (serverMeta.assistant_seq !== undefined && serverMeta.assistant_seq !== null) turn.seq = serverMeta.assistant_seq;
                    if (serverMeta.assistant_message_id !== undefined && serverMeta.assistant_message_id !== null) turn.id = serverMeta.assistant_message_id;
                }
                if (persist.onTurn) {
                    persist.onTurn({
                        type: 'chat', chatId: shortId(serverMeta.id) || chatId, chat: serverMeta,
                        title: serverMeta.title, titleSource: serverMeta.title_source,
                        seq: serverMeta.seq, assistantSeq: serverMeta.assistant_seq,
                        userMessageId: serverMeta.user_message_id,
                        assistantMessageId: serverMeta.assistant_message_id,
                        clientMessageId, userMessage: userTurn, assistantMessage: turn, thread,
                    });
                }
                return undefined;
            }
            if (persisted && data.saved) {
                const tr = ensureTurn();
                if (data.assistant_message_id !== undefined && data.assistant_message_id !== null) tr.id = data.assistant_message_id;
                if (data.seq !== undefined && data.seq !== null) tr.seq = data.seq;
                tr.status = data.status || (tr.errorCode ? 'failed' : 'complete');
                tr.streaming = false;
                tr.saved = true;
                tr.failed = tr.status === 'failed';
                if (userTurn) userTurn.saved = true;
                if (persist.onTurn) {
                    persist.onTurn({
                        type: 'saved', saved: true, chatId, status: tr.status,
                        messageId: tr.id, seq: tr.seq,
                        assistantMessage: tr, userMessage: userTurn,
                        clientMessageId, thread,
                    });
                }
                return 'done';
            }

            if (data.agent_step) {
                upsertStep(ensureTurn().steps, data.agent_step);
                follow(thread);
            }
            if (data.agent_summary) {
                const s = data.agent_summary;
                const tr = ensureTurn();
                tr.stepsLabel = s.label || '';
                tr.activitySummary = s.line || '';
                tr.agentStepCount = s.steps || 0;
            }
            if (data.status && data.message) thread.status = data.message;
            // The embeddings were unavailable: the library search ran as a
            // keyword search, and the answer says so (#723).
            if (data.search_mode === 'keyword') ensureTurn().keywordSearch = true;
            if (data.thinking) {
                const tr = ensureTurn();
                tr.thinking = tr.thinking ? tr.thinking + '\n\n' + data.thinking : data.thinking;
                follow(thread);
            }
            // A segment citation arrives before the text that carries it.
            if (data.source) upsertSegmentSource(ensureTurn().segmentSources, data.source);
            const delta = data.delta || data.content;
            if (typeof delta === 'string' && delta) {
                const tr = ensureTurn();
                tr.content += delta;
                render(tr, list, thread);
                follow(thread);
            }
            if (data.end_of_stream) {
                if (persisted) {
                    // The saved event follows the end of the stream; wait for it.
                    if (data.truncated && turn) turn.status = 'truncated';
                    return undefined;
                }
                // The provider's output-token limit: keep the partial answer
                // and mark it as truncated (#349).
                if (data.truncated && turn && typeof turn.content === 'string' && turn.content.trim()) {
                    turn.notice = { code: 'truncated' };
                    render(turn, list, thread);
                }
                return 'done';
            }
            if (data.error) {
                if (persisted) {
                    const tr = ensureTurn();
                    tr.status = 'failed';
                    tr.failed = true;
                    tr.errorCode = normalizeErrorCode(data);
                    tr.streaming = false;
                    if (persist.onError) {
                        persist.onError({ code: tr.errorCode, text: chatErrorText(tr.errorCode, t), stage: 'stream', thread });
                    }
                    return undefined;
                }
                throw new Error(data.budget_exceeded ? t('adminDashboard.tokenBudgetExceeded') : data.error);
            }
            return undefined;
        };

        try {
            let response;
            if (persisted) {
                let rawId = persist.chatId ? await persist.chatId(thread) : null;
                chatId = shortId(rawId);
                if (!chatId && persist.ensureChat) chatId = shortId(await persist.ensureChat(thread));
                if (!chatId) {
                    const err = new Error(chatErrorText('chat_not_found', t));
                    err.code = 'chat_not_found';
                    err.isHttp = true;
                    throw err;
                }
                const requestFn = persist.request || opts.request || persistedFetch;
                response = await requestFn({
                    chatId, message: text, clientMessageId, signal: controller.signal, thread,
                    body: { message: text, client_message_id: clientMessageId },
                });
            } else {
                response = await opts.request({ message: text, history, signal: controller.signal, thread });
            }
            const explicitFailure = response && (response.ok === false
                || (typeof response.status === 'number' && response.status >= 400));
            if (explicitFailure) {
                let body = {};
                if (typeof response.json === 'function') {
                    try { body = await response.json(); } catch (_) { body = {}; }
                } else if (response && typeof response === 'object') {
                    body = response.body && typeof response.body === 'object' ? response.body : response;
                }
                const code = normalizeErrorCode(body && (body.code || body.errorCode)) === 'chat_error'
                    ? (response.status === 409 ? 'chat_error' : normalizeErrorCode(body && body.code))
                    : normalizeErrorCode(body && body.code);
                const err = new Error(chatErrorText(code, t));
                err.code = code;
                err.status = response.status;
                err.isHttp = true;
                throw err;
            }
            responseStarted = true;
            if (userTurn) userTurn.saved = true;

            if (persisted && response) {
                const contentType = response.headers && typeof response.headers.get === 'function'
                    ? (response.headers.get('content-type') || '') : '';
                const isReplay = response.replayed === true
                    || /application\/json/i.test(contentType)
                    || (typeof response.json === 'function' && !response.body);
                if (isReplay) {
                    let data = response;
                    if (typeof response.json === 'function' && !response.replayed) {
                        try { data = await response.json(); } catch (_) { data = {}; }
                    }
                    if (data && data.replayed) {
                        const converted = turnsFromServer(data.messages || []);
                        const userIndex = list.indexOf(userTurn);
                        if (converted.length) {
                            if (userIndex >= 0) list.splice(userIndex, 1, ...converted);
                            else list.push(...converted);
                            for (const item of converted) {
                                if (item.role === 'assistant') {
                                    try { render(item, list, thread); } catch (_) { /* DOM unavailable */ }
                                }
                                if (item.role === 'user' && item.clientMessageId === clientMessageId) userTurn = item;
                            }
                            turn = [...converted].reverse().find((m) => m.role === 'assistant') || null;
                        }
                        replayHandled = true;
                        if (persist.onTurn) {
                            persist.onTurn({
                                type: 'replayed', replayed: true,
                                chatId: (data.chat && data.chat.id !== undefined) ? shortId(data.chat.id) : chatId,
                                chat: data.chat || null, messages: data.messages || [],
                                clientMessageId, userMessage: userTurn,
                                assistantMessage: turn, thread,
                            });
                        }
                        return;
                    }
                }
            }
            if (persisted && response && !response.body) {
                // A transport double without a stream: the turn is complete.
                const tr = ensureTurn();
                tr.status = 'complete';
                tr.saved = true;
                return;
            }
            await readEvents(response, onEvent);
        } catch (error) {
            if (error && error.name === 'AbortError') {
                // Stop: keep what arrived and mark a partial answer as stopped.
                if (persisted && turn) {
                    if (turn.streaming || turn.status === 'streaming') {
                        turn.status = turn.stopRequested ? 'stopped' : 'interrupted';
                    }
                    turn.streaming = false;
                } else if (turn && typeof turn.content === 'string' && turn.content.trim()) {
                    turn.notice = { code: 'stopped' };
                    render(turn, list, thread);
                }
            } else if (persisted) {
                const code = error && error.isHttp
                    ? normalizeErrorCode(error.code || 'chat_error')
                    : 'network_error';
                if (error && error.isHttp) {
                    if (userTurn) {
                        userTurn.notSent = true;
                        userTurn.saved = false;
                        userTurn.errorCode = code;
                    }
                    if (!thread.input) thread.input = text;
                    if (persist.onError) {
                        persist.onError({ code, text: chatErrorText(code, t), stage: 'send', status: error.status, thread });
                    }
                    if (persist.onTurn) {
                        persist.onTurn({
                            type: 'error', chatId, code, notSent: true,
                            userMessage: userTurn, clientMessageId, thread,
                        });
                    }
                } else {
                    let reconciled = null;
                    if (chatId) {
                        try {
                            const args = { chatId, clientMessageId, lastSeq, delayMs: persist.reconcileDelayMs };
                            reconciled = persist.reconcile
                                ? await persist.reconcile(args)
                                : await defaultReconcile(chatId, clientMessageId, lastSeq, persist.reconcileDelayMs);
                        } catch (_) { reconciled = null; }
                    }
                    const accepted = responseStarted || (userTurn && userTurn.saved);
                    const kept = reconciled && reconciled.found ? applyReconciled(reconciled) : false;
                    if (kept) {
                        if (userTurn) userTurn.notSent = false;
                    } else if (accepted) {
                        const tr = ensureTurn();
                        if (tr.status === 'streaming') tr.status = 'interrupted';
                        tr.errorCode = code === 'chat_error' ? 'network_error' : code;
                        tr.streaming = false;
                        if (persist.onError) {
                            persist.onError({ code: 'network_error', text: chatErrorText('network_error', t), stage: 'stream', thread });
                        }
                        if (persist.onTurn) {
                            persist.onTurn({
                                type: 'error', chatId, code: 'network_error', notSent: false,
                                assistantMessage: tr, clientMessageId, thread,
                            });
                        }
                    } else {
                        if (userTurn) {
                            userTurn.notSent = true;
                            userTurn.saved = false;
                            userTurn.errorCode = 'network_error';
                        }
                        if (!thread.input) thread.input = text;
                        if (persist.onError) {
                            persist.onError({ code: 'network_error', text: chatErrorText('network_error', t), stage: 'send', thread });
                        }
                        if (persist.onTurn) {
                            persist.onTurn({
                                type: 'error', chatId, code: 'network_error', notSent: true,
                                userMessage: userTurn, clientMessageId, thread,
                            });
                        }
                    }
                }
            } else {
                // Keep a partial answer and mark the connection-ended notice
                // (#282); with nothing yet, the error is the answer.
                const tr = ensureTurn();
                const reason = (error && error.message) || t('chat.responseFailed');
                if ((tr.content || '').trim()) {
                    tr.content = tr.content.trim();
                    tr.notice = { code: 'connection', detail: reason };
                    render(tr, list, thread);
                } else {
                    tr.failed = true;
                    tr.notice = null;
                    tr.content = t('chat.errorWithMessage', { error: reason });
                    const span = document.createElement('span');
                    span.className = 'text-red-500';
                    span.textContent = tr.content;
                    tr.html = span.outerHTML;
                }
            }
        } finally {
            if (turn) {
                if (persisted && !replayHandled) {
                    if (turn.status === 'streaming' && !turn.saved) {
                        turn.status = turn.stopRequested ? 'stopped'
                            : (turn.errorCode ? 'failed' : 'complete');
                    }
                    turn.streaming = false;
                } else if (!persisted) {
                    turn.streaming = false;
                }
            }
            thread.loading = false;
            thread.status = '';
            if (thread.controller === controller) thread.controller = null;
            follow(thread);
            if (thread === current()) focusInput();
            if (opts.onDone) opts.onDone(thread);
        }
    };

    const stopRoute = async ({ chatId, messageId }) => {
        if (!chatId || messageId === null || messageId === undefined) return null;
        return fetchImpl(`/api/chats/${chatId}/stop`, {
            method: 'POST',
            headers: Object.assign({ 'Content-Type': 'application/json' }, csrfHeaders()),
            body: JSON.stringify({ message_id: messageId }),
            keepalive: true,
        });
    };

    /** Stop the answer arriving in the thread on screen. */
    const stop = () => {
        const thread = current();
        const list = thread.messages || [];
        const streamingTurn = [...list].reverse().find((m) => m && m.role === 'assistant' && m.streaming);
        if (!persisted) {
            if (thread.controller) thread.controller.abort();
            return;
        }
        if (streamingTurn) {
            streamingTurn.stopRequested = true;
            if (!streamingTurn.status) streamingTurn.status = 'streaming';
        }
        const controller = thread.controller;
        return (async () => {
            let chatId = null;
            try { chatId = shortId(persist.chatId ? await persist.chatId(thread) : null); } catch (_) { chatId = null; }
            if (persist.onTurn && streamingTurn) {
                try {
                    persist.onTurn({ type: 'stopping', chatId, assistantMessage: streamingTurn, stopRequested: true });
                } catch (_) { /* host callback failed */ }
            }
            try {
                const messageId = streamingTurn && streamingTurn.id !== null && streamingTurn.id !== undefined
                    ? streamingTurn.id : null;
                if (persist.stop) {
                    const stopParams = { chatId, messageId };
                    if (opts.thread) stopParams.thread = thread;
                    await persist.stop(stopParams);
                } else if (chatId && messageId !== null) {
                    await stopRoute({ chatId, messageId });
                }
            } catch (_) {
                /* Abort below still stops the local fetch. */
            } finally {
                if (controller) {
                    try { controller.abort(); } catch (_) { /* gone */ }
                }
            }
        })();
    };

    /** Retry a question marked Not sent: put it back in the composer and send again. */
    const retry = (message) => {
        const thread = current();
        const list = thread.messages || [];
        const at = list.indexOf(message);
        if (at < 0) return undefined;
        if (message.notSent) list.splice(at, 1);
        thread.input = message.content || '';
        return send();
    };

    const notSentText = () => localized(t, 'chatHistory.status.notSent') || STATUS_FALLBACKS.notSent;
    const retryLabel = () => localized(t, 'chatHistory.retry') || STATUS_FALLBACKS.retry;
    const continueHint = (message) => {
        if (!message || message.role !== 'assistant' || message.status !== 'interrupted') return '';
        return localized(t, 'chatHistory.status.continueHint') || 'Continue with a new question';
    };

    const onKeydown = (event) => {
        if (event.key !== 'Enter' || event.ctrlKey || event.shiftKey || event.isComposing) return;
        event.preventDefault();
        send();
    };

    // ---------------------------------------------------------------- timeline
    /** A marker or chip with data-seek plays the open recording from there. */
    const onTimelineClick = (event) => {
        const chip = event.target.closest && event.target.closest('[data-seek]');
        if (!chip) return;
        const seconds = parseInt(chip.dataset.seek, 10);
        if (!isFinite(seconds)) return;
        // The detail view's player streams from /audio/; incognito uses a
        // blob URL, so fall back to any media element on the page.
        const all = [...document.querySelectorAll('audio, video')];
        const media = all.find((el) => ((el.currentSrc || el.src || '').includes('/audio/')))
            || all.find((el) => (el.currentSrc || el.src));
        if (!media) return;
        media.currentTime = isFinite(media.duration) ? Math.min(seconds, Math.max(0, media.duration - 1)) : seconds;
        media.play().catch(() => {});
    };

    const isLast = (index) => index === (current().messages || []).length - 1;
    /** Copy and Download wait until the answer has finished. */
    const showActions = (message, index) => message.role === 'assistant' && hasText(message) && !message.failed &&
        !(current().loading && isLast(index));
    /** The steps list is open while a turn runs, then folds into its steps line. */
    const stepsOpen = (message) => !!message.streaming || !!message.showSteps;
    const runningLabel = computed(() => {
        const thread = current();
        const list = thread.messages || [];
        const last = list[list.length - 1];
        const steps = last && last.role === 'assistant' ? last.steps : [];
        const running = [...(steps || [])].reverse().find((s) => s.status === 'running');
        return (running && running.label) || thread.status || t('chat.thinking');
    });
    /** The thinking row: while waiting for the answer's first words. */
    const waiting = computed(() => {
        const thread = current();
        if (!thread.loading) return false;
        const list = thread.messages || [];
        const last = list[list.length - 1];
        return !(last && last.role === 'assistant' && hasText(last));
    });

    const copy = (message, event) => {
        const text = messageText(message);
        const button = event && event.currentTarget;
        const flash = () => {
            if (!button) return;
            button.classList.add('copy-success');
            const original = button.innerHTML;
            button.innerHTML = '<i class="fas fa-check"></i>';
            setTimeout(() => { button.classList.remove('copy-success'); button.innerHTML = original; }, 1500);
        };
        const fallback = () => {
            try {
                const area = document.createElement('textarea');
                area.value = text;
                area.style.position = 'fixed';
                area.style.left = '-999999px';
                area.style.top = '-999999px';
                document.body.appendChild(area);
                area.focus();
                area.select();
                const ok = document.execCommand('copy');
                document.body.removeChild(area);
                if (ok) { opts.toast && opts.toast(t('messages.copiedSuccessfully')); flash(); }
                else opts.toast && opts.toast(t('messages.copyNotSupported'), 'fa-exclamation-circle');
            } catch (err) {
                opts.toast && opts.toast(t('messages.copyFailed') + ': ' + err.message, 'fa-exclamation-circle');
            }
        };
        if (navigator.clipboard && window.isSecureContext) {
            navigator.clipboard.writeText(text)
                .then(() => { opts.toast && opts.toast(t('messages.copiedSuccessfully')); flash(); })
                .catch(fallback);
        } else {
            fallback();
        }
    };

    return reactive({
        messages: field('messages'), input: field('input'), loading: field('loading'),
        following: field('following'), status: field('status'), runningLabel, waiting,
        historyLoading,
        disabled: computed(() => !!(opts.isDisabled && opts.isDisabled())),
        setScroller: (el) => { scroller.value = el; },
        setInput: (el) => { inputEl.value = el; },
        send, stop, retry, onKeydown, onScroll, jumpToLatest, onTimelineClick,
        showActions, stepsOpen, messageText, answerText, copy, render,
        turnStatus: (message) => turnStatusText(message, t),
        notSentText, retryLabel, continueHint,
        rerenderCurrent: () => {
            const thread = current();
            const list = thread.messages || [];
            for (let i = 0; i < list.length; i += 1) {
                const m = list[i];
                if (m && m.role === 'assistant' && typeof m.content === 'string' && m.content) {
                    try { render(m, list, thread); } catch (_) { /* renderer unavailable */ }
                }
            }
        },
        scrollToBottom: toBottom, focusInput,
    });
}
