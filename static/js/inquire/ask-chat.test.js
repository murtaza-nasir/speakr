/**
 * Pure helpers of the Ask page's saved chats: filter mapping, saved-chat
 * conversion, memory divider/top pinning and polling.
 */
import { describe, expect, it } from 'vitest';
import {
    hasActiveStream, hydrateAskChat, libraryDownloadSources, memoryStateAfterCompaction,
    memoryStateFromChat, pollAfterSeq, savedTurnsFromServer,
} from './ask-chat.js';
import { filterFields, filterStateFromFields } from '../modules/assistant/search-in.js';

describe('saved Ask filters', () => {
    it('maps canonical saved fields into the filter column state', () => {
        const fields = {
            filter_tags: [3, 5],
            filter_folders: [9],
            filter_speakers: ['Dana', 'Sam'],
            filter_recording_ids: [12],
            filter_date_from: '2026-01-01',
            filter_date_to: null,
        };
        const state = filterStateFromFields(fields);
        expect(state).toEqual({
            selectedTags: [3, 5], selectedFolders: [9], selectedSpeakers: ['Dana', 'Sam'],
            selectedRecordings: [12], dateFrom: '2026-01-01', dateTo: null,
        });
        expect(state.selectedTags).not.toBe(fields.filter_tags);
        expect(filterFields(state)).toEqual(fields);
    });

    it('defaults missing or malformed fields to an empty filter state', () => {
        expect(filterStateFromFields(null)).toEqual({
            selectedTags: [], selectedFolders: [], selectedSpeakers: [], selectedRecordings: [],
            dateFrom: null, dateTo: null,
        });
        expect(filterStateFromFields({ filter_tags: 'bad', filter_date_from: 5 })).toMatchObject({
            selectedTags: [], dateFrom: null, dateTo: null,
        });
    });
});

describe('saved Ask chat hydration', () => {
    const raw = [
        { id: 1, seq: 1, role: 'user', content: 'What did we decide?', status: 'complete', client_message_id: 'cid-1' },
        {
            id: 2, seq: 2, role: 'assistant', content: 'We agreed.', status: 'stopped', error_code: null,
            sources: [{ n: 1, kind: 'library', recording_id: 7, seconds: 12, title: 'Sync', available: true }],
            steps: [{ id: 's1', label: 'Search', status: 'done' }], steps_label: '1 step',
            activity_summary: '1 search', agent_step_count: 1, keyword_search: true,
        },
    ];

    it('converts saved messages to turns and renders through the supplied renderer', () => {
        const turns = savedTurnsFromServer(raw, {
            render: (turn) => { turn.html = `<p>${turn.content}</p>`; },
        });
        expect(turns[0]).toMatchObject({
            role: 'user', content: 'What did we decide?', seq: 1, clientMessageId: 'cid-1', saved: true,
            notSent: false,
        });
        expect(turns[1]).toMatchObject({
            role: 'assistant', content: 'We agreed.', html: '<p>We agreed.</p>', seq: 2, status: 'stopped',
            failed: false, keywordSearch: true, saved: true, stepsLabel: '1 step',
        });
        expect(turns[1].persistedSources[0]).toMatchObject({ recording_id: 7, n: 1 });
    });

    it('leaves answers without rendered HTML when rendering is skipped', () => {
        const turns = savedTurnsFromServer(raw, { render: false });
        expect(turns[1].html).toBe('');
        expect(turns[1].persistedSources).toHaveLength(1);
    });

    it('reuses pre-converted store turns without converting or rendering again', () => {
        const chat = { id: 4, kind: 'ask', memory_start_seq: 3, memory: 'Older summary', context_usage: 62 };
        const turns = [
            { seq: 1, role: 'user', content: 'old' },
            { seq: 3, role: 'user', content: 'kept' },
            { seq: 4, role: 'assistant', content: 'kept answer', html: '<p>already rendered</p>' },
        ];
        let renders = 0;
        const hydrated = hydrateAskChat(chat, raw, {
            turns,
            render: () => { renders += 1; },
        });
        expect(hydrated.messages).toBe(turns);
        expect(renders).toBe(0);
        expect(hydrated.messages[2].html).toBe('<p>already rendered</p>');
        expect(hydrated.contextUsage).toBe(62);
        expect(hydrated.memoryState).toMatchObject({ memory: 'Older summary', fromIndex: 1, dividerIndex: 1 });
    });

    it('omits unavailable and untitled library sources from download sources', () => {
        const message = {
            role: 'assistant', sources: [
                { n: 1, kind: 'library', recording_id: 80, title: null, available: false },
                { n: 2, kind: 'library', recording_id: 81, title: 'Gone name', available: false },
                { n: 3, kind: 'library', recording_id: 82, title: null },
                { n: 4, kind: 'library', recording_id: 73, title: 'Budget review', available: true },
                { n: 5, kind: 'segment', segment_index: 1 },
            ],
        };
        expect(libraryDownloadSources(message)).toEqual([
            { n: 4, title: 'Budget review', url: '/recordings/73' },
        ]);
        expect(libraryDownloadSources({ role: 'user', sources: message.sources })).toBeUndefined();
        expect(libraryDownloadSources({
            role: 'assistant',
            persistedSources: [{ n: 1, kind: 'library', recording_id: 9, title: 'Kept' }],
        })).toEqual([{ n: 1, title: 'Kept', url: '/recordings/9' }]);
    });

    it('restores context usage and the memory divider', () => {
        const chat = { id: 4, kind: 'ask', memory_start_seq: 3, memory: 'Older summary', context_usage: 62 };
        const messages = [
            { seq: 1, role: 'user', content: 'old' },
            { seq: 2, role: 'assistant', content: 'old answer' },
            { seq: 3, role: 'user', content: 'kept' },
            { seq: 4, role: 'assistant', content: 'kept answer' },
        ];
        const hydrated = hydrateAskChat(chat, messages, { render: false });
        expect(hydrated.contextUsage).toBe(62);
        expect(hydrated.memoryState).toEqual({
            memory: 'Older summary', fromIndex: 2, dividerIndex: 2, showMemory: false, pinned: false,
        });
    });
});

