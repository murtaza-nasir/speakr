/**
 * The shared Ambrose chat's stream and history helpers (phase 2b).
 */
import { describe, expect, it, vi } from 'vitest';

vi.mock('./render.js', () => ({
    renderAnswer: (turn) => { turn.html = `<p>${turn.content}</p>`; return turn.html; },
}));

import {
    historyOf, readEvents, upsertSegmentSource, upsertStep, useAssistantChat,
    newClientMessageId, normalizeErrorCode, chatErrorText, turnStatusText, turnFromServer, turnsFromServer,
} from './chat.js';
import { filterFields, filterSummary } from './search-in.js';

vi.mock('./render.js', () => ({
    renderAnswer: (turn) => `<p>${turn.content || ''}</p>${turn.notice
        ? `<p class="assistant-notice">${turn.notice.code}</p>` : ''}`,
}));

const NOTICE_STRINGS = {
    'chat.responseTruncated': 'The answer stopped at the output token limit.',
    'chatExport.noticeStopped': 'The answer was stopped.',
    'chat.connectionEnded': 'The connection ended before the answer was complete: {{error}}.',
    'chat.responseFailed': 'No reply',
    'chat.sources': 'Sources',
};
const tNotice = (key, vars = {}) => {
    const value = Object.prototype.hasOwnProperty.call(NOTICE_STRINGS, key) ? NOTICE_STRINGS[key] : key;
    return value.replace(/\{\{(\w+)\}\}/g, (_match, name) => (vars[name] == null ? '' : String(vars[name])));
};

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

const controlledStream = (signal) => {
    const queue = [];
    let wake = null;
    const push = (item) => {
        queue.push(item);
        if (wake) { const resume = wake; wake = null; resume(); }
    };
    const aborted = () => { const error = new Error('aborted'); error.name = 'AbortError'; return error; };
    if (signal) {
        signal.addEventListener('abort', () => {
            if (wake) { const resume = wake; wake = null; resume(); }
        });
    }
    const response = {
        ok: true,
        body: {
            getReader() {
                return {
                    read: async () => {
                        while (!queue.length) {
                            if (signal && signal.aborted) throw aborted();
                            await new Promise((resolve) => { wake = resolve; });
                        }
                        if (signal && signal.aborted) throw aborted();
                        const item = queue.shift();
                        if (item === null) return { done: true };
                        return { done: false, value: new TextEncoder().encode(item) };
                    },
                    cancel() {},
                };
            },
        },
    };
    return {
        response,
        delta: (text) => push(`data: ${JSON.stringify({ delta: text })}\n\n`),
        event: (data) => push(`data: ${JSON.stringify(data)}\n\n`),
    };
};

const streamOf = (...parts) => ({
    body: {
        getReader() {
            const chunks = parts.map((p) => new TextEncoder().encode(p));
            return { read: async () => (chunks.length ? { done: false, value: chunks.shift() } : { done: true }), cancel() {} };
        },
    },
});

describe('readEvents', () => {
    it('joins lines split across chunks and stops at the end of the stream', async () => {
        const seen = [];
        await readEvents(streamOf('data: {"delta": "Hel', 'lo"}\n\ndata: {"end_of_stream": true}\n\ndata: {"delta": "late"}\n\n'),
            (data) => { seen.push(data); return data.end_of_stream ? 'done' : undefined; });
        expect(seen).toEqual([{ delta: 'Hello' }, { end_of_stream: true }]);
    });

    it('passes the incognito route\'s [DONE]', async () => {
        const seen = [];
        await readEvents(streamOf('data: {"delta": "x"}\n\ndata: [DONE]\n\n'), (d) => { seen.push(d); return d === '[DONE]' ? 'done' : undefined; });
        expect(seen).toEqual([{ delta: 'x' }, '[DONE]']);
    });
});

