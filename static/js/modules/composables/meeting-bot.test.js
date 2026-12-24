/**
 * The meeting bot composable against the API of the server (#796): what the form sends, the refusals in
 * words, the cards, Leave meeting, and when the list is polled. It runs with
 * a minimal Vue, a fake fetch that plays the server and a fake document.
 */

import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';

import { useMeetingBot } from './meeting-bot.js';

const ref = (value) => ({ value });
globalThis.Vue = {
    ref,
    reactive: (object) => object,
    computed: (fn) => ({ get value() { return fn(); } }),
    watch: () => {},
};

const listeners = {};
globalThis.document = {
    visibilityState: 'visible',
    addEventListener: (name, fn) => { (listeners[name] = listeners[name] || []).push(fn); },
};
const setVisibility = (state) => {
    document.visibilityState = state;
    for (const fn of listeners.visibilitychange || []) fn();
};
const store = new Map();
globalThis.sessionStorage = {
    getItem: (key) => (store.has(key) ? store.get(key) : null),
    setItem: (key, value) => store.set(key, String(value)),
};

const CONFIG = {
    enabled: true, provider: 'vexa', platforms: ['teams', 'zoom', 'google_meet'], default_name: 'Speakr recorder',
    notice_supported: { google_meet: true, teams: false, zoom: false }, max_minutes: 180,
};
const bot = (id, state, extra = {}) => ({
    id, platform: 'zoom', title: null, bot_name: 'Speakr recorder', state, failure_reason: null,
    created_at: '2026-12-05T10:00:00Z', recording_started_at: null, ended_at: null, recording_id: null, ...extra,
});

let server;
const json = (status, body) => ({ ok: status < 400, status, json: async () => body });

function makeServer() {
    return {
        config: { ...CONFIG },
        bots: [],
        calls: [],
        refuse: null,
        async fetch(url, options = {}) {
            const method = options.method || 'GET';
            const body = options.body ? JSON.parse(options.body) : null;
            this.calls.push({ url, method, body });
            if (url === '/api/meeting-bots/config') return json(200, this.config);
            if (url === '/api/meeting-bots/detect') {
                if (body.url.includes('zoom.us')) return json(200, { platform: 'zoom' });
                if (body.url.includes('meet.google.com')) return json(200, { platform: 'google_meet' });
                return json(400, { error: 'Unsupported', code: 'unsupported_host' });
            }
            if (url === '/api/meeting-bots' && method === 'GET') return json(200, { bots: this.bots });
            if (url === '/api/meeting-bots' && method === 'POST') {
                if (this.refuse) return json(409, { error: 'Server words', code: this.refuse });
                if (this.stranger && !body.separate && this.bots.some(b => b.state === 'asked')) {
                    return json(409, { error: 'Waiting', code: 'bot_request_waiting' });
                }
                if (this.taken && !body.join && !body.separate) return json(409, { error: 'Taken', code: this.stranger ? 'bot_ask_first' : 'bot_in_meeting' });
                if (this.oneBot && body.separate) return json(409, { error: 'One', code: 'provider_one_bot' });
                if (this.stranger && !body.separate) {
                    const asked = bot(5, 'asked', { title: body.title || null, bot_name: null, can_send_separate: true });
                    this.bots = [asked, ...this.bots];
                    return json(201, { bot: asked, joined: false });
                }
                const created = bot(this.stranger ? 6 : 5, 'joining', { title: body.title || null, held_by_others: !!this.taken });
                this.bots = [created, ...this.bots];
                return json(201, { bot: created, joined: !!this.taken });
            }
            const notes = url.match(/^\/api\/meeting-bots\/(\d+)\/notes$/);
            if (notes && method === 'PUT') {
                if (this.notesClosed) return json(409, { error: 'Closed', code: 'meeting_notes_closed' });
                const found = this.bots.find(b => b.id === Number(notes[1]));
                found.notes = body.notes;
                return json(200, { bot: { ...found } });
            }
            const leave = url.match(/^\/api\/meeting-bots\/(\d+)\/leave$/);
            if (leave && method === 'POST') {
                const found = this.bots.find(b => b.id === Number(leave[1]));
                if (found.state === 'asked') {
                    this.bots = this.bots.filter(b => b !== found);
                    return json(200, { bot: null });
                }
                if (found.held_by_others) found.released = true;
                else found.state = 'leaving';
                return json(200, { bot: { ...found } });
            }
            const answered = url.match(/^\/api\/meeting-bots\/(\d+)\/answer$/);
            if (answered && method === 'POST') {
                const found = this.bots.find(b => b.id === Number(answered[1]));
                const person = found.people.find(p => p.request_id === body.request_id);
                if (person.status !== 'asked') return json(409, { error: 'Late', code: 'bot_request_answered' });
                found.people = found.people.map(p => (p === person ? { ...p, status: body.accept ? 'accepted' : 'declined' } : p));
                return json(200, { bot: { ...found } });
            }
            return json(404, {});
        },
        count(url, method = 'GET') {
            return this.calls.filter(c => c.url === url && c.method === method).length;
        },
    };
}

