// The Calendar tab of Account settings: connect an Outlook calendar, choose
// which meetings get the meeting bot, and switch single meetings on or off.
// The rules are on the server (src/services/meeting_calendar/service.py);
// the words come from modules/utils/meeting-calendar.js.
//
// While the tab is open and the page visible, the state is read again: every
// few seconds until the first check of a new connection, then every minute.
// A refresh leaves unsaved settings and a choice list in use as they are.
//
// Titles and names come from the calendar, so every text of a meeting is set
// with textContent, never as HTML.

import {
    CHOICES, FIRST_CHECK_DELAY_MS, REFRESH_DELAY_MS, canChoose, canResume, foldAttendees, formatMeetingTime,
    hasUnsavedSettings, joinNames, meetingStatus, reasonKey, refreshDelay, resultMessage, retryDelay,
} from '../modules/utils/meeting-calendar.js';
import { platformLabel } from '../modules/utils/meeting-bot.js';

// The badge of a meeting's status by tone: colours and symbol. The badge of a
// coming bot has the colours of the ok badge the other way round, so it is the
// strongest on the page in every theme. A muted status is text without a badge.
const BADGES = {
    bot: ['bg-[var(--text-success-strong)] text-[var(--bg-success-light)]', 'fa-robot'],
    ok: ['bg-[var(--bg-success-light)] text-[var(--text-success-strong)]', 'fa-check'],
    warn: ['bg-[var(--bg-warn-light)] text-[var(--text-warn-strong)]', 'fa-exclamation-triangle'],
    error: ['bg-[var(--bg-danger-light)] text-[var(--text-danger-strong)]', 'fa-times-circle'],
};
// The mark at the left edge of a row the bot comes to; a shadow, since the
// border colour of a row belongs to the dividers of the list.
const BOT_ROW_CLASS = 'shadow-[inset_4px_0_0_var(--text-success-strong)]';

function csrfHeaders() {
    const token = document.querySelector('meta[name="csrf-token"]')?.getAttribute('content');
    const headers = { 'Content-Type': 'application/json', Accept: 'application/json' };
    if (token) headers['X-CSRFToken'] = token;
    return headers;
}

/**
 * Wire the tab. tf(key, fallback, params) translates and showToast(message,
 * type) shows a message. The server renders the tab only for an account that
 * may use the calendar. load() reads the state and is called when the tab is
 * opened; it repeats itself until the tab or the page is hidden.
 */
