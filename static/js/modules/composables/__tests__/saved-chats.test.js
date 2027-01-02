/**
 * Saved Ambrose chats: the controller (saved-chats.js) with the shared chat
 * (assistant/chat.js) on top and a server in memory.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { useAssistantChat } from '../../assistant/chat.js';
import { useSavedChats } from '../saved-chats.js';
import { installPage, memoryStorage, settle, t, tc } from './chats-harness.js';

vi.mock('../../assistant/render.js', async () => {
    const { numberAnswer } = await import('../../assistant/citations.js');
    return {
        renderAnswer: vi.fn((turn, prior, options) => {
            const { text, sources } = numberAnswer(turn.content, turn.segmentSources, prior, turn.librarySources);
            turn.sources = sources;
            return `<p>${text}</p>${turn.notice ? turn.notice.code : ''}${options.timestamps ? ' chips' : ''}`;
        }),
    };
});

let page;
let server;

/** A page with the chats of a scope, as a recording or the Ask page has them. */
const setup = async ({ scope = 'recording:42', resume = true, days = 0, enabled = true, ...over } = {}) => {
    const host = window.Vue.reactive({ scope, turnedOff: null, shown: 0 });
    const chats = useSavedChats({
        config: { enabled, days, userId: 7 },
        scope: () => host.scope,
        filters: () => ({ filter_tags: [3] }),
        render: (...args) => assistant.render(...args),
        onShown: () => { host.shown += 1; },
        onTurnedOff: (chat) => { host.turnedOff = chat; },
        t, tc, toast: page.toast, locale: () => 'en-US', ...over,
    });
    const tabThread = { messages: [], input: '', loading: false };
    const assistant = useAssistantChat({
        t, toast: page.toast, timestamps: true, saved: chats,
        thread: () => (chats.enabled.value ? chats.active.value : tabThread),
    });
    await chats.start({ resume });
    await settle();
    return { ...chats.bindings, host, chats, assistant };
};
/** Type a question and send it. */
const ask = async (app, text) => {
    app.assistant.input = text;
    app.assistant.send();
    await settle();
};
const shown = (app) => app.assistant.messages.map((message) => message.content);
const rows = (app) => app.chatGroups.value.flatMap((group) => group.items);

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

describe('opening a scope', () => {
    it('opens the chat last open there, else the latest one', async () => {
        const older = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        server.addChat({ recording_id: 42 }, ['q2', 'a2']);
        expect(shown(await setup())).toEqual(['q2', 'a2']);
        page.local.setItem('speakr.lastChat.7.42', String(older.id));
        expect(shown(await setup())).toEqual(['q1', 'a1']);
    });

    it('starts with an empty chat without one, and on the Ask page', async () => {
        server.addChat({}, ['q', 'a']);
        const app = await setup({ scope: 'ask', resume: false });
        expect(shown(app)).toEqual([]);
        expect(rows(app)).toHaveLength(1);
        expect(app.chatTitle.value).toBe('chatHistory.newChat');
    });

    it('sends nothing with saved chats turned off', async () => {
        const app = await setup({ enabled: false });
        page.focusWindow();
        await settle(10000);
        expect(server.calls).toEqual([]);
        expect(app.assistant.messages).toEqual([]);
    });

    it('renders bare timestamps of a reopened recording chat as chips', async () => {
        server.addChat({ recording_id: 42 }, ['When?', 'At [00:07:35].']);
        const app = await setup();
        expect(app.assistant.messages[1].html).toBe('<p>At [00:07:35].</p> chips');
    });

    it('shows why a chat could not be opened, and opens it on Retry', async () => {
        server.addChat({ recording_id: 42 }, ['q', 'a']);
        server.failNext(/GET \/api\/chats\/\d+/, server.json({ code: 'server_error', error: 'Broken' }, 500));
        const app = await setup();
        expect(app.chatOpenError.value).toBe('Broken');
        expect(app.assistant.disabled).toBe(true);
        app.retryOpenChat();
        await settle();
        expect(app.chatOpenError.value).toBe(null);
        expect(shown(app)).toEqual(['q', 'a']);
    });
});