describe('turn helpers', () => {
    it('updates a step by id', () => {
        const steps = [];
        upsertStep(steps, { id: 1, label: 'Searching for “budget”', status: 'running' });
        upsertStep(steps, { id: 1, status: 'done', detail: '3 matches' });
        expect(steps).toEqual([{ id: 1, label: 'Searching for “budget”', status: 'done', detail: '3 matches' }]);
    });

    it('keeps one segment source per marker', () => {
        const list = [];
        upsertSegmentSource(list, { marker: '[S1]', n: 1 });
        upsertSegmentSource(list, { marker: '[S1]', n: 1, verified: true });
        expect(list).toEqual([{ marker: '[S1]', n: 1, verified: true }]);
    });

    it('sends the history with the activity line and the numbering shown, without failed turns', () => {
        const messages = [
            { role: 'user', content: 'q1' },
            { role: 'assistant', content: 'a1', html: '<p>a1</p>', activitySummary: '1 search',
              sources: [{ n: 4, kind: 'library', recording_id: 9, title: 'Sync' }] },
            { role: 'user', content: 'q2' },
            { role: 'assistant', content: 'Error: boom', failed: true },
        ];
        expect(historyOf(messages)).toEqual([
            { role: 'user', content: 'q1' },
            { role: 'assistant', content: 'a1', activity: '1 search', sources: [{ n: 4, recording_id: 9, title: 'Sync' }] },
            { role: 'user', content: 'q2' },
        ]);
        expect(historyOf(messages, 2)).toEqual([{ role: 'user', content: 'q2' }]);
    });
});

describe('Ask page filters', () => {
    const t = (key) => ({ 'inquire.tagsCount': 'tags', 'inquire.dateRange': 'Date Range' }[key] || key);
    const filters = { selectedTags: [1, 2], selectedFolders: [], selectedSpeakers: [], selectedRecordings: [],
        dateFrom: '2026-01-01', dateTo: null };

    it('summarizes the active filters', () => {
        expect(filterSummary(filters, t)).toBe('2 tags · Date Range');
        expect(filterSummary({ ...filters, selectedTags: [], dateFrom: null }, t)).toBe('');
    });

    it('sends the keys the Ask chat route reads', () => {
        expect(filterFields(filters)).toEqual({
            filter_tags: [1, 2], filter_folders: [], filter_speakers: [], filter_recording_ids: [],
            filter_date_from: '2026-01-01', filter_date_to: null,
        });
    });
});

describe('a keyword search during an embedding outage (#723)', () => {
    // A minimal stand-in for the Vue functions the chat uses; no answer text
    // arrives, so nothing is rendered into the DOM.
    const vue = {
        ref: (value) => ({ value }),
        reactive: (o) => o,
        computed: (getter) => ({ get value() { return typeof getter === 'function' ? getter() : getter.get(); } }),
        nextTick: (fn) => Promise.resolve().then(fn),
    };
    const ask = async (...events) => {
        globalThis.window = { Vue: vue };
        const messages = vue.ref([]);
        const chat = useAssistantChat({
            messages, input: vue.ref('What was decided?'), loading: vue.ref(false), t: (key) => key,
            request: async () => ({ ok: true, ...streamOf(...events.map((e) => `data: ${JSON.stringify(e)}\n\n`)) }),
        });
        await chat.send();
        return messages.value;
    };

    it('marks the answer when the server reports a keyword search', async () => {
        const list = await ask({ search_mode: 'keyword', degraded_reason: 'embedding_api_unavailable' }, { end_of_stream: true });
        expect(list.map((m) => m.role)).toEqual(['user', 'assistant']);
        expect(list[1].keywordSearch).toBe(true);
    });

    it('leaves an answer of a semantic search unmarked', async () => {
        const list = await ask({ status: 'searching', message: 'Searching' }, { agent_step: { id: 1, label: 'Search', status: 'done' } },
            { end_of_stream: true });
        expect(list[1].keywordSearch).toBe(false);
    });
});

