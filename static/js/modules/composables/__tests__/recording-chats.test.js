/**
 * Saved chats on a recording: what recording-chats.js and chat-import.js add
 * to the controller, through the recording chat (chat.js) as the app sets it up.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useChat } from '../chat.js';
import { createChatThreads } from '../chat-threads.js';
import { importableChats, importBatches } from '../chat-import.js';
import { chatDrawerPlacement } from '../recording-chats.js';
import { installPage, settle, t, tc } from './chats-harness.js';

vi.mock('../../assistant/render.js', () => ({
    renderAnswer: (turn, _prior, options) => `<p>${turn.content}</p>${options.timestamps ? ' with chips' : ''}`,
}));

let page;
let server;

const RECORDINGS = [42, 43, 44].map((id) => ({ id, title: `Recording ${id}`, status: 'COMPLETED' }));
const pair = (question, answer, fields = {}) => [
    { role: 'user', content: question }, { role: 'assistant', content: answer, streaming: false, ...fields }];

/**
 * The recording page with recording 42 open; `tab` has the messages this tab
 * keeps, by recording; with `restore`, the threads stored in sessionStorage
 * are brought back instead (a reload).
 */
const setup = async ({ enabled = true, tab = {}, open = 42, dismissed = true, restore = false } = {}) => {
    if (dismissed) page.local.setItem('speakr.chatImportDismissed.7', '1');
    const { ref, shallowRef, computed, reactive } = window.Vue;
    const threads = createChatThreads({ reactive, userId: 7, storage: () => page.session });
    if (restore) {
        threads.restore();
    } else {
        for (const [id, thread] of Object.entries(tab)) {
            threads.select({ id: Number(id), title: `Recording ${id}` });
            Object.assign(threads.current(), thread);
        }
    }
    const selectedRecording = ref(null);
    const chatThreadShown = shallowRef(() => threads.current());
    const field = (name) => computed({
        get: () => chatThreadShown.value()[name], set: (value) => { chatThreadShown.value()[name] = value; },
    });
    const sheet = { open: vi.fn(), close: vi.fn() };
    const chatPanelW = ref(480);
    const chatPanelState = ref('floating');
    const dockWidth = ref(900);     // the columns a docked panel covers
    const chat = useChat({
        selectedRecording, recordings: ref(RECORDINGS), chatThreads: threads, chatThreadShown, chatSheet: sheet,
        chatHistory: { enabled, days: 0, userId: 7 },
        chatPanelState, chatPanelW,
        floatingChatPanelStyle: computed(() => ({ width: `${chatPanelState.value === 'floating' ? chatPanelW.value : dockWidth.value}px` })),
        showChat: ref(true), isChatMaximized: ref(false),
        chatMessages: field('messages'), chatInput: field('input'), isChatLoading: field('loading'),
        chatMessagesRef: ref(null), chatInputRef: ref(null),
    }, { t, tc, showToast: page.toast, setGlobalError: vi.fn() });
    const select = async (id, fields = {}) => {
        selectedRecording.value = id === null ? null : { ...(RECORDINGS.find((item) => item.id === id) || { id }), ...fields };
        threads.select(selectedRecording.value);
        const done = chat.onRecordingChanged();
        await settle();
        await done;
    };
    await select(open);
    return { chat, threads, select, sheet, chatPanelW, chatPanelState, dockWidth };
};
const shown = (chat) => chat.assistant.messages.map((message) => message.content);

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

