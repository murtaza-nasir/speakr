/** Requests to /api/chats and their errors, for saved-chats.js and chat-import.js. */

import { csrfHeaders } from '../csrf.js';

export class ChatError extends Error {
    constructor(code, status = 0, text = '') {
        super(text || code);
        this.code = code;       // the server's code, 'network_error' or 'aborted'
        this.status = status;   // 0 when no answer arrived
        this.text = text;       // the server's message in the user's language
    }
}

export const asChatError = (error) => (error instanceof ChatError ? error
    : new ChatError(error && error.name === 'AbortError' ? 'aborted' : 'network_error'));

/** A request to /api/chats. Resolves to the JSON, or to the response with `stream`. */
export async function requestChats(method, path, body, { signal, keepalive, stream = false } = {}) {
    try {
        const response = await fetch(path, {
            method, signal, keepalive,
            headers: csrfHeaders(body ? { 'Content-Type': 'application/json' } : {}),
            body: body && JSON.stringify(body),
        });
        if (!response.ok) {
            const data = await response.json().catch(() => ({}));
            const code = data.code || (data.budget_exceeded ? 'budget_exceeded' : 'chat_error');
            throw new ChatError(code, response.status, data.error);
        }
        return stream ? response : await response.json();
    } catch (error) {
        throw asChatError(error);
    }
}
