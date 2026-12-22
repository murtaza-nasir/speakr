// The Calendar tab of Account settings against a small fake page: when it
// reads the state, what a refresh leaves alone, and what a failure shows.
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { initMeetingCalendar } from './meeting-calendar.js';
import { FIRST_CHECK_DELAY_MS, REFRESH_DELAY_MS, RETRY_DELAY_MS } from '../modules/utils/meeting-calendar.js';

class FakeElement {
    constructor(classes = []) {
        this.classes = new Set(classes);
        this.classList = {
            contains: (name) => this.classes.has(name),
            add: (name) => this.classes.add(name),
            remove: (name) => this.classes.delete(name),
        };
        this.hidden = false;
        this.textContent = '';
        this.value = '';
        this.children = [];
        this.listeners = {};
    }
    addEventListener(type, fn) { (this.listeners[type] ||= []).push(fn); }
    fire(type) { (this.listeners[type] || []).forEach((fn) => fn({ preventDefault() {} })); }
    setAttribute() {}
    append(...nodes) { this.children.push(...nodes); }
    appendChild(node) { this.children.push(node); }
    replaceChildren(...nodes) { this.children = nodes; this.replaced = (this.replaced || 0) + 1; }
    querySelector() { return this.focusedSelect || null; }
    querySelectorAll() { return this.inputs || []; }
}

const IDS = ['calendarStatusText', 'calendarError', 'calendarStatusDetail', 'calendarConnectBtn', 'calendarConnectLabel',
    'calendarDisconnectBtn', 'calendarSettingsForm', 'calendarKeywordRow', 'calendarKeyword', 'calendarDomains',
    'calendarMeetingsSection', 'calendarMeetings', 'calendarMeetingsEmpty', 'calendarUpcomingHelp'];

const meeting = (extra = {}) => ({
    id: 1, title: 'Weekly', start_at: '2026-12-21T13:00:00Z', end_at: '2026-12-21T14:00:00Z', platform: 'teams',
    choice: 'auto', state: 'scheduled', reason: null, gets_bot: false, series_paused: false, ...extra,
});
const answer = (connection = {}, meetings = []) => ({
    available: true, default_keyword: '#speakr', keyword_max_length: 50, lookahead_hours: 12, meetings,
    connection: { account_email: 'a@example.test', mode: 'off', keyword: null, status: 'connected',
        last_sync_at: '2026-12-21T12:00:00Z', ...connection },
});

let page;
let requests;
let respond;

function openPage({ search = '', withTab = true } = {}) {
    const els = Object.fromEntries(IDS.map((id) => [id, new FakeElement()]));
    els['content-calendar'] = new FakeElement();
    els.calendarSettingsForm.inputs = ['off', 'all', 'keyword'].map((value) => ({ value, checked: false }));
    const documentListeners = {};
    vi.stubGlobal('document', {
        hidden: false,
        getElementById: (id) => (withTab ? els[id] : null) || null,
        querySelector: () => null,
        createElement: () => new FakeElement(),
        addEventListener: (type, fn) => { documentListeners[type] = fn; },
    });
    vi.stubGlobal('window', {
        location: { search, pathname: '/account', hash: '#calendar' },
        history: { replaceState: vi.fn() },
    });
    const toasts = [];
    const calendar = initMeetingCalendar({
        tf: (key, fallback) => fallback, showToast: (message, type) => toasts.push([message, type]),
    });
    page = {
        els, toasts, calendar,
        choose: (mode) => els.calendarSettingsForm.inputs.forEach((input) => { input.checked = input.value === mode; }),
        mode: () => (els.calendarSettingsForm.inputs.find((input) => input.checked) || {}).value,
        visibility: (hidden) => { document.hidden = hidden; documentListeners.visibilitychange(); },
    };
    return page;
}

const pass = (ms) => vi.advanceTimersByTimeAsync(ms);