describe('which chat is on screen', () => {
    it('is that of the tab with saved chats turned off, without a request to /api/chats', async () => {
        const { chat } = await setup({ enabled: false, tab: { 42: { messages: pair('q', 'a') } } });
        expect(chat.persistentMode.value).toBe(false);
        expect(shown(chat)).toEqual(['q', 'a']);
        expect(chat.chatRowMark(42)).toBe('chat');
        expect(server.calls).toEqual([]);
    });

    it('is that of the tab for an incognito recording', async () => {
        const { chat, select } = await setup();
        const before = server.calls.length;
        await select('incognito', { incognito: true });
        expect(chat.persistentMode.value).toBe(false);
        expect(server.calls.length).toBe(before);
    });

    it('is the saved chat, and moves the text typed before into its draft', async () => {
        const { chat, threads } = await setup({ tab: { 42: { input: 'Typed before' } } });
        expect(chat.assistant.input).toBe('Typed before');
        expect(threads.current().input).toBe('');
    });

    it('has bare timestamps to click after it was reopened', async () => {
        server.addChat({ recording_id: 42 }, ['When?', 'At [00:07:35].']);
        const { chat } = await setup();
        expect(chat.assistant.messages[1].html).toBe('<p>At [00:07:35].</p> with chips');
    });

    it('goes on in this tab when saved chats are turned off meanwhile', async () => {
        server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const { chat, threads } = await setup();
        server.failNext(/messages/, server.json({ code: 'chat_history_disabled', error: 'Off' }, 403));
        chat.assistant.input = 'q2';
        chat.assistant.send();
        await settle();
        expect(chat.persistentMode.value).toBe(false);
        expect(shown(chat)).toEqual(['q1', 'a1']);
        expect(threads.current().input).toBe('q2');
        expect(chat.assistant.loading).toBe(false);
    });
});

describe('answers in the background', () => {
    it('finishes the answer of a recording that is not open, marks its row and announces it', async () => {
        const { chat, select } = await setup();
        chat.assistant.input = 'Long question';
        chat.assistant.send();
        await settle();
        expect(chat.chatRowMark(42)).not.toBe('answering');
        await select(43);
        expect(chat.chatRowMark(42)).toBe('answering');
        server.streams[0].write('Answer');
        server.streams[0].finish();
        await settle();
        expect(chat.chatRowMark(42)).toBe('chat');
        expect(page.toasts).toEqual(['chat.answeredIn {"name":"Ambrose","title":"Recording 42"}']);
        await select(42);
        expect(shown(chat)).toEqual(['Long question', 'Answer']);
    });
});

describe('download', () => {
    it('has the whole chat', async () => {
        server.addChat({ recording_id: 42 }, ...Array.from({ length: 120 }, (_, i) => [`q${i}`, `a${i}`]));
        const { chat } = await setup();
        const sent = [];
        const { fetch } = globalThis;
        vi.stubGlobal('fetch', async (path, options) => {
            if (!path.includes('/download/chat')) return fetch(path, options);
            sent.push(JSON.parse(options.body));
            return { ok: false, json: async () => ({}) };
        });
        await chat.downloadChat();
        expect(sent[0].messages).toHaveLength(240);
        expect(sent[0].messages[0].content).toBe('q0');
    });
});

describe('the list', () => {
    it('is beside the chat, or in its place in a narrow panel', () => {
        expect(chatDrawerPlacement('floating', 480)).toBe('replace');
        expect(chatDrawerPlacement('floating', 700)).toBe('left');
        expect(chatDrawerPlacement('dock-left', 700)).toBe('left');
        expect(chatDrawerPlacement('dock-right', 700)).toBe('right');
        expect(chatDrawerPlacement('dock-full', 1200)).toBe('rail');
    });

    it('is beside the chat in a docked panel that is wide enough', async () => {
        const { chat, chatPanelState, dockWidth } = await setup();
        expect(chat.chatDrawerPlacement.value).toBe('replace');
        chatPanelState.value = 'dock-full';
        expect(chat.chatDrawerPlacement.value).toBe('rail');
        chatPanelState.value = 'dock-right';
        dockWidth.value = 410;
        expect(chat.chatDrawerPlacement.value).toBe('replace');
    });

    it('makes way for the chosen chat only where it covers the chat', async () => {
        const saved = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const { chat, sheet, chatPanelW } = await setup();
        chat.toggleChatsDrawer();
        await chat.selectChat(saved);
        expect(chat.chatListOpen.value).toBe(false);
        expect(sheet.close).toHaveBeenCalled();
        chatPanelW.value = 800;
        chat.toggleChatsDrawer();
        await chat.selectChat(saved);
        expect(chat.chatListOpen.value).toBe(true);
        const event = { key: 'Escape', stopPropagation: vi.fn() };
        chat.onChatDrawerKeydown(event);
        expect(chat.chatListOpen.value).toBe(false);
        expect(event.stopPropagation).toHaveBeenCalled();
    });
});