describe('Ask memory divider', () => {
    const state = (messages, chat, previous = null) => memoryStateFromChat(chat, messages, previous);

    it('places the divider before the first verbatim message', () => {
        const messages = [{ seq: 1 }, { seq: 2 }, { seq: 3 }, { seq: 4 }];
        expect(state(messages, { memory_start_seq: 3, memory: 'Summary' })).toMatchObject({
            fromIndex: 2, dividerIndex: 2, pinned: false, memory: 'Summary',
        });
    });

    it('pins the divider at the top when memory_start_seq precedes the loaded messages', () => {
        const messages = [{ seq: 10 }, { seq: 11 }];
        expect(state(messages, { memory_start_seq: 3, memory: 'Summary' })).toMatchObject({
            fromIndex: 0, dividerIndex: -1, pinned: true, memory: 'Summary',
        });
    });

    it('keeps the divider inline when the page starts exactly at memory_start_seq', () => {
        const messages = [{ seq: 3 }, { seq: 4 }];
        expect(state(messages, { memory_start_seq: 3, memory: 'Summary' })).toEqual({
            memory: 'Summary', fromIndex: 0, dividerIndex: 0, showMemory: false, pinned: false,
        });
    });

    it('clears memory state when the chat has no memory start and keeps the open flag', () => {
        expect(state([{ seq: 1 }], { memory_start_seq: null }, { showMemory: true })).toEqual({
            memory: '', fromIndex: 0, dividerIndex: -1, showMemory: true, pinned: false,
        });
    });

    it('computes the divider after live compaction', () => {
        const next = memoryStateAfterCompaction(
            { memory: 'old', fromIndex: 0, dividerIndex: -1, showMemory: true, pinned: true },
            9, 2, { memory: 'new summary', keep_last: 4 },
        );
        expect(next).toEqual({
            memory: 'new summary', fromIndex: 4, dividerIndex: 4, showMemory: true, pinned: false,
        });
        expect(memoryStateAfterCompaction({ fromIndex: 0 }, 4, 3, { memory: 'm', keep_last: 10 }).fromIndex).toBe(3);
    });
});

describe('Ask chat polling helpers', () => {
    it('polls from before the streaming assistant row', () => {
        expect(pollAfterSeq([
            { role: 'user', seq: 1 }, { role: 'assistant', seq: 2 },
            { role: 'user', seq: 3 }, { role: 'assistant', seq: 4, streaming: true }, { role: 'user', seq: 5 },
        ])).toBe(3);
        expect(pollAfterSeq([{ role: 'user', seq: 4 }, { role: 'assistant', seq: 5 }])).toBe(5);
        expect(pollAfterSeq([])).toBe(0);
    });

    it('detects active streams on summary or message rows', () => {
        expect(hasActiveStream({ has_active_stream: true }, [])).toBe(true);
        expect(hasActiveStream({}, [{ role: 'assistant', streaming: true }])).toBe(true);
        expect(hasActiveStream({}, [{ role: 'assistant', status: 'stopped' }])).toBe(false);
    });
});