beforeEach(() => {
    vi.useFakeTimers();
    requests = [];
    respond = () => answer();
    vi.stubGlobal('fetch', async (url, options) => {
        requests.push(`${options.method} ${url}`);
        const body = await respond(options.method, url);
        if (body instanceof Error) throw body;
        const { status = 200, ...data } = body;
        return { ok: status < 400, status, json: async () => data };
    });
});

afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
});

describe('reading the state', () => {
    it('asks nothing before the tab is opened', async () => {
        openPage();
        await pass(REFRESH_DELAY_MS * 2);
        expect(requests).toEqual([]);
    });

    it('asks often until the first check of a new connection, then every minute', async () => {
        openPage();
        respond = () => answer({ last_sync_at: null });
        page.calendar.load();
        await pass(0);
        expect(page.els.calendarStatusDetail.textContent).toContain('Not checked yet');
        respond = () => answer({}, [meeting()]);
        await pass(FIRST_CHECK_DELAY_MS);
        expect(page.els.calendarStatusDetail.textContent).toContain('Last checked');
        expect(page.els.calendarMeetings.children).toHaveLength(1);
        expect(requests).toHaveLength(2);
        await pass(REFRESH_DELAY_MS);
        expect(requests).toHaveLength(3);
    });

    it('stays well inside 1000 requests per hour when the first check never comes', async () => {
        openPage();
        respond = () => answer({ last_sync_at: null });
        page.calendar.load();
        await pass(3600000);
        expect(requests.length).toBeLessThan(150);
    });

    it('stops while the page is hidden and catches up when it is shown', async () => {
        openPage();
        page.calendar.load();
        await pass(0);
        page.visibility(true);
        await pass(REFRESH_DELAY_MS * 5);
        expect(requests).toHaveLength(1);
        page.visibility(false);
        await pass(0);
        expect(requests).toHaveLength(2);
    });

    it('does not ask again at once when the page was hidden for a moment', async () => {
        openPage();
        page.calendar.load();
        await pass(1000);
        page.visibility(true);
        page.visibility(false);
        await pass(1000);
        expect(requests).toHaveLength(1);
    });

    it('stops when another tab is opened', async () => {
        openPage();
        page.calendar.load();
        await pass(0);
        page.els['content-calendar'].classes.add('hidden');
        await pass(REFRESH_DELAY_MS * 3);
        expect(requests.length).toBeLessThanOrEqual(2);
    });

    it('asks only once without a connection', async () => {
        openPage();
        respond = () => ({ ...answer(), connection: null });
        page.calendar.load();
        await pass(REFRESH_DELAY_MS * 3);
        expect(requests).toHaveLength(1);
    });
});