function setup(overrides = {}) {
    const deps = {
        t: (key, params) => (params ? `${key} ${JSON.stringify(params)}` : key),
        tc: (key, count) => `${key}:${count}`,
        showToast: vi.fn(),
        csrfToken: ref('token'),
        currentUserName: ref('Ana'),
        selectedTagIds: ref([3, 1]),
        selectedFolderId: ref(7),
        uploadDialogTab: ref('meeting'),
        closeUploadView: vi.fn(),
        openUploadView: vi.fn(async () => {}),
        parseServerInstant: Date.parse,
        openRecording: vi.fn(async () => {}),
        onRecordingCreated: vi.fn(),
        showMeetingView: vi.fn(),
        hideMeetingView: vi.fn(),
        ...overrides,
    };
    return { deps, bot: useMeetingBot(deps) };
}

const flush = async () => { for (let i = 0; i < 10; i++) await Promise.resolve(); };

beforeEach(() => {
    vi.useFakeTimers();
    server = makeServer();
    globalThis.fetch = vi.fn((url, options) => server.fetch(url, options));
    globalThis.window = { confirmDialog: vi.fn(async () => true) };
    document.visibilityState = 'visible';
    for (const key of Object.keys(listeners)) delete listeners[key];
    store.clear();
});
afterEach(() => {
    vi.useRealTimers();
});