describe('New chat and slow requests', () => {
    it('stays on the new chat while another chat is loading', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const app = await setup({ resume: false });
        const release = server.hold(/GET \/api\/chats\/\d+/);
        app.chats.open(chat.id);
        await settle();
        app.chats.newChat();
        release();
        await settle();
        expect(app.chatActive.value).toBe(null);
        expect(shown(app)).toEqual([]);
    });

    it('stays on the new chat while the list of the recording is loading', async () => {
        server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const release = server.hold(/GET \/api\/chats\?/);
        const starting = setup();
        await settle();
        release();
        const app = await starting;
        // The same with New chat pressed during the wait
        const again = server.hold(/GET \/api\/chats\?/);
        app.chats.start({ resume: true });
        await settle();
        app.chats.newChat();
        again();
        await settle();
        expect(app.chatActive.value).toBe(null);
        await ask(app, 'New question');
        expect(server.streams[0].chat.id).not.toBe(server.chats[0].id);
    });

    it('does not show the chat of a recording that is no longer open', async () => {
        server.addChat({ recording_id: 42 }, ['q42', 'a42']);
        server.addChat({ recording_id: 43 }, ['q43', 'a43']);
        const app = await setup();
        const release = server.hold(/recording_id=43/);
        app.host.scope = 'recording:43';
        app.chats.start({ resume: true });
        await settle();
        app.host.scope = 'recording:42';
        app.chats.start({ resume: true });
        await settle();
        release();
        await settle();
        expect(shown(app)).toEqual(['q42', 'a42']);
    });
});

describe('asking', () => {
    it('makes the chat with the first question and adds its row', async () => {
        const app = await setup({ scope: 'ask', days: 90 });
        await ask(app, 'What did we decide?');
        expect(server.calls.find((call) => call.line === 'POST /api/chats').body).toEqual({ kind: 'ask', filters: { filter_tags: [3] } });
        expect(app.chatStatusLines.value).toEqual([{ key: 'chatHistory.status.saving', busy: true }]);
        server.streams[0].write('We agreed.');
        server.streams[0].finish();
        await settle();
        expect(shown(app)).toEqual(['What did we decide?', 'We agreed.']);
        expect(app.assistant.loading).toBe(false);
        expect(rows(app).map((row) => [row.title, row.message_count])).toEqual([['What did we decide?', 2]]);
        expect(app.chatTitle.value).toBe('What did we decide?');
        expect(app.chatStatusLines.value).toEqual([{ key: 'chatHistory.status.savedToAccount' },
            { key: 'chatHistory.status.keptDays', params: { days: 90 } }]);
        await ask(app, 'And then?');
        expect(server.chats).toHaveLength(1);
        expect(server.chats[0].messages).toHaveLength(4);
    });

    it('keeps a question sent while the messages are being refreshed', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const app = await setup();
        server.addMessage(chat, { role: 'user', content: 'from another tab' });
        server.addMessage(chat, { role: 'assistant', content: 'a2' });
        const release = server.hold(/GET \/api\/chats\/\d+/);
        page.focusWindow();
        await settle();
        await ask(app, 'q3');
        server.streams[0].write('Half');
        release();
        await settle();
        expect(shown(app)).toEqual(['q1', 'a1', 'q3', 'Half']);
        server.streams[0].write(' and all');
        server.streams[0].finish();
        await settle();
        expect(shown(app)).toEqual(['q1', 'a1', 'from another tab', 'a2', 'q3', 'Half and all']);
    });

    it('looks at the list on focus and loads messages only when the chat changed', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'a1'], ['q2', 'a2']);
        const app = await setup();
        app.assistant.messages[1].showSteps = true;
        const answer = app.assistant.messages[1];
        const loaded = () => server.sent(/GET \/api\/chats\/\d+/).length;
        const before = loaded();
        page.focusWindow();
        await settle(5000);
        expect(loaded()).toBe(before);
        server.addMessage(chat, { role: 'user', content: 'q3' });
        server.addMessage(chat, { role: 'assistant', content: 'a3' });
        page.focusWindow();
        await settle();
        expect(loaded()).toBe(before + 1);
        expect(shown(app)).toEqual(['q1', 'a1', 'q2', 'a2', 'q3', 'a3']);
        expect(app.assistant.messages[1]).toBe(answer);
        expect(answer.showSteps).toBe(true);
    });

    it('removes messages the server no longer has', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'a1'], ['q2', 'a2'], ['q3', 'a3']);
        const app = await setup();
        chat.messages.splice(2, 2);
        page.focusWindow();
        await settle();
        expect(shown(app)).toEqual(['q1', 'a1', 'q3', 'a3']);
    });

    it('goes on with an answer after another chat was opened', async () => {
        const other = server.addChat({ recording_id: 42 }, ['q0', 'a0']);
        const app = await setup();
        app.chats.newChat();
        await ask(app, 'Long question');
        await app.chats.open(other.id);
        server.streams[0].write('Long answer');
        server.streams[0].finish();
        await settle();
        expect(server.streams[0].aborted).toBe(false);
        expect(shown(app)).toEqual(['q0', 'a0']);
        await app.chats.open(server.streams[0].chat.id);
        expect(shown(app)).toEqual(['Long question', 'Long answer']);
        expect(app.assistant.loading).toBe(false);
    });
});

