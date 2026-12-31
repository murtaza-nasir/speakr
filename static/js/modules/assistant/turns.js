/**
 * The messages of a saved Ambrose chat as the turns the shared chat shows
 * (chat.js), the texts of its error codes, and the state an answer ended in.
 * Pure functions; the answer's html is rendered in the browser (render.js).
 */

import { noticeSentence } from './notices.js';

// States of a partial answer; each is a notice of notices.js, so the chat,
// copy, downloads and notes all say the same.
const PARTIAL = new Set(['stopped', 'interrupted', 'truncated']);

/** An answer before its first event. */
export const blankTurn = () => ({
    role: 'assistant', content: '', html: '', thinking: '', thinkingExpanded: false,
    steps: [], stepsLabel: '', activitySummary: '', agentStepCount: 0, showSteps: false,
    segmentSources: [], sources: [], streaming: true, failed: false, keywordSearch: false,
    notice: null,
});

/** Set how a saved answer stands: the status of its row on the server. */
export function setStatus(turn, status, errorCode = null) {
    turn.streaming = status === 'streaming';
    turn.failed = status === 'failed';
    turn.errorCode = turn.failed ? errorCode || turn.errorCode || 'chat_error' : null;
    turn.notice = PARTIAL.has(status) ? { code: status } : null;
    return turn;
}

/** One message of GET /api/chats/<id> as a turn. */
export function turnFromServer(message) {
    const shared = {
        id: message.id, seq: message.seq, createdAt: message.created_at || null,
        content: message.content || '',
    };
    if (message.role === 'user') {
        return { role: 'user', ...shared, clientMessageId: message.client_message_id || null, notSent: false };
    }
    // `stored`: the number n was given by the server and stays (citations.js)
    const sources = (message.sources || []).map((source) => ({ ...source, stored: true }));
    return setStatus({
        ...blankTurn(),
        ...shared,
        thinking: message.thinking || '',
        steps: message.steps || [],
        stepsLabel: message.steps_label || '',
        activitySummary: message.activity_summary || '',
        agentStepCount: message.agent_step_count || 0,
        keywordSearch: !!message.keyword_search,
        segmentSources: sources.filter((source) => source.kind === 'segment'),
        librarySources: sources.filter((source) => source.kind === 'library'),
        stopRequested: !!message.stop_requested,
    }, message.status, message.error_code);
}

/** Whether an answer was written before the transcript changed at `staleAt`. */
export const isOlderThan = (turn, staleAt) => !!(staleAt && turn.createdAt
    && Date.parse(turn.createdAt) < Date.parse(staleAt));

/** The identifier of one question; sending it again never stores the question twice. */
export const newClientMessageId = () => Array.from(crypto.getRandomValues(new Uint8Array(16)),
    (byte) => byte.toString(16).padStart(2, '0')).join('');

/** The text of an error code: the chat's own, else the server's, else `otherwise`. */
export function chatErrorText(code, t, otherwise = t('chatHistory.errors.chat_error')) {
    for (const key of [`chatHistory.errors.${code}`, `server.apiError.${code}`]) {
        const text = t(key);
        if (text && text !== key) return text;
    }
    return otherwise;
}

/**
 * The line under an answer: that it is being stopped, why it failed, or how
 * it ended when no text arrived. With text, the notice is part of the answer.
 */
export function turnStatusText(message, t) {
    if (message.role !== 'assistant') return '';
    if (message.streaming) return message.stopRequested ? t('chatHistory.status.stopping') : '';
    if (message.failed && message.errorCode) return chatErrorText(message.errorCode, t);
    return message.content ? '' : noticeSentence(message.notice, t, { saved: true });
}