describe('the Copy and Download row of an answer', () => {
    const vue = {
        ref: (value) => ({ value }),
        reactive: (o) => o,
        computed: (getter) => ({ get value() { return typeof getter === 'function' ? getter() : getter.get(); } }),
        nextTick: (fn) => Promise.resolve().then(fn),
    };
    const chatOf = (list, { loading = false, toast, t = (key) => key } = {}) => {
        globalThis.window = { Vue: vue, isSecureContext: true };
        return useAssistantChat({
            messages: vue.ref(list), input: vue.ref(''), loading: vue.ref(loading), t, toast,
            request: async () => ({ ok: false }),
        });
    };
    const copyText = async (message, list, options = {}) => {
        const written = [];
        const originalNavigator = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
        Object.defineProperty(globalThis, 'navigator', {
            value: { clipboard: { writeText: async (text) => { written.push(text); } } },
            configurable: true,
            writable: true,
        });
        try {
            const chat = chatOf(list, options);
            chat.copy(message);
            await new Promise((resolve) => setTimeout(resolve, 0));
            return written;
        } finally {
            if (originalNavigator) {
                Object.defineProperty(globalThis, 'navigator', originalNavigator);
            } else {
                delete globalThis.navigator;
            }
        }
    };
    const question = { role: 'user', content: 'What was decided?' };
    const answer = { role: 'assistant', content: 'The budget.', segmentSources: [] };

    it('shows for a finished answer with text only', () => {
        const chat = chatOf([question, answer]);
        expect(chat.showActions(answer, 1)).toBe(true);
        expect(chat.showActions(question, 0)).toBe(false);
        expect(chat.showActions({ ...answer, content: '' }, 1)).toBe(false);
        expect(chat.showActions({ ...answer, content: '', notice: { code: 'truncated' } }, 1)).toBe(false);
        expect(chat.showActions({ ...answer, failed: true }, 1)).toBe(false);
        expect(chat.showActions({ ...answer, failed: true, notice: { code: 'stopped' } }, 1)).toBe(false);
    });

    it('waits while the last answer is still arriving', () => {
        const chat = chatOf([question, answer, question, answer], { loading: true });
        expect(chat.showActions(answer, 3)).toBe(false);
        // An earlier answer of the same chat keeps its row.
        expect(chat.showActions(answer, 1)).toBe(true);
    });

    it('copies the answer and says so in a toast', async () => {
        const written = [];
        const toasts = [];
        const originalNavigator = Object.getOwnPropertyDescriptor(globalThis, 'navigator');
        Object.defineProperty(globalThis, 'navigator', {
            value: { clipboard: { writeText: async (text) => { written.push(text); } } },
            configurable: true,
            writable: true,
        });
        try {
            const chat = chatOf([question, answer], { toast: (text) => toasts.push(text) });
            chat.copy(answer);
            await new Promise((resolve) => setTimeout(resolve, 0));
            expect(written).toEqual(['The budget.']);
            expect(toasts).toEqual(['messages.copiedSuccessfully']);
        } finally {
            if (originalNavigator) {
                Object.defineProperty(globalThis, 'navigator', originalNavigator);
            } else {
                delete globalThis.navigator;
            }
        }
    });

    it('copies a structured notice after the answer', async () => {
        const message = { role: 'assistant', content: 'The budget.', segmentSources: [], notice: { code: 'truncated' } };
        expect(await copyText(message, [question, message], { t: tNotice }))
            .toEqual(['The budget.\n\n⚠️ The answer stopped at the output token limit.']);
    });

    it('normalizes a confident legacy warning for copy but keeps other italic endings', async () => {
        const legacy = { role: 'assistant', content: 'Partial.\n\n_⚠️ Legacy warning._' };
        expect(await copyText(legacy, [question, legacy], { t: tNotice }))
            .toEqual(['Partial.\n\n⚠️ Legacy warning.']);
        const italic = { role: 'assistant', content: 'Answer.\n\n_Just emphasis._' };
        expect(await copyText(italic, [question, italic], { t: tNotice }))
            .toEqual(['Answer.\n\n_Just emphasis._']);
    });

    it('returns answer content and notice without Sources for Word downloads', () => {
        const marked = {
            role: 'assistant',
            content: 'The budget. [S1 "q"]',
            segmentSources: [],
            notice: { code: 'stopped' },
        };
        const chat = chatOf([question, marked], { t: tNotice });
        expect(chat.answerText(marked)).toBe('The budget. [S1 "q"]\n\n⚠️ The answer was stopped.');
        expect(chat.answerText({ role: 'assistant', content: 'Done.\n\n_⚠️ Legacy._' }))
            .toBe('Done.\n\n⚠️ Legacy.');
        expect(chat.answerText(question)).toBe('What was decided?');
        expect(chat.answerText({ role: 'assistant', content: '', notice: { code: 'stopped' } })).toBe('');
    });
});