describe('questions that were not sent, and Retry', () => {
    it('sends the same question again with the same identifier and leaves newer text alone', async () => {
        const app = await setup();
        server.failNext(/messages/, server.json({ code: 'chat_limit_reached', error: 'Limit reached' }, 409));
        await ask(app, 'What now?');
        expect(app.assistant.messages.map((m) => [m.content, m.notSent])).toEqual([['What now?', true]]);
        expect(app.chatError.value).toBe('Limit reached');
        app.assistant.input = 'Something else';
        app.assistant.retry(app.assistant.messages[0]);
        await settle();
        const [first, second] = server.sent(/messages$/);
        expect(second.body).toEqual(first.body);
        expect(app.assistant.input).toBe('Something else');
        expect(app.chatError.value).toBe('');
        server.streams[0].write('This.');
        server.streams[0].finish();
        await settle();
        expect(shown(app)).toEqual(['What now?', 'This.']);
        expect(server.chats).toHaveLength(1);
    });

    it('finds the question on the server after the connection failed before the answer', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const app = await setup();
        server.failNext(/messages/, 'network');
        await ask(app, 'q2');
        const { body } = server.sent(/messages$/)[0];
        server.addMessage(chat, { role: 'user', content: 'q2', client_message_id: body.client_message_id });
        server.addMessage(chat, { role: 'assistant', content: 'a2' });
        await settle(1500);
        expect(shown(app)).toEqual(['q1', 'a1', 'q2', 'a2']);
        expect(app.chatError.value).toBe('');
        expect(app.assistant.messages[2].notSent).toBe(false);
    });

    it('says "Not sent" when the server never got the question', async () => {
        server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const app = await setup();
        server.failNext(/messages/, 'network');
        await ask(app, 'q2');
        await settle(1500);
        expect(app.assistant.messages[2]).toMatchObject({ content: 'q2', notSent: true });
        expect(app.chatError.value).toBe('No connection');
        expect(app.assistant.canRetry(app.assistant.messages[2], 2)).toBe(true);
        page.focusWindow();
        await settle();
        expect(shown(app)).toEqual(['q1', 'a1', 'q2']);
    });

    it('asks a failed answer again in its place', async () => {
        const app = await setup();
        await ask(app, 'q1');
        server.streams[0].finish('failed', 'llm_connection_failed');
        await settle();
        const failed = app.assistant.messages[1];
        expect(app.assistant.turnStatus(failed)).toBe('Model unreachable');
        app.assistant.retry(failed);
        await settle();
        server.streams[1].write('Now');
        server.streams[1].finish();
        await settle();
        expect(shown(app)).toEqual(['q1', 'Now']);
        expect(server.chats[0].messages).toHaveLength(2);
    });

    it('shows the failed answer the server stored for a refused question', async () => {
        const app = await setup();
        server.refuseNext = { status: 'failed', error_code: 'budget_exceeded' };
        await ask(app, 'q1');
        expect(shown(app)).toEqual(['q1', '']);
        expect(app.assistant.messages[0].notSent).toBe(false);
        expect(app.chatError.value).toBe('');
        expect(app.assistant.turnStatus(app.assistant.messages[1])).toBe('Budget used up');
        expect(rows(app)).toHaveLength(1);
        app.assistant.retry(app.assistant.messages[1]);
        await settle();
        server.streams[0].write('Now');
        server.streams[0].finish();
        await settle();
        expect(shown(app)).toEqual(['q1', 'Now']);
    });

    it('shows an answer that still runs when its question is sent again', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const app = await setup();
        server.failNext(/messages/, server.json({ code: 'server_error', error: 'Broken' }, 500));
        await ask(app, 'q2');
        const { body } = server.sent(/messages$/)[0];
        server.addMessage(chat, { role: 'user', content: 'q2', client_message_id: body.client_message_id });
        const answer = server.addMessage(chat, { role: 'assistant', content: 'Par', status: 'streaming' });
        app.assistant.retry(app.assistant.messages[2]);
        await settle();
        expect(shown(app)).toEqual(['q1', 'a1', 'q2', 'Par']);
        expect(app.assistant.loading).toBe(true);
        Object.assign(answer, { content: 'Partial no more', status: 'complete' });
        await settle(2000);
        expect(shown(app)).toEqual(['q1', 'a1', 'q2', 'Partial no more']);
        expect(app.assistant.loading).toBe(false);
    });
});