describe('the config', () => {
    it('offers nothing and asks for no list when the feature is off', async () => {
        server.config = { enabled: false };
        const { deps, bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        expect(mb.meetingBotEnabled.value).toBe(false);
        expect(server.count('/api/meeting-bots')).toBe(0);
        expect(deps.uploadDialogTab.value).toBe('upload');
    });

    it('treats a missing route as off', async () => {
        globalThis.fetch = vi.fn(async () => json(404, {}));
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        expect(mb.meetingBotEnabled.value).toBe(false);
    });

    it('fills the bot name from the config and asks for the list once', async () => {
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        expect(mb.meetingForm.botName).toBe('Speakr recorder');
        expect(mb.meetingForm.notice).toBe(true);
        expect(server.count('/api/meeting-bots')).toBe(1);
    });
});

describe('the form', () => {
    it('detects the platform after a pause in typing, and only the latest answer counts', async () => {
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        mb.meetingForm.url = 'https://example.com/x';
        mb.onMeetingUrlInput();
        mb.meetingForm.url = 'https://meet.google.com/abc-defg-hij';
        mb.onMeetingUrlInput();
        expect(mb.meetingForm.detecting).toBe(true);
        await vi.advanceTimersByTimeAsync(400);
        await flush();
        expect(server.count('/api/meeting-bots/detect', 'POST')).toBe(1);
        expect(mb.meetingForm.platform).toBe('google_meet');
        expect(mb.meetingPlatformName.value).toBe('Google Meet');
        expect(mb.meetingNoticeShown.value).toBe(true);
        expect(mb.canStartMeeting.value).toBe(true);
    });

    it('says why a link is refused', async () => {
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        mb.meetingForm.url = 'https://example.com/x';
        mb.onMeetingUrlInput();
        await vi.advanceTimersByTimeAsync(400);
        await flush();
        expect(mb.meetingForm.platform).toBeNull();
        expect(mb.meetingForm.detectError).toBe('meetingBot.errors.unsupported_host');
        expect(mb.canStartMeeting.value).toBe(false);
    });

    it('sends the form as the contract has it, closes the dialog and polls', async () => {
        const { deps, bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        mb.meetingForm.url = ' https://us02web.zoom.us/j/1?pwd=x ';
        mb.onMeetingUrlPaste();
        await vi.advanceTimersByTimeAsync(0);
        await flush();
        mb.meetingForm.title = 'Budget review';
        await mb.startMeetingBot();
        const post = server.calls.find(c => c.url === '/api/meeting-bots' && c.method === 'POST');
        // Zoom has no notice with this provider: false is sent whatever the box says
        expect(post.body).toEqual({ url: 'https://us02web.zoom.us/j/1?pwd=x', bot_name: 'Speakr recorder', notice: false,
            title: 'Budget review', tag_ids: [3, 1], folder_id: 7 });
        expect(deps.closeUploadView).toHaveBeenCalled();
        // The new bot opens in the meeting view
        expect(deps.showMeetingView).toHaveBeenCalled();
        expect(mb.meetingViewCard.value.id).toBe(5);
        expect(mb.meetingViewHint.value).toBe('meetingBot.view.joiningHint');
        expect(mb.meetingForm.url).toBe('');
        expect(mb.meetingCards.value.map(c => c.id)).toEqual([5]);
        const lists = server.count('/api/meeting-bots');
        await vi.advanceTimersByTimeAsync(5000);
        await flush();
        expect(server.count('/api/meeting-bots')).toBe(lists + 1);
    });

    it('sends nothing with a name refused, and shows the rule', async () => {
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        mb.meetingForm.url = 'https://us02web.zoom.us/j/1';
        mb.onMeetingUrlPaste();
        await vi.advanceTimersByTimeAsync(0);
        await flush();
        mb.meetingForm.botName = 'Ana';
        expect(mb.meetingNameMessage.value).toBe('');
        await mb.startMeetingBot();
        expect(server.count('/api/meeting-bots', 'POST')).toBe(0);
        expect(mb.meetingNameMessage.value).toContain('meetingBot.name.recorderWord');
        mb.meetingForm.botName = '';
        expect(mb.meetingNameMessage.value).toContain('meetingBot.name.empty');
    });

    it('words a refusal by its code, and keeps the words of the server for another code', async () => {
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        mb.meetingForm.url = 'https://us02web.zoom.us/j/1';
        mb.onMeetingUrlPaste();
        await vi.advanceTimersByTimeAsync(0);
        await flush();
        server.refuse = 'limit_instance';
        await mb.startMeetingBot();
        expect(mb.meetingForm.error).toBe('meetingBot.errors.limit_instance');
        server.refuse = 'something_new';
        await mb.startMeetingBot();
        expect(mb.meetingForm.error).toBe('Server words');
    });

    it('offers to join when a bot is in the meeting, and joins only after that choice', async () => {
        server.taken = true;
        const { deps, bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        const paste = async (url) => {
            mb.meetingForm.url = url;
            mb.onMeetingUrlPaste();
            mb.onMeetingUrlInput();
            await vi.advanceTimersByTimeAsync(400);
            await flush();
        };
        const posts = () => server.calls.filter(c => c.url === '/api/meeting-bots' && c.method === 'POST');
        await paste('https://us02web.zoom.us/j/1');
        await mb.startMeetingBot();
        expect(mb.meetingForm.joinOffered).toBe('join');
        expect(mb.meetingForm.error).toBe('');
        expect(posts().map(c => c.body.join)).toEqual([undefined]);
        // Another link is another meeting
        await paste('https://us02web.zoom.us/j/2');
        expect(mb.meetingForm.joinOffered).toBe('');
        await mb.startMeetingBot();
        await mb.startMeetingBot();
        expect(posts().map(c => c.body.join)).toEqual([undefined, undefined, true]);
        expect(mb.meetingForm.joinOffered).toBe('');
        expect(deps.showToast.mock.calls[0][0]).toBe('meetingBot.joined');
        expect(mb.meetingViewCard.value.id).toBe(5);
    });
});

describe('the cards and the polling', () => {
    it('polls every 5 s while a bot is active, and stops when none is', async () => {
        server.bots = [bot(1, 'recording', { recording_started_at: '2026-12-05T10:00:00Z' })];
        const { deps, bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        expect(mb.activeMeetingCount.value).toBe(1);
        expect(mb.meetingQueuePart.value).toMatchObject({ key: 'meetings', count: 1, text: 'meetingBot.queueCount:1' });
        const card = mb.meetingCards.value[0];
        expect(card.view).toMatchObject({ platform: 'Zoom', tone: 'proc', canLeave: true, canOpen: false,
            since: Date.parse('2026-12-05T10:00:00Z') });
        await vi.advanceTimersByTimeAsync(5000);
        await flush();
        expect(server.count('/api/meeting-bots')).toBe(2);

        server.bots = [bot(1, 'done', { recording_id: 44, ended_at: new Date().toISOString() })];
        await vi.advanceTimersByTimeAsync(5000);
        await flush();
        expect(deps.onRecordingCreated).toHaveBeenCalledTimes(1);
        expect(deps.showToast).toHaveBeenCalled();
        const ended = mb.meetingCards.value[0];
        expect(ended.view).toMatchObject({ canOpen: true, canLeave: false, ended: true, tone: 'ok' });
        const lists = server.count('/api/meeting-bots');
        await vi.advanceTimersByTimeAsync(20000);
        await flush();
        expect(server.count('/api/meeting-bots')).toBe(lists);

        await mb.openMeetingRecording(ended);
        expect(deps.openRecording).toHaveBeenCalledWith(44);
        mb.dismissMeetingCard(ended);
        expect(mb.meetingCards.value).toEqual([]);
        expect(JSON.parse(store.get('speakr.meetingBotDismissed'))).toEqual([1]);
    });

    it('keeps the bots in a meeting apart from the ended ones, and clears ended ones by a rule', async () => {
        const now = new Date().toISOString();
        server.bots = [
            bot(1, 'recording', { recording_started_at: now }),
            bot(2, 'done', { recording_id: 44, ended_at: now }),
            bot(3, 'failed', { failure_reason: 'join_failed', ended_at: now }),
        ];
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        expect(mb.liveMeetingCards.value.map(c => c.id)).toEqual([1]);
        expect(mb.endedMeetingCards.value.map(c => c.id)).toEqual([2, 3]);
        mb.dismissMeetingCardsWhere(b => b.state === 'done');
        expect(mb.endedMeetingCards.value.map(c => c.id)).toEqual([3]);
        // A bot in a meeting is never cleared
        mb.dismissMeetingCardsWhere(() => true);
        expect(mb.endedMeetingCards.value).toEqual([]);
        expect(mb.liveMeetingCards.value.map(c => c.id)).toEqual([1]);
    });

    it('pauses while the tab is hidden and asks at once when it is back', async () => {
        server.bots = [bot(1, 'joining')];
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        setVisibility('hidden');
        await vi.advanceTimersByTimeAsync(20000);
        await flush();
        expect(server.count('/api/meeting-bots')).toBe(1);
        setVisibility('visible');
        await flush();
        expect(server.count('/api/meeting-bots')).toBe(2);
    });

    it('asks before the bot leaves, and sends nothing when the user stays', async () => {
        server.bots = [bot(2, 'waiting_room', { title: 'Weekly sync' })];
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        window.confirmDialog = vi.fn(async () => false);
        await mb.leaveMeetingBot(mb.meetingCards.value[0]);
        expect(server.count('/api/meeting-bots/2/leave', 'POST')).toBe(0);
        window.confirmDialog = vi.fn(async () => true);
        await mb.leaveMeetingBot(mb.meetingCards.value[0]);
        expect(window.confirmDialog.mock.calls[0][0]).toMatchObject({ danger: true, confirmLabel: 'meetingBot.leave' });
        expect(server.count('/api/meeting-bots/2/leave', 'POST')).toBe(1);
        expect(mb.meetingCards.value[0].state).toBe('leaving');
        expect(mb.meetingCards.value[0].view.canLeave).toBe(false);
    });

    it('says that the bot stays for the others, and keeps the card of a user who left', async () => {
        server.bots = [bot(4, 'recording', { title: 'Weekly sync', held_by_others: true })];
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        await mb.leaveMeetingBot(mb.meetingCards.value[0]);
        expect(window.confirmDialog.mock.calls[0][0].message).toContain('meetingBot.leaveConfirm.messageShared');
        const card = mb.liveMeetingCards.value[0];
        expect(card.state).toBe('recording');
        expect(card.view).toMatchObject({ released: true, canLeave: false });
        mb.openMeetingView(card);
        expect(mb.meetingViewHint.value).toBe('meetingBot.view.releasedHint');
        mb.closeMeetingView();
    });

    it('says that a recording of someone else is shared', async () => {
        server.bots = [bot(6, 'processing', { title: 'Weekly sync' })];
        const { deps, bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        server.bots = [bot(6, 'done', { title: 'Weekly sync', recording_id: 9, shared: true })];
        await mb.loadMeetingBots();
        expect(deps.showToast.mock.calls[0][0]).toContain('meetingBot.sharedToast');
        mb.openMeetingView(mb.meetingCards.value[0]);
        expect(mb.meetingViewHint.value).toBe('meetingBot.view.sharedHint');
        mb.closeMeetingView();
    });

    it('says why a bot failed', async () => {
        server.bots = [bot(3, 'failed', { failure_reason: 'removed', ended_at: new Date().toISOString() })];
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        expect(mb.meetingCards.value[0].view).toMatchObject({ reason: 'meetingBot.failure.removed', tone: 'error' });
        expect(mb.meetingQueuePart.value).toBeNull();
    });
});

describe('the meeting view', () => {
    it('shows the state and the time since the recording started, and saves the notes when it closes', async () => {
        const started = new Date(Date.now() - 65_000).toISOString();
        server.bots = [bot(1, 'recording', { recording_started_at: started, notes: '- agenda' })];
        const { deps, bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        mb.openMeetingView(mb.liveMeetingCards.value[0]);
        expect(deps.showMeetingView).toHaveBeenCalled();
        expect(mb.meetingViewCard.value.view.canLeave).toBe(true);
        expect(mb.meetingNotes.value).toBe('- agenda');
        expect(mb.meetingViewElapsed.value).toBe('1:05');
        await vi.advanceTimersByTimeAsync(2000);
        expect(mb.meetingViewElapsed.value).toBe('1:07');

        mb.meetingNotes.value = '- agenda\n- budget';
        mb.closeMeetingView();
        await flush();
        const put = server.calls.find(c => c.url === '/api/meeting-bots/1/notes');
        expect(put).toMatchObject({ method: 'PUT', body: { notes: '- agenda\n- budget' } });
        expect(deps.hideMeetingView).toHaveBeenCalled();
        expect(mb.meetingViewCard.value).toBeNull();
    });

    it('sends nothing when the notes did not change, and closes them once the recording holds them', async () => {
        server.bots = [bot(2, 'waiting_room')];
        const { bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        mb.openMeetingView(mb.liveMeetingCards.value[0]);
        expect(mb.meetingViewHint.value).toBe('meetingBot.view.waitingHint {"name":"Speakr recorder"}');
        mb.meetingViewClosed();
        await flush();
        expect(server.count('/api/meeting-bots/2/notes', 'PUT')).toBe(0);

        mb.openMeetingView(mb.liveMeetingCards.value[0]);
        server.notesClosed = true;
        mb.meetingNotes.value = 'late';
        mb.meetingViewClosed();
        await flush();
        expect(mb.meetingNotesState.value).toBe('closed');
    });

    it('opens the recording of a finished meeting', async () => {
        server.bots = [bot(3, 'done', { recording_id: 44, ended_at: new Date().toISOString() })];
        const { deps, bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        mb.openMeetingView(server.bots[0]);
        expect(mb.meetingNotesClosed.value).toBe(true);
        expect(mb.meetingViewHint.value).toBe('meetingBot.view.doneHint');
        await mb.openMeetingViewRecording();
        expect(deps.openRecording).toHaveBeenCalledWith(44);
    });
});

describe('requests for a recording', () => {
    const question = (id, name, status = 'asked') => ({ request_id: id, name, status });

    it('asks after that choice, shows the wait, and can be withdrawn', async () => {
        server.taken = server.stranger = true;
        const { deps, bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        mb.meetingForm.url = 'https://us02web.zoom.us/j/1';
        mb.onMeetingUrlPaste();
        mb.onMeetingUrlInput();
        await vi.advanceTimersByTimeAsync(400);
        await flush();
        await mb.startMeetingBot();
        expect(mb.meetingForm.joinOffered).toBe('ask');
        await mb.startMeetingBot();
        expect(deps.showToast.mock.calls[0][0]).toBe('meetingBot.asked');
        expect(mb.meetingViewHint.value).toBe('meetingBot.view.askedHint');
        const card = mb.liveMeetingCards.value[0];
        expect(card.view).toMatchObject({ canWithdraw: true, canLeave: false, ended: false, request: true });
        expect(mb.meetingQueuePart.value).toBeNull();
        expect(mb.meetingRequestPart.value.text).toBe('meetingBot.state.asked');
        await mb.withdrawMeetingRequest(card);
        expect(mb.liveMeetingCards.value).toEqual([]);
        expect(deps.hideMeetingView).toHaveBeenCalled();
    });

    it('offers a separate bot beside the wait, with the link typed before', async () => {
        server.taken = server.stranger = true;
        const { deps, bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        const paste = async (url) => {
            mb.meetingForm.url = url;
            mb.onMeetingUrlPaste();
            mb.onMeetingUrlInput();
            await vi.advanceTimersByTimeAsync(400);
            await flush();
        };
        const posts = () => server.calls.filter(c => c.url === '/api/meeting-bots' && c.method === 'POST').map(c => c.body);
        await paste('https://us02web.zoom.us/j/1');
        await mb.startMeetingBot();
        await mb.startMeetingBot();
        // The link again: the form says that the user waits, and offers the separate bot
        await paste('https://us02web.zoom.us/j/1');
        await mb.startMeetingBot();
        expect([mb.meetingForm.joinOffered, mb.meetingForm.offerCode]).toEqual(['separate', 'bot_request_waiting']);
        mb.resetMeetingOffer();
        // From the card
        await mb.openSeparateMeetingBot(mb.liveMeetingCards.value[0]);
        await flush();
        expect(deps.openUploadView).toHaveBeenCalled();
        expect(mb.meetingForm).toMatchObject({ url: 'https://us02web.zoom.us/j/1', platform: 'zoom', joinOffered: 'separate' });
        server.oneBot = true;
        await mb.startMeetingBot();
        expect(mb.meetingForm.error).toBe('meetingBot.errors.provider_one_bot');
        expect(mb.meetingForm.joinOffered).toBe('separate');
        server.oneBot = false;
        // A name outside the rule stops it, as for any bot that is sent
        mb.meetingForm.botName = 'Ana';
        const before = posts().length;
        await mb.startMeetingBot();
        expect(posts().length).toBe(before);
        mb.meetingForm.botName = 'Speakr recorder';
        await mb.startMeetingBot();
        expect(posts().at(-1)).toMatchObject({ separate: true });
        expect(posts().at(-1).join).toBeUndefined();
        expect(mb.meetingForm.separate).toBe(false);
        expect(mb.meetingViewCard.value.id).toBe(6);
    });

    it('tells the user the answer, once', async () => {
        server.bots = [bot(1, 'asked'), bot(2, 'asked')];
        const { deps, bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        server.bots = [bot(1, 'done', { recording_id: 9, shared: true }), bot(2, 'declined')];
        await vi.advanceTimersByTimeAsync(60000);
        await flush();
        expect(deps.showToast.mock.calls.map(c => c[0].split(' ')[0]))
            .toEqual(['notifications.meetingBotAccepted', 'notifications.meetingBotDeclined']);
        expect(deps.onRecordingCreated).toHaveBeenCalledTimes(1);
        // The declined request stays in the group of the meetings until it is removed
        expect(mb.liveMeetingCards.value.map(c => [c.id, c.view.ended])).toEqual([[2, true]]);
        mb.dismissMeetingCard(mb.liveMeetingCards.value[0]);
        expect(mb.liveMeetingCards.value).toEqual([]);
    });

    it('announces a new question and sends the answer', async () => {
        const recording = bot(1, 'recording', { can_answer: true, people: [question(7, 'Ben')] });
        server.bots = [recording];
        const { deps, bot: mb } = setup();
        await mb.loadMeetingBotConfig();
        expect(deps.showToast).not.toHaveBeenCalled();
        server.bots = [{ ...recording, people: [question(7, 'Ben'), question(8, 'Cleo')] }];
        await vi.advanceTimersByTimeAsync(5000);
        await flush();
        expect(deps.showToast).toHaveBeenCalledTimes(1);
        expect(deps.showToast.mock.calls[0][0]).toContain('Cleo');
        expect(mb.meetingRequestPart.value).toMatchObject({ count: 2, text: 'meetingBot.question.count {"count":2}' });
        const [first, second] = mb.meetingQuestions.value;
        await mb.answerMeetingRequest(first.bot, first, true);
        await mb.answerMeetingRequest(second.bot, second, false);
        expect(server.calls.filter(c => c.url.endsWith('/answer')).map(c => c.body))
            .toEqual([{ request_id: 7, accept: true }, { request_id: 8, accept: false }]);
        expect(mb.meetingQuestions.value).toEqual([]);
        // Somebody else was first
        await mb.answerMeetingRequest(first.bot, first, true);
        expect(deps.showToast.mock.calls.at(-1)[0]).toBe('meetingBot.errors.bot_request_answered');
    });
});
