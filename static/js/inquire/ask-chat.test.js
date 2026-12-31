/**
 * Saved chats on the Ask page: filters, the memory of older turns, and the
 * recordings of a download (ask-chat.js).
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { applyContextEvent, downloadSources, memoryDividerIndex, useAskChats } from './ask-chat.js';
import { useAssistantChat } from '../modules/assistant/chat.js';
import { filterFields, filterStateFromFields, useSearchIn } from '../modules/assistant/search-in.js';
import { installPage, settle, t, tc } from '../modules/composables/__tests__/chats-harness.js';

vi.mock('../modules/assistant/render.js', () => ({ renderAnswer: (turn) => `<p>${turn.content}</p>` }));

describe('saved filters', () => {
    it('go to the filter column and back', () => {
        const fields = {
            filter_tags: [3, 5], filter_folders: [9], filter_speakers: ['Dana', 'Sam'],
            filter_recording_ids: [12], filter_date_from: '2026-01-01', filter_date_to: null,
        };
        expect(filterFields(filterStateFromFields(fields))).toEqual(fields);
        expect(filterStateFromFields({ filter_tags: 'bad', filter_date_from: 5 })).toMatchObject({ selectedTags: [], dateFrom: null });
    });
});

describe('the memory of older turns', () => {
    const messages = [3, 4, 5, 6].map((seq) => ({ id: seq, seq, role: seq % 2 ? 'user' : 'assistant' }));

    it('has its divider before the first verbatim message, or above the loaded ones', () => {
        expect(memoryDividerIndex({ memory: 'm', memory_start_seq: 5 }, messages)).toBe(2);
        expect(memoryDividerIndex({ memory: 'm', memory_start_seq: 1 }, messages)).toBe(0);
        expect(memoryDividerIndex({ memory: '', memory_start_seq: 5 }, messages)).toBe(-1);
        expect(memoryDividerIndex({ memory: 'm', memory_start_seq: null }, messages)).toBe(-1);
    });

    it('follows the context events of a running answer', () => {
        const chat = { memory: '', memory_start_seq: null };
        const thread = { chat, messages: [...messages, { id: 7, seq: 7, role: 'user' }] };
        expect(applyContextEvent(thread, { context_usage: 81 })).toBe(true);
        expect(applyContextEvent(thread, { context_compacted: { memory: 'folded', keep_last: 2 } })).toBe(true);
        expect(chat).toEqual({ memory: 'folded', memory_start_seq: 5, context_usage: 81 });
        expect(applyContextEvent(thread, { delta: 'text' })).toBe(false);
    });
});

it('lists the recordings of an answer for a download, also those that are gone', () => {
    const sources = [
        { n: 1, kind: 'library', recording_id: 7, title: 'Sync' },
        { n: 2, kind: 'library', recording_id: 8, title: null },
        { n: 3, kind: 'library', recording_id: 9, title: null, available: false },
        { n: 4, kind: 'segment' },
    ];
    expect(downloadSources({ role: 'assistant', sources }, 'Source unavailable')).toEqual([
        { n: 1, title: 'Sync', url: '/recordings/7' },
        { n: 2, title: '#8', url: '/recordings/8' },
        { n: 3, title: 'Source unavailable', url: '/recordings/9' },
    ]);
    expect(downloadSources({ role: 'user', content: 'q' })).toBe(undefined);
});

describe('chats and filters', () => {
    let page;
    let server;
    const setup = async () => {
        const searchIn = useSearchIn({ t });
        const chats = useAskChats({
            config: { enabled: true, days: 0, userId: 7 }, searchIn, t, tc, toast: page.toast, locale: () => 'en-US',
            render: (...args) => assistant.render(...args), onShown() {}, focusInput() {}, closeFilters() {}, onTurnedOff() {},
        });
        const { ref } = window.Vue;
        const assistant = useAssistantChat({
            t, toast: page.toast, thread: chats.thread, saved: chats.saved, onEvent: chats.onEvent,
            messages: ref([]), input: ref(''), loading: ref(false),
        });
        await chats.saved.start();
        await settle();
        return { searchIn, chats, assistant };
    };

    beforeEach(() => {
        vi.useFakeTimers({ now: Date.parse('2026-12-30T12:00:00Z') });
        page = installPage();
        server = page.server;
    });
    afterEach(async () => {
        await settle();
        vi.useRealTimers();
        vi.unstubAllGlobals();
    });

    it('restores the filters of a chat without starting another one', async () => {
        const chat = server.addChat({ filters: { filter_tags: [3] } }, ['q', 'a']);
        const { searchIn, chats, assistant } = await setup();
        await chats.bindings.selectChat(chat);
        await settle();
        expect(searchIn.filters.selectedTags).toEqual([3]);
        expect(assistant.messages).toHaveLength(2);
        expect(page.toasts).toEqual([]);
    });

    it('starts another chat with new filters; the text stays and a running answer finishes', async () => {
        const { searchIn, assistant } = await setup();
        assistant.input = 'q1';
        assistant.send();
        await settle();
        assistant.input = 'Next question';
        searchIn.filters.selectedTags = [5];
        await settle();
        expect(assistant.messages).toEqual([]);
        expect(assistant.input).toBe('Next question');
        expect(page.toasts).toEqual(['chatHistory.filtersChangedNewChat']);
        server.streams[0].write('Answer');
        server.streams[0].finish();
        await settle();
        expect(server.streams[0].aborted).toBe(false);
        assistant.send();
        await settle();
        expect(server.sent(/POST \/api\/chats$/).at(-1).body.filters.filter_tags).toEqual([5]);
    });

    it('takes new filters into a draft, also after its chat was made and the question refused', async () => {
        const { searchIn, assistant } = await setup();
        searchIn.filters.selectedTags = [5];
        await settle();
        expect(page.toasts).toEqual([]);
        server.failNext(/messages/, server.json({ code: 'turn_in_progress', error: 'Busy' }, 409));
        assistant.input = 'q1';
        assistant.send();
        await settle();
        searchIn.filters.selectedTags = [6];
        await settle();
        expect(assistant.input).toBe('q1');
        assistant.send();
        await settle();
        expect(server.sent(/POST \/api\/chats$/).map((call) => call.body.filters.filter_tags)).toEqual([[5], [6]]);
    });
});