describe('partial answer notices in send', () => {
    const vue = {
        ref: (value) => ({ value }),
        reactive: (o) => o,
        computed: (getter) => ({ get value() { return typeof getter === 'function' ? getter() : getter.get(); } }),
        nextTick: (fn) => Promise.resolve().then(fn),
    };
    const startSend = (request, { t = tNotice } = {}) => {
        globalThis.window = { Vue: vue };
        const messages = vue.ref([]);
        const input = vue.ref('What was decided?');
        const loading = vue.ref(false);
        const chat = useAssistantChat({ messages, input, loading, t, request });
        const sending = chat.send();
        return { chat, messages, loading, sending };
    };
    const streamResponse = (...events) => ({
        ok: true,
        ...streamOf(...events.map((event) => `data: ${JSON.stringify(event)}\n\n`)),
    });

    it('starts a new turn with no notice', async () => {
        const run = startSend(async () => streamResponse({ delta: 'Hello' }, { end_of_stream: true }));
        await run.sending;
        expect(run.messages.value[1].notice).toBe(null);
        expect(run.messages.value[1].content).toBe('Hello');
        expect(run.messages.value[1].content).not.toContain('⚠️');
    });

    it('sets a truncated notice on partial content without appending warning markdown', async () => {
        const run = startSend(async () => streamResponse(
            { delta: 'Partial answer' },
            { truncated: true, end_of_stream: true },
        ));
        await run.sending;
        const answer = run.messages.value[1];
        expect(answer.content).toBe('Partial answer');
        expect(answer.notice).toEqual({ code: 'truncated' });
        expect(answer.streaming).toBe(false);
        expect(answer.content).not.toContain('⚠️');
        expect(answer.html).toContain('assistant-notice');
    });

    it('does not set a truncation notice without non-whitespace content', async () => {
        const whitespace = startSend(async () => streamResponse(
            { delta: '   ' },
            { truncated: true, end_of_stream: true },
        ));
        await whitespace.sending;
        expect(whitespace.messages.value[1].content).toBe('   ');
        expect(whitespace.messages.value[1].notice).toBe(null);

        const empty = startSend(async () => streamResponse({ truncated: true, end_of_stream: true }));
        await empty.sending;
        expect(empty.messages.value.map((m) => m.role)).toEqual(['user']);
    });

    it('sets a connection notice with detail on partial content', async () => {
        const chunk = `data: ${JSON.stringify({ delta: 'Partial answer' })}\n\n`;
        const response = {
            ok: true,
            body: {
                getReader() {
                    let sent = false;
                    return {
                        read: async () => {
                            if (!sent) {
                                sent = true;
                                return { done: false, value: new TextEncoder().encode(chunk) };
                            }
                            throw new Error('socket reset');
                        },
                        cancel() {},
                    };
                },
            },
        };
        const run = startSend(async () => response);
        await run.sending;
        const answer = run.messages.value[1];
        expect(answer.content).toBe('Partial answer');
        expect(answer.notice).toEqual({ code: 'connection', detail: 'socket reset' });
        expect(answer.failed).toBe(false);
        expect(answer.content).not.toContain('⚠️');
        expect(answer.html).toContain('assistant-notice');
    });

    it('keeps a failed answer with no content free of a notice', async () => {
        const previousDocument = globalThis.document;
        globalThis.document = {
            createElement: () => ({
                className: '',
                textContent: '',
                get outerHTML() { return `<span class="${this.className}">${this.textContent}</span>`; },
            }),
        };
        try {
            const run = startSend(async () => { throw new Error('boom'); });
            await run.sending;
            const answer = run.messages.value[1];
            expect(answer.failed).toBe(true);
            expect(answer.notice).toBe(null);
            expect(answer.html).toContain('text-red-500');
        } finally {
            if (previousDocument === undefined) delete globalThis.document;
            else globalThis.document = previousDocument;
        }
    });

    it('sets a stopped notice on partial content when the user stops', async () => {
        let stream = null;
        const run = startSend(async ({ signal }) => {
            stream = controlledStream(signal);
            return stream.response;
        });
        await flush();
        stream.delta('Partial answer');
        await flush();
        run.chat.stop();
        await run.sending;
        const answer = run.messages.value[1];
        expect(answer.content).toBe('Partial answer');
        expect(answer.notice).toEqual({ code: 'stopped' });
        expect(answer.streaming).toBe(false);
        expect(run.loading.value).toBe(false);
        expect(answer.content).not.toContain('⚠️');
        expect(answer.html).toContain('assistant-notice');
    });

    it('does not create a notice-only answer when stopped without content', async () => {
        const empty = startSend(async ({ signal }) => controlledStream(signal).response);
        await flush();
        empty.chat.stop();
        await empty.sending;
        expect(empty.messages.value.map((m) => m.role)).toEqual(['user']);

        let stream = null;
        const thinking = startSend(async ({ signal }) => {
            stream = controlledStream(signal);
            return stream.response;
        });
        await flush();
        stream.event({ thinking: 'reasoning' });
        await flush();
        thinking.chat.stop();
        await thinking.sending;
        expect(thinking.messages.value[1].content).toBe('');
        expect(thinking.messages.value[1].notice).toBe(null);
    });
});