export function initMeetingCalendar({ tf, showToast }) {
    // The result of the Microsoft sign-in comes back as ?calendar=<code>.
    const params = new URLSearchParams(window.location.search);
    const result = resultMessage(params.get('calendar'));
    if (params.has('calendar')) {
        params.delete('calendar');
        const query = params.toString();
        window.history.replaceState(null, '', window.location.pathname + (query ? `?${query}` : '') + window.location.hash);
    }
    if (result) showToast(tf(result.key, result.key), result.type);

    const el = (id) => document.getElementById(id);
    const panel = el('content-calendar');
    if (!panel) return { load: () => {} };
    const statusText = el('calendarStatusText');
    const errorText = el('calendarError');
    const statusDetail = el('calendarStatusDetail');
    const connectBtn = el('calendarConnectBtn');
    const connectLabel = el('calendarConnectLabel');
    const disconnectBtn = el('calendarDisconnectBtn');
    const form = el('calendarSettingsForm');
    const keywordRow = el('calendarKeywordRow');
    const keywordInput = el('calendarKeyword');
    const domains = el('calendarDomains');
    const section = el('calendarMeetingsSection');
    const list = el('calendarMeetings');
    const empty = el('calendarMeetingsEmpty');
    const help = el('calendarUpcomingHelp');
    const locale = window.i18n?.getIntlLocale?.();
    const loadError = () => tf('meetingCalendar.loadError', 'The calendar could not be loaded.');
    // The settings the form was filled with, and the meetings listed, as JSON.
    let filled = null;
    let listed = null;
    // Meetings whose full list of attendees is open, by id.
    const expanded = new Set();
    let shown = false;
    // Requests are numbered: an answer that a later request overtook is dropped.
    let lastRequest = 0;
    // Changes on their way; the state is not read again before they are answered.
    let changing = 0;
    let lastLoadAt = 0;
    let delay = REFRESH_DELAY_MS;
    let firstChecks = 0;
    // Failed requests in a row.
    let failures = 0;
    let timer = null;

    const modeInputs = () => Array.from(form.querySelectorAll('input[name="calendarMode"]'));
    const selectedMode = () => (modeInputs().find((input) => input.checked) || {}).value || 'off';
    const syncKeywordRow = () => { keywordRow.hidden = selectedMode() !== 'keyword'; };

    async function request(method, url, body) {
        let response;
        try {
            response = await fetch(url, {
                method, headers: csrfHeaders(), body: body === undefined ? undefined : JSON.stringify(body),
            });
        } catch (error) {
            throw new Error(loadError());
        }
        const data = await response.json().catch(() => null);
        if (!response.ok || !data) throw new Error((data && data.error) || loadError());
        if (!data.available) {
            throw new Error(tf('server.apiError.calendar_not_available', loadError()));
        }
        return data;
    }

    function renderConnection(connection) {
        statusDetail.hidden = true;
        disconnectBtn.hidden = !connection;
        connectBtn.hidden = Boolean(connection && connection.status !== 'reauth_required');
        connectLabel.textContent = connection
            ? tf('meetingCalendar.reconnect', 'Connect again')
            : tf('meetingCalendar.connect', 'Connect Outlook calendar');
        if (!connection) {
            statusText.textContent = tf('meetingCalendar.notConnected', 'No calendar is connected.');
            return;
        }
        statusText.textContent = connection.account_email
            ? tf('meetingCalendar.connectedAs', `Connected: ${connection.account_email}`, { account: connection.account_email })
            : tf('meetingCalendar.connected', 'Connected');
        let detail = '';
        if (connection.status === 'reauth_required') {
            detail = tf('meetingCalendar.connectionStatus.reauth_required',
                'Microsoft no longer accepts the connection. Connect your calendar again.');
        } else if (connection.status === 'error') {
            detail = tf('meetingCalendar.connectionStatus.error',
                'The last check of your calendar failed. Speakr tries again every minute.');
        } else if (connection.last_sync_at) {
            const time = new Date(connection.last_sync_at).toLocaleTimeString(locale, { hour: '2-digit', minute: '2-digit' });
            detail = tf('meetingCalendar.lastSync', `Last checked: ${time}`, { time });
        } else {
            detail = tf('meetingCalendar.neverSynced', 'Not checked yet. The first check follows within a minute.');
        }
        statusDetail.textContent = detail;
        statusDetail.hidden = false;
    }

    function renderSettings(data, saved) {
        const connection = data.connection;
        form.hidden = !connection;
        if (!connection) {
            filled = null;
            return;
        }
        const entered = { mode: selectedMode(), keyword: keywordInput.value };
        const stored = { mode: connection.mode, keyword: connection.keyword || data.default_keyword || '' };
        if (saved || !hasUnsavedSettings(entered, filled) || !hasUnsavedSettings(entered, stored)) {
            filled = stored;
            modeInputs().forEach((input) => { input.checked = input.value === filled.mode; });
            if (keywordInput.value !== filled.keyword) keywordInput.value = filled.keyword;
        }
        keywordInput.maxLength = data.keyword_max_length || 50;
        domains.textContent = (data.internal_domains || []).length ? `(${data.internal_domains.join(', ')})` : '';
        syncKeywordRow();
    }

    function choiceSelect(meeting) {
        const select = document.createElement('select');
        select.className = 'text-sm pl-2 pr-8 py-1 border border-[var(--border-secondary)] rounded-md bg-[var(--bg-input)] text-[var(--text-primary)]';
        select.setAttribute('aria-label', tf('meetingCalendar.choiceLabel', 'Bot for this meeting'));
        CHOICES.forEach((choice) => {
            const option = document.createElement('option');
            option.value = choice;
            option.textContent = tf(`meetingCalendar.choice.${choice}`, choice);
            option.selected = meeting.choice === choice;
            select.appendChild(option);
        });
        select.addEventListener('change', () => update(() =>
            request('PUT', `/api/meeting-calendar/meetings/${meeting.id}`, { choice: select.value })));
        return select;
    }

    // "Organizer: A · Attendees: B; C; D +5 more", the rest behind a button; null without people.
    function peopleLine(meeting) {
        const attendees = meeting.attendees || [];
        if (!meeting.organizer && !attendees.length) return null;
        const line = document.createElement('p');
        line.className = 'text-xs text-[var(--text-muted)] break-words';
        const names = document.createElement('span');
        const toggle = document.createElement('button');
        toggle.type = 'button';
        toggle.className = 'ml-1 text-[var(--text-accent)] hover:underline';
        const fill = () => {
            const open = expanded.has(meeting.id);
            const fold = foldAttendees(attendees, open);
            const parts = [];
            if (meeting.organizer) {
                parts.push(tf('meetingCalendar.organizer', `Organizer: ${meeting.organizer}`, { name: meeting.organizer }));
            }
            if (attendees.length) {
                const list = joinNames(fold.names);
                parts.push(tf('meetingCalendar.attendees', `Attendees: ${list}`, { names: list }));
            }
            names.textContent = parts.join(' · ');
            toggle.hidden = !open && !fold.more;
            toggle.textContent = open
                ? tf('meetingCalendar.fewerAttendees', 'Show fewer')
                : tf('meetingCalendar.moreAttendees', `+${fold.more} more`, { count: fold.more });
            toggle.setAttribute('aria-expanded', String(open));
        };
        toggle.addEventListener('click', () => {
            if (!expanded.delete(meeting.id)) expanded.add(meeting.id);
            fill();
        });
        fill();
        line.append(names, toggle);
        return line;
    }

    function statusBadge(meeting, status) {
        const words = document.createElement('span');
        words.textContent = tf(status.key, status.key);
        const why = reasonKey(meeting);
        if (why) words.textContent += ` (${tf(why, meeting.reason)})`;
        const badge = document.createElement('span');
        const [colors, symbol] = BADGES[status.tone] || [];
        if (colors) {
            badge.className = `pill-status text-xs whitespace-normal rounded-xl ${colors}`;
            const icon = document.createElement('i');
            icon.className = `fas ${symbol}`;
            icon.setAttribute('aria-hidden', 'true');
            badge.append(icon, words);
        } else {
            badge.className = 'text-xs text-[var(--text-muted)]';
            badge.append(words);
        }
        return badge;
    }

    function meetingRow(meeting) {
        const status = meetingStatus(meeting);
        const item = document.createElement('li');
        item.className = `p-3 flex flex-wrap items-center justify-between gap-3 ${status.tone === 'bot' ? BOT_ROW_CLASS : ''}`;
        const text = document.createElement('div');
        // On a phone the controls go below the text.
        text.className = 'min-w-0 w-full sm:w-auto sm:flex-1';
        const head = document.createElement('div');
        head.className = 'flex flex-wrap items-center gap-x-2 gap-y-1 mb-0.5';
        const title = document.createElement('p');
        title.className = 'min-w-0 text-sm font-medium text-[var(--text-primary)] truncate';
        title.textContent = meeting.title || tf('meetingCalendar.untitled', '(no subject)');
        const when = document.createElement('p');
        when.className = 'text-xs text-[var(--text-muted)]';
        const platform = meeting.platform ? ` · ${platformLabel(meeting.platform)}` : '';
        when.textContent = formatMeetingTime(meeting.start_at, meeting.end_at, locale) + platform;
        head.append(title, statusBadge(meeting, status));
        const people = peopleLine(meeting);
        text.append(head, when, ...(people ? [people] : []));
        item.appendChild(text);
        const actions = document.createElement('div');
        actions.className = 'flex items-center gap-2';
        if (canResume(meeting)) {
            const resume = document.createElement('button');
            resume.type = 'button';
            resume.className = 'text-sm px-2 py-1 border border-[var(--border-secondary)] rounded-md hover:bg-[var(--bg-secondary)] text-[var(--text-primary)]';
            resume.textContent = tf('meetingCalendar.resume', 'Resume series');
            resume.addEventListener('click', () => update(() =>
                request('POST', `/api/meeting-calendar/meetings/${meeting.id}/resume`)));
            actions.appendChild(resume);
        }
        if (canChoose(meeting)) actions.appendChild(choiceSelect(meeting));
        if (actions.children.length) item.appendChild(actions);
        return item;
    }

    function renderMeetings(data, refresh) {
        section.hidden = !data.connection;
        if (!data.connection) return;
        // Rows are replaced only for a change, and not under a choice list in use.
        const meetings = JSON.stringify(data.meetings || []);
        if (refresh && (meetings === listed || list.querySelector('select:focus'))) return;
        listed = meetings;
        help.textContent = tf('meetingCalendar.upcomingHelp',
            `The next ${data.lookahead_hours} hours of your calendar.`, { hours: data.lookahead_hours });
        list.replaceChildren(...(data.meetings || []).map(meetingRow));
        list.hidden = !(data.meetings || []).length;
        empty.hidden = Boolean((data.meetings || []).length);
    }

    // refresh: an answer nobody on the page asked for; saved: of the settings form.
    function render(data, { refresh = false, saved = false } = {}) {
        try {
            renderConnection(data.connection);
            renderSettings(data, saved);
            renderMeetings(data, refresh);
        } catch (error) {
            console.error('Meeting calendar could not be shown:', error);
            throw new Error(loadError());
        }
        shown = true;
        statusText.hidden = false;
        errorText.hidden = true;
        failures = 0;
        delay = refreshDelay(data.connection, firstChecks);
    }

    // What is on the page stays; before the first answer that is only "Loading".
    function showError(message) {
        if (errorText.textContent !== message) errorText.textContent = message;
        errorText.hidden = false;
        if (!shown) statusText.hidden = true;
    }

    const isOpen = () => !document.hidden && !panel.classList.contains('hidden');

    function schedule(wait) {
        clearTimeout(timer);
        timer = null;
        if (wait === null || changing || !isOpen()) return;
        timer = setTimeout(() => load(true), wait);
    }

    async function update(call, options) {
        const number = ++lastRequest;
        changing += 1;
        clearTimeout(timer);
        let failed = false;
        try {
            const data = await call();
            if (number === lastRequest) render(data, options);
        } catch (error) {
            showToast(error.message, 'error');
            failed = true;
        }
        changing -= 1;
        if (failed) load();
        else schedule(delay);
    }

    async function load(refresh = false) {
        const number = ++lastRequest;
        clearTimeout(timer);
        timer = null;
        if (!refresh) firstChecks = 0;
        lastLoadAt = Date.now();
        try {
            const data = await request('GET', '/api/meeting-calendar');
            if (number === lastRequest) render(data, { refresh });
            if (delay === FIRST_CHECK_DELAY_MS) firstChecks += 1;
        } catch (error) {
            if (number === lastRequest) showError(error.message);
            failures += 1;
            delay = retryDelay(failures);
        }
        schedule(delay);
    }

    // A hidden page asks nothing; one that is shown again catches up when due.
    document.addEventListener('visibilitychange', () => {
        if (delay !== null) schedule(Math.max(0, lastLoadAt + delay - Date.now()));
    });

    form.addEventListener('change', syncKeywordRow);
    form.addEventListener('submit', (event) => {
        event.preventDefault();
        update(async () => {
            const data = await request('PUT', '/api/meeting-calendar/settings',
                { mode: selectedMode(), keyword: keywordInput.value });
            showToast(tf('meetingCalendar.saved', 'Saved'), 'success');
            return data;
        }, { saved: true });
    });
    disconnectBtn.addEventListener('click', async () => {
        const confirmed = await window.confirmDialog({
            message: tf('meetingCalendar.disconnectConfirm',
                'Disconnect your calendar? Bots already in meetings stay; no new bots are sent from the calendar.'),
            confirmLabel: tf('meetingCalendar.disconnect', 'Disconnect'),
            danger: true,
        });
        if (confirmed) update(() => request('DELETE', '/api/meeting-calendar'));
    });

    return { load: () => load() };
}