describe('chats kept in this tab', () => {
    const tab = () => ({ 42: { messages: pair('old question', 'old answer') }, 43: { messages: pair('q43', 'a43') } });

    it('can be opened from the list, read and continued', async () => {
        const saved = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const { chat } = await setup({ tab: tab() });
        expect(shown(chat)).toEqual(['q1', 'a1']);
        expect(chat.hasTabChat.value).toBe(true);
        expect(chat.importCount.value).toBe(2);
        chat.openTabChat();
        expect(shown(chat)).toEqual(['old question', 'old answer']);
        expect(chat.chatTitle.value).toBe('chat.chatInThisTab');
        expect(chat.chatActive.value).toBe(null);
        expect(chat.persistentMode.value).toBe(true);
        await chat.selectChat(saved);
        expect(shown(chat)).toEqual(['q1', 'a1']);
    });

    it('asks once in a tab, and not at all after "Don\'t ask again"', async () => {
        page.confirm = false;
        const { select } = await setup({ tab: tab(), dismissed: false });
        await select(43);
        expect(page.dialogs).toHaveLength(1);
        page.session.removeItem('speakr.chatImportKept.7');
        page.confirm = 'alternate';
        await select(42);
        await select(43);
        page.session.removeItem('speakr.chatImportKept.7');
        await select(42);
        expect(page.dialogs).toHaveLength(2);
        expect(server.sent(/import/)).toEqual([]);
    });

    it('imports them after "Save" and opens the one of this recording', async () => {
        server.onImport = ({ chats }) => server.json({
            imported: chats.length, skipped: 0, errors: [],
            chats: chats.map((chat) => server.row(server.addChat({ recording_id: chat.recording_id }, chat.messages.map((m) => m.content)))),
        }, 201);
        const { chat, threads } = await setup({ tab: tab(), dismissed: false });
        expect(chat.importCount.value).toBe(0);
        expect(threads.hasChat(42)).toBe(false);
        expect(shown(chat)).toEqual(['old question', 'old answer']);
        expect(page.toasts).toEqual(['chatHistory.import.success:2']);
    });

    it('removes only what the server confirmed, and says why the rest stays', async () => {
        server.onImport = ({ chats }) => server.json({
            imported: 1, skipped: 1, errors: [{ index: 0, code: 'recording_not_found' }],
            chats: [server.row(server.addChat({ recording_id: chats[1].recording_id }, ['q43', 'a43']))],
        });
        const { chat, threads } = await setup({ tab: tab() });
        await chat.runChatImport();
        expect(threads.hasChat(42)).toBe(true);
        expect(threads.hasChat(43)).toBe(false);
        expect(chat.importCount.value).toBe(1);
        expect(page.toasts[0]).toContain('chatHistory.import.partial {"saved":1,"total":2}');
        expect(page.toasts[0]).toContain('Recording not found');
    });

    it('keeps everything when the request fails or the answer is not understood', async () => {
        const { chat, threads } = await setup({ tab: tab() });
        server.failNext(/import/, server.json({ code: 'body_too_large' }, 413));
        await chat.runChatImport();
        server.onImport = () => server.json({});
        await chat.runChatImport();
        expect(threads.hasChat(42) && threads.hasChat(43)).toBe(true);
        expect(page.toasts).toHaveLength(2);
        expect(chat.importBusy.value).toBe(false);
    });

    it('sends finished questions with the citation text of their sources', () => {
        const segment = { n: 1, kind: 'segment', marker: '[S2 "yes"]', segment_index: 1, start_time: 3, end_time: 4,
            speaker: 'Dana', quote: 'yes', verified: true };
        const messages = [
            ...pair('q1', 'Yes [S2 "yes"].', { sources: [segment], activitySummary: '1 search' }),
            ...pair('q2', 'failed', { failed: true }),
            ...pair('q3', 'See it.', { sources: [{ n: 2, kind: 'library', recording_id: 9, seconds: 5, title: 'Sync' }] }),
            { role: 'user', content: 'never answered' },
        ];
        const threads = {
            a: { key: 'a', recordingId: 42, messages },
            incognito: { key: 'incognito', recordingId: null, incognito: true, messages },
        };
        const { quote, ...sent } = segment;
        expect(importableChats(threads)).toEqual({ cut: false, chats: [{ recording_id: 42, messages: [
            { role: 'user', content: 'q1' },
            { role: 'assistant', content: 'Yes [S2 "yes"].', activity: '1 search', sources: [sent] },
            { role: 'user', content: 'q3' },
            { role: 'assistant', content: 'See it.', sources: [{ n: 2, kind: 'library', recording_id: 9, seconds: 5 }] },
        ] }] });
    });

    it('sends the newest 200 messages of a long chat and says so', async () => {
        const long = Array.from({ length: 101 }, (_, i) => pair(`q${i}`, `a${i}`)).flat();
        const { chats, cut } = importableChats({ a: { key: 'a', recordingId: 42, messages: long } });
        expect(cut).toBe(true);
        expect(chats[0].messages).toHaveLength(200);
        expect(chats[0].messages[0].content).toBe('q1');
        page.confirm = false;
        await setup({ tab: { 42: { messages: long } }, dismissed: false });
        expect(page.dialogs[0].message).toContain('chatHistory.import.newestOnly {"max":200}');
    });

    it('splits what one request cannot take', () => {
        const chat = (id, size) => ({ recording_id: id, messages: [{ role: 'user', content: 'ü'.repeat(size / 2) }] });
        const many = Array.from({ length: 21 }, (_, i) => chat(i, 10));
        expect(importBatches(many).batches.map((batch) => batch.length)).toEqual([20, 1]);
        const { batches, tooLarge } = importBatches([chat(1, 600), chat(2, 600), chat(3, 2000), chat(4, 100)], 1000);
        expect(batches.map((batch) => batch.map((item) => item.recording_id))).toEqual([[1], [2, 4]]);
        expect(tooLarge.map((item) => item.recording_id)).toEqual([3]);
    });
});