describe('persisted chat mode', () => {
    const vue = {
        ref: (value) => ({ value }),
        reactive: (o) => o,
        computed: (getter) => ({ get value() { return typeof getter === 'function' ? getter() : getter.get(); } }),
        nextTick: (fn) => Promise.resolve().then(fn),
    };
    const flush = () => new Promise((resolve) => setTimeout(resolve, 0));
    const event = (data) => `data: ${JSON.stringify(data)}\n\n`;
    const persisted = ({ request, stop, reconcile, onTurn, onError, onDone, input = 'What was decided?', messages = [] }) => {
        globalThis.window = { Vue: vue };
        const refs = { messages: vue.ref(messages), input: vue.ref(input), loading: vue.ref(false) };
        const chat = useAssistantChat({
            ...refs, t: (key) => key,
            persist: { chatId: () => 42, ensureChat: vi.fn(), request, stop, reconcile, onTurn, onError },
            onDone,
        });
        return { chat, ...refs };
    };

    it('sends only the strict body and waits for the saved event before finishing', async () => {
        let captured = null;
        const onTurn = vi.fn();
        const onDone = vi.fn();
        const request = vi.fn(async (params) => {
            captured = params;
            return streamOf(
                event({ chat: { id: 42, kind: 'recording', recording_id: 1, title: 'Budget',
                    title_source: 'auto', seq: 1, user_message_id: 11, assistant_seq: 2,
                    assistant_message_id: 22 } }),
                event({ delta: 'Hello [S1 "budget freeze"]' }),
                event({ end_of_stream: true }),
                event({ saved: true, assistant_message_id: 22, status: 'complete', seq: 2 }),
                event({ delta: ' after saved' }),
            );
        });
        const { chat, messages, input, loading } = persisted({ request, onTurn, onDone });
        await chat.send();

        expect(request).toHaveBeenCalledTimes(1);
        expect(captured.chatId).toBe(42);
        expect(Object.keys(captured.body).sort()).toEqual(['client_message_id', 'message']);
        expect(captured.body.message).toBe('What was decided?');
        expect(captured.history).toBeUndefined();
        expect(input.value).toBe('');
        expect(loading.value).toBe(false);
        expect(messages.value).toHaveLength(2);
        expect(messages.value[0]).toMatchObject({
            role: 'user', content: 'What was decided?', clientMessageId: captured.body.client_message_id,
            seq: 1, id: 11, saved: true, notSent: false,
        });
        expect(messages.value[1]).toMatchObject({
            role: 'assistant', content: 'Hello [S1 "budget freeze"]', html: '<p>Hello [S1 "budget freeze"]</p>',
            seq: 2, id: 22, status: 'complete', streaming: false, saved: true, failed: false,
        });
        expect(messages.value[1].content).not.toContain('after saved');
        expect(onTurn.mock.calls.map(([meta]) => meta.type)).toEqual(['chat', 'saved']);
        expect(onDone).toHaveBeenCalledTimes(1);
    });

    it('keeps a still-streaming replayed turn streaming and reports it to the host', async () => {
        const onTurn = vi.fn();
        const onDone = vi.fn();
        const request = vi.fn(async () => ({
            replayed: true,
            chat: { id: 42, kind: 'recording', recording_id: 1, title: 'Budget' },
            messages: [
                { seq: 1, id: 11, role: 'user', content: 'What was decided?', status: 'complete' },
                { seq: 2, id: 22, role: 'assistant', content: 'Working', status: 'streaming', sources: [], steps: [] },
            ],
        }));
        const { chat, messages } = persisted({ request, onTurn, onDone });
        await chat.send();
        const answer = messages.value[messages.value.length - 1];
        expect(answer.role).toBe('assistant');
        expect(answer.streaming).toBe(true);
        expect(answer.status).toBe('streaming');
        const replayMeta = onTurn.mock.calls.map(([meta]) => meta).find((m) => m.type === 'replayed');
        expect(replayMeta).toBeTruthy();
        expect(replayMeta.assistantMessage.streaming).toBe(true);
        expect(onDone).toHaveBeenCalledTimes(1);
    });

    it('does not mark a terminal replayed turn as streaming', async () => {
        const onTurn = vi.fn();
        const request = vi.fn(async () => ({
            replayed: true,
            chat: { id: 42, kind: 'recording', recording_id: 1 },
            messages: [
                { seq: 1, id: 11, role: 'user', content: 'What was decided?', status: 'complete' },
                { seq: 2, id: 22, role: 'assistant', content: 'Done', status: 'complete', sources: [], steps: [] },
            ],
        }));
        const { chat, messages } = persisted({ request, onTurn });
        await chat.send();
        const answer = messages.value[messages.value.length - 1];
        expect(answer.streaming).toBe(false);
        expect(answer.status).toBe('complete');
        const replayMeta = onTurn.mock.calls.map(([meta]) => meta).find((m) => m.type === 'replayed');
        expect(replayMeta.assistantMessage.streaming).toBeFalsy();
    });

    it('keeps truncated content raw and leaves the warning as UI status', async () => {
        const request = vi.fn(async () => streamOf(
            event({ chat: { id: 42, kind: 'recording', recording_id: 1, seq: 1, assistant_seq: 2 } }),
            event({ delta: 'partial' }),
            event({ end_of_stream: true, truncated: true }),
            event({ saved: true, assistant_message_id: 22, status: 'truncated', seq: 2 }),
        ));
        const { chat, messages } = persisted({ request });
        await chat.send();
        const answer = messages.value[1];
        expect(answer.content).toBe('partial');
        expect(answer.content).not.toContain('chat.responseTruncated');
        expect(answer.status).toBe('truncated');
        expect(chat.turnStatus(answer)).toBe('The reply was cut off.');
    });

    it('keeps the legacy local truncation warning when persistence is off', async () => {
        globalThis.window = { Vue: vue };
        const messages = vue.ref([]);
        const chat = useAssistantChat({
            messages, input: vue.ref('q'), loading: vue.ref(false), t: (key) => key,
            request: async () => streamOf(
                event({ delta: 'partial' }),
                event({ end_of_stream: true, truncated: true }),
            ),
        });
        await chat.send();
        expect(messages.value[1].content).toContain('partial');
        expect(messages.value[1].content).toContain('chat.responseTruncated');
    });

    it('marks an HTTP error Not sent, restores the question and reports the code', async () => {
        const onError = vi.fn();
        const onTurn = vi.fn();
        const request = vi.fn(async () => ({
            ok: false, status: 409, json: async () => ({ code: 'chat_context_stale' }),
        }));
        const { chat, messages, input, loading } = persisted({ request, onError, onTurn });
        await chat.send();
        expect(messages.value).toHaveLength(1);
        expect(messages.value[0]).toMatchObject({
            role: 'user', content: 'What was decided?', notSent: true, saved: false,
            errorCode: 'chat_context_stale',
        });
        expect(input.value).toBe('What was decided?');
        expect(loading.value).toBe(false);
        expect(onError).toHaveBeenCalledWith(expect.objectContaining({
            code: 'chat_context_stale', stage: 'send', status: 409,
        }));
        expect(onTurn).toHaveBeenCalledWith(expect.objectContaining({
            type: 'error', code: 'chat_context_stale', notSent: true, chatId: 42,
        }));
    });

    it('reconciles a network error by client_message_id and keeps the saved turn', async () => {
        let clientMessageId = null;
        const onError = vi.fn();
        const reconcile = vi.fn(async (args) => {
            clientMessageId = args.clientMessageId;
            return {
                found: true,
                chat: { id: 42, kind: 'recording', recording_id: 1 },
                messages: [
                    { seq: 1, id: 11, role: 'user', content: 'What was decided?',
                        client_message_id: args.clientMessageId, status: 'complete' },
                    { seq: 2, id: 22, role: 'assistant', content: 'Saved answer',
                        status: 'complete', sources: [] },
                ],
            };
        });
        const request = vi.fn(async ({ clientMessageId: cid }) => {
            expect(cid).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
            throw new Error('offline');
        });
        const { chat, messages, input, loading } = persisted({ request, reconcile, onError });
        await chat.send();
        expect(reconcile).toHaveBeenCalledWith(expect.objectContaining({
            chatId: 42, clientMessageId, lastSeq: 0,
        }));
        expect(input.value).toBe('');
        expect(loading.value).toBe(false);
        expect(onError).not.toHaveBeenCalled();
        expect(messages.value).toHaveLength(2);
        expect(messages.value[0]).toMatchObject({ seq: 1, id: 11, saved: true, notSent: false });
        expect(messages.value[1]).toMatchObject({
            role: 'assistant', content: 'Saved answer', seq: 2, id: 22,
            saved: true, streaming: false, status: 'complete',
        });
    });

    it('restores the question when reconciliation finds no stored message', async () => {
        const onError = vi.fn();
        const reconcile = vi.fn(async () => ({ found: false }));
        const request = vi.fn(async () => { throw new Error('offline'); });
        const { chat, messages, input } = persisted({ request, reconcile, onError });
        await chat.send();
        expect(messages.value[0]).toMatchObject({
            content: 'What was decided?', notSent: true, saved: false, errorCode: 'network_error',
        });
        expect(input.value).toBe('What was decided?');
        expect(onError).toHaveBeenCalledWith(expect.objectContaining({
            code: 'network_error', stage: 'send',
        }));
    });

    it('posts stop before aborting the stream and marks the answer stopped', async () => {
        const order = [];
        let signalRef = null;
        const stream = () => {
            const queue = [];
            let wake = null;
            const push = (item) => { queue.push(item); if (wake) { wake(); wake = null; } };
            const response = {
                ok: true,
                body: {
                    getReader() {
                        return {
                            read: async () => {
                                while (!queue.length) {
                                    if (signalRef && signalRef.aborted) {
                                        const e = new Error('aborted'); e.name = 'AbortError'; throw e;
                                    }
                                    await new Promise((resolve) => { wake = resolve; });
                                }
                                if (signalRef && signalRef.aborted) {
                                    const e = new Error('aborted'); e.name = 'AbortError'; throw e;
                                }
                                const item = queue.shift();
                                if (item === null) return { done: true };
                                return { done: false, value: new TextEncoder().encode(item) };
                            },
                            cancel() {},
                        };
                    },
                },
            };
            return { response, push, wake: () => { if (wake) { wake(); wake = null; } } };
        };
        const source = stream();
        const stop = vi.fn(async () => { order.push('stop'); });
        const request = vi.fn(async ({ signal }) => {
            signalRef = signal;
            signal.addEventListener('abort', () => { order.push('abort'); source.wake(); }, { once: true });
            return source.response;
        });
        const { chat, messages } = persisted({ request, stop });
        const sending = chat.send();
        await flush();
        source.push(event({ chat: { id: 42, kind: 'recording', recording_id: 1,
            seq: 1, assistant_seq: 2, assistant_message_id: 22 } }));
        source.push(event({ delta: 'The bud' }));
        await flush();
        await flush();
        expect(messages.value[1]).toMatchObject({ id: 22, content: 'The bud', streaming: true });

        await chat.stop();
        await sending;
        expect(order).toEqual(['stop', 'abort']);
        expect(stop).toHaveBeenCalledWith({ chatId: 42, messageId: 22 });
        expect(messages.value[1]).toMatchObject({
            content: 'The bud', status: 'stopped', streaming: false, stopRequested: true,
        });
    });
});

