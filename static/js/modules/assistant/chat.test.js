/**
 * The shared Ambrose chat's stream and history helpers (phase 2b).
 */
import { describe, expect, it, vi } from 'vitest';
import { historyOf, readEvents, upsertSegmentSource, upsertStep, useAssistantChat } from './chat.js';
import { filterFields, filterSummary } from './search-in.js';

vi.mock('./render.js', () => ({
    renderAnswer: (turn) => `<p>${turn.content || ''}</p>${turn.notice
        ? `<p class="assistant-notice">${turn.notice.code}</p>` : ''}`,
}));

const NOTICE_STRINGS = {
    'chatExport.noticeTruncated': 'The answer stopped at the output token limit.',
    'chatExport.noticeStopped': 'The answer was stopped.',
    'chatExport.noticeConnection': 'The connection ended before the answer was complete: {{detail}}.',
    'chatExport.noticeConnectionNoDetail': 'The connection ended before the answer was complete.',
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