describe('Stop', () => {
    it('is not an error before the answer starts', async () => {
        const app = await setup();
        const release = server.hold(/messages/);
        await ask(app, 'q1');
        app.assistant.stop();
        await settle();
        expect(app.assistant.status).toBe('chatHistory.status.stopping');
        release();
        await settle(1500);
        expect(app.chatError.value).toBe('');
        expect(server.sent(/stop$/)).toHaveLength(1);
        await settle(3000);
        expect(app.assistant.loading).toBe(false);
        expect(app.assistant.messages[0].notSent).toBe(false);
        expect(app.assistant.messages[1].notice).toEqual({ code: 'stopped' });
    });

    it('is not an error when the question had not left yet', async () => {
        const app = await setup();
        const release = server.hold(/POST/);
        await ask(app, 'q1');
        app.assistant.stop();
        release();
        await settle(3000);
        expect(app.assistant.messages.map((m) => [m.content, m.notSent])).toEqual([['q1', true]]);
        expect(app.chatError.value).toBe('');
        expect(app.assistant.loading).toBe(false);
    });

    it('tells the server first and keeps the partial answer with its notice', async () => {
        const app = await setup();
        await ask(app, 'q1');
        server.streams[0].write('Half');
        await settle();
        const release = server.hold(/stop$/);
        app.assistant.stop();
        await settle();
        expect(server.streams[0].aborted).toBe(false);
        expect(app.assistant.turnStatus(app.assistant.messages[1])).toBe('chatHistory.status.stopping');
        release();
        await settle(1500);
        expect(server.streams[0].aborted).toBe(true);
        expect(app.assistant.messages[1]).toMatchObject({ content: 'Half', notice: { code: 'stopped' }, streaming: false });
        expect(app.assistant.answerText(app.assistant.messages[1])).toBe('Half\n\n⚠️ chatExport.noticeStopped');
    });
});