describe('what a refresh leaves alone', () => {
    it('keeps an unsaved mode and keyword, and takes over a change made elsewhere otherwise', async () => {
        openPage();
        page.calendar.load();
        await pass(0);
        expect(page.mode()).toBe('off');
        page.choose('keyword');
        page.els.calendarKeyword.value = '#mine';
        await pass(REFRESH_DELAY_MS);
        expect(requests).toHaveLength(2);
        expect([page.mode(), page.els.calendarKeyword.value]).toEqual(['keyword', '#mine']);
        page.choose('off');
        page.els.calendarKeyword.value = '#speakr';
        respond = () => answer({ mode: 'all' });
        await pass(REFRESH_DELAY_MS);
        expect(page.mode()).toBe('all');
    });

    it('shows the saved settings as the server stored them', async () => {
        openPage();
        page.calendar.load();
        await pass(0);
        page.choose('keyword');
        page.els.calendarKeyword.value = '  #mine ';
        respond = () => answer({ mode: 'keyword', keyword: '#mine' });
        page.els.calendarSettingsForm.fire('submit');
        await pass(0);
        expect(requests.at(-1)).toBe('PUT /api/meeting-calendar/settings');
        expect(page.els.calendarKeyword.value).toBe('#mine');
    });

    it('leaves the list alone while a choice list is in use, and when nothing changed', async () => {
        openPage();
        respond = () => answer({}, [meeting()]);
        page.calendar.load();
        await pass(0);
        const list = page.els.calendarMeetings;
        expect(list.replaced).toBe(1);
        await pass(REFRESH_DELAY_MS);
        expect(list.replaced).toBe(1);
        respond = () => answer({}, [meeting({ title: 'Moved' })]);
        list.focusedSelect = {};
        await pass(REFRESH_DELAY_MS);
        expect(list.replaced).toBe(1);
        list.focusedSelect = null;
        await pass(REFRESH_DELAY_MS);
        expect(list.replaced).toBe(2);
    });

    it('drops a refresh that a change overtook, and asks nothing during the change', async () => {
        openPage();
        page.calendar.load();
        await pass(0);
        let finishRefresh;
        let finishSave;
        respond = () => new Promise((resolve) => { finishRefresh = resolve; });
        await pass(REFRESH_DELAY_MS);
        page.choose('all');
        respond = () => new Promise((resolve) => { finishSave = resolve; });
        page.els.calendarSettingsForm.fire('submit');
        await pass(0);
        finishSave(answer({ mode: 'all' }));
        await pass(0);
        finishRefresh(answer({ mode: 'off' }));
        await pass(0);
        expect(page.mode()).toBe('all');

        page.els.calendarSettingsForm.fire('submit');
        const before = requests.length;
        page.visibility(true);
        page.visibility(false);
        await pass(REFRESH_DELAY_MS * 2);
        expect(requests).toHaveLength(before);
    });
});

describe('the people of a meeting', () => {
    const people = (extra) => meeting({ organizer: 'Bob', attendees: ['A', 'B', 'C', 'D', 'E'], ...extra });
    // The row's text block: title and status, time, people.
    const lines = () => page.els.calendarMeetings.children[0].children[0].children;
    const show = async (row) => {
        respond = () => answer({}, [row]);
        page.calendar.load();
        await pass(0);
    };

    it('are shown with the rest folded away, and stay open over a refresh', async () => {
        openPage();
        await show(people());
        let [names, toggle] = lines()[2].children;
        expect(names.textContent).toBe('Organizer: Bob · Attendees: A; B; C');
        expect([toggle.hidden, toggle.textContent]).toEqual([false, '+2 more']);
        toggle.fire('click');
        expect(names.textContent).toBe('Organizer: Bob · Attendees: A; B; C; D; E');
        expect(toggle.textContent).toBe('Show fewer');
        respond = () => answer({}, [people({ title: 'Renamed' })]);
        await pass(REFRESH_DELAY_MS);
        expect(lines()[0].children[0].textContent).toBe('Renamed');
        [names, toggle] = lines()[2].children;
        expect(names.textContent).toContain('D; E');
        toggle.fire('click');
        expect(names.textContent).not.toContain('D; E');
    });

    it('need no button when they fit, and no line when there are none', async () => {
        openPage();
        await show(people({ attendees: ['<b>A</b>'] }));
        expect(lines()[2].children[0].textContent).toBe('Organizer: Bob · Attendees: <b>A</b>');
        expect(lines()[2].children[1].hidden).toBe(true);
        await show(meeting());
        expect(lines()).toHaveLength(2);
    });
});