describe('messages copied when saved chats turn off', () => {
    const turnOff = async (chat, question, code) => {
        server.failNext(/messages/, server.json({ code, error: 'Off' }, 403));
        chat.assistant.input = question;
        chat.assistant.send();
        await settle();
    };

    it('keeps a disabled chat out of import after a reload while the server still has it', async () => {
        const saved = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const ids = saved.messages.map((m) => m.id);
        const first = await setup({ dismissed: false });
        await turnOff(first.chat, 'q2', 'persistent_chats_disabled');
        expect(first.threads.current().messages.map((m) => [m.content, m.serverCopy, m.id, m.serverId]))
            .toEqual([['q1', true, undefined, ids[0]], ['a1', true, undefined, ids[1]]]);
        expect(page.local.data['speakr.chatImportDismissed.7']).toBeUndefined();

        const { chat, threads } = await setup({ dismissed: false, restore: true });
        expect(chat.persistentMode.value).toBe(true);
        expect(chat.importCount.value).toBe(0);
        expect(importableChats(threads.state.threads).chats).toEqual([]);
        expect(page.dialogs).toEqual([]);
        await chat.runChatImport();
        expect(server.sent(/import/)).toEqual([]);
        expect(server.chats).toHaveLength(1);
        expect(shown(chat)).toEqual(['q1', 'a1']);
    });

    it('does not resurrect a deleted chat after a user opt-out and re-enable', async () => {
        server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const first = await setup({ dismissed: false });
        server.chats.length = 0;
        await turnOff(first.chat, 'q2', 'chat_history_disabled');
        expect(first.threads.current().messages).toHaveLength(2);
        expect(first.threads.current().messages.every((m) => m.serverCopy && m.id === undefined)).toBe(true);

        const { chat, threads } = await setup({ dismissed: false, restore: true });
        expect(chat.persistentMode.value).toBe(true);
        expect(chat.importCount.value).toBe(0);
        expect(importableChats(threads.state.threads).chats).toEqual([]);
        expect(page.dialogs).toEqual([]);
        await chat.runChatImport();
        expect(server.sent(/import/)).toEqual([]);
        expect(server.chats).toEqual([]);
    });

    it('replaces repeated disable-time copies with one copy of each server message', async () => {
        const saved = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const ids = saved.messages.map((m) => m.id);
        const first = await setup();
        await turnOff(first.chat, 'q2', 'persistent_chats_disabled');
        expect(first.threads.current().messages.map((m) => m.serverId)).toEqual(ids);

        saved.messages[1].content = 'a1 revised';
        const second = await setup({ restore: true });
        await turnOff(second.chat, 'q3', 'persistent_chats_disabled');
        const copies = second.threads.current().messages;
        expect(copies.map((m) => [m.role, m.content, m.serverCopy, m.serverId]))
            .toEqual([['user', 'q1', true, ids[0]], ['assistant', 'a1 revised', true, ids[1]]]);
        expect(new Set(copies.map((m) => m.serverId)).size).toBe(2);
        expect(second.chat.importCount.value).toBe(0);
    });

    it('still offers a genuine chat made in the tab for import', async () => {
        const { chat, threads } = await setup({ tab: { 42: { messages: pair('tab q', 'tab a') } } });
        expect(chat.importCount.value).toBe(1);
        expect(importableChats(threads.state.threads)).toEqual({
            cut: false,
            chats: [{ recording_id: 42, messages: [
                { role: 'user', content: 'tab q' },
                { role: 'assistant', content: 'tab a' },
            ] }],
        });
    });

    it('imports only the genuine tab conversation from a mixed thread', async () => {
        server.onImport = ({ chats }) => server.json({
            imported: chats.length, skipped: 0, errors: [],
            chats: chats.map((item) => server.row(server.addChat(
                { recording_id: item.recording_id },
                ...Array.from({ length: item.messages.length / 2 }, (_, i) =>
                    [item.messages[i * 2].content, item.messages[i * 2 + 1].content])))),
        }, 201);
        const messages = [
            ...pair('genuine q1', 'genuine a1'),
            { role: 'user', content: 'saved q', streaming: false, serverCopy: true, serverId: 101 },
            { role: 'assistant', content: 'saved a', streaming: false, serverCopy: true, serverId: 102 },
            ...pair('genuine q2', 'genuine a2'),
        ];
        const { chat, threads } = await setup({ tab: { 42: { messages } } });
        expect(chat.importCount.value).toBe(1);
        const expected = [
            { role: 'user', content: 'genuine q1' },
            { role: 'assistant', content: 'genuine a1' },
            { role: 'user', content: 'genuine q2' },
            { role: 'assistant', content: 'genuine a2' },
        ];
        expect(importableChats(threads.state.threads).chats)
            .toEqual([{ recording_id: 42, messages: expected }]);
        await chat.runChatImport();
        expect(server.sent(/import/)[0].body.chats).toEqual([{ recording_id: 42, messages: expected }]);
        expect(server.chats.at(-1).messages.map((m) => m.content))
            .toEqual(['genuine q1', 'genuine a1', 'genuine q2', 'genuine a2']);
    });
});