describe('answers that arrive elsewhere', () => {
    const otherTab = () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        server.addMessage(chat, { role: 'user', content: 'q2' });
        return { chat, answer: server.addMessage(chat, { role: 'assistant', content: 'Ha', status: 'streaming' }) };
    };

    it('follows the answer of another tab until it ends', async () => {
        const { answer } = otherTab();
        const app = await setup();
        expect(app.assistant.loading).toBe(true);
        answer.content = 'Half';
        await settle(2000);
        expect(shown(app).at(-1)).toBe('Half');
        Object.assign(answer, { content: 'Whole', status: 'interrupted' });
        await settle(2000);
        expect(app.assistant.messages[3]).toMatchObject({ content: 'Whole', streaming: false, notice: { code: 'interrupted' } });
        const requests = server.calls.length;
        await settle(20000);
        expect(server.calls.length).toBe(requests);
    });

    it('goes on showing the newest message unless the user has scrolled away', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q', 'a']);
        const app = await setup();
        const before = app.host.shown;
        server.addMessage(chat, { role: 'user', content: 'q2' });
        server.addMessage(chat, { role: 'assistant', content: 'a2' });
        page.focusWindow();
        await settle();
        expect(app.host.shown).toBeGreaterThan(before);
        app.assistant.following = false;
        const after = app.host.shown;
        await settle(2000);     // two looks within a second count as one
        server.addMessage(chat, { role: 'user', content: 'q3' });
        server.addMessage(chat, { role: 'assistant', content: 'a3' });
        page.focusWindow();
        await settle(2000);
        expect(app.host.shown).toBe(after);
    });

    it('does not leave a row "answering" after another chat was opened', async () => {
        const { chat, answer } = otherTab();
        const app = await setup();
        app.chats.newChat();
        expect(app.isChatAnswering(rows(app)[0])).toBe(true);
        Object.assign(answer, { content: 'Whole', status: 'complete' });
        chat.updated_at = '2026-12-30T11:00:00Z';
        await settle(4000);
        expect(app.isChatAnswering(rows(app)[0])).toBe(false);
    });

    it('clears "answering" of a row that was never opened', async () => {
        const { answer } = otherTab();
        const app = await setup({ resume: false });
        expect(app.isChatAnswering(rows(app)[0])).toBe(true);
        Object.assign(answer, { content: 'Whole', status: 'complete' });
        await settle(4000);
        expect(app.isChatAnswering(rows(app)[0])).toBe(false);
    });

    it('goes on following the open chat after another one was deleted', async () => {
        const { answer } = otherTab();
        const other = server.addChat({ recording_id: 42 }, ['old', 'answer']);
        page.local.setItem('speakr.lastChat.7.42', String(server.chats[0].id));
        const app = await setup();
        await app.chats.open(other.id);
        await app.chats.open(server.chats[0].id);
        await app.confirmDeleteChat(other);
        expect(rows(app)).toHaveLength(1);
        Object.assign(answer, { content: 'Whole', status: 'complete' });
        await settle(2000);
        expect(shown(app).at(-1)).toBe('Whole');
    });
});

describe('drafts', () => {
    it('keeps the text of every chat and recording without a question', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const app = await setup();
        app.assistant.input = 'About this chat';
        app.chats.newChat();
        app.assistant.input = 'Something new';
        app.host.scope = 'recording:43';
        await app.chats.start({ resume: true });
        expect(app.assistant.input).toBe('');
        app.host.scope = 'recording:42';
        await app.chats.start({ resume: true });
        expect(app.assistant.input).toBe('Something new');
        await app.chats.open(chat.id);
        expect(app.assistant.input).toBe('About this chat');
        expect(page.dialogs).toEqual([]);
        // After a reload
        const again = await setup();
        await again.chats.open(chat.id);
        expect(again.assistant.input).toBe('About this chat');
    });

    it('keeps the text of a deleted chat in a new one', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        server.addChat({ recording_id: 42 }, ['q2', 'a2']);
        const app = await setup();
        await app.chats.open(chat.id);
        app.assistant.input = 'Typed';
        await app.confirmDeleteChat(chat);
        expect(app.chatActive.value).toBe(null);
        expect(app.assistant.input).toBe('Typed');
    });

    it('works where the browser refuses storage', async () => {
        const refuse = () => { throw new Error('SecurityError'); };
        page = installPage({ session: { getItem: refuse, setItem: refuse, removeItem: refuse },
            local: { getItem: refuse, setItem: refuse, removeItem: refuse } });
        server = page.server;
        const app = await setup();
        await ask(app, 'q1');
        server.streams[0].finish();
        await settle();
        expect(server.chats).toHaveLength(1);
    });
});