describe('the status of a meeting', () => {
    const row = async (extra) => {
        openPage();
        respond = () => answer({}, [meeting(extra)]);
        page.calendar.load();
        await pass(0);
        const item = page.els.calendarMeetings.children[0];
        return { marked: item.className.includes('inset'), badge: item.children[0].children[0].children[1] };
    };

    it.each([
        ['a coming bot', { gets_bot: true }, 'fa-robot', 'meetingCalendar.status.botJoins', true],
        ['a bot on its way', { state: 'sent' }, 'fa-robot', 'meetingCalendar.state.sent', true],
        ['a recording', { state: 'recorded' }, 'fa-check', 'meetingCalendar.state.recorded', false],
        ['another try', { gets_bot: true, reason: 'limit_user' }, 'fa-exclamation-triangle', 'meetingCalendar.status.retrying', false],
        ['a paused series', { series_paused: true }, 'fa-exclamation-triangle', 'meetingCalendar.status.seriesPaused', false],
        ['a refusal', { state: 'not_admitted' }, 'fa-exclamation-triangle', 'meetingCalendar.state.not_admitted', false],
        ['a missed meeting', { state: 'missed' }, 'fa-times-circle', 'meetingCalendar.state.missed', false],
    ])('is a badge with a symbol beside the title: %s', async (name, extra, symbol, words, marks) => {
        const { marked, badge } = await row(extra);
        expect(badge.className).toContain('pill-status');
        expect(badge.children[0].className).toBe(`fas ${symbol}`);
        expect(badge.children[1].textContent).toContain(words);
        expect(marked).toBe(marks);
    });

    it.each([
        ['no bot', {}, 'meetingCalendar.status.noBot'],
        ['no link', { platform: null }, 'meetingCalendar.status.noLink'],
    ])('is plain text without a badge: %s', async (name, extra, words) => {
        const { marked, badge } = await row(extra);
        expect(badge.className).not.toContain('pill-status');
        expect(badge.children).toHaveLength(1);
        expect(badge.children[0].textContent).toBe(words);
        expect(marked).toBe(false);
    });
});

describe('failures', () => {
    it.each([
        ['an error of the server', () => ({ status: 429, error: 'Too many requests' }), 'Too many requests'],
        ['no answer', () => new TypeError('Failed to fetch'), 'The calendar could not be loaded.'],
        ['an answer that cannot be shown', () => answer({}, [null]), 'The calendar could not be loaded.'],
        ['a calendar switched off since', () => ({ available: false }), 'The calendar could not be loaded.'],
    ])('says so in the tab and tries again: %s', async (name, failure, message) => {
        vi.spyOn(console, 'error').mockImplementation(() => {});
        openPage();
        respond = failure;
        page.calendar.load();
        await pass(0);
        expect(page.els.calendarError.hidden).toBe(false);
        expect(page.els.calendarError.textContent).toBe(message);
        expect(page.els.calendarStatusText.hidden).toBe(true);
        respond = () => answer();
        await pass(RETRY_DELAY_MS);
        expect(page.els.calendarError.hidden).toBe(true);
        expect(page.els.calendarStatusText.hidden).toBe(false);
    });

    it('are followed by tries at growing waits, and by the usual minute after an answer', async () => {
        openPage();
        respond = () => new TypeError('Failed to fetch');
        page.calendar.load();
        await pass(0);
        const counts = [];
        for (const wait of [2000, 4000, 8000, 16000, 32000, 60000, 60000]) {
            await pass(wait - 1);
            const before = requests.length;
            await pass(1);
            counts.push(requests.length - before);
        }
        expect(counts).toEqual([1, 1, 1, 1, 1, 1, 1]);
        expect(requests).toHaveLength(8);
        respond = () => answer();
        await pass(60000);
        await pass(REFRESH_DELAY_MS - 1);
        expect(requests).toHaveLength(9);
        respond = () => new TypeError('Failed to fetch');
        await pass(1);
        await pass(RETRY_DELAY_MS);
        expect(requests).toHaveLength(11);
    });
});

describe('the result of the sign-in', () => {
    it('is shown and removed from the address, also when the account has no Calendar tab', () => {
        openPage({ search: '?calendar=calendar_not_available', withTab: false });
        expect(page.toasts).toEqual([['server.apiError.calendar_not_available', 'error']]);
        expect(window.history.replaceState).toHaveBeenCalledWith(null, '', '/account#calendar');
        expect(() => page.calendar.load()).not.toThrow();
    });
});