describe('persisted turn and error helpers', () => {
    it('converts server rows without trusting server html', () => {
        const rows = turnsFromServer([
            { seq: 1, id: 11, role: 'user', content: 'Question', client_message_id: 'cid',
                html: '<b>bad</b>', status: 'complete' },
            { seq: 2, id: 22, role: 'assistant', content: 'Answer [S1 "q"]',
                html: '<script>alert(1)</script>', sources_json: JSON.stringify([
                    { n: 4, kind: 'segment', segment_index: 1, start_time: 2, speaker: 'Dana',
                        verified: true, quote_hash: 'abc' },
                ]), steps: [{ id: 1, status: 'done' }], activity_summary: '1 search',
                keyword_search: true, status: 'stopped', stop_requested: true, error_code: null },
            { role: 'system', content: 'ignored' },
        ]);
        expect(rows).toHaveLength(2);
        expect(rows[0]).toMatchObject({
            role: 'user', content: 'Question', html: '', seq: 1, id: 11,
            clientMessageId: 'cid', saved: true,
        });
        expect(rows[1]).toMatchObject({
            role: 'assistant', content: 'Answer [S1 "q"]', html: '', seq: 2, id: 22,
            status: 'stopped', streaming: false, failed: false, stopRequested: true,
            activitySummary: '1 search', keywordSearch: true,
        });
        expect(rows[1].persistedSources).toEqual([
            { n: 4, kind: 'segment', segment_index: 1, start_time: 2, speaker: 'Dana',
                verified: true, quote_hash: 'abc' },
        ]);
        const failed = turnFromServer({ role: 'assistant', status: 'failed',
            error_code: 'budget_exceeded', content: '' });
        expect(failed).toMatchObject({ failed: true, errorCode: 'budget_exceeded' });
        expect(turnStatusText(failed, (key) => key)).toBe('The token budget was reached.');
    });

    it('normalizes codes and shows localized status rows', () => {
        expect(normalizeErrorCode('raw provider error: details')).toBe('chat_error');
        expect(normalizeErrorCode({ code: 'turn_in_progress' })).toBe('turn_in_progress');
        expect(normalizeErrorCode({ budget_exceeded: true })).toBe('budget_exceeded');
        expect(normalizeErrorCode({ name: 'AbortError' })).toBe('aborted');
        expect(chatErrorText('chat_history_disabled', () => 'Disabled locally')).toBe('Disabled locally');
        expect(chatErrorText('chat_history_disabled', (key) => key))
            .toBe('Saved chats are turned off for your account.');
        expect(chatErrorText('unknown_provider_code', (key) => key))
            .toBe('The answer could not be completed.');

        const t = (key) => ({
            'chatHistory.status.stopped': 'Stopped locally',
            'chatHistory.status.stopping': 'Stopping locally',
        }[key] || key);
        expect(turnStatusText({ role: 'assistant', status: 'streaming', stopRequested: true }, t))
            .toBe('Stopping locally');
        expect(turnStatusText({ role: 'assistant', status: 'stopped' }, t)).toBe('Stopped locally');
        expect(turnStatusText({ role: 'assistant', status: 'interrupted' }, t))
            .toBe('The reply was interrupted.');
        expect(turnStatusText({ role: 'assistant', status: 'complete' }, null)).toBe('');
        expect(turnStatusText({ role: 'assistant', status: 'streaming' }, null)).toBe('');
    });

    it('creates stable-format client message ids', () => {
        const first = newClientMessageId();
        const second = newClientMessageId();
        expect(first).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
        expect(second).toMatch(/^[A-Za-z0-9_-]{8,64}$/);
        expect(first).not.toBe(second);
    });
});