describe('long chats', () => {
    const longChat = () => server.addChat({ recording_id: 42 },
        ...Array.from({ length: 130 }, (_, i) => [`q${i}`, `a${i}`]));

    it('loads earlier messages above the ones shown', async () => {
        longChat();
        const app = await setup();
        expect(app.assistant.messages).toHaveLength(100);
        expect(app.assistant.hasOlder).toBe(true);
        await app.assistant.loadOlder();
        expect(app.assistant.messages).toHaveLength(200);
        expect(shown(app)[0]).toBe('q30');
        await app.assistant.loadOlder();
        expect(app.assistant.messages).toHaveLength(260);
        expect(app.assistant.hasOlder).toBe(false);
    });

    it('loads the whole chat for a download or a note, or says that it failed', async () => {
        longChat();
        const app = await setup();
        server.failNext(/before_seq/, 'network');
        expect(await app.chats.loadWhole()).toBe(false);
        expect(page.toasts).toEqual(['chatHistory.loadEarlierFailed']);
        expect(await app.chats.loadWhole()).toBe(true);
        expect(shown(app)).toHaveLength(260);
        expect(shown(app)[0]).toBe('q0');
    });

    it('keeps loaded earlier messages when the newest page is fetched again', async () => {
        const chat = longChat();
        const app = await setup();
        await app.chats.loadWhole();
        server.addMessage(chat, { role: 'user', content: 'new' });
        page.focusWindow();
        await settle();
        expect(app.assistant.messages).toHaveLength(261);
        expect(shown(app)[0]).toBe('q0');
        expect(app.assistant.hasOlder).toBe(false);
    });
});

describe('sources and a changed transcript', () => {
    it('numbers the citations of a reopened answer as the server stored them', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'He said [S12 "ship it"] and [S4].']);
        chat.messages[1].sources = [
            { n: 5, kind: 'segment', marker: '[S12 "ship it"]', segment_index: 11, start_time: 60, end_time: 64, speaker: 'Dana', quote: 'ship it', verified: true },
            { n: 6, kind: 'segment', marker: '[S4]', segment_index: 3, start_time: 12, end_time: 13, speaker: 'Sam', quote: null, verified: true },
        ];
        const app = await setup();
        const [, answer] = app.assistant.messages;
        expect(answer.sources.map((source) => [source.n, source.quote])).toEqual([[5, 'ship it'], [6, null]]);
        expect(app.assistant.messageText(answer)).toContain('ship it');
    });

    it('only notes that the transcript changed, and only for older answers', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        chat.stale_at = '2026-12-30T10:30:00Z';
        const app = await setup();
        expect(app.chatChanged.value).toBe(true);
        expect(app.assistant.disabled).toBe(false);
        chat.stale_at = chat.created_at;
        chat.updated_at = '2026-12-30T10:31:00Z';
        page.focusWindow();
        await settle();
        expect(app.chatChanged.value).toBe(false);
    });
});

describe('the list', () => {
    it('searches after a pause and ignores a reply for earlier text', async () => {
        server.addChat({ recording_id: 42, title: 'Budget' }, ['q', 'a']);
        server.addChat({ recording_id: 42, title: 'Travel' }, ['q', 'a']);
        const app = await setup();
        const release = server.hold(/q=bud/);
        app.onChatSearchInput('bud');
        await settle(250);
        app.onChatSearchInput('tra');
        await settle(250);
        release();
        await settle();
        expect(rows(app).map((row) => row.title)).toEqual(['Travel']);
        app.onChatSearchInput('zzz');
        await settle(250);
        expect(app.chatListView.value).toBe('noResults');
        app.onChatSearchInput('');
        await settle();
        expect(rows(app)).toHaveLength(2);
    });

    it('knows how many chats there are while a search shows some of them', async () => {
        server.addChat({ recording_id: 42, title: 'Budget' }, ['q', 'a']);
        const other = server.addChat({ recording_id: 42, title: 'Plan' }, ['q', 'a']);
        const app = await setup();
        const list = app.chats.lists['recording:42'];
        app.onChatSearchInput('nothing like it');
        await settle(300);
        expect(rows(app)).toEqual([]);
        expect(list.total).toBe(2);
        app.chats.newChat();
        await ask(app, 'One more');
        expect(list.total).toBe(3);
        app.onChatSearchInput('');
        await settle(300);
        expect(list.total).toBe(3);
        page.confirm = true;
        await app.confirmDeleteChat(other);
        expect(list.total).toBe(2);
        expect(list.total).toBe(rows(app).length);
    });

    it('pins at once and takes the pin back when that failed', async () => {
        server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        server.addChat({ recording_id: 42 }, ['q2', 'a2']);
        const app = await setup();
        await app.toggleChatPin(rows(app)[1]);
        expect(app.chatGroups.value[0].key).toBe('pinned');
        server.failNext(/PATCH/, 'network');
        await app.toggleChatPin(rows(app)[0]);
        expect(app.chatGroups.value[0].key).toBe('pinned');
        expect(page.toasts).toEqual(['chatHistory.actions.pinFailed']);
    });

    it('renames in a row and says what is wrong with a title', async () => {
        server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const app = await setup();
        app.beginChatRename(rows(app)[0]);
        app.chatRename.value = ' ';
        await app.commitChatRename();
        expect(app.chatRename.error).toBe('chatHistory.actions.renameEmpty');
        app.chatRename.value = 'Budget';
        await app.commitChatRename();
        expect(app.chatTitle.value).toBe('Budget');
        expect(app.isRenaming(rows(app)[0])).toBe(false);
    });

    it('deletes the open chat and shows the next one', async () => {
        server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const latest = server.addChat({ recording_id: 42 }, ['q2', 'a2']);
        const app = await setup();
        page.confirm = false;
        await app.confirmDeleteChat(latest);
        expect(server.chats).toHaveLength(2);
        page.confirm = true;
        await app.confirmDeleteChat(latest);
        expect(shown(app)).toEqual(['q1', 'a1']);
        expect(page.local.data['speakr.lastChat.7.42']).toBe(String(server.chats[0].id));
    });

    it('leaves a chat that was deleted elsewhere', async () => {
        server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const app = await setup();
        server.chats.length = 0;
        page.focusWindow();
        await settle();
        expect(page.toasts).toEqual(['chatHistory.chatDeleted']);
        expect(app.chatActive.value).toBe(null);
    });

    it('forgets the chats of deleted recordings', async () => {
        server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const app = await setup();
        app.assistant.input = 'Typed';
        app.chats.dropRecordings([42]);
        expect(page.session.data).toEqual({});
        expect(page.local.data).toEqual({});
    });
});

describe('saved chats turned off meanwhile', () => {
    it('goes on in this tab with the messages and the question', async () => {
        const chat = server.addChat({ recording_id: 42 }, ['q1', 'a1']);
        const app = await setup();
        server.failNext(/messages/, server.json({ code: 'persistent_chats_disabled', error: 'Turned off' }, 403));
        await ask(app, 'q2');
        expect(app.chats.enabled.value).toBe(false);
        const copied = app.host.turnedOff.messages;
        expect(copied.map((m) => m.content)).toEqual(['q1', 'a1']);
        expect(copied.map((m) => m.serverCopy)).toEqual([true, true]);
        expect(copied.map((m) => m.serverId)).toEqual(chat.messages.map((m) => m.id));
        copied.forEach((message) => expect(message).not.toHaveProperty('id'));
        expect(app.host.turnedOff.input).toBe('q2');
        expect(page.toasts).toEqual(['Turned off']);
    });
});
